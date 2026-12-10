"""Pre-PCB gate and post-PCB rebuild policy."""

from __future__ import annotations

from kicad_pcb_agent.pcb_rebuild import decide_rebuild, pre_pcb_gate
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
    def resolve(self, lib_id: str) -> _Info:
        return _Info(
            [
                _Pin("IN", "1"),
                _Pin("OUT", "2"),
                _Pin("FB", "3"),
                _Pin("GND", "4"),
                _Pin("~{SD}", "6"),
            ]
        )


def _design(*, rtop: str = "120k", en_to_5v: bool = True) -> Design:
    nets = [
        Net("+5V", ["U1:IN", "J1:1"], "power"),
        Net("+3V3", ["U1:OUT", "R1:1"], "power"),
        Net("LDO_FB", ["U1:FB", "R1:2", "R2:1"], "signal"),
        Net("GND", ["U1:GND", "R2:2", "J1:2"], "power"),
    ]
    if en_to_5v:
        nets[0].pins.append("U1:~{SD}")
    else:
        nets[3].pins.append("U1:~{SD}")
    return Design(
        spec=Spec(title="rebuild fixture", supply="+5V to +3V3"),
        ir=IR(
            components=[
                Component("U1", "Regulator_Linear:TESTLDO", "TESTLDO"),
                Component("R1", "Device:R", rtop),
                Component("R2", "Device:R", "100k"),
                Component("J1", "Connector_Generic:Conn_01x02", "PWR"),
            ],
            nets=nets,
        ),
    )


def test_pre_pcb_gate_catches_disabled_and_wrong_feedback():
    gate = pre_pcb_gate(_design(), _Libs())
    codes = {e["code"] for e in gate.errors}
    assert "PWR-EN-001" in codes
    assert "PWR-FB-001" in codes
    assert gate.ok is False


def test_pre_pcb_gate_passes_correct_divider_and_enable():
    gate = pre_pcb_gate(_design(rtop="180k", en_to_5v=False), _Libs())
    assert gate.ok is True, gate.errors


def test_design_issue_requires_schematic_change():
    review = {
        "issues": [
            {
                "code": "PWR-FB-001",
                "failure_mode": "wrong_value",
                "message": "2.59V instead of 3.3V",
            }
        ]
    }
    decision = decide_rebuild(review, {}, {"errors": 0, "unconnected": 0})
    assert decision.action == "schematic_change"
    assert decision.design_issues


def test_geometry_only_issue_relayouts():
    review = {"issues": [{"code": "CONN-001", "failure_mode": "unrouted"}]}
    decision = decide_rebuild(review, {}, {"errors": 0, "unconnected": 3})
    assert decision.action == "relayout"
    assert decision.retry_order == "span"


def test_clean_review_does_nothing():
    assert decide_rebuild({"issues": []}, {}, {}).action == "none"
