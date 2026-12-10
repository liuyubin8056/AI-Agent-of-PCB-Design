from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent.llm import parse_json_text  # noqa: E402


def _design_json() -> str:
    return (
        '{"spec":{"title":"demo","board_type":"battery_charger"},'
        '"ir":{"components":[{"ref":"R1","value":"1k","lib_id":"Device:R"}],'
        '"nets":[{"name":"VBUS","pins":["R1:1"]}],"no_connect":[]}}'
    )


class ModelJsonRecoveryTests(unittest.TestCase):
    def test_extra_brace_after_root_and_blocks_used_outside(self) -> None:
        # Shape seen from deepseek-flash when it copies the current design and
        # appends one closing brace too many.
        broken = _design_json() + '},"blocks_used":["USB 输入"]}'
        parsed = parse_json_text(broken)
        self.assertEqual(parsed["spec"]["title"], "demo")
        self.assertIn("ir", parsed)
        self.assertNotIn("blocks_used", parsed)

    def test_type_json_object_envelope_is_unwrapped(self) -> None:
        body = _design_json()
        wrapped = '{"type":"json_object",' + body[1:] + '}},"blocks_used":{}}'
        parsed = parse_json_text(wrapped)
        self.assertEqual(parsed["spec"]["title"], "demo")
        self.assertEqual(parsed["ir"]["components"][0]["ref"], "R1")
        self.assertNotIn("type", parsed)

    def test_plain_design_is_untouched(self) -> None:
        parsed = parse_json_text(_design_json())
        self.assertEqual(parsed["spec"]["title"], "demo")
        self.assertIn("ir", parsed)

    def test_review_shaped_object_keeps_its_fields(self) -> None:
        text = '{"verdict":"pass","summary":"ok","issues":[]}'
        parsed = parse_json_text(text)
        self.assertEqual(parsed["verdict"], "pass")
        self.assertEqual(parsed["issues"], [])


if __name__ == "__main__":
    unittest.main()
