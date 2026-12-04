from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nl2board import html as html_mod  # noqa: E402
from nl2board.pipeline import _final_status  # noqa: E402
from nl2board.review import ReviewResult, review_visual  # noqa: E402


class VisualReviewTests(unittest.TestCase):
    def test_visual_findings_are_advisory_warnings(self) -> None:
        class Client:
            def chat(self, *_args, **_kwargs):
                return (
                    '{"verdict":"fail","summary":"布局有交叉","issues":['
                    '{"code":"V001","severity":"error","evidence":"图中导线交叉",'
                    '"message":"布局不够清晰"}]}'
                )

        with patch(
            "nl2board.review.image_message",
            return_value={"role": "user", "content": []},
        ):
            result = review_visual(
                Client(), "一位加法器", {"ir": {}}, Path("unused.png")
            )

        self.assertTrue(result.advisory)
        self.assertEqual(result.verdict, "warning")
        self.assertEqual(result.issues[0]["severity"], "warning")
        card = html_mod._review_card(result.to_dict(), "视觉意见")
        self.assertIn("仅供参考", card)
        self.assertIn("issue warn", card)
        self.assertNotIn("chip err", card)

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
