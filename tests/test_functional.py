"""Tests for the functional contract and the small DC behaviour simulator.

A design that *looks* complete (all pins connected, DRC clean) can still be
functionally dead.  These tests pin down the generic checks that catch a wrong
feedback ratio and a permanently disabled regulator.
"""

from __future__ import annotations

import pytest

from kicad_pcb_agent import config
from kicad_pcb_agent.behavior import simulate
from kicad_pcb_agent.functional import build_contract, parse_value
from kicad_pcb_agent.schema import Component, Design, IR, Net, Spec


class _Pin:
    def __init__(self, name: str, number: str):
        self.name = name
        self.number = number


class _Info:
    def __init__(self, pins: list[_Pin]):
        self._pins = pins

    def pins_of(self, unit: int = 1) -> list[_Pin]:
        return list(self._pins)


class _Libs:
    def __init__(self, table: dict[str, list[_Pin]]):
        self.table = table

    def resolve(self, lib_id: str) -> _Info:
        return _Info(self.table[lib_id])


def _design(*, rtop: str = "180k", rbot: str = "100k", en_net: str = "GND") -> Design:
    components = [
        Component("U1", "Regulator_Linear:TESTLDO", "TESTLDO"),
        Component("R1", "Device:R", rtop),
        Component("R2", "Device:R", rbot),
        Component("R3", "Device:R", "4.7k"),
        Component("R4", "Device:R", "4.7k"),
        Component("R7", "Device:R", "5.1k"),
        Component("R8", "Device:R", "5.1k"),
        Component("J1", "Connector_Generic:Conn_01x02", "I2C"),
        Component("J2", "Connector_Generic:Conn_01x02", "USB"),
    ]
    nets = [
        Net("+5V", ["U1:IN", "J2:2"], "power"),
        Net("+3V3", ["U1:OUT", "R1:1"], "power"),
        Net("LDO_FB", ["U1:FB", "R1:2", "R2:1"], "signal"),
        Net("GND", ["U1:GND", "R2:2", "R3:2", "R4:2", "R7:2", "R8:2", "J1:2"], "power"),
        Net("I2C_SDA", ["J1:1", "R3:1", "U1:EN"], "signal"),
        Net("I2C_SCL", ["R4:1", "J2:1"], "signal"),
        Net("USB_CC1", ["J2:1", "R7:1"], "signal"),
        Net("USB_CC2", ["J2:2", "R8:1"], "signal"),
    ]
    en_pin = "U1:EN"
    if en_net == "GND":
        nets[3].pins.append(en_pin)
    else:
        nets[0].pins.append(en_pin)
    return Design(
        spec=Spec(title="contract fixture", supply="+5V to +3V3"),
        ir=IR(components=components, nets=nets),
    )


def _complex(design: Design) -> Design:
    design.ir.components.append(Component("Q1", "Device:Q_NPN", "Q_NPN"))
    return design


_LIBS = _Libs(
    {
        "Regulator_Linear:TESTLDO": [
            _Pin("IN", "1"),
            _Pin("OUT", "2"),
            _Pin("FB", "3"),
            _Pin("GND", "4"),
            _Pin("~{SD}", "6"),
        ],
        "Device:R": [_Pin("1", "1"), _Pin("2", "2")],
    }
)


def test_advisory_env_switch(monkeypatch):
    monkeypatch.setenv("KICAD_PCB_AGENT_FUNCTIONAL_ADVISORY", "1")
    assert config.functional_advisory() is True
    monkeypatch.setenv("KICAD_PCB_AGENT_FUNCTIONAL_ADVISORY", "0")
    assert config.functional_advisory() is False


def test_advisory_switch_downgrades_complex_topology(monkeypatch):
    monkeypatch.setattr("kicad_pcb_agent.functional.functional_advisory", lambda: True)
    contract = build_contract(_complex(_design(rtop="120k")), _LIBS)
    assert contract.downgraded is True
    fb = next(c for c in contract.checks if c.id == "PWR-FB-001")
    assert fb.status == "warning" and fb.severity == "warning"
    assert "advisory" in fb.evidence


