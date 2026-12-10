from __future__ import annotations

import json
import sys
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory
from http.server import ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent import webapp  # noqa: E402
from kicad_pcb_agent.config import find_kicad_cli, find_kicad_libs  # noqa: E402
from kicad_pcb_agent.kicadlib import SymbolLibrary  # noqa: E402
from kicad_pcb_agent.render import KicadTools  # noqa: E402
from kicad_pcb_agent.schema import Design  # noqa: E402
from kicad_pcb_agent.session_store import SessionStore  # noqa: E402
from kicad_pcb_agent.verify import check_netlist  # noqa: E402


class SessionApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.store_patch = patch.object(
            webapp, "SESSION_STORE", SessionStore(Path(self.temp.name))
        )
        self.store_patch.start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.store_patch.stop()
        self.temp.cleanup()

    def request(self, path: str, method: str = "GET", data: dict | None = None) -> dict:
        payload = json.dumps(data).encode() if data is not None else None
        request = urllib.request.Request(
            self.base + path,
            data=payload,
            headers={"Content-Type": "application/json"} if payload else {},
            method=method,
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            return json.loads(response.read().decode())

    def test_session_context_and_references_are_managed_over_http(self) -> None:
        session = self.request("/api/sessions", "POST", {"title": "Adder"})
        session_id = session["id"]
        updated = self.request(
            f"/api/sessions/{session_id}/update",
            "POST",
            {"context": "Use 5V", "title": "Full adder"},
        )
        self.assertEqual(updated["context"], "Use 5V")
        reference = self.request(
            f"/api/sessions/{session_id}/references",
            "POST",
            {"name": "notes.md", "content": "74HC08"},
        )
        self.assertEqual(reference["name"], "notes.md")
        self.request(
            f"/api/sessions/{session_id}/references/{reference['id']}", "DELETE"
        )
        restored = self.request(f"/api/sessions/{session_id}")
        self.assertEqual(restored["references"], [])
        self.request(f"/api/sessions/{session_id}", "DELETE")
        self.assertEqual(self.request("/api/sessions")["sessions"], [])


class WebDeliveryApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cli = find_kicad_cli()
        libs = find_kicad_libs()
        if not cli or not libs:
            raise unittest.SkipTest("KiCad CLI and symbol library are required")
        cls.cli = cli
        cls.libs = SymbolLibrary(libs)

    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.runs_dir_patch = patch.object(webapp, "RUNS_DIR", Path(self.temp.name))
        self.runs_dir_patch.start()
        with webapp._JOBS_LOCK:
            webapp._JOBS.clear()

        self.calls: list[dict] = []
        fixture_path = (
            Path(__file__).resolve().parents[1] / "examples" / "led_5v.json"
        )
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))

        def deterministic_run(prompt: str, options):
            data = options.seed_design or fixture
            data = json.loads(json.dumps(data))
            if options.instruction:
                for component in data["ir"]["components"]:
                    if component["ref"] == "R1":
                        component["value"] = "470"
            design = Design.from_dict(data)
            run_id = f"api-run-{len(self.calls) + 1}"
            run_dir = Path(webapp.RUNS_DIR) / run_id
            run_dir.mkdir(parents=True)
            (run_dir / "02_design.json").write_text(
                json.dumps(design.to_dict(), ensure_ascii=False), encoding="utf-8"
            )
            schematic = run_dir / "schematic.kicad_sch"
            from kicad_pcb_agent.emitter import SchematicEmitter

            SchematicEmitter(self.libs).emit(design.spec, design.ir, schematic)
            tools = KicadTools(self.cli)
            net = tools.export_netlist(schematic, run_dir / "netlist.net")
            verify = check_netlist(design.ir, self.libs, net)
            erc = tools.erc(schematic, run_dir / "erc.json")
            status = (
                "fail"
                if verify
                or any(item.get("severity") == "error" for item in erc)
                else "pass"
            )
            report = {
                "run_id": run_id,
                "prompt": prompt,
                "spec": design.spec.to_dict(),
                "ir": design.ir.to_dict(),
                "status": status,
                "parent_run": options.parent_run,
                "instruction": options.instruction,
                "artifacts": {"schematic": schematic.name},
                "verify": [item.to_dict() for item in verify],
                "erc": erc,
            }
            (run_dir / "09_report.json").write_text(
                json.dumps(report, ensure_ascii=False), encoding="utf-8"
            )
            (run_dir / "manifest.json").write_text(
                json.dumps(
                    {
                        "run_id": run_id,
                        "prompt": prompt,
                        "status": status,
                        "spec": design.spec.to_dict(),
                        "stats": {},
                        "artifacts": report["artifacts"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            self.calls.append(
                {
                    "prompt": prompt,
                    "parent_run": options.parent_run,
                    "instruction": options.instruction,
                    "design": design.to_dict(),
                }
            )
            return report

        self.run_patch = patch.object(webapp.pipeline, "run", side_effect=deterministic_run)
        self.run_patch.start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.run_patch.stop()
        self.runs_dir_patch.stop()
        self.temp.cleanup()

    def request(self, path: str, method: str = "GET", data: dict | None = None) -> dict:
        payload = json.dumps(data).encode() if data is not None else None
        request = urllib.request.Request(
            self.base + path,
            data=payload,
            headers={"Content-Type": "application/json"} if payload else {},
            method=method,
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.loads(response.read().decode())

    def wait_for_job(self, job_id: str) -> dict:
        for _ in range(100):
            job = self.request(f"/api/jobs/{job_id}")
            if job["state"] in ("done", "error"):
                return job
            time.sleep(0.05)
        self.fail(f"job {job_id} did not finish")

    def test_generate_open_and_modify_flow_uses_emitted_schematic(self) -> None:
        with urllib.request.urlopen(self.base + "/", timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertIn(b"kicad_pcb_agent", response.read())

        started = self.request("/api/run", "POST", {"prompt": "5V LED indicator"})
        first_job = self.wait_for_job(started["job_id"])
        self.assertEqual(first_job["state"], "done", first_job["error"])
        first_report = first_job["report"]
        self.assertEqual(first_report["status"], "pass")
        run_id = first_report["run_id"]

        listed = self.request("/api/runs")
        self.assertTrue(any(run["run_id"] == run_id and run["has_schematic"] for run in listed["runs"]))
        loaded = self.request(f"/api/run/{run_id}")
        self.assertEqual(loaded["verify"], [])
        with urllib.request.urlopen(
            self.base + f"/run/{run_id}/schematic.kicad_sch", timeout=5
        ) as response:
            schematic = response.read()
        self.assertIn(b"kicad_sch", schematic)
        self.assertIn(b"20231120", schematic)

        with patch("kicad_pcb_agent.webapp.os.startfile", create=True) as startfile:
            opened = self.request("/api/open", "POST", {"run_id": run_id})
        self.assertTrue(opened["ok"])
        startfile.assert_called_once()

        modified = self.request(
            "/api/modify",
            "POST",
            {"run_id": run_id, "instruction": "将限流电阻改为470欧姆"},
        )
        second_job = self.wait_for_job(modified["job_id"])
        self.assertEqual(second_job["state"], "done", second_job["error"])
        second_report = second_job["report"]
        self.assertEqual(second_report["status"], "pass")
        self.assertEqual(second_report["parent_run"], run_id)
        self.assertEqual(second_report["instruction"], "将限流电阻改为470欧姆")
        resistor = next(
            item for item in second_report["ir"]["components"] if item["ref"] == "R1"
        )
        self.assertEqual(resistor["value"], "470")


if __name__ == "__main__":
    unittest.main()

class HealthAndEventsTest(unittest.TestCase):
    def test_health_route_reports_events_feature(self):
        from kicad_pcb_agent.webapp import _JOBS, _JOBS_LOCK, _append_event

        with _JOBS_LOCK:
            _JOBS["test-health"] = {"id": "test-health", "events": []}
        _append_event("test-health", {"kind": "stage", "title": "x"})
        with _JOBS_LOCK:
            events = list(_JOBS["test-health"]["events"])
            _JOBS.pop("test-health", None)
        self.assertEqual(events[0]["kind"], "stage")
        self.assertIn("ts", events[0])


if __name__ == "__main__":
    unittest.main()
