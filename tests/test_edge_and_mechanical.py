"""Edge/mechanical rules that used to be product-specific patches."""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from kicad_pcb_agent.board_contract import BoardSpec
from kicad_pcb_agent.constraints import PlacementItem, _enforce_near, legalize, mounting_holes
from kicad_pcb_agent.dru import dru_text, dru_path, write_dru


def test_board_spec_roundtrips_edge_pad_flag() -> None:
    spec = BoardSpec.from_dict({"edge_pads_allowed": False, "decoupling_max_mm": 4.0})
    assert spec.edge_pads_allowed is False
    assert spec.decoupling_max_mm == 4.0
    again = BoardSpec.from_dict(spec.to_dict())
    assert again.edge_pads_allowed is False
    assert again.decoupling_max_mm == 4.0


def test_dru_exempts_pads_only() -> None:
    text = dru_text(BoardSpec())
    assert "edge_clearance" in text
    assert "A.Type == 'pad'" in text
    # Track/via keep the board-level 0.3 mm clearance.
    assert "A.Type == 'track'" not in text
    assert "min 0mm" in text


def test_write_dru_sits_next_to_board_and_can_be_removed() -> None:
    root = Path("tests") / f"_dru_tmp_{uuid.uuid4().hex}"
    root.mkdir(parents=True, exist_ok=True)
    try:
        board = root / "pcb.kicad_pcb"
        board.write_text("(kicad_pcb)", encoding="utf-8")
        path = write_dru(board, BoardSpec())
        assert path == dru_path(board)
        assert path.exists()
        write_dru(board, BoardSpec(edge_pads_allowed=False))
        assert not path.exists()
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_near_is_a_maximum_not_only_an_attraction() -> None:
    positions = {"C1": (5.0, 5.0, 0), "U1": (25.0, 5.0, 0)}
    warnings: list[str] = []
    _enforce_near(
        positions,
        {"C1": (2.0, 2.0), "U1": (4.0, 4.0)},
        [("C1", "U1", 10.0)],
        fixed={"U1"},
        frame=(0.0, 0.0, 40.0, 20.0),
        keepouts=[],
        warnings=warnings,
    )
    dx = positions["C1"][0] - positions["U1"][0]
    assert abs(dx) <= 10.0
    assert warnings == []


def test_mounting_holes_search_the_whole_outline() -> None:
    spec = BoardSpec(mounting_holes=4, mounting_hole_mm=3.2)
    outline = {"x0": 0.0, "y0": 0.0, "x1": 60.0, "y1": 40.0}
    # Block the four corners: the old +/-24 mm corner search gave up, the
    # outline-wide search must still find four legal spots.
    obstacles = [
        (0.0, 0.0, 18.0, 18.0),
        (42.0, 0.0, 60.0, 18.0),
        (0.0, 22.0, 18.0, 40.0),
        (42.0, 22.0, 60.0, 40.0),
    ]
    holes = mounting_holes(spec, outline, obstacles)
    assert len(holes) == 4


def test_legalize_keeps_parts_apart_after_near_move() -> None:
    items = [
        PlacementItem("U1", 6.0, 6.0, "core"),
        PlacementItem("C1", 2.0, 1.0, "core"),
    ]
    placed = legalize(
        items,
        BoardSpec(max_area_mm2=2000.0),
        near_pairs=[("C1", "U1", 8.0)],
    )
    assert set(placed) == {"U1", "C1"}
    (x1, y1, _), (x2, y2, _) = placed["U1"], placed["C1"]
    assert abs(x1 - x2) + abs(y1 - y2) > 0.0
