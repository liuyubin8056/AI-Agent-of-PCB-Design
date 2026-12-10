from __future__ import annotations

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from kicad_pcb_agent import webapp
from kicad_pcb_agent.board_contract import BoardSpec
from kicad_pcb_agent.clarify import build_clarification, format_brief
from kicad_pcb_agent.design_brief import apply_brief_to_design, build_brief
from kicad_pcb_agent.schema import Design
from kicad_pcb_agent.session_store import SessionStore


def _design(board=None) -> Design:
    return Design.from_dict(
        {
            "spec": {"title": "test", "supply": "5V"},
            "ir": {
                "components": [
                    {"ref": "R1", "value": "1k", "lib_id": "Device:R", "pins": []},
                ],
                "nets": [],
                "board": board or {},
            },
        }
    )


def test_clarify_falls_back_when_llm_is_unavailable() -> None:
    with patch("kicad_pcb_agent.llm.LLMClient.chat_json", side_effect=RuntimeError("offline")):
        brief = build_clarification(
            "设计一个 50×40mm 双层 ESP32-S3 采集板，USB-C 供电，I2C 温度传感器。",
            history=[],
        )
    assert brief["source"] == "fallback"
    assert brief["mode"] == "generate"
    assert "ESP32" in " ".join(item["part"] for item in brief["components"])
    assert any("50×40" in item for item in brief["pcb"])
    assert any(option["id"] == "confirm" for option in brief["options"])
    assert "需求" not in format_brief(brief) or brief["summary"]


def test_apply_brief_fills_only_missing_board_fields() -> None:
    design = _design()
    notes = apply_brief_to_design(
        design, build_brief("做一个 60×45mm 的双层板")
    )
    assert design.ir.board["width_mm"] == 60.0
    assert design.ir.board["height_mm"] == 45.0
    assert design.ir.board["layers"] == 2
    assert notes

    fixed = _design({"width_mm": 99.0, "height_mm": 88.0, "layers": 4})
    apply_brief_to_design(fixed, build_brief("做一个 60×45mm 的双层板"))
    assert fixed.ir.board["width_mm"] == 99.0
    assert fixed.ir.board["height_mm"] == 88.0
    assert fixed.ir.board["layers"] == 4


def test_confirmed_board_reaches_board_spec() -> None:
    design = _design()
    apply_brief_to_design(design, build_brief("做一个 50×40mm 双层 ESP32 板，必须有去耦"))
    spec = BoardSpec.from_design(design)
    assert spec.width_mm == 50.0
    assert spec.height_mm == 40.0
    assert spec.layers == 2
    assert any("去耦" in item for item in design.spec.constraints)


class TestChatApiTests:
    def setup_method(self) -> None:
        self.temp = TemporaryDirectory()
        self.runs = Path(self.temp.name)
        self.store_patch = patch.object(webapp, "SESSION_STORE", SessionStore(self.runs / "sessions"))
        self.runs_patch = patch.object(webapp, "RUNS_DIR", self.runs)
        self.store_patch.start()
        self.runs_patch.start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def teardown_method(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.runs_patch.stop()
        self.store_patch.stop()
        self.temp.cleanup()

    def request(self, path: str, method: str = "GET", data: dict | None = None) -> dict:
        payload = json.dumps(data).encode() if data is not None else None
        req = urllib.request.Request(
            self.base + path,
            data=payload,
            headers={"Content-Type": "application/json"} if payload else {},
            method=method,
        )
        with urllib.request.urlopen(req, timeout=4) as response:
            return json.loads(response.read().decode())

    def test_clarify_then_confirm_starts_one_job_without_duplicate_user(self) -> None:
        session = self.request("/api/sessions", "POST", {"title": "新会话"})
        fixed = {
            "summary": "5V LED",
            "requirements": ["5V 点亮 LED"],
            "components": [{"role": "指示灯", "part": "LED", "reason": "用户要求"}],
            "interfaces": [],
            "pcb": ["双层板"],
            "assumptions": [],
            "questions": [],
            "prompt": "5V 点亮 LED",
            "mode": "generate",
            "instruction": "",
            "raw": "5V 点亮 LED",
            "options": [{"id": "confirm", "label": "确认", "description": ""}],
            "ready": True,
        }
        with patch.object(webapp, "build_clarification", return_value=fixed):
            brief = self.request(
                "/api/chat/clarify",
                "POST",
                {"session_id": session["id"], "message": "5V 点亮 LED"},
            )
        assert brief["summary"] == "5V LED"
        stored = self.request(f"/api/sessions/{session['id']}")
        assert stored["messages"][0]["content"] == "5V 点亮 LED"
        assert stored["messages"][1]["meta"]["kind"] == "brief"

        calls: list[dict] = []

        def fake_job(prompt, parent, instruction, session_id=None, pcb=True, record_user=True):
            calls.append(
                {
                    "prompt": prompt,
                    "parent": parent,
                    "instruction": instruction,
                    "record_user": record_user,
                    "session_id": session_id,
                }
            )
            return "job-1"

        with patch.object(webapp, "_new_job", side_effect=fake_job):
            started = self.request(
                "/api/chat/start",
                "POST",
                {"session_id": session["id"], "brief": fixed, "pcb": True},
            )
        assert started["job_id"] == "job-1"
        assert calls[0]["record_user"] is False
        assert calls[0]["parent"] is None
        stored = self.request(f"/api/sessions/{session['id']}")
        assert [item["content"] for item in stored["messages"]].count("5V 点亮 LED") == 1

    def test_modify_start_uses_parent_run_prompt(self) -> None:
        session = self.request("/api/sessions", "POST", {"title": "new"})
        run_dir = self.runs / "run1"
        run_dir.mkdir(parents=True)
        (run_dir / "09_report.json").write_text(
            json.dumps({"prompt": "original prompt"}, ensure_ascii=False), encoding="utf-8"
        )
        brief = {
            "summary": "把 R1 改成 1k",
            "mode": "modify",
            "instruction": "把 R1 改成 1k",
            "raw": "把 R1 改成 1k",
            "prompt": "把 R1 改成 1k",
        }
        calls: list[dict] = []

        def fake_job(prompt, parent, instruction, session_id=None, pcb=True, record_user=True):
            calls.append({"prompt": prompt, "parent": parent, "instruction": instruction})
            return "job-2"

        with patch.object(webapp, "_new_job", side_effect=fake_job):
            self.request(
                "/api/chat/start",
                "POST",
                {"session_id": session["id"], "brief": brief, "run_id": "run1"},
            )
        assert calls[0]["parent"] == "run1"
        assert calls[0]["instruction"] == "把 R1 改成 1k"
        assert "original prompt" in calls[0]["prompt"]
