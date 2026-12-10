"""Local web UI: type a circuit in Chinese, get a KiCad schematic.

Standard library only.  The page talks to this server over JSON; heavy work
runs in a worker thread and the browser polls ``/api/jobs/<id>`` for progress.

    python -m kicad_pcb_agent.cli web
"""

from __future__ import annotations

import json
import mimetypes
import os
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import pipeline
from .clarify import build_clarification, confirmed_prompt
from .config import RUNS_DIR
from .runstore import RunStore
from .session_store import SessionError, SessionStore

WEB_DIR = Path(__file__).resolve().parent / "web"
SESSION_STORE = SessionStore(RUNS_DIR / "sessions")

_JOBS: dict[str, dict] = {}
_JOBS_LOCK = threading.Lock()


def _new_job(
    prompt: str,
    parent_run: str | None,
    instruction: str | None,
    session_id: str | None = None,
    pcb: bool = True,
    record_user: bool = True,
) -> str:
    session_context = ""
    reference_files: list[dict] = []
    if session_id:
        session = SESSION_STORE.get(session_id)
        if not session["messages"] and session["title"] == "新会话":
            session = SESSION_STORE.update(
                session_id, title=instruction if instruction else prompt
            )
        history = session["messages"][-12:]
        history_text = "\n".join(
            f"{item['role']} ({item.get('agent_role', item['role'])}): "
            f"{str(item.get('content', ''))[:2000]}"
            for item in history
        )
        session_context = session.get("context", "")
        if history_text:
            session_context += (
                ("\n\n" if session_context else "")
                + "最近会话记录：\n"
                + history_text
            )
        reference_files = session.get("references", [])
        if record_user:
            SESSION_STORE.append_message(
                session_id,
                role="user",
                content=instruction if instruction else prompt,
                run_id=parent_run,
            )
    job_id = uuid.uuid4().hex[:12]
    with _JOBS_LOCK:
        _JOBS[job_id] = {
            "id": job_id,
            "state": "queued",
            "prompt": prompt,
            "parent_run": parent_run,
            "instruction": instruction,
            "session_id": session_id,
            "pcb": pcb,
            "log": [],
            "events": [],
            "report": None,
            "error": None,
            "started": time.time(),
        }
    thread = threading.Thread(
        target=_run_job,
        args=(job_id, prompt, parent_run, instruction, session_id, session_context, reference_files, pcb),
        daemon=True,
    )
    thread.start()
    return job_id


def _append_event(job_id: str, event: dict) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            return
        payload = dict(event)
        payload.setdefault("ts", time.time())
        job["events"].append(payload)
        if len(job["events"]) > 600:
            del job["events"][:200]


def _append(job_id: str, line: str) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is not None:
            job["log"].append(line)
            if len(job["log"]) > 800:
                del job["log"][:200]


def _run_job(
    job_id: str,
    prompt: str,
    parent_run: str | None,
    instruction: str | None,
    session_id: str | None,
    session_context: str,
    reference_files: list[dict],
    pcb: bool = True,
) -> None:
    with _JOBS_LOCK:
        job = _JOBS[job_id]
        job["state"] = "running"

    def sink(line: str) -> None:
        _append(job_id, line)

    def event_sink(event: dict) -> None:
        _append_event(job_id, event)

    try:
        options = pipeline.Options(
            session_id=session_id,
            session_context=session_context,
            reference_files=reference_files,
            pcb=bool(pcb),
            logger=sink,
            event_sink=event_sink,
        )
        if parent_run:
            seed = _load_seed(parent_run)
            options.seed_design = seed
            options.instruction = instruction or ""
            options.parent_run = parent_run
        report = pipeline.run(prompt, options)
        if session_id:
            SESSION_STORE.append_message(
                session_id,
                role="assistant",
                content=(
                    f"生成完成：{report.get('spec', {}).get('title', '未命名')}，"
                    f"状态 {report.get('status', 'unknown')}。"
                ),
                run_id=report.get("run_id"),
                agent_role="orchestrator",
            )
        with _JOBS_LOCK:
            job["report"] = report
            job["run_id"] = report.get("run_id")
            job["state"] = "done"
    except Exception as exc:  # surface the error in the page instead of crashing
        traceback.print_exc()
        if isinstance(exc, json.JSONDecodeError):
            _append_event(job_id, {"kind": "error", "title": "模型 JSON 解析失败",
                                   "detail": str(exc)})
        error = f"{type(exc).__name__}: {exc}"
        if session_id:
            try:
                SESSION_STORE.append_message(
                    session_id,
                    role="assistant",
                    content=f"生成失败：{error}",
                    agent_role="orchestrator",
                )
            except SessionError as store_exc:
                error += f"; could not save session result: {store_exc}"
        with _JOBS_LOCK:
            job["state"] = "error"
            job["error"] = error
    finally:
        _persist_job(job_id)


