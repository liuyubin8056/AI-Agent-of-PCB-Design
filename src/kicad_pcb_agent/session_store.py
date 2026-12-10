"""Local persistence for web conversations, context and text references."""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path

SESSION_ID = re.compile(r"^[0-9a-f]{32}$")
MAX_CONTEXT_CHARS = 20_000
MAX_REFERENCE_CHARS = 50_000
MAX_SESSION_REFERENCE_CHARS = 120_000
MAX_REFERENCES = 8
TEXT_EXTENSIONS = {
    ".c",
    ".cc",
    ".cfg",
    ".cpp",
    ".css",
    ".csv",
    ".h",
    ".hpp",
    ".html",
    ".ini",
    ".js",
    ".json",
    ".kicad_pcb",
    ".kicad_sch",
    ".kicad_sym",
    ".log",
    ".md",
    ".py",
    ".sh",
    ".sql",
    ".svg",
    ".tcl",
    ".toml",
    ".ts",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
}


class SessionError(ValueError):
    """Raised when a session request is invalid or references missing data."""


class SessionStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def create(self, title: str = "新会话") -> dict:
        with self._lock:
            session_id = uuid.uuid4().hex
            now = time.time()
            data = {
                "id": session_id,
                "title": self._title(title),
                "context": "",
                "references": [],
                "messages": [],
                "created": now,
                "updated": now,
            }
            self._save(data)
            return data

    def list(self) -> list[dict]:
        with self._lock:
            sessions = []
            for path in self.root.glob("*.json"):
                data = self._read(path)
                messages = data.get("messages", [])
                last_run = ""
                for message in reversed(messages):
                    if message.get("run_id"):
                        last_run = message["run_id"]
                        break
                sessions.append(
                    {
                        "id": data["id"],
                        "title": data["title"],
                        "updated": data["updated"],
                        "message_count": len(messages),
                        "last_run": last_run,
                        "empty": not messages and not data.get("context") and not data.get("references"),
                    }
                )
            return sorted(sessions, key=lambda item: item["updated"], reverse=True)

    def get(self, session_id: str) -> dict:
        with self._lock:
            return self._read(self._path(session_id))

    def update(self, session_id: str, *, title: str | None = None, context: str | None = None) -> dict:
        with self._lock:
            data = self.get(session_id)
            if title is not None:
                data["title"] = self._title(title)
            if context is not None:
                if not isinstance(context, str) or len(context) > MAX_CONTEXT_CHARS:
                    raise SessionError(
                        f"context must be text of at most {MAX_CONTEXT_CHARS} characters"
                    )
                data["context"] = context
            data["updated"] = time.time()
            self._save(data)
            return data

    def add_reference(self, session_id: str, name: str, content: str) -> dict:
        with self._lock:
            data = self.get(session_id)
            clean_name = str(name).replace("\\", "/").rsplit("/", 1)[-1].strip()
            suffix = Path(clean_name).suffix.lower()
            if not clean_name or suffix not in TEXT_EXTENSIONS:
                raise SessionError("reference must be a supported text, source, or KiCad file")
            if not isinstance(content, str) or "\x00" in content:
                raise SessionError("reference content must be valid text")
            if len(content) > MAX_REFERENCE_CHARS:
                raise SessionError(
                    f"reference exceeds the {MAX_REFERENCE_CHARS}-character limit"
                )
            if len(data["references"]) >= MAX_REFERENCES:
                raise SessionError(f"a session can contain at most {MAX_REFERENCES} references")
            total_chars = sum(len(item["content"]) for item in data["references"])
            if total_chars + len(content) > MAX_SESSION_REFERENCE_CHARS:
                raise SessionError(
                    f"session references exceed the {MAX_SESSION_REFERENCE_CHARS}-character limit"
                )
            reference = {
                "id": uuid.uuid4().hex,
                "name": clean_name,
                "content": content,
                "chars": len(content),
            }
            data["references"].append(reference)
            data["updated"] = time.time()
            self._save(data)
            return reference

    def remove_reference(self, session_id: str, reference_id: str) -> dict:
        with self._lock:
            data = self.get(session_id)
            remaining = [ref for ref in data["references"] if ref["id"] != reference_id]
            if len(remaining) == len(data["references"]):
                raise SessionError("reference not found")
            data["references"] = remaining
            data["updated"] = time.time()
            self._save(data)
            return data

    def append_message(
        self,
        session_id: str,
        *,
        role: str,
        content: str,
        run_id: str | None = None,
        agent_role: str | None = None,
        meta: dict | None = None,
    ) -> dict:
        with self._lock:
            if role not in ("user", "assistant"):
                raise SessionError("message role must be user or assistant")
            data = self.get(session_id)
            message = {
                "id": uuid.uuid4().hex,
                "role": role,
                "agent_role": agent_role or ("user" if role == "user" else "orchestrator"),
                "content": content,
                "run_id": run_id,
                "created": time.time(),
            }
            if meta:
                message["meta"] = dict(meta)
            data["messages"].append(message)
            data["updated"] = message["created"]
            self._save(data)
            return message

    def delete(self, session_id: str) -> None:
        with self._lock:
            try:
                self._path(session_id).unlink(missing_ok=False)
            except FileNotFoundError as exc:
                raise SessionError("session not found") from exc

    def _path(self, session_id: str) -> Path:
        if not SESSION_ID.fullmatch(session_id):
            raise SessionError("invalid session id")
        return self.root / f"{session_id}.json"

    def _read(self, path: Path) -> dict:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise SessionError("session not found") from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise SessionError(f"could not read session: {exc}") from exc
        if not isinstance(data, dict):
            raise SessionError("session data must be an object")
        return data

    def _save(self, data: dict) -> None:
        path = self._path(data["id"])
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)

    @staticmethod
    def _title(value: str) -> str:
        if not isinstance(value, str):
            raise SessionError("title must be text")
        title = value.strip()[:120]
        return title or "新会话"
