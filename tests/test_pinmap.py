"""Hidden stacked-pin handling: IR completion, coverage errors, netlist aliases."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent.config import find_kicad_libs  # noqa: E402
from kicad_pcb_agent.kicadlib import SymbolLibrary  # noqa: E402
from kicad_pcb_agent.pinmap import AliasTable, expand  # noqa: E402
from kicad_pcb_agent.schema import Design  # noqa: E402
from kicad_pcb_agent.validate import validate  # noqa: E402

CHARGER = {
    "spec": {"title": "charger", "board_type": "charger", "supply": "5V"},
    "ir": {
        "components": [
            {"ref": "U1", "lib_id": "Battery_Management:BQ24075RGT", "value": "BQ24075"},
        ],
        "nets": [
            {"name": "VBUS", "pins": ["U1:IN"], "class": "power"},
            {"name": "GND", "pins": ["U1:VSS"], "class": "power"},
            {"name": "SYS", "pins": ["U1:OUT"], "class": "power"},
            {"name": "BAT", "pins": ["U1:BAT"], "class": "power"},
            {"name": "EN1", "pins": ["U1:EN1"], "class": "signal"},
            {"name": "EN2", "pins": ["U1:EN2"], "class": "signal"},
            {"name": "ILIM", "pins": ["U1:ILIM"], "class": "signal"},
            {"name": "ISET", "pins": ["U1:ISET"], "class": "signal"},
            {"name": "TS", "pins": ["U1:TS"], "class": "signal"},
            {"name": "TMR", "pins": ["U1:TMR"], "class": "signal"},
            {"name": "SYSOFF", "pins": ["U1:SYSOFF"], "class": "signal"},
            {"name": "CE", "pins": ["U1:CE"], "class": "signal"},
        ],
        "no_connect": ["U1:PGOOD", "U1:CHG"],
    },
}

USB_C = {
    "spec": {"title": "usb", "board_type": "charger", "supply": "5V"},
    "ir": {
        "components": [
            {
                "ref": "J1",
                "lib_id": "Connector:USB_C_Receptacle_PowerOnly_24P",
                "value": "USB-C",
            },
        ],
        "nets": [
            {"name": "VBUS", "pins": ["J1:VBUS"], "class": "power"},
            {"name": "GND", "pins": ["J1:GND"], "class": "power"},
            {"name": "CC1", "pins": ["J1:CC1"], "class": "signal"},
            {"name": "CC2", "pins": ["J1:CC2"], "class": "signal"},
        ],
        "no_connect": ["J1:SHIELD"],
    },
}


def library() -> SymbolLibrary | None:
    path = find_kicad_libs()
    return SymbolLibrary(path) if path else None


class PinMapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.libs = library()

    def setUp(self) -> None:
        if not self.libs:
            self.skipTest("KiCad symbol library not available")

    def test_charger_hidden_bat_pins_join_the_net(self) -> None:
        design = Design.from_dict(CHARGER)
        coverage = expand(design, self.libs)
        bat = next(n for n in coverage.expanded.ir.nets if n.name == "BAT")
        self.assertIn("U1:3", bat.pins)
        sys_net = next(n for n in coverage.expanded.ir.nets if n.name == "SYS")
        self.assertIn("U1:11", sys_net.pins)
        gnd = next(n for n in coverage.expanded.ir.nets if n.name == "GND")
        self.assertIn("U1:17", gnd.pins)
        self.assertEqual(coverage.visible_unconnected, [])
        codes = {d.code for d in validate(design, self.libs)}
        self.assertNotIn("V032", codes)

    def test_usb_c_stacked_power_pads_are_aliased(self) -> None:
        design = Design.from_dict(USB_C)
        table = AliasTable.build(design, self.libs)
        self.assertEqual(table.canonical("J1", "A4"), "A9")
        self.assertEqual(table.canonical("J1", "B9"), "A9")
        self.assertEqual(table.canonical("J1", "B1"), "A12")
        coverage = expand(design, self.libs)
        vbus = next(n for n in coverage.expanded.ir.nets if n.name == "VBUS")
        for pin in ("A4", "B4", "B9"):
            self.assertIn(f"J1:{pin}", vbus.pins)

    def test_visible_pin_without_net_is_a_coverage_error(self) -> None:
        data = {
            "spec": {"title": "r", "board_type": "led_indicator", "supply": "5V"},
            "ir": {
                "components": [
                    {"ref": "R1", "lib_id": "Device:R", "value": "1k"},
                    {"ref": "R2", "lib_id": "Device:R", "value": "1k"},
                ],
                "nets": [
                    {"name": "A", "pins": ["R1:1"], "class": "signal"},
                    {"name": "B", "pins": ["R1:2", "R2:1"], "class": "signal"},
                ],
            },
        }
        codes = {
            d.code
            for d in validate(Design.from_dict(data), self.libs)
            if d.is_error
        }
        self.assertIn("V032", codes)


if __name__ == "__main__":
    unittest.main()
