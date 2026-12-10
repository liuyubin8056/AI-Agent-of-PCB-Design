"""Emitter tests: file shape plus a real ERC run through kicad-cli."""

from __future__ import annotations

import json
import shutil
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent.config import find_kicad_cli, find_kicad_libs  # noqa: E402
from kicad_pcb_agent.emitter import EmitError, SchematicEmitter  # noqa: E402
from kicad_pcb_agent.kicadlib import SymbolLibrary  # noqa: E402
from kicad_pcb_agent.layout import Placement  # noqa: E402
from kicad_pcb_agent.render import KicadTools  # noqa: E402
from kicad_pcb_agent.schema import Design  # noqa: E402
from kicad_pcb_agent.verify import check_netlist  # noqa: E402

BASE = Path(__file__).resolve().parents[1]


def load_fixture(name: str) -> dict:
    return json.loads((BASE / "tests" / "fixtures" / name).read_text(encoding="utf-8"))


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
MULTI_UNIT = {
    "spec": {"title": "Multi-unit logic", "board_type": "logic", "supply": "5V"},
    "ir": {
        "components": [
            {"ref": "U1", "lib_id": "74xx:74LS08", "value": "74LS08", "unit": 1},
            {"ref": "U1", "lib_id": "74xx:74LS08", "value": "74LS08", "unit": 2},
            {"ref": "U1", "lib_id": "74xx:74LS08", "value": "74LS08", "unit": 5},
            {"ref": "J1", "lib_id": "Connector_Generic:Conn_01x03", "value": "INPUT/OUTPUT"},
            {"ref": "J2", "lib_id": "Connector_Generic:Conn_01x03", "value": "INPUT/OUTPUT"},
        ],
        "nets": [
            {"name": "+5V", "pins": ["U1:14"], "class": "power"},
            {"name": "GND", "pins": ["U1:7"], "class": "power"},
            {"name": "A1", "pins": ["U1:1", "J1:1"], "class": "signal"},
            {"name": "B1", "pins": ["U1:2", "J1:2"], "class": "signal"},
            {"name": "Y1", "pins": ["U1:3", "J1:3"], "class": "signal"},
            {"name": "A2", "pins": ["U1:4", "J2:1"], "class": "signal"},
            {"name": "B2", "pins": ["U1:5", "J2:2"], "class": "signal"},
            {"name": "Y2", "pins": ["U1:6", "J2:3"], "class": "signal"},
        ],
    },
}
DUAL_POT = {
    "spec": {"title": "Dual potentiometer facing pins", "supply": "5V"},
    "ir": {
        "components": [
            {"ref": "RV1", "lib_id": "Device:R_Potentiometer_Dual", "value": "10k"},
            {"ref": "R1", "lib_id": "Device:R", "value": "1k"},
            {"ref": "R2", "lib_id": "Device:R", "value": "1k"},
        ],
        "nets": [
            {"name": "OSC_VIN", "pins": ["RV1:2", "RV1:3", "R1:1"], "class": "signal"},
            {"name": "SQ_OUT", "pins": ["RV1:4", "R2:1"], "class": "signal"},
            {"name": "GND", "pins": ["R1:2", "R2:2"], "class": "power"},
        ],
    },
}
SHARED_POWER_CONNECTORS = {
    "spec": {"title": "Shared power connector placement", "supply": "5V"},
    "ir": {
        "components": [
            {"ref": "U1", "lib_id": "74xx:74HC86", "value": "74HC86", "unit": 1},
            {"ref": "U1", "lib_id": "74xx:74HC86", "value": "74HC86", "unit": 5},
            {
                "ref": "J1",
                "lib_id": "Connector_Generic:Conn_01x02",
                "value": "J1",
            },
            {
                "ref": "J2",
                "lib_id": "Connector_Generic:Conn_01x02",
                "value": "J2",
            },
        ],
        "nets": [
            {"name": "+5V", "class": "power", "pins": ["U1:14", "J1:1"]},
            {"name": "GND", "class": "power", "pins": ["U1:7", "J2:1"]},
            {"name": "IN", "pins": ["U1:1", "J1:2"]},
            {"name": "OUT", "pins": ["U1:3", "J2:2"]},
        ],
    },
}
ADDER = {
    "spec": {"title": "Single-bit full adder", "board_type": "logic_adder", "supply": "+5V"},
    "ir": {
        "components": [
            *[
                {
                    "ref": "U1",
                    "lib_id": "74xx:74HC86",
                    "value": "74HC86",
                    "block": "sum_path",
                    "unit": unit,
                }
                for unit in range(1, 6)
            ],
            *[
                {
                    "ref": "U2",
                    "lib_id": "74xx:74HC00",
                    "value": "74HC00",
                    "block": "carry_path",
                    "unit": unit,
                }
                for unit in range(1, 6)
            ],
            {"ref": "C1", "lib_id": "Device:C", "value": "100nF", "block": "power_input"},
            {"ref": "C2", "lib_id": "Device:C", "value": "100nF", "block": "power_input"},
            {
                "ref": "J1",
                "lib_id": "Connector_Generic:Conn_01x02",
                "value": "Conn_01x02",
                "block": "power_input",
            },
            {
                "ref": "J2",
                "lib_id": "Connector_Generic:Conn_01x04",
                "value": "Conn_01x04",
                "block": "input_interface",
            },
            {
                "ref": "J3",
                "lib_id": "Connector_Generic:Conn_01x03",
                "value": "Conn_01x03",
                "block": "output_interface",
            },
            *[
                {
                    "ref": f"R{index}",
                    "lib_id": "Device:R",
                    "value": "10k",
                    "block": "input_interface",
                }
                for index in range(1, 4)
            ],
        ],
        "nets": [
            {"name": "+5V", "class": "power", "pins": ["J1:1", "U1:14", "U2:14", "C1:1", "C2:1"]},
            {
                "name": "GND",
                "class": "power",
                "pins": [
                    "J1:2", "J2:4", "J3:3", "U1:7", "U2:7", "C1:2", "C2:2",
                    "R1:2", "R2:2", "R3:2", "U1:9", "U1:10", "U1:12", "U1:13",
                    "U2:12", "U2:13",
                ],
            },
            {"name": "A", "pins": ["J2:1", "R1:1", "U1:1", "U2:1"]},
            {"name": "B", "pins": ["J2:2", "R2:1", "U1:2", "U2:2"]},
            {"name": "CIN", "pins": ["J2:3", "R3:1", "U1:5", "U2:5"]},
            {"name": "X1", "pins": ["U1:3", "U1:4", "U2:4"]},
            {"name": "SUM", "pins": ["U1:6", "J3:1"]},
            {"name": "nAB", "pins": ["U2:3", "U2:9"]},
            {"name": "nCX", "pins": ["U2:6", "U2:10"]},
            {"name": "COUT", "pins": ["U2:8", "J3:2"]},
        ],
    },
}


