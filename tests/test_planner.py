from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent.planner import Plan, PlanPart, generate_plan, review_plan  # noqa: E402


class _SequenceClient:
    def __init__(self, responses: list[str]):
        self.responses = iter(responses)
        self.calls: list[dict] = []

    def chat(self, messages: list[dict], **kwargs) -> str:
        self.calls.append({"messages": messages, **kwargs})
        return next(self.responses)


class _UnavailableReviewer:
    def chat_json(self, messages: list[dict], **kwargs) -> dict:
        raise ValueError("invalid response")


class _InvalidPayloadReviewer:
    def chat_json(self, messages: list[dict], **kwargs) -> dict:
        return {}


class PlannerRetryTests(unittest.TestCase):
    def test_retries_after_invalid_json(self) -> None:
        client = _SequenceClient(
            [
                '{"summary": "truncated"',
                (
                    '{"summary":"Square-wave generator",'
                    '"parts":[{"ref":"U1","lib_id":"NE555","value":"NE555"}]}'
                ),
            ]
        )

        plan = generate_plan(client, "Build a square-wave generator", "catalog", "")

        self.assertIsNotNone(plan)
        self.assertEqual(plan.parts[0].ref, "U1")
        self.assertEqual(len(client.calls), 2)
        self.assertIn("previous plan was rejected", client.calls[1]["messages"][-1]["content"])

    def test_unavailable_plan_review_fails_closed(self) -> None:
        plan = Plan(parts=[PlanPart(ref="U1", lib_id="Timer:NE555P")])
        review = review_plan(_UnavailableReviewer(), "Build a square-wave generator", plan, attempts=1)
        self.assertFalse(review.passed)
        self.assertEqual(review.issues[0]["code"], "P107")

    def test_invalid_plan_review_payload_fails_closed(self) -> None:
        plan = Plan(parts=[PlanPart(ref="U1", lib_id="Timer:NE555P")])
        review = review_plan(
            _InvalidPayloadReviewer(), "Build a square-wave generator", plan, attempts=1
        )
        self.assertFalse(review.passed)
        self.assertEqual(review.issues[0]["code"], "P107")


if __name__ == "__main__":
    unittest.main()


class PlanFailureTest(unittest.TestCase):
    def test_transport_error_becomes_plan_error(self) -> None:
        from kicad_pcb_agent.llm import LLMError
        from kicad_pcb_agent.planner import PlanError, generate_plan

        class Boom:
            def chat(self, *args, **kwargs):
                raise LLMError("HTTP 400: expired key")

        with self.assertRaises(PlanError) as ctx:
            generate_plan(Boom(), "led", "catalog", "")
        self.assertIn("expired key", str(ctx.exception))
