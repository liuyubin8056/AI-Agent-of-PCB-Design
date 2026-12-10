"""Schema and deterministic validation tests."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent.config import find_kicad_libs  # noqa: E402
from kicad_pcb_agent.kicadlib import SymbolLibrary  # noqa: E402
from kicad_pcb_agent.schema import Design, SchemaError  # noqa: E402
from kicad_pcb_agent.validate import errors_of, validate  # noqa: E402

LED = {
    "spec": {"title": "LED", "board_type": "led_indicator", "supply": "5V"},
    "ir": {
        "components": [
            {"ref": "R1", "lib_id": "Device:R", "value": "330"},
            {"ref": "D1", "lib_id": "Device:LED", "value": "Red"},
        ],
        "nets": [
            {"name": "+5V", "pins": ["R1:1"], "class": "power"},
            {"name": "LED_A", "pins": ["R1:2", "D1:A"], "class": "signal"},
            {"name": "GND", "pins": ["D1:K"], "class": "power"},
        ],
    },
}


def library() -> SymbolLibrary | None:
    path = find_kicad_libs()
    return SymbolLibrary(path) if path else None


class SchemaTests(unittest.TestCase):
    def test_round_trip(self) -> None:
        design = Design.from_dict(LED)
        self.assertEqual(sorted(design.ir.refs()), ["D1", "R1"])
        self.assertEqual(Design.from_dict(design.to_dict()).to_dict(), design.to_dict())

    def test_rejects_unknown_field_type(self) -> None:
        broken = {"components": "not-a-list"}
        with self.assertRaises(SchemaError):
            Design.from_dict({"ir": broken})


class ValidateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.libs = library()

    def test_clean_design_has_no_errors(self) -> None:
        if not self.libs:
            self.skipTest("KiCad symbol library not available")
        design = Design.from_dict(LED)
        self.assertEqual(errors_of(validate(design, self.libs)), [])

    def test_design_without_nets_is_an_error(self) -> None:
        if not self.libs:
            self.skipTest("KiCad symbol library not available")
        data = Design.from_dict(LED).to_dict()
        data["ir"]["nets"] = []
        codes = {d.code for d in validate(Design.from_dict(data), self.libs) if d.is_error}
        self.assertIn("V019", codes)

    def test_duplicate_reference_is_caught(self) -> None:
        if not self.libs:
            self.skipTest("KiCad symbol library not available")
        data = Design.from_dict(LED).to_dict()
        data["ir"]["components"][1]["ref"] = "R1"
        codes = {d.code for d in validate(Design.from_dict(data), self.libs)}
        self.assertIn("V011", codes)

    def test_bad_pin_name_is_caught(self) -> None:
        if not self.libs:
            self.skipTest("KiCad symbol library not available")
        data = Design.from_dict(LED).to_dict()
        data["ir"]["nets"][1]["pins"] = ["R1:2", "D1:NOPE"]
        codes = {d.code for d in validate(Design.from_dict(data), self.libs)}
        self.assertIn("V030", codes)


if __name__ == "__main__":
    unittest.main()