def test_strict_mode_keeps_complex_topology_failure(monkeypatch):
    monkeypatch.setattr("kicad_pcb_agent.functional.functional_advisory", lambda: False)
    contract = build_contract(_complex(_design(rtop="120k")), _LIBS)
    assert contract.downgraded is False
    fb = next(c for c in contract.checks if c.id == "PWR-FB-001")
    assert fb.status == "fail" and fb.severity == "error"


def test_advisory_switch_downgrades_simulation(monkeypatch):
    monkeypatch.setattr("kicad_pcb_agent.functional.functional_advisory", lambda: True)
    design = _complex(_design(rtop="120k"))
    contract = build_contract(design, _LIBS)
    report = simulate(design, _LIBS, contract)
    assert report.downgraded is True
    assert report.failed == []
    assert all(c.severity == "warning" for c in report.checks if c.status == "warning")


def test_parse_value_engineering_units():
    assert parse_value("120k") == 120_000
    assert parse_value("4.7k") == 4_700
    assert parse_value("100nF") == pytest.approx(100e-9)
    assert parse_value("5.1R") == 5.1
    assert parse_value("") is None


def test_feedback_divider_pass_and_fail_are_computed_from_values():
    passing = build_contract(_design(rtop="180k", rbot="100k"), _LIBS)
    fb = [c for c in passing.checks if c.id == "PWR-FB-001"][0]
    assert fb.status == "pass", fb.message
    assert fb.measured == pytest.approx(3.36, abs=0.02)

    failing = build_contract(_design(rtop="120k", rbot="100k"), _LIBS)
    fb = [c for c in failing.checks if c.id == "PWR-FB-001"][0]
    assert fb.status == "fail"
    assert fb.failure_mode == "wrong_value"
    assert "2.6" in fb.message


def test_enable_low_tied_to_supply_is_topology_error():
    contract = build_contract(_design(en_net="+5V"), _LIBS)
    en = [c for c in contract.checks if c.id == "PWR-EN-001"][0]
    assert en.status == "fail"
    assert en.failure_mode == "wrong_topology"
    assert "永久关断" in en.message


def test_enable_low_tied_to_ground_passes():
    contract = build_contract(_design(en_net="GND"), _LIBS)
    en = [c for c in contract.checks if c.id == "PWR-EN-001"]
    assert en and en[0].status == "pass"


def test_i2c_pullups_and_cc_rd_are_found_by_net_topology():
    contract = build_contract(_design(), _LIBS)
    pulls = [c for c in contract.checks if c.id == "BUS-PU-001"]
    assert pulls and all(c.status == "pass" for c in pulls)
    cc = [c for c in contract.checks if c.id == "USB-CC-001"]
    assert cc and all(c.status == "pass" for c in cc)


def test_simulator_solves_divider_node_and_emits_spice():
    design = _design(rtop="180k", rbot="100k")
    contract = build_contract(design, _LIBS)
    report = simulate(design, _LIBS, contract)
    assert report.node_voltages["LDO_FB"] == pytest.approx(1.2, abs=0.05)
    assert "R1" in report.spice and ".op" in report.spice
    assert not [c for c in report.checks if c.id == "SIM-FB-001"]


def test_simulator_confirms_a_bad_feedback_ratio():
    design = _design(rtop="120k", rbot="100k")
    contract = build_contract(design, _LIBS)
    report = simulate(design, _LIBS, contract)
    assert report.node_voltages["+3V3"] == pytest.approx(2.64, abs=0.03)
    assert report.node_voltages["LDO_FB"] == pytest.approx(1.2, abs=0.05)
    fb = [c for c in report.checks if c.id == "SIM-FB-001"]
    assert fb and fb[0].status == "fail"
    assert fb[0].failure_mode == "wrong_value"


def test_pipeline_maps_behavior_failure_to_error_diagnostic():
    from kicad_pcb_agent.behavior import BehaviorCheck, BehaviorReport
    from kicad_pcb_agent.pipeline import _behavior_diagnostics

    check = BehaviorCheck(
        id="SIM-EN-001",
        status="fail",
        severity="error",
        target="U1:~{SD}",
        message="enable tied high",
        evidence="+5V=5.000V",
    )
    diagnostics = _behavior_diagnostics(BehaviorReport(checks=[check]))
    assert diagnostics[0].code == "SIM-EN-001"
    assert diagnostics[0].is_error
    assert diagnostics[0].source == "simulation"
