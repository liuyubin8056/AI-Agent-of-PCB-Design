"""Thin stdio client for the KiCAD-MCP-Server (Node + Python bridge).

The project emits KiCad files with deterministic code and uses an external
"referee" for validation.  Historically that referee was ``kicad-cli``; the
same checks are also exposed by KiCAD-MCP-Server, which additionally offers
rendered views of the schematic.  This module speaks just enough MCP
(JSON-RPC 2.0 over stdio) to call those tools, and degrades gracefully when
the server is not installed so the CLI path keeps working.

Environment:
    KICAD_MCP_DIR     directory that contains ``dist/index.js``
    KICAD_PYTHON      python executable with the KiCad bridge dependencies
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

DEFAULT_TIMEOUT = 300.0
PROTOCOL_VERSION = "2025-06-18"


class MCPError(RuntimeError):
    pass


def find_server_dir() -> Path | None:
    """Locate a built KiCAD-MCP-Server checkout."""
    candidates: list[Path] = []
    env = os.environ.get("KICAD_MCP_DIR")
    if env:
        candidates.append(Path(env))
    here = Path(__file__).resolve()
    # src/kicad_pcb_agent/mcp_kicad.py -> <project>/tools/KiCAD-MCP-Server
    for parent in here.parents:
        candidates.append(parent / "tools" / "KiCAD-MCP-Server")
    for candidate in candidates:
        if (candidate / "dist" / "index.js").exists():
            return candidate
    return None


def find_kicad_python() -> str | None:
    for env in ("KICAD_PYTHON", "KICAD_PCB_AGENT_KICAD_PYTHON"):
        value = os.environ.get(env)
        if value and Path(value).exists():
            return value
    try:
        from .config import find_kicad_cli

        cli = find_kicad_cli()
        if cli is not None:
            candidate = cli.parent / "python.exe"
            if candidate.exists():
                return str(candidate)
    except Exception:  # pragma: no cover
        pass
    for candidate in (
        Path(r"C:\Program Files\KiCad\10.0\bin\python.exe"),
        Path(r"C:\Program Files\KiCad\9.0\bin\python.exe"),
        Path(r"C:\Program Files\KiCad\8.0\bin\python.exe"),
    ):
        if candidate.exists():
            return str(candidate)
    return None


class KicadMCP:
    """Minimal MCP client: initialize, tools/call, close."""

    def __init__(
        self,
        directory: Path | None = None,
        node: str = "node",
        python: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.directory = Path(directory) if directory else find_server_dir()
        if not self.directory or not (self.directory / "dist" / "index.js").exists():
            raise MCPError("KiCAD-MCP-Server not found (set KICAD_MCP_DIR)")
        self.node = node
        self.python = python or find_kicad_python()
        self.timeout = timeout
        self._proc: subprocess.Popen | None = None
        self._next_id = 0
        self._lock = threading.Lock()

    # -------------------------------------------------------------- lifecycle
    def __enter__(self) -> "KicadMCP":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def start(self) -> None:
        env = dict(os.environ)
        env["LOG_LEVEL"] = env.get("LOG_LEVEL", "error")
        env["PYTHONIOENCODING"] = "utf-8"
        if self.python:
            env["KICAD_PYTHON"] = self.python
        env.pop("PYTHONPATH", None)  # let the server derive KiCad site-packages
        self._proc = subprocess.Popen(
            [self.node, "dist/index.js"],
            cwd=str(self.directory),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "kicad_pcb_agent", "version": "0.1"},
            },
        )
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def close(self) -> None:
        if not self._proc:
            return
        try:
            if self._proc.stdin:
                self._proc.stdin.close()
        except OSError:
            pass
        try:
            self._proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._proc.kill()
        self._proc = None

    # ---------------------------------------------------------------- protocol
    def _send(self, payload: dict[str, Any]) -> None:
        assert self._proc and self._proc.stdin
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

    def _request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self._proc and self._proc.stdout
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
            if params is not None:
                message["params"] = params
            self._send(message)
            while True:
                line = self._proc.stdout.readline()
                if not line:
                    raise MCPError("KiCAD-MCP-Server exited unexpectedly")
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if payload.get("id") != request_id:
                    continue
                if "error" in payload:
                    raise MCPError(str(payload["error"]))
                return payload.get("result") or {}

    def call(self, tool: str, arguments: dict[str, Any]) -> tuple[str, list[bytes]]:
        """Call a tool, returning (joined text, image bytes)."""
        result = self._request("tools/call", {"name": tool, "arguments": arguments})
        texts: list[str] = []
        images: list[bytes] = []
        for item in result.get("content") or []:
            if item.get("type") == "text":
                texts.append(str(item.get("text", "")))
            elif item.get("type") == "image":
                images.append(base64.b64decode(item.get("data", "")))
        return "\n".join(texts), images

    # ----------------------------------------------------------------- helpers
    def erc(self, schematic: Path) -> tuple[int, str]:
        text, _ = self.call("run_erc", {"schematicPath": str(Path(schematic))})
        count = 0
        for token in text.replace(",", " ").split():
            if token.isdigit():
                count = int(token)
                break
        return count, text

    def view_png(self, schematic: Path, out_png: Path, width: int = 1600, height: int = 1200) -> Path | None:
        text, images = self.call(
            "get_schematic_view",
            {
                "schematicPath": str(Path(schematic)),
                "format": "png",
                "width": width,
                "height": height,
            },
        )
        if images:
            out_png = Path(out_png)
            out_png.parent.mkdir(parents=True, exist_ok=True)
            out_png.write_bytes(images[0])
            return out_png
        if "<svg" in text and "No PNG converter" in text:
            raise MCPError("MCP server has no PNG converter; install pymupdf for KICAD_PYTHON")
        return None

    def export_netlist(self, schematic: Path, out_net: Path) -> Path | None:
        text, _ = self.call(
            "export_netlist",
            {"schematicPath": str(Path(schematic)), "outputPath": str(Path(out_net))},
        )
        if Path(out_net).exists():
            return Path(out_net)
        raise MCPError(f"netlist export failed: {text[:200]}")