class UnconnectedPinsTest(unittest.TestCase):
    """A design whose nets are still empty must not crash the emitter."""

    def test_design_without_nets_still_emits(self) -> None:
        design = Design.from_dict(
            {
                "spec": {"title": "unconnected", "board_type": "misc", "supply": "5V"},
                "ir": {
                    "components": [
                        {"ref": "J1", "lib_id": "Connector_Generic:Conn_01x02",
                         "value": "Conn_01x02"},
                        {"ref": "C1", "lib_id": "Device:C", "value": "10uF"},
                        {"ref": "C2", "lib_id": "Device:C", "value": "100nF"},
                    ],
                    "nets": [],
                },
            }
        )
        libs = SymbolLibrary(find_kicad_libs())
        emitter = SchematicEmitter(libs)
        out = Path(__file__).resolve().parent / ".tmp" / ("nonets-" + uuid.uuid4().hex)
        out.mkdir(parents=True, exist_ok=True)
        result = emitter.emit(design.spec, design.ir, out / "board.kicad_sch")
        text = result.path.read_text(encoding="utf-8")
        self.assertIn('"Device:C"', text)
        self.assertEqual(sorted(result.unconnected), ["C1:1", "C1:2", "C2:1", "C2:2", "J1:1", "J1:2"])


class ExtendedSymbolTest(unittest.TestCase):
    """``extends`` children must be renamed to the child symbol (KiCad rejects otherwise)."""

    def test_embedded_child_matches_child_symbol_name(self) -> None:
        libs = SymbolLibrary(find_kicad_libs())
        try:
            node = libs.embed("Regulator_Linear:AMS1117-3.3")
        except Exception as exc:  # library variant may not exist
            self.skipTest(f"symbol unavailable: {exc}")
        children = [str(c[1]) for c in node if isinstance(c, list) and c[0] == "symbol"]
        self.assertTrue(children)
        for name in children:
            self.assertTrue(name.startswith("AMS1117-3.3_"), name)


class EmitterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        lib_path = find_kicad_libs()
        if not lib_path:
            raise unittest.SkipTest("KiCad symbol library not available")
        cls.libs = SymbolLibrary(lib_path)

    def setUp(self) -> None:
        # The DSH sandbox denies writes below the OS temp directory, so the
        # tests build inside the checkout instead.
        scratch = Path(__file__).resolve().parent / ".tmp"
        scratch.mkdir(exist_ok=True)
        # tempfile.mkdtemp() mangles non-ASCII workspace paths on Windows, so
        # build a plain unique directory instead.
        self.tmp = scratch / f"case-{uuid.uuid4().hex[:10]}"
        self.tmp.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_emits_kicad8_shell(self) -> None:
        out = self.tmp / "board.kicad_sch"
        design = Design.from_dict(LED)
        result = SchematicEmitter(self.libs).emit(design.spec, design.ir, out)
        text = out.read_text(encoding="utf-8")
        self.assertIn("(version 20231120)", text)
        self.assertIn("lib_symbols", text)
        self.assertIn('"Device:LED"', text)
        self.assertEqual(len(result.pins), 4)
        self.assertTrue(result.symbols)

    def test_erc_is_clean(self) -> None:
        cli = find_kicad_cli()
        if not cli:
            self.skipTest("kicad-cli not available")
        out = self.tmp / "board.kicad_sch"
        design = Design.from_dict(LED)
        SchematicEmitter(self.libs).emit(design.spec, design.ir, out)
        violations = KicadTools(cli).erc(out, self.tmp / "erc.json")
        self.assertEqual(violations, [])

    def test_single_pin_power_nets_round_trip(self) -> None:
        cli = find_kicad_cli()
        if not cli:
            self.skipTest("kicad-cli not available")
        design = Design.from_dict(LED)
        out = self.tmp / "single_pin_power.kicad_sch"
        SchematicEmitter(self.libs).emit(design.spec, design.ir, out)
        net = KicadTools(cli).export_netlist(out, self.tmp / "single_pin_power.net")
        self.assertEqual(check_netlist(design.ir, self.libs, net), [])

    def test_rejects_different_nets_sharing_pin_coordinates(self) -> None:
        design = Design.from_dict(
            {
                "spec": {"title": "Coordinate collision", "supply": "5V"},
                "ir": {
                    "components": [
                        {"ref": "R1", "lib_id": "Device:R", "value": "1k"},
                        {"ref": "R2", "lib_id": "Device:R", "value": "1k"},
                    ],
                    "nets": [
                        {"name": "NET_A", "pins": ["R1:1"], "class": "signal"},
                        {"name": "NET_B", "pins": ["R2:1"], "class": "signal"},
                    ],
                },
            }
        )
        placement = {"R1@1": Placement(100, 100, 0), "R2@1": Placement(100, 100, 0)}
        with patch("kicad_pcb_agent.emitter.Placer.place", return_value=placement):
            with self.assertRaisesRegex(EmitError, "different nets"):
                SchematicEmitter(self.libs).emit(
                    design.spec, design.ir, self.tmp / "collision.kicad_sch"
                )

    def test_separates_a_pin_stub_that_ends_on_another_net_pin(self) -> None:
        design = Design.from_dict(
            {
                "spec": {"title": "Power stub collision", "supply": "5V"},
                "ir": {
                    "components": [
                        {"ref": "R3", "lib_id": "Device:R", "value": "1k"},
                        {
                            "ref": "J2",
                            "lib_id": "Connector_Generic:Conn_01x02",
                            "value": "Power",
                        },
                    ],
                    "nets": [
                        {"name": "OUT", "pins": ["R3:1"]},
                        {"name": "+5V", "pins": ["J2:1"], "class": "power"},
                        {"name": "GND", "pins": ["J2:2"], "class": "power"},
                    ],
                    "no_connect": ["R3:2"],
                },
            }
        )
        placement = {
            "R3@1": Placement(63.5, 105.41, 0),
            "J2@1": Placement(73.66, 99.06, 0),
        }
        with patch("kicad_pcb_agent.layout.Placer.place", return_value=placement):
            result = SchematicEmitter(self.libs).emit(
                design.spec, design.ir, self.tmp / "power_stub_collision.kicad_sch"
            )
        r3_pin = next(pin for pin in result.pins if pin.ref == "R3" and pin.pin.number == "1")
        ground_pin = next(pin for pin in result.pins if pin.ref == "J2" and pin.pin.number == "2")
        self.assertNotEqual((r3_pin.x, r3_pin.y), (ground_pin.ex, ground_pin.ey))

    def test_multi_unit_design_round_trips_without_net_mismatches(self) -> None:
        cli = find_kicad_cli()
        if not cli:
            self.skipTest("kicad-cli not available")
        design = Design.from_dict(MULTI_UNIT)
        out = self.tmp / "multi_unit.kicad_sch"
        SchematicEmitter(self.libs).emit(design.spec, design.ir, out)
        net = KicadTools(cli).export_netlist(out, self.tmp / "multi_unit.net")
        self.assertEqual(check_netlist(design.ir, self.libs, net), [])

    def test_connectors_sharing_a_power_anchor_are_separated(self) -> None:
        cli = find_kicad_cli()
        if not cli:
            self.skipTest("kicad-cli not available")
        design = Design.from_dict(SHARED_POWER_CONNECTORS)
        out = self.tmp / "shared_power_connectors.kicad_sch"
        with patch("kicad_pcb_agent.layout.Placer._block_bands", return_value=None):
            SchematicEmitter(self.libs).emit(design.spec, design.ir, out)
        net = KicadTools(cli).export_netlist(
            out, self.tmp / "shared_power_connectors.net"
        )
        self.assertEqual(check_netlist(design.ir, self.libs, net), [])

    def test_adder_routes_do_not_short_power_and_signal_nets(self) -> None:
        cli = find_kicad_cli()
        if not cli:
            self.skipTest("kicad-cli not available")
        design = Design.from_dict(ADDER)
        out = self.tmp / "adder.kicad_sch"
        SchematicEmitter(self.libs).emit(design.spec, design.ir, out)
        net = KicadTools(cli).export_netlist(out, self.tmp / "adder.net")
        self.assertEqual(check_netlist(design.ir, self.libs, net), [])

    def test_historical_adder_fixture_round_trips_without_errors(self) -> None:
        cli = find_kicad_cli()
        if not cli:
            self.skipTest("kicad-cli not available")
        design = Design.from_dict(load_fixture("adder_pre_emitter_fix.json"))
        out = self.tmp / "historical_adder.kicad_sch"
        SchematicEmitter(self.libs).emit(design.spec, design.ir, out)
        net = KicadTools(cli).export_netlist(out, self.tmp / "historical_adder.net")
        self.assertEqual(check_netlist(design.ir, self.libs, net), [])
        erc = KicadTools(cli).erc(out, self.tmp / "historical_adder_erc.json")
        self.assertFalse([item for item in erc if item.get("severity") == "error"], erc)

    def test_ne555_fixture_round_trips_and_passes_erc(self) -> None:
        cli = find_kicad_cli()
        if not cli:
            self.skipTest("kicad-cli not available")
        design = Design.from_dict(load_fixture("ne555_1hz.json"))
        out = self.tmp / "ne555.kicad_sch"
        SchematicEmitter(self.libs).emit(design.spec, design.ir, out)
        net = KicadTools(cli).export_netlist(out, self.tmp / "ne555.net")
        self.assertEqual(check_netlist(design.ir, self.libs, net), [])
        self.assertEqual(KicadTools(cli).erc(out, self.tmp / "ne555_erc.json"), [])

    def test_dual_potentiometer_facing_pins_do_not_raise(self) -> None:
        """Pin 3 and pin 4 of R_Potentiometer_Dual point at each other.

        Both stubs would otherwise overlap on the same segment, which used to
        raise ``EmitError`` before the emitter learned to route facing pins
        sideways.
        """
        design = Design.from_dict(DUAL_POT)
        out = self.tmp / "dual_pot.kicad_sch"
        SchematicEmitter(self.libs).emit(design.spec, design.ir, out)
        text = out.read_text(encoding="utf-8")
        self.assertIn("OSC_VIN", text)
        self.assertIn("SQ_OUT", text)


if __name__ == "__main__":
    unittest.main()