def _persist_job(job_id: str) -> None:
    """Save log + agent events beside the run so history bubbles can replay them."""
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            return
        run_id = job.get("run_id")
        payload = {
            "job_id": job_id,
            "session_id": job.get("session_id"),
            "state": job.get("state"),
            "error": job.get("error"),
            "started": job.get("started"),
            "log": list(job.get("log") or [])[-800:],
            "events": list(job.get("events") or [])[-600:],
        }
    if not run_id:
        return
    path = RUNS_DIR / run_id / "web_job.json"
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _active_jobs() -> dict[str, dict]:
    with _JOBS_LOCK:
        return {
            job_id: {
                "id": job_id,
                "session_id": job.get("session_id"),
                "state": job.get("state"),
                "started": job.get("started"),
                "prompt": job.get("prompt"),
            }
            for job_id, job in _JOBS.items()
            if job.get("state") in ("queued", "running")
        }


def _session_active_job(session_id: str | None) -> dict | None:
    if not session_id:
        return None
    for item in _active_jobs().values():
        if item.get("session_id") == session_id:
            return item
    return None


def _load_seed(run_id: str) -> dict:
    path = RUNS_DIR / run_id / "02_design_reviewed.json"
    if not path.exists():
        path = RUNS_DIR / run_id / "02_design.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _list_runs() -> list[dict]:
    out: list[dict] = []
    if not RUNS_DIR.is_dir():
        return out
    for manifest in RUNS_DIR.glob("*/manifest.json"):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        run_dir = manifest.parent
        data["run_id"] = run_dir.name
        data["has_schematic"] = (run_dir / "schematic.kicad_sch").exists()
        data["mtime"] = (run_dir / "manifest.json").stat().st_mtime
        out.append(data)
    out.sort(key=lambda item: item.get("mtime", 0), reverse=True)
    return out


def _run_summary(run_id: str) -> dict | None:
    run_dir = RUNS_DIR / run_id
    manifest = run_dir / "manifest.json"
    if not manifest.is_file():
        return None
    summary = {"run_id": run_id}
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        summary.update(
            {
                "title": data.get("title") or data.get("spec", {}).get("title") or run_id,
                "prompt": data.get("prompt", ""),
                "status": data.get("status", ""),
                "mtime": manifest.stat().st_mtime,
            }
        )
    except (OSError, ValueError):
        pass
    report = run_dir / "09_report.json"
    if report.is_file():
        try:
            payload = json.loads(report.read_text(encoding="utf-8"))
            summary["status"] = payload.get("status", summary.get("status", ""))
            summary["review1"] = (payload.get("review1") or {}).get("verdict")
            summary["review2"] = (payload.get("review2") or {}).get("verdict")
            summary["components"] = len((payload.get("ir") or {}).get("components", []))
        except (OSError, ValueError):
            pass
    return summary


def _safe_run_file(run_id: str, rest: str) -> Path | None:
    base = (RUNS_DIR / run_id).resolve()
    target = (base / rest).resolve()
    if base not in target.parents and target != base:
        return None
    return target if target.is_file() else None


