from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent.llm import LLMClient, LLMConfig  # noqa: E402


class _Response:
    def __init__(self, content: str = '{"ok": true}', finish_reason: str = "stop"):
        self.content = content
        self.finish_reason = finish_reason

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self) -> bytes:
        return json.dumps(
            {
                "choices": [
                    {
                        "message": {"content": self.content},
                        "finish_reason": self.finish_reason,
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 3},
                "model": "test-model",
            }
        ).encode()


class LLMTraceTests(unittest.TestCase):
    def test_trace_records_prompt_and_redacts_inline_image_payload(self) -> None:
        with TemporaryDirectory() as temp:
            trace = Path(temp) / "prompt_trace.jsonl"
            client = LLMClient(
                LLMConfig("test-key", "https://example.invalid", "test-model"),
                cache_dir=Path(temp) / "cache",
                use_cache=False,
                trace_path=trace,
            )
            messages = [
                {"role": "system", "content": "system instructions"},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "inspect this"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/png;base64,private-image-data"},
                        },
                    ],
                },
            ]
            with patch("kicad_pcb_agent.llm.urllib.request.urlopen", return_value=_Response()):
                self.assertEqual(
                    client.chat(messages, stage="visual_reviewer"), '{"ok": true}'
                )

            entry = json.loads(trace.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(entry["stage"], "visual_reviewer")
            self.assertEqual(entry["messages"][0]["content"], "system instructions")
            self.assertEqual(entry["messages"][1]["content"][0]["text"], "inspect this")
            image = entry["messages"][1]["content"][1]
            self.assertEqual(image["type"], "image")
            self.assertEqual(image["mime_type"], "image/png")
            self.assertNotIn("private-image-data", trace.read_text(encoding="utf-8"))
            self.assertEqual(entry["response"], '{"ok": true}')

    def test_retries_truncated_completion_with_a_larger_token_budget(self) -> None:
        with TemporaryDirectory() as temp:
            trace = Path(temp) / "prompt_trace.jsonl"
            cache = Path(temp) / "cache"
            client = LLMClient(
                LLMConfig("test-key", "https://example.invalid", "test-model"),
                cache_dir=cache,
                use_cache=True,
                trace_path=trace,
            )
            responses = [
                _Response("", finish_reason="length"),
                _Response('{"ok":', finish_reason="length"),
                _Response('{"ok": true}'),
            ]
            with patch(
                "kicad_pcb_agent.llm.urllib.request.urlopen", side_effect=responses
            ) as urlopen:
                result = client.chat(
                    [{"role": "user", "content": "return JSON"}],
                    max_tokens=100,
                    stage="planner",
                )

            self.assertEqual(result, '{"ok": true}')
            self.assertEqual(urlopen.call_count, 3)
            entries = [
                json.loads(line)
                for line in trace.read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(
                [entry["max_tokens"] for entry in entries], [100, 200, 400]
            )
            self.assertEqual(
                [entry["finish_reason"] for entry in entries],
                ["length", "length", "stop"],
            )
            self.assertEqual(len(list(cache.rglob("*.json"))), 1)


class JsonRepairTest(unittest.TestCase):
    def test_trailing_comma_and_fence(self):
        from kicad_pcb_agent.llm import parse_json_text

        text = "```json" + chr(10) + '{"a": 1,}' + chr(10) + "```"
        self.assertEqual(parse_json_text(text), {"a": 1})

    def test_raw_newline_inside_string(self):
        from kicad_pcb_agent.llm import parse_json_text

        junk = '{"a": "line1' + chr(10) + 'line2"}'
        self.assertEqual(parse_json_text(junk)["a"], "line1" + chr(10) + "line2")

    def test_truncated_object_is_closed(self):
        from kicad_pcb_agent.llm import parse_json_text

        self.assertEqual(parse_json_text('{"a": [1, 2'), {"a": [1, 2]})

    def test_surrounding_prose_is_ignored(self):
        from kicad_pcb_agent.llm import parse_json_text

        self.assertEqual(parse_json_text('here {"a": {"b": 2}} thanks'), {"a": {"b": 2}})

    def test_unrepairable_text_raises_llm_error(self):
        from kicad_pcb_agent.llm import LLMError, parse_json_text

        with self.assertRaises(LLMError):
            parse_json_text("no json at all")


if __name__ == "__main__":
    unittest.main()
