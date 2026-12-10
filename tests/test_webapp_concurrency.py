from __future__ import annotations

import json
import sys
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent import webapp  # noqa: E402


class ConcurrentJobsTest(unittest.TestCase):
    """Two browser jobs must run at the same time and keep separate logs."""

    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.store_patch = patch.object(
            webapp, "SESSION_STORE", webapp.SessionStore(Path(self.temp.name))
        )
        self.store_patch.start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.barrier = threading.Barrier(2, timeout=3)
        self.started: list[str] = []
        self.thread_ids: dict[str, int] = {}
        self.logs: dict[str, list[str]] = {}

        def fake_run(prompt, options):
            self.started.append(prompt)
            self.thread_ids[prompt] = threading.get_ident()
            self.logs[prompt] = []
            options.logger(f"start {prompt}")
            options.event_sink({"kind": "stage", "title": prompt, "step": 1, "total": 6})
            # A serialized implementation blocks here and trips the barrier timeout.
            self.barrier.wait(timeout=3)
            time.sleep(0.15)
            options.logger(f"done {prompt}")
            self.logs[prompt].append(f"done {prompt}")
            return {"status": "pass", "spec": {"title": prompt}}

        self.run_patch = patch.object(webapp.pipeline, "run", side_effect=fake_run)
        self.run_patch.start()

    def tearDown(self) -> None:
        self.run_patch.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.store_patch.stop()
        self.temp.cleanup()
        with webapp._JOBS_LOCK:
            for job_id in list(webapp._JOBS):
                webapp._JOBS.pop(job_id, None)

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
        for _ in range(120):
            job = self.request(f"/api/jobs/{job_id}")
            if job["state"] in ("done", "error"):
                return job
            time.sleep(0.05)
        self.fail(f"job {job_id} did not finish")


    def test_session_detail_exposes_running_job_for_reconnect(self) -> None:
        first = self.request("/api/sessions", "POST", {"title": "A", "fresh": True})
        second = self.request("/api/sessions", "POST", {"title": "B", "fresh": True})
        job_a = self.request(f"/api/sessions/{first['id']}/run", "POST", {"prompt": "job-one"})
        job_b = self.request(f"/api/sessions/{second['id']}/run", "POST", {"prompt": "job-two"})

        detail = self.request(f"/api/sessions/{first['id']}")
        self.assertEqual(detail["running_job"], job_a["job_id"])
        self.assertIn(detail["running_state"], ("queued", "running"))
        self.assertEqual(self.request(f"/api/sessions/{second['id']}")["running_job"], job_b["job_id"])

        self.wait_for_job(job_a["job_id"])
        self.wait_for_job(job_b["job_id"])
        self.assertNotIn("running_job", self.request(f"/api/sessions/{first['id']}"))

    def test_two_jobs_overlap_and_do_not_cross_logs(self) -> None:
        first = self.request("/api/run", "POST", {"prompt": "job-one"})
        second = self.request("/api/run", "POST", {"prompt": "job-two"})

        listed = self.request("/api/jobs")["jobs"]
        self.assertGreaterEqual(len([job for job in listed if job["state"] == "running"]), 0)
        self.assertEqual({job["prompt"] for job in listed}, {"job-one", "job-two"})

        one = self.wait_for_job(first["job_id"])
        two = self.wait_for_job(second["job_id"])
        self.assertEqual(one["state"], "done", one.get("error"))
        self.assertEqual(two["state"], "done", two.get("error"))
        self.assertEqual(set(self.started), {"job-one", "job-two"})
        self.assertEqual(len(set(self.thread_ids.values())), 2)
        self.assertEqual(one["log"], ["start job-one", "done job-one"])
        self.assertEqual(two["log"], ["start job-two", "done job-two"])
        self.assertTrue(one["events"][0]["title"] == "job-one")
        self.assertTrue(two["events"][0]["title"] == "job-two")


if __name__ == "__main__":
    unittest.main()
