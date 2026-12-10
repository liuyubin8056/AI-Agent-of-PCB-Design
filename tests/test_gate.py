"""Gate behaviour: a failed schematic must never reach the user as a design."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from kicad_pcb_agent.validate import Diagnostic  # noqa: E402
from kicad_pcb_agent.pipeline import _final_status, _visual_unavailable, _visual_warnings  # noqa: E402
from kicad_pcb_agent.review import ReviewResult  # noqa: E402


def _review(issues, verdict="warning", gate="visual"):
    return ReviewResult(gate=gate, verdict=verdict, summary="", issues=list(issues), raw={})


class FinalStatusTests(unittest.TestCase):
    def status(self, **kw):
        base = dict(
            deterministic_failed=False,
            gated_analyzer=False,
            reviews_enabled=True,
            review1=None,
            review2=None,
        )
        base.update(kw)
        return _final_status(**base)

    def test_clean_schematic_is_pass(self) -> None:
        ok = _review([], verdict="pass")
        self.assertEqual(
            self.status(review1=ok, review2=ok), "pass"
        )

    def test_deterministic_errors_fail(self) -> None:
        ok = _review([], verdict="pass")
        self.assertEqual(
            self.status(deterministic_failed=True, review1=ok, review2=ok), "fail"
        )

    def test_visual_blockers_fail(self) -> None:
        ok = _review([], verdict="pass")
        self.assertEqual(
            self.status(visual_failed=True, review1=ok, review2=ok), "fail"
        )

    def test_missing_vision_review_is_not_a_pass(self) -> None:
        ok = _review([], verdict="pass")
        self.assertEqual(
            self.status(review1=ok, review2=None, visual_unavailable=True), "warning"
        )

    def test_blocking_pcb_review_fails(self) -> None:
        ok = _review([], verdict="pass")
        self.assertEqual(
            self.status(review1=ok, review2=ok, pcb_review_failed=True), "fail"
        )

    def test_reviews_option_off_keeps_pass(self) -> None:
        self.assertEqual(
            self.status(reviews_enabled=False), "pass"
        )


class VisualHelpersTests(unittest.TestCase):
    def test_warning_issues_become_diagnostics(self) -> None:
        result = _review(
            [
                {"code": "V101", "severity": "warning", "target": "U1",
                 "message": "pin labels overlap", "fix": "move labels"},
                {"code": "V102", "severity": "error", "target": "J1",
                 "message": "crossing", "fix": "reroute"},
            ]
        )
        warns = _visual_warnings(result)
        self.assertEqual([w.code for w in warns], ["V101"])
        self.assertTrue(all(isinstance(w, Diagnostic) for w in warns))

    def test_r901_marks_review_unavailable(self) -> None:
        result = _review([])
        result.issues = [{"code": "R901", "severity": "error", "message": "no vision"}]
        self.assertTrue(_visual_unavailable(result))
        self.assertFalse(_visual_unavailable(_review([])))
        self.assertFalse(_visual_unavailable(_review([{"code": "V1", "severity": "error"}])))


if __name__ == "__main__":
    unittest.main()
