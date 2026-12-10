"""Board contract: defaults, round-trip, validation and IR wiring."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent.board_contract import BoardSpec  # noqa: E402
from kicad_pcb_agent.schema import Design, IR, Spec  # noqa: E402


class BoardSpecDefaultsTests(unittest.TestCase):
    def test_defaults_are_buildable(self) -> None:
        spec = BoardSpec()
        self.assertEqual(spec.width_mm, 0.0)
        self.assertEqual(spec.height_mm, 0.0)
        self.assertEqual(spec.max_area_mm2, 4800.0)
        self.assertEqual(spec.layers, 2)
        self.assertEqual(spec.thickness_mm, 1.6)
        self.assertEqual(spec.min_track_mm, 0.15)
        self.assertEqual(spec.min_clearance_mm, 0.15)
        self.assertEqual(spec.min_via_mm, 0.45)
        self.assertEqual(spec.min_via_drill_mm, 0.2)
        self.assertEqual(spec.edge_clearance_mm, 0.3)
        self.assertEqual(spec.connector_edge_mm, 1.0)
        self.assertEqual(spec.mounting_holes, 4)
        self.assertEqual(spec.mounting_hole_mm, 3.2)
        self.assertEqual(spec.mounting_hole_offset_mm, 3.2)
        self.assertEqual(spec.fiducials, 3)
        self.assertEqual(spec.fiducial_mm, 1.0)
        self.assertEqual(spec.keepouts, [])
        self.assertEqual(spec.netclasses, [])
        self.assertEqual(spec.validate(), [])

    def test_from_dict_coerces_numbers_and_ignores_garbage(self) -> None:
        spec = BoardSpec.from_dict(
            {
                "width_mm": "80",
                "height_mm": 60,
                "layers": "4",
                "min_track_mm": "bad",
                "keepouts": [{"x": 1, "y": 2, "w": 3, "h": 4}, "nope"],
                "netclasses": [{"name": "USB", "width_mm": 0.3}, 7],
            }
        )
        self.assertEqual(spec.width_mm, 80.0)
        self.assertEqual(spec.height_mm, 60.0)
        self.assertEqual(spec.layers, 4)
        # Invalid values keep the default instead of poisoning the board.
        self.assertEqual(spec.min_track_mm, 0.15)
        self.assertEqual(len(spec.keepouts), 1)
        self.assertEqual(len(spec.netclasses), 1)

    def test_from_dict_rejects_non_dict(self) -> None:
        self.assertEqual(BoardSpec.from_dict(None), BoardSpec())
        self.assertEqual(BoardSpec.from_dict("board"), BoardSpec())

    def test_dict_roundtrip(self) -> None:
        original = BoardSpec(
            width_mm=70,
            height_mm=50,
            layers=4,
            netclasses=[{"name": "USB", "width_mm": 0.3}],
            keepouts=[{"x": 1, "y": 2, "w": 3, "h": 4}],
        )
        restored = BoardSpec.from_dict(original.to_dict())
        self.assertEqual(restored, original)
        self.assertEqual(restored.to_dict(), original.to_dict())

    def test_keepout_rects_normalised(self) -> None:
        spec = BoardSpec(
            keepouts=[
                {"x": 1, "y": 2, "w": 3, "h": 4},
                {"x": 0, "y": 0, "w": 0, "h": 5},
                {"x": "bad", "y": 0, "w": 1, "h": 1},
            ]
        )
        self.assertEqual(spec.keepout_rects(), [(1.0, 2.0, 4.0, 6.0)])

    def test_resolved_area(self) -> None:
        self.assertEqual(BoardSpec().resolved_area_mm2(), 0.0)
        self.assertEqual(
            BoardSpec(width_mm=80, height_mm=60).resolved_area_mm2(), 4800.0
        )


class BoardSpecValidateTests(unittest.TestCase):
    def test_partial_explicit_outline_is_rejected(self) -> None:
        problems = BoardSpec(width_mm=80).validate()
        self.assertTrue(any("together" in problem for problem in problems))

    def test_impossible_via_is_rejected(self) -> None:
        problems = BoardSpec(min_via_mm=0.2, min_via_drill_mm=0.3).validate()
        self.assertTrue(any("min_via_mm" in problem for problem in problems))

    def test_odd_layer_count_is_rejected(self) -> None:
        self.assertTrue(BoardSpec(layers=3).validate())

    def test_bad_keepout_is_reported(self) -> None:
        problems = BoardSpec(keepouts=[{"x": 0, "y": 0, "w": -2, "h": 1}]).validate()
        self.assertTrue(any("keepouts[0]" in problem for problem in problems))

    def test_connector_edge_below_edge_clearance_is_reported(self) -> None:
        problems = BoardSpec(connector_edge_mm=0.1).validate()
        self.assertTrue(any("connector_edge_mm" in p for p in problems))

    def test_oversized_explicit_board_is_reported(self) -> None:
        problems = BoardSpec(width_mm=100, height_mm=100, max_area_mm2=4800).validate()
        self.assertTrue(any("max_area_mm2" in problem for problem in problems))


class BoardSpecDesignTests(unittest.TestCase):
    @staticmethod
    def _design(board: dict | None) -> Design:
        ir = IR(board=board) if board is not None else IR()
        return Design(spec=Spec(title="test"), ir=ir)

    def test_from_design_reads_ir_board(self) -> None:
        spec = BoardSpec.from_design(
            self._design({"width_mm": 90, "height_mm": 60, "layers": 4})
        )
        self.assertEqual((spec.width_mm, spec.height_mm, spec.layers), (90.0, 60.0, 4))

    def test_from_design_defaults_without_board(self) -> None:
        spec = BoardSpec.from_design(self._design(None))
        self.assertEqual(spec, BoardSpec())

    def test_from_design_ignores_component_refs(self) -> None:
        # Whatever the circuit is called, the board contract must not change.
        design = self._design({"max_area_mm2": 3000})
        design.ir.components = []
        spec = BoardSpec.from_design(design)
        self.assertNotIn("refdes", spec.to_dict())
        self.assertEqual(spec.max_area_mm2, 3000.0)

    def test_from_design_accepts_plain_dict_ir(self) -> None:
        spec = BoardSpec.from_design({"ir": {"board": {"fiducials": 2}}})
        self.assertEqual(spec.fiducials, 2)


class IRBoardFieldTests(unittest.TestCase):
    def test_ir_reads_board_and_roundtrips(self) -> None:
        ir = IR.from_dict(
            {
                "components": [],
                "nets": [],
                "board": {"width_mm": 80, "height_mm": 60, "mounting_holes": 4},
            }
        )
        self.assertEqual(ir.board["width_mm"], 80)
        self.assertEqual(ir.to_dict()["board"]["height_mm"], 60)

    def test_ir_omits_empty_board(self) -> None:
        self.assertNotIn("board", IR().to_dict())

    def test_design_roundtrip_keeps_board(self) -> None:
        data = {
            "spec": {"title": "board contract"},
            "ir": {"components": [], "nets": [], "board": {"max_area_mm2": 2500}},
        }
        design = Design.from_dict(data)
        self.assertEqual(design.ir.board["max_area_mm2"], 2500)
        self.assertEqual(design.to_dict()["ir"]["board"]["max_area_mm2"], 2500)


if __name__ == "__main__":
    unittest.main()
