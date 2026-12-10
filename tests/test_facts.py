"""Facts layer: one board snapshot, no rule logic.

These tests pin the three bugs that motivated ``facts.py``:

* footprint keepout polygons are stored in *board* coordinates by KiCad, so
  parsing them must not apply the footprint transform a second time;
* stacked symbol pins (1/2/3, 7/8) must map to every physical pad, not just
  the first one;
* thermal/unnamed pads are not "extra" electrical pads.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from kicad_pcb_agent.facts import PadFact, build_facts, load_facts
from kicad_pcb_agent.pcb_audit import _parse_board
BOARD = """(kicad_pcb
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal))
  (gr_rect (start 0 0) (end 20 20) (layer "Edge.Cuts") (width 0.1))
  (footprint "Test:TwoPin"
    (at 10 10)
    (property "Reference" "U1")
    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "+3V3"))
    (pad "2" smd rect (at 2 0) (size 1 1) (layers "F.Cu") (net 2 "GND"))
    (pad "" np_thru_hole circle (at 4 0) (size 2 2) (drill 1) (layers "*.Cu" "*.Mask"))
    (zone (net 0) (layer "F.Cu")
      (keepout (tracks not_allowed) (vias not_allowed) (pads not_allowed)
               (copperpour not_allowed) (footprints not_allowed))
      (polygon (pts (xy 12 12) (xy 20 12) (xy 20 18) (xy 12 18))))
  )
  (segment (start 0 0) (end 10 0) (width 0.25) (layer "F.Cu") (net 1))
)
"""


def _design(ref: str = "U1", lib_id: str = "Test:TwoPin"):
    return SimpleNamespace(
        ir=SimpleNamespace(
            components=[SimpleNamespace(ref=ref, lib_id=lib_id, unit=1)]
        )
    )


class _Libs:
    def __init__(self, pins):
        self._pins = pins

    def resolve(self, lib_id: str):  # noqa: ARG002 - test double
        return SimpleNamespace(pins_of=lambda unit: list(self._pins))


def test_keepout_polygon_is_already_in_board_coordinates() -> None:
    facts = build_facts(_design(), _parse_board(BOARD), board_text=BOARD)
    assert len(facts.keepouts) == 1
    # A second footprint transform would yield (22, 22, 30, 28).
    assert facts.keepouts[0].bbox == (12.0, 12.0, 20.0, 18.0)


def test_unnamed_pad_is_mechanical_and_not_counted_as_electrical() -> None:
    facts = build_facts(_design(), _parse_board(BOARD), board_text=BOARD)
    component = facts.components["U1"]
    assert len(component.pads) == 3
    assert len(component.numbered_pads) == 2
    assert component.pads[2].number == ""
    assert component.pads[2].mechanical is True


def test_stack_pin_name_maps_to_every_number() -> None:
    libs = _Libs(
        [
            SimpleNamespace(name="IN", number="1", etype="power_in"),
            SimpleNamespace(name="IN", number="2", etype="power_in"),
            SimpleNamespace(name="OUT", number="3", etype="power_out"),
        ]
    )
    facts = build_facts(_design(), _parse_board(BOARD), libs=libs, board_text=BOARD)
    assert facts.pad_map["U1"]["IN"] == ("1", "2")
    assert facts.pad_map["U1"]["OUT"] == ("3",)
    assert facts.missing_pin_numbers["U1"] == ("3",)


def test_load_facts_parses_the_board_file() -> None:
    path = Path(__file__).with_name("_facts_board_tmp.kicad_pcb")
    path.write_text(BOARD, encoding="utf-8")
    try:
        facts = load_facts(_design(), path)
    finally:
        path.unlink(missing_ok=True)
    assert facts.components["U1"].value == ""
    assert facts.board_width > 0
    assert facts.net_pads["+3V3"][0].ref == "U1"