class Handler(BaseHTTPRequestHandler):
    server_version = "kicad_pcb_agent"

    # ------------------------------------------------------------------ helpers
    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict | list) -> None:
        self._send(
            code,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def log_message(self, fmt: str, *args) -> None:  # quieter console
        return

    # --------------------------------------------------------------------- GET
    def do_GET(self) -> None:  # noqa: N802
        path = unquote(urlparse(self.path).path)
        if path in ("/", "/index.html"):
            page = WEB_DIR / "index.html"
            if not page.is_file():
                self._json(500, {"error": "web/index.html missing"})
                return
            self._send(200, page.read_bytes(), "text/html; charset=utf-8")
            return
        if path == "/api/health":
            self._json(
                200,
                {
                    "ok": True,
                    "service": "kicad_pcb_agent",
                    "version": "2025.12",
                    "routes": [
                        "GET /api/health",
                        "GET /api/runs",
                        "POST /api/sessions",
                        "POST /api/sessions/<id>/run",
                        "GET /api/jobs/<id>",
                    ],
                    "features": {"events": True, "sessions": True, "concurrent": True},
                    "cwd": str(RUNS_DIR.parent),
                },
            )
            return
        if path == "/api/runs":
            self._json(200, {"runs": _list_runs()})
            return
        if path == "/api/sessions":
            try:
                sessions = SESSION_STORE.list()
                active = _active_jobs()
                by_session = {
                    job["session_id"]: job
                    for job in active.values()
                    if job.get("session_id")
                }
                for item in sessions:
                    summary = _run_summary(item.get("last_run") or "")
                    if summary:
                        item["last_status"] = summary.get("status")
                        item["last_title"] = summary.get("title")
                    job = by_session.get(item.get("id"))
                    if job:
                        item["running_job"] = job["id"]
                        item["running_state"] = job["state"]
                self._json(200, {"sessions": sessions})
            except SessionError as exc:
                self._json(500, {"error": str(exc)})
            return
        if path.startswith("/api/sessions/"):
            session_id = path.rsplit("/", 1)[-1]
            try:
                session = SESSION_STORE.get(session_id)
                run_ids = []
                for message in session.get("messages", []):
                    rid = message.get("run_id")
                    if rid and rid not in run_ids:
                        run_ids.append(rid)
                session["runs"] = [_run_summary(rid) for rid in run_ids if _run_summary(rid)]
                active = _session_active_job(session.get("id"))
                if active:
                    session["running_job"] = active["id"]
                    session["running_state"] = active["state"]
                self._json(200, session)
            except SessionError as exc:
                code = 404 if "not found" in str(exc) else 400
                self._json(code, {"error": str(exc)})
            return
        if path == "/api/jobs":
            self._json(200, {"jobs": list(_active_jobs().values())})
            return
        if path.startswith("/api/jobs/"):
            job_id = path.rsplit("/", 1)[-1]
            with _JOBS_LOCK:
                job = _JOBS.get(job_id)
                if job is None:
                    self._json(404, {"error": "unknown job"})
                    return
                payload = {
                    "id": job["id"],
                    "state": job["state"],
                    "log": job["log"][-120:],
                    "events": job["events"][-400:],
                    "error": job["error"],
                    "report": job["report"],
                    "run_id": job.get("run_id"),
                    "session_id": job.get("session_id"),
                }
            self._json(200, payload)
            return
        if path.startswith("/api/run/") and path.endswith("/job"):
            run_id = path.split("/")[3]
            job_path = _safe_run_file(run_id, "web_job.json")
            if job_path is None:
                self._json(200, {"log": [], "events": [], "missing": True})
                return
            try:
                payload = json.loads(job_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                payload = {"log": [], "events": [], "missing": True}
            self._json(200, payload)
            return
        if path.startswith("/api/run/") and path.endswith("/prompt-trace"):
            run_id = path.split("/")[3]
            trace_path = _safe_run_file(run_id, "prompt_trace.jsonl")
            if trace_path is None:
                self._json(404, {"error": "prompt trace not found"})
                return
            calls = [
                json.loads(line)
                for line in trace_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            manifest_path = _safe_run_file(run_id, "manifest.json")
            manifest = (
                json.loads(manifest_path.read_text(encoding="utf-8"))
                if manifest_path is not None
                else {}
            )
            self._json(
                200,
                {
                    "calls": calls,
                    "skills": [
                        {
                            "name": "可复用电路积木",
                            "source": "src/kicad_pcb_agent/knowledge/blocks.json",
                            "sent_to_model": manifest.get("mode", "block") == "block",
                        },
                        {
                            "name": "kicad-happy 原理图分析器",
                            "source": ".agents/skills/kicad/scripts/analyze_schematic.py",
                            "sent_to_model": False,
                        },
                    ],
                    "note": "分析器是确定性本地工具，不是发送给大模型的 Agent Skill。",
                },
            )
            return
        if path.startswith("/api/run/"):
            run_id = path.split("/")[3]
            report_path = _safe_run_file(run_id, "09_report.json")
            if report_path is not None:
                payload = json.loads(report_path.read_text(encoding="utf-8"))
                payload.setdefault("run_id", run_id)
                self._json(200, payload)
                return
            manifest_path = _safe_run_file(run_id, "manifest.json")
            if manifest_path is None:
                self._json(404, {"error": "run not found"})
                return
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            # Older runs predate 09_report.json: expose what the manifest has.
            self._json(
                200,
                {
                    "run_id": run_id,
                    "prompt": data.get("prompt", ""),
                    "status": data.get("status", "unknown"),
                    "spec": data.get("spec") or {"title": data.get("title", "")},
                    "ir": {"components": [], "nets": [], "no_connect": []},
                    "diagnostics": [],
                    "erc": [],
                    "review1": None,
                    "review2": None,
                    "artifacts": data.get("artifacts") or {},
                    "stats": data.get("stats") or {},
                    "legacy": True,
                },
            )
            return
            return
        if path.startswith("/run/"):
            parts = path[len("/run/") :].split("/", 1)
            if len(parts) != 2:
                self._json(404, {"error": "bad path"})
                return
            target = _safe_run_file(parts[0], parts[1])
            if target is None:
                self._json(404, {"error": "file not found"})
                return
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if target.suffix == ".kicad_sch":
                ctype = "text/plain; charset=utf-8"
            self._send(200, target.read_bytes(), ctype)
            return
        self._json(404, {"error": "not found"})

    # -------------------------------------------------------------------- POST
    def do_POST(self) -> None:  # noqa: N802
        path = unquote(urlparse(self.path).path)
        body = self._read_body()
        if path == "/api/chat/clarify":
            message = str(body.get("message") or "").strip()
            session_id = str(body.get("session_id") or "").strip()
            run_id = str(body.get("run_id") or "").strip() or None
            if not message or not session_id:
                self._json(400, {"error": "message and session_id are required"})
                return
            try:
                session = SESSION_STORE.get(session_id)
                if not session.get("messages") and session.get("title") == "新会话":
                    session = SESSION_STORE.update(session_id, title=message)
            except SessionError as exc:
                self._json(404, {"error": str(exc)})
                return
            history = body.get("history")
            if not isinstance(history, list) or not history:
                history = session.get("messages", [])[-10:]
            try:
                brief = build_clarification(
                    message,
                    session_context=str(session.get("context") or ""),
                    history=history,
                    run_id=run_id,
                )
            except Exception as exc:  # keep the page alive; show why
                self._json(500, {"error": f"clarify failed: {type(exc).__name__}: {exc}"})
                return
            try:
                SESSION_STORE.append_message(
                    session_id,
                    role="user",
                    content=message,
                    run_id=run_id,
                )
                SESSION_STORE.append_message(
                    session_id,
                    role="assistant",
                    content=str(brief.get("summary") or ""),
                    agent_role="clarifier",
                    meta={"kind": "brief", "brief": brief},
                )
            except SessionError as exc:
                self._json(400, {"error": str(exc)})
                return
            self._json(200, brief)
            return
        if path == "/api/chat/start":
            session_id = str(body.get("session_id") or "").strip()
            brief = body.get("brief") if isinstance(body.get("brief"), dict) else {}
            run_id = str(body.get("run_id") or "").strip() or None
            if not session_id or not brief:
                self._json(400, {"error": "session_id and brief are required"})
                return
            pcb = bool(body.get("pcb", True))
            if run_id:
                try:
                    report = json.loads(
                        (_safe_run_file(run_id, "09_report.json") or Path()).read_text(encoding="utf-8")
                    )
                except (OSError, ValueError):
                    self._json(404, {"error": "run not found"})
                    return
                instruction = str(brief.get("instruction") or brief.get("raw") or "").strip()
                prompt = str(report.get("prompt") or "") + "\n\n修改要求：" + instruction
                extra = confirmed_prompt({**brief, "prompt": ""})
                if extra:
                    prompt += "\n\n" + extra
                try:
                    job_id = _new_job(
                        prompt, run_id, instruction, session_id, pcb=pcb, record_user=False
                    )
                except SessionError as exc:
                    self._json(404, {"error": str(exc)})
                    return
            else:
                prompt = confirmed_prompt(brief).strip()
                if not prompt:
                    self._json(400, {"error": "brief has no prompt"})
                    return
                try:
                    job_id = _new_job(
                        prompt, None, None, session_id, pcb=pcb, record_user=False
                    )
                except SessionError as exc:
                    self._json(404, {"error": str(exc)})
                    return
            self._json(200, {"job_id": job_id, "prompt": prompt})
            return
        if path == "/api/sessions":
            try:
                if not body.get("fresh"):
                    for item in SESSION_STORE.list():
                        if item.get("empty"):
                            existing = SESSION_STORE.get(item["id"])
                            existing["reused"] = True
                            self._json(200, existing)
                            return
                session = SESSION_STORE.create(str(body.get("title") or "新会话"))
            except SessionError as exc:
                self._json(400, {"error": str(exc)})
                return
            self._json(201, session)
            return
        if path.startswith("/api/sessions/"):
            parts = path.strip("/").split("/")
            if len(parts) == 4 and parts[3] == "update":
                session_id = parts[2]
                try:
                    session = SESSION_STORE.update(
                        session_id,
                        title=body.get("title") if "title" in body else None,
                        context=body.get("context") if "context" in body else None,
                    )
                    self._json(200, session)
                except SessionError as exc:
                    code = 404 if "not found" in str(exc) else 400
                    self._json(code, {"error": str(exc)})
                return
            if len(parts) == 4 and parts[3] == "references":
                session_id = parts[2]
                try:
                    reference = SESSION_STORE.add_reference(
                        session_id,
                        str(body.get("name") or ""),
                        body.get("content"),
                    )
                    self._json(201, reference)
                except SessionError as exc:
                    code = 404 if "not found" in str(exc) else 400
                    self._json(code, {"error": str(exc)})
                return
            if len(parts) == 4 and parts[3] == "run":
                session_id = parts[2]
                prompt = str(body.get("prompt") or "").strip()
                if not prompt:
                    self._json(400, {"error": "prompt is empty"})
                    return
                try:
                    job_id = _new_job(
                        prompt, None, None, session_id, pcb=bool(body.get("pcb", True))
                    )
                except SessionError as exc:
                    code = 404 if "not found" in str(exc) else 400
                    self._json(code, {"error": str(exc)})
                    return
                self._json(200, {"job_id": job_id})
                return
        if path == "/api/run":
            prompt = str(body.get("prompt") or "").strip()
            if not prompt:
                self._json(400, {"error": "prompt is empty"})
                return
            job_id = _new_job(
                prompt, None, None, pcb=bool(body.get("pcb", True))
            )
            self._json(200, {"job_id": job_id})
            return
        if path == "/api/modify":
            run_id = str(body.get("run_id") or "").strip()
            session_id = str(body.get("session_id") or "").strip() or None
            instruction = str(body.get("instruction") or "").strip()
            if not instruction:
                self._json(400, {"error": "instruction is empty"})
                return
            try:
                report = json.loads(
                    (_safe_run_file(run_id, "09_report.json") or Path()).read_text(encoding="utf-8")
                )
            except (OSError, ValueError):
                self._json(404, {"error": "run not found"})
                return
            prompt = (
                str(report.get("prompt") or "")
                + "\n\n修改要求："
                + instruction
            )
            try:
                job_id = _new_job(
                    prompt,
                    run_id,
                    instruction,
                    session_id,
                    pcb=bool(body.get("pcb", True)),
                )
            except SessionError as exc:
                code = 404 if "not found" in str(exc) else 400
                self._json(code, {"error": str(exc)})
                return
            self._json(200, {"job_id": job_id})
            return
        if path == "/api/open":
            run_id = str(body.get("run_id") or "").strip()
            artifact = str(body.get("artifact") or "schematic.kicad_sch").strip()
            target = _safe_run_file(run_id, artifact)
            if target is None:
                self._json(404, {"error": "file not found"})
                return
            try:
                os.startfile(str(target))  # noqa: S606 - intended: open in KiCad
                self._json(200, {"ok": True, "path": str(target)})
            except OSError as exc:
                self._json(200, {"ok": False, "path": str(target), "error": str(exc)})
            return
        self._json(404, {"error": "not found"})

    def do_DELETE(self) -> None:  # noqa: N802
        parts = unquote(urlparse(self.path).path).strip("/").split("/")
        if parts[:2] != ["api", "sessions"]:
            self._json(404, {"error": "not found"})
            return
        if len(parts) == 5 and parts[3] == "references":
            try:
                SESSION_STORE.remove_reference(parts[2], parts[4])
            except SessionError as exc:
                code = 404 if "not found" in str(exc) else 400
                self._json(code, {"error": str(exc)})
                return
            self._json(200, {"ok": True})
            return
        if len(parts) != 3:
            self._json(404, {"error": "not found"})
            return
        try:
            SESSION_STORE.delete(parts[2])
        except SessionError as exc:
            code = 404 if "not found" in str(exc) else 400
            self._json(code, {"error": str(exc)})
        except OSError as exc:
            self._json(500, {"error": f"could not delete session: {exc}"})
        else:
            self._json(200, {"ok": True})


def serve(host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), Handler)
    return httpd
