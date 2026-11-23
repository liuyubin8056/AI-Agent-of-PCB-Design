"""Local web UI: type a circuit in Chinese, get a KiCad schematic.

Standard library only.  The page talks to this server over JSON; heavy work
runs in a worker thread and the browser polls ``/api/jobs/<id>`` for progress.

    python -m nl2board.cli web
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
from .config import RUNS_DIR
from .runstore import RunStore

WEB_DIR = Path(__file__).resolve().parent / "web"

_JOBS: dict[str, dict] = {}
_JOBS_LOCK = threading.Lock()
_RUN_LOCK = threading.Lock()  # one generation at a time keeps the LLM cache sane


def _new_job(prompt: str, parent_run: str | None, instruction: str | None) -> str:
    job_id = uuid.uuid4().hex[:12]
    with _JOBS_LOCK:
        _JOBS[job_id] = {
            "id": job_id,
            "state": "queued",
            "prompt": prompt,
            "parent_run": parent_run,
            "instruction": instruction,
            "log": [],
            "report": None,
            "error": None,
            "started": time.time(),
        }
    thread = threading.Thread(
        target=_run_job, args=(job_id, prompt, parent_run, instruction), daemon=True
    )
    thread.start()
    return job_id


def _append(job_id: str, line: str) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is not None:
            job["log"].append(line)
            if len(job["log"]) > 800:
                del job["log"][:200]


def _run_job(job_id: str, prompt: str, parent_run: str | None, instruction: str | None) -> None:
    with _JOBS_LOCK:
        job = _JOBS[job_id]
        job["state"] = "running"

    def sink(line: str) -> None:
        _append(job_id, line)

    with _RUN_LOCK:
        pipeline.LOGGER = sink
        try:
            options = pipeline.Options()
            if parent_run:
                seed = _load_seed(parent_run)
                options.seed_design = seed
                options.instruction = instruction or ""
                options.parent_run = parent_run
            report = pipeline.run(prompt, options)
            with _JOBS_LOCK:
                job["report"] = report
                job["state"] = "done"
        except Exception as exc:  # surface the error in the page instead of crashing
            traceback.print_exc()
            with _JOBS_LOCK:
                job["state"] = "error"
                job["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            pipeline.LOGGER = None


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


def _safe_run_file(run_id: str, rest: str) -> Path | None:
    base = (RUNS_DIR / run_id).resolve()
    target = (base / rest).resolve()
    if base not in target.parents and target != base:
        return None
    return target if target.is_file() else None


class Handler(BaseHTTPRequestHandler):
    server_version = "nl2board"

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
        if path == "/api/runs":
            self._json(200, {"runs": _list_runs()})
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
                    "error": job["error"],
                    "report": job["report"],
                }
            self._json(200, payload)
            return
        if path.startswith("/api/run/"):
            run_id = path.split("/")[3]
            report_path = _safe_run_file(run_id, "09_report.json")
            if report_path is not None:
                self._json(200, json.loads(report_path.read_text(encoding="utf-8")))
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
        if path == "/api/run":
            prompt = str(body.get("prompt") or "").strip()
            if not prompt:
                self._json(400, {"error": "prompt is empty"})
                return
            job_id = _new_job(prompt, None, None)
            self._json(200, {"job_id": job_id})
            return
        if path == "/api/modify":
            run_id = str(body.get("run_id") or "").strip()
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
            job_id = _new_job(prompt, run_id, instruction)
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


def serve(host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), Handler)
    return httpd
