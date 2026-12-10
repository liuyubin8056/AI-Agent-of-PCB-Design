"""Route-B layout intent: schema tolerance and deterministic execution."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent.config import find_kicad_libs  # noqa: E402
from kicad_pcb_agent.kicadlib import SymbolLibrary  # noqa: E402
from kicad_pcb_agent.layout import Placer  # noqa: E402
from kicad_pcb_agent.schema import Design, LayoutIntent  # noqa: E402

LED = {
    "spec": {"title": "LED 指示灯", "board_type": "led_indicator", "supply": "5V"},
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


def design_with(layout: dict) -> Design:
    data = json.loads(json.dumps(LED))
    data["ir"]["layout"] = layout
    return Design.from_dict(data)


class LayoutIntentSchemaTests(unittest.TestCase):
    def test_parses_all_supported_hints(self) -> None:
        design = design_with({
            "flow": "left-to-right",
            "blocks": [
                {"name": "usb", "order": 1, "side": "left"},
                {"name": "charge", "order": 2, "side": "center"},
            ],
            "constraints": [
                {"type": "near", "a": "R1", "b": "D1", "max_mm": 12},
                {"type": "edge", "ref": "R1", "side": "left"},
                {"type": "keepout", "x": 10, "y": 10, "w": 20, "h": 15},
                {"type": "fixed", "ref": "D1", "x": 120, "y": 90, "rot": 90},
            ],
            "nets": {
                "LED_A": {"route_first": True, "layer": "B.Cu", "width_mm": 0.4},
            },
        })
        intent = design.ir.layout
        self.assertEqual(len(intent.blocks), 2)
        self.assertEqual(len(intent.constraints), 4)
        self.assertEqual(intent.nets["LED_A"].layer, "B.Cu")
        self.assertTrue(intent.nets["LED_A"].route_first)
        self.assertEqual(intent.warnings, [])

    def test_roundtrip_keeps_layout(self) -> None:
        design = design_with({
            "constraints": [
                {"type": "fixed", "ref": "R1", "x": 100, "y": 80, "rot": 0},
            ],
            "nets": {"+5V": {"route_first": True}},
        })
        again = Design.from_dict(design.to_dict())
        self.assertEqual(again.ir.layout.constraints[0].ref, "R1")
        self.assertTrue(again.ir.layout.nets["+5V"].route_first)

    def test_bad_entries_are_warnings_not_errors(self) -> None:
        design = design_with({
            "constraints": [
                {"type": "nope", "ref": "R1"},
                {"type": "near", "a": "R1", "b": "D1", "max_mm": 999},
                {"type": "fixed", "ref": "R404", "x": 10, "y": 10},
            ],
            "nets": {"NOT_A_NET": {"route_first": True}},
        })
        intent = design.ir.layout
        # Only the fixed entry parses; the unknown ref is then warned about.
        self.assertEqual(len(intent.constraints), 1)
        self.assertTrue(any("unknown type" in w for w in intent.warnings))
        self.assertTrue(any("unknown net" in w for w in intent.warnings))
        self.assertTrue(any("max_mm" in w for w in intent.warnings))

    def test_non_numeric_rotation_is_a_warning(self) -> None:
        design = design_with({
            "constraints": [
                {"type": "fixed", "ref": "R1", "x": 10, "y": 10, "rot": "left"},
            ],
        })
        self.assertEqual(design.ir.layout.constraints, [])
        self.assertTrue(any("rot must be an integer" in w for w in design.ir.layout.warnings))

    def test_unknown_near_endpoint_is_a_warning(self) -> None:
        design = design_with({
            "constraints": [
                {"type": "near", "a": "R1", "b": "D404", "max_mm": 8},
            ],
        })
        self.assertEqual(len(design.ir.layout.constraints), 1)
        self.assertTrue(any("D404" in w for w in design.ir.layout.warnings))

    def test_empty_layout_is_omitted_from_json(self) -> None:
        self.assertEqual(LayoutIntent().to_dict(), {})
        self.assertNotIn("layout", json.loads(json.dumps(LED))["ir"])


class LayoutIntentExecutionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.libs = SymbolLibrary(find_kicad_libs())

    def test_fixed_coordinate_is_honoured(self) -> None:
        design = design_with({
            "constraints": [
                {"type": "fixed", "ref": "R1", "x": 120, "y": 90, "rot": 90},
            ],
        })
        place = Placer(design.ir, self.libs).place()
        self.assertEqual((place["R1@1"].x, place["R1@1"].y), (120.0, 90.0))
        self.assertEqual(place["R1@1"].rotation, 90)

    def test_near_moves_partner_within_limit(self) -> None:
        design = design_with({
            "constraints": [
                {"type": "fixed", "ref": "R1", "x": 120, "y": 90, "rot": 0},
                {"type": "near", "a": "R1", "b": "D1", "max_mm": 8},
            ],
        })
        place = Placer(design.ir, self.libs).place()
        r1, d1 = place["R1@1"], place["D1@1"]
        self.assertLessEqual(((r1.x - d1.x) ** 2 + (r1.y - d1.y) ** 2) ** 0.5, 8.0)

    def test_block_order_drives_component_order(self) -> None:
        data = json.loads(json.dumps(LED))
        data["ir"]["components"][0]["block"] = "charge"
        data["ir"]["components"][1]["block"] = "usb"
        data["ir"]["layout"] = {
            "blocks": [
                {"name": "usb", "order": 1},
                {"name": "charge", "order": 2},
            ],
        }
        design = Design.from_dict(data)
        placer = Placer(design.ir, self.libs)
        ordered = [c.ref for c in placer._intent_order(design.ir.components)]
        self.assertEqual(ordered, ["D1", "R1"])


if __name__ == "__main__":
    unittest.main()
