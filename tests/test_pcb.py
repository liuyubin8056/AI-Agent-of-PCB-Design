"""PCB plan mapping tests.

The layout itself runs inside KiCad's bundled Python (``pcbnew``), so these
tests cover the pure-Python planning half: footprint choice, multi-unit
deduplication and ``REF:PIN`` -> pad-number translation.
"""

import unittest

from kicad_pcb_agent.config import find_kicad_libs
from kicad_pcb_agent.kicadlib import SymbolLibrary
from kicad_pcb_agent.pcb import _net_pads, footprint_for, make_plan
from kicad_pcb_agent.schema import Design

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


class LayoutPlanTest(unittest.TestCase):
    def test_make_plan_carries_layout_intent(self):
        data = dict(LED)
        data["ir"] = dict(LED["ir"])
        data["ir"]["layout"] = {
            "nets": {"LED_A": {"route_first": True, "layer": "B.Cu"}},
        }
        plan, _ = make_plan(Design.from_dict(data), _libs())
        self.assertEqual(plan["layout"]["nets"]["LED_A"]["layer"], "B.Cu")


class NetPadsTest(unittest.TestCase):
    def test_pin_names_become_numbers(self):
        design = Design.from_dict(LED)
        nets = {net["name"]: net["pads"] for net in _net_pads(design, _libs())}
        self.assertEqual(nets["LED_A"], ["R1:2", "D1:2"])  # LED anode is pad 2

    def test_single_pin_net_is_dropped(self):
        design = Design.from_dict(LED)
        names = {net["name"] for net in _net_pads(design, _libs())}
        self.assertNotIn("+5V", names)

    def test_stacked_pins_become_every_pad_number(self):
        """MSOP-8 OUT is pin 1/2/3 on one symbol coordinate but three pads."""
        design = Design.from_dict(
            {
                "spec": {"title": "ldo"},
                "ir": {
                    "components": [
                        {
                            "ref": "U1",
                            "lib_id": "Regulator_Linear:ADP3336ARMZ",
                            "value": "ADP3336",
                        },
                        {"ref": "C1", "lib_id": "Device:C", "value": "1u"},
                    ],
                    "nets": [
                        {"name": "+3V3", "pins": ["U1:OUT", "C1:1"]},
                        {"name": "GND", "pins": ["U1:GND", "C1:2"]},
                    ],
                    "no_connect": [],
                },
            }
        )
        nets = {net["name"]: set(net["pads"]) for net in _net_pads(design, _libs())}
        self.assertTrue({"U1:1", "U1:2", "U1:3"} <= nets["+3V3"])


class RealPartFootprintTest(unittest.TestCase):
    """Symbols carry KiCad's own package filters; the PCB must not invent a
    pin header for a USB-C socket or a DIP-8 for a SOT-23 regulator."""

    def test_usb_c_gets_usb_c_receptacle(self):
        lib, name = footprint_for(
            _comp("J1", "Connector:USB_C_Receptacle_PowerOnly_24P"), [], _libs()
        )
        self.assertEqual(lib, "Connector_USB")
        self.assertIn("USB_C_Receptacle", name)

    def test_charger_gets_qfn(self):
        lib, name = footprint_for(_comp("U1", "Battery_Management:BQ24075RGT"), [], _libs())
        self.assertEqual(lib, "Package_DFN_QFN")
        self.assertTrue(name.startswith("QFN-16"))

    def test_ldo_gets_sot23_5(self):
        lib, name = footprint_for(_comp("U2", "Regulator_Linear:AP2112K-3.3"), [], _libs())
        self.assertEqual(lib, "Package_TO_SOT_SMD")
        self.assertEqual(name, "SOT-23-5")

    def test_socket_stays_a_socket(self):
        lib, name = footprint_for(_comp("J3", "Connector:Conn_01x02_Socket"), [], _libs())
        self.assertEqual(lib, "Connector_PinSocket_2.54mm")
        self.assertIn("PinSocket", name)

    def test_passives_are_chip_packages(self):
        for ref, lib_id, expect in (
            ("R1", "Device:R", "R_0805"),
            ("C1", "Device:C", "C_0805"),
        ):
            lib, name = footprint_for(_comp(ref, lib_id), [], _libs())
            self.assertIn(expect, name)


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
