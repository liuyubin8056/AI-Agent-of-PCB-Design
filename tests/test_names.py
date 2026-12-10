"""Symbol/net-name normalisation checks."""

from __future__ import annotations

from kicad_pcb_agent.names import canonical_net, check_names
from kicad_pcb_agent.schema import Component, Design, IR, Net, Spec


class _Pin:
    def __init__(self, name: str, number: str = ""):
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


def _design(nets: list[Net], comps: list[Component] | None = None) -> Design:
    return Design(
        spec=Spec(title="name fixture"),
        ir=IR(
            components=comps or [Component("U1", "Test:IC", "IC")],
            nets=nets,
        ),
    )


def test_power_aliases_are_canonicalised():
    assert canonical_net("+3.3V") == canonical_net("3V3") == canonical_net("+3V3")
    assert canonical_net("gnd") == "GND"


def test_mixed_power_spellings_are_an_error():
    design = _design([Net("+3V3", ["U1:1"]), Net("3V3", ["J1:1"])])
    issues = check_names(design, _Libs({"Test:IC": [_Pin("VDD", "1")]}))
    assert any(i.code == "NAME-003" and i.severity == "error" for i in issues)


def test_passive_unnamed_pins_are_not_errors():
    design = _design([Net("A", ["R1:1"]), Net("B", ["R1:2"])], [Component("R1", "Device:R", "1k")])
    issues = check_names(design, _Libs({"Device:R": [_Pin("", "1"), _Pin("", "2")]}))
    assert not [i for i in issues if i.code == "NAME-007"]


def test_duplicate_pin_number_is_an_error():
    design = _design([Net("A", ["U1:1"])])
    issues = check_names(
        design, _Libs({"Test:IC": [_Pin("IN", "1"), _Pin("OUT", "1")]})
    )
    assert any(i.code == "NAME-009" and i.severity == "error" for i in issues)


def test_bad_refdes_warns():
    design = _design([Net("A", ["x:1"])], [Component("x", "Test:IC", "IC")])
    issues = check_names(design, _Libs({"Test:IC": [_Pin("IN", "1")]}))
    assert any(i.code == "NAME-004" for i in issues)
