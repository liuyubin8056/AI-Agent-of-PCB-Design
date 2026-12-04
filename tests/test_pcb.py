"""PCB plan mapping tests.

The layout itself runs inside KiCad's bundled Python (``pcbnew``), so these
tests cover the pure-Python planning half: footprint choice, multi-unit
deduplication and ``REF:PIN`` -> pad-number translation.
"""

import unittest

from nl2board.config import find_kicad_libs
from nl2board.kicadlib import SymbolLibrary
from nl2board.pcb import _net_pads, footprint_for, make_plan
from nl2board.schema import Design

LED = {
    "spec": {"title": "led"},
    "ir": {
        "components": [
            {"ref": "R1", "lib_id": "Device:R", "value": "330"},
            {"ref": "D1", "lib_id": "Device:LED", "value": "Red"},
        ],
        "nets": [
            {"name": "+5V", "pins": ["R1:1"], "cls": "power"},
            {"name": "LED_A", "pins": ["R1:2", "D1:A"]},
            {"name": "GND", "pins": ["D1:K"], "cls": "power"},
        ],
        "no_connect": [],
    },
}


class FootprintChoiceTest(unittest.TestCase):
    def test_passives_use_0805(self):
        lib, name = footprint_for(_comp("R1", "Device:R"), [])
        self.assertEqual(lib, "Resistor_SMD")
        self.assertIn("0805", name)

    def test_ic_uses_dil(self):
        self.assertTrue(footprint_for(_comp("U1", "Timer:NE555P"), [])[1].startswith("DIP-8"))
        pins = [type("P", (), {"number": str(i)})() for i in range(1, 15)]
        self.assertTrue(footprint_for(_comp("U2", "74LS08"), pins)[1].startswith("DIP-14"))

    def test_power_symbols_are_skipped(self):
        self.assertIsNone(footprint_for(_comp("PWR", "power:GND"), []))


class NetPadsTest(unittest.TestCase):
    def test_pin_names_become_numbers(self):
        design = Design.from_dict(LED)
        nets = {net["name"]: net["pads"] for net in _net_pads(design, _libs())}
        self.assertEqual(nets["LED_A"], ["R1:2", "D1:2"])  # LED anode is pad 2

    def test_single_pin_net_is_dropped(self):
        design = Design.from_dict(LED)
        names = {net["name"] for net in _net_pads(design, _libs())}
        self.assertNotIn("+5V", names)


class PlanTest(unittest.TestCase):
    def test_plan_has_one_footprint_per_ref(self):
        design = Design.from_dict(LED)
        plan, skipped = make_plan(design, _libs())
        refs = [fp["ref"] for fp in plan["footprints"]]
        self.assertEqual(refs.count("R1"), 1)
        self.assertEqual(refs.count("D1"), 1)
        self.assertEqual(skipped, [])
        self.assertIn("nets", plan)


def _comp(ref: str, lib_id: str):
    return type("C", (), {"ref": ref, "lib_id": lib_id, "value": "", "unit": 1})()


def _libs() -> SymbolLibrary:
    return SymbolLibrary(find_kicad_libs())


if __name__ == "__main__":
    unittest.main()
