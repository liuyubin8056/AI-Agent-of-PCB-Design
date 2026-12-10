"""Rule registry tests: every rule must be stated on properties, not refdes."""

from __future__ import annotations

from types import SimpleNamespace

from kicad_pcb_agent.facts import ComponentFact, Facts, KeepoutFact, PadFact, PinFact
from kicad_pcb_agent.rules import RULES, Finding, RuleContext, evaluate
from kicad_pcb_agent.rules import board as board_rules  # noqa: F401 - registers rules
from kicad_pcb_agent.rules import connectivity as conn_rules  # noqa: F401
from kicad_pcb_agent.rules import padmap as padmap_rules  # noqa: F401


def _pad(number: str, net: str = "", x: float = 0.0, y: float = 0.0) -> PadFact:
    return PadFact(
        ref="U1",
        number=number,
        x=x,
        y=y,
        w=1.0,
        h=1.0,
        shape="rect",
        kind="smd",
        net=net,
        layers=("F.Cu",),
        angle=0.0,
        drill=None,
    )


def _facts(pads, keepouts=(), board=(0.0, 0.0, 20.0, 20.0)) -> Facts:
    x0, y0, x1, y1 = board
    comp = ComponentFact(
        ref="U1",
        footprint="Test:FP",
        value="",
        x=10.0,
        y=10.0,
        rot=0.0,
        pads=tuple(pads),
        pins=(
            PinFact(ref="U1", name="IN", number="1"),
            PinFact(ref="U1", name="OUT", number="2"),
            PinFact(ref="U1", name="FB", number="3"),
        ),
    )
    pin_numbers = {p.number for p in comp.pins if p.number}
    pad_numbers = {p.number for p in comp.pads if p.number}
    counts: dict[str, int] = {}
    for pad in comp.pads:
        if pad.number:
            counts[pad.number] = counts.get(pad.number, 0) + 1
    return Facts(
        design=SimpleNamespace(),
        board=SimpleNamespace(
            x0=x0,
            y0=y0,
            x1=x1,
            y1=y1,
            width=x1 - x0,
            height=y1 - y0,
            segments=(),
            vias=(),
        ),
        components={"U1": comp},
        pad_map={"U1": {"IN": ("1",), "OUT": ("2",), "FB": ("3",)}},
        missing_pin_numbers={"U1": tuple(sorted(pin_numbers - pad_numbers))},
        orphan_pad_numbers={"U1": tuple(sorted(pad_numbers - pin_numbers))},
        duplicate_pad_numbers={
            "U1": {n: c for n, c in counts.items() if c > 1}
        },
        keepouts=tuple(keepouts),
    )


def test_registry_ids_are_unique_and_declarative() -> None:
    ids = [rule.id for rule in RULES]
    assert len(ids) == len(set(ids))
    assert {"PAD-MAP-001", "PAD-MAP-003", "KEEP-001", "CONN-001"} <= set(ids)


def test_missing_pad_number_is_an_error_not_a_case_patch() -> None:
    facts = _facts([_pad("1", "+3V3"), _pad("2", "GND")])
    findings = evaluate(RuleContext(facts=facts))
    missing = [f for f in findings if f.id == "PAD-MAP-001"]
    assert missing and missing[0].severity == "error"
    assert missing[0].refs == ("U1",)
    assert "3" in missing[0].title


def test_duplicate_thermal_pads_with_same_net_are_not_errors() -> None:
    pads = [_pad("1", "+3V3"), _pad("2", "GND")] + [
        _pad("41", "GND") for _ in range(9)
    ]
    findings = evaluate(RuleContext(facts=_facts(pads)))
    padmap = [f for f in findings if f.id.startswith("PAD-MAP-003")]
    assert not [f for f in padmap if f.severity == "error"]


def test_duplicate_pads_with_conflicting_nets_are_errors() -> None:
    pads = [_pad("1", "+3V3"), _pad("2", "GND"), _pad("3", "GND"), _pad("3", "")]
    findings = evaluate(RuleContext(facts=_facts(pads)))
    assert any(f.id == "PAD-MAP-003" and f.severity == "error" for f in findings)


def test_track_crossing_keepout_is_reported_from_geometry() -> None:
    facts = _facts(
        [_pad("1", "+3V3"), _pad("2", "GND")],
        keepouts=(
            KeepoutFact(ref="U1", layers=("F.Cu",), polygon=((5, 5), (8, 5), (8, 8), (5, 8))),
        ),
    )
    facts.board.segments = (
        SimpleNamespace(
            net="+3V3",
            layer="F.Cu",
            width=0.25,
            x1=0.0,
            y1=6.0,
            x2=10.0,
            y2=6.0,
            length=10.0,
        ),
    )
    findings = evaluate(RuleContext(facts=facts))
    keep = [f for f in findings if f.id == "KEEP-001"]
    assert keep and keep[0].severity == "error"
    assert keep[0].refs == ("U1",)
    assert "keepout" in keep[0].title


def test_unconnected_drc_entries_become_a_connectivity_error() -> None:
    drc = (
        {
            "type": "unconnected_items",
            "severity": "error",
            "items": [
                {"description": "走线 [I2C_SDA] (F.Cu), 长度: 1.1809 mm"},
                {"description": "走线 [I2C_SDA] (B.Cu), 长度: 5.5000 mm"},
            ],
        },
    )
    findings = evaluate(RuleContext(facts=_facts([_pad("1"), _pad("2")]), drc=drc))
    conn = [f for f in findings if f.id == "CONN-001"]
    assert conn and conn[0].refs == ("I2C_SDA",)
    assert conn[0].severity == "error"


def test_board_area_budget_is_a_generic_contract_rule() -> None:
    facts = _facts([_pad("1"), _pad("2")], board=(0.0, 0.0, 50.0, 50.0))
    spec = SimpleNamespace(max_area_mm2=100.0)
    findings = evaluate(RuleContext(facts=facts, board_spec=spec))
    area = [f for f in findings if f.id == "BOARD-001"]
    assert area and area[0].severity == "warning"
    assert area[0].measurements["area_mm2"] == 2500.0


def test_rule_failure_is_isolated() -> None:
    from kicad_pcb_agent.rules.base import RULES as registry
    from kicad_pcb_agent.rules.base import Rule

    class Broken(Rule):
        id = "TEST-BROKEN"

        def evaluate(self, ctx):  # noqa: ARG002
            raise RuntimeError("boom")

    registry.append(Broken())
    try:
        findings = evaluate(RuleContext(facts=_facts([_pad("1")])))
    finally:
        registry.pop()
    assert any(f.id == "TEST-BROKEN-ERROR" and f.severity == "warning" for f in findings)
