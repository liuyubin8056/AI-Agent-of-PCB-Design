from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent import html as html_mod  # noqa: E402
from kicad_pcb_agent.pipeline import _final_status  # noqa: E402
from kicad_pcb_agent.review import ReviewResult, review_visual  # noqa: E402


class VisualReviewTests(unittest.TestCase):
    def test_evidenced_visual_error_blocks(self) -> None:
        class Client:
            def chat(self, *_args, **_kwargs):
                return (
                    '{"verdict":"fail","summary":"布局有交叉","issues":['
                    '{"code":"V001","severity":"error","evidence":"图中 U1:3 导线交叉",'
                    '"message":"两条不同网络的线被画到一起"}]}'
                )

        with patch(
            "kicad_pcb_agent.review.image_message",
            return_value={"role": "user", "content": []},
        ):
            result = review_visual(
                Client(), "一位加法器", {"ir": {}}, Path("unused.png")
            )

        self.assertFalse(result.advisory)
        self.assertEqual(result.verdict, "fail")
        self.assertEqual(result.issues[0]["severity"], "error")
        card = html_mod._review_card(result.to_dict(), "视觉意见")
        self.assertIn("chip err", card)

    def test_visual_error_without_evidence_is_a_warning(self) -> None:
        class Client:
            def chat(self, *_args, **_kwargs):
                return (
                    '{"verdict":"fail","summary":"看着不顺眼","issues":['
                    '{"code":"V002","severity":"error","message":"也许有问题"}]}'
                )

        with patch(
            "kicad_pcb_agent.review.image_message",
            return_value={"role": "user", "content": []},
        ):
            result = review_visual(
                Client(), "一位加法器", {"ir": {}}, Path("unused.png")
            )

        self.assertEqual(result.verdict, "pass")
        self.assertEqual(result.issues[0]["severity"], "warning")

    def test_deterministic_failure_still_fails_with_visual_warnings(self) -> None:
        netlist_review = ReviewResult(gate="netlist", verdict="pass")
        visual_review = ReviewResult(
            gate="visual",
            verdict="warning",
            advisory=True,
            issues=[{"severity": "warning", "message": "布局建议"}],
        )

        self.assertEqual(
            _final_status(
                deterministic_failed=True,
                gated_analyzer=False,
                reviews_enabled=True,
                review1=netlist_review,
                review2=visual_review,
            ),
            "fail",
        )
        self.assertEqual(
            _final_status(
                deterministic_failed=False,
                gated_analyzer=False,
                reviews_enabled=True,
                review1=netlist_review,
                review2=visual_review,
            ),
            "warning",
        )


if __name__ == "__main__":
    unittest.main()
