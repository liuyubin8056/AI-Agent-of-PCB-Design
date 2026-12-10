"""Deterministic PCB legalisation: overlap, outline, edge, keep-out, area."""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent.board_contract import BoardSpec  # noqa: E402
from kicad_pcb_agent.constraints import (  # noqa: E402
    PlacementItem,
    board_outline,
    fiducials,
    legalize,
    mounting_holes,
)

NETS: dict[str, tuple[str, ...]] = {
    "VBUS": ("J1", "D2"),
    "GND": ("J1", "C1", "C2", "U1", "U2"),
    "+5V": ("D2", "L1", "C1"),
    "SW": ("L1", "R1"),
    "LED1": ("R1", "D1"),
    "+3V3": ("C2", "U1"),
    "I2C": ("U2", "R2"),
    "LED2": ("R2", "D3"),
}


def sample_items() -> list[PlacementItem]:
    """A small but realistic board: MCU, power, USB connector and LEDs."""
    return [
        PlacementItem("U1", 12.0, 12.0, group="mcu", nets=["+3V3", "GND"]),
        PlacementItem("U2", 8.0, 8.0, group="mcu", nets=["I2C"]),
        PlacementItem("C1", 5.0, 3.0, group="power", nets=["+5V", "GND"]),
        PlacementItem("C2", 5.0, 3.0, group="power", nets=["+3V3", "GND"]),
        PlacementItem("L1", 6.0, 6.0, group="power", nets=["+5V", "SW"]),
        PlacementItem("J1", 9.0, 7.0, group="usb", edge="left", nets=["VBUS", "GND"]),
        PlacementItem("D2", 3.0, 2.0, group="usb", nets=["VBUS", "+5V"]),
        PlacementItem("R1", 2.0, 1.2, group="led", nets=["SW", "LED1"]),
        PlacementItem("D1", 3.0, 2.0, group="led", nets=["LED1"]),
        PlacementItem("R2", 2.0, 1.2, group="led", nets=["I2C", "LED2"]),
        PlacementItem("D3", 3.0, 2.0, group="led", nets=["LED2"]),
        PlacementItem("C3", 3.0, 2.0, group="led", nets=["GND"]),
    ]


def net_adjacency() -> dict[str, set[str]]:
    adjacency: dict[str, set[str]] = {}
    for refs in NETS.values():
        for ref in refs:
            adjacency.setdefault(ref, set()).update(r for r in refs if r != ref)
    return adjacency


def sizes_for(
    items: list[PlacementItem], positions: dict[str, tuple[float, float, int]]
) -> dict[str, tuple[float, float]]:
    sizes: dict[str, tuple[float, float]] = {}
    for item in items:
        rot = positions[item.ref][2]
        w, h = item.w, item.h
        if rot % 180 == 90:
            w, h = h, w
        sizes[item.ref] = (w, h)
    return sizes


def boxes_for(
    sizes: dict[str, tuple[float, float]],
    positions: dict[str, tuple[float, float, int]],
) -> dict[str, tuple[float, float, float, float]]:
    boxes: dict[str, tuple[float, float, float, float]] = {}
    for ref, (cx, cy, _rot) in positions.items():
        w, h = sizes[ref]
        boxes[ref] = (cx - w / 2.0, cy - h / 2.0, cx + w / 2.0, cy + h / 2.0)
    return boxes


def overlaps(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float], eps: float = 1e-6
) -> bool:
    return (
        a[0] < b[2] - eps
        and a[2] > b[0] + eps
        and a[1] < b[3] - eps
        and a[3] > b[1] + eps
    )


class PlacementTestBase(unittest.TestCase):
    def place(
        self,
        spec: BoardSpec | None = None,
        items: list[PlacementItem] | None = None,
        keepouts: list[dict] | None = None,
        near_pairs: list[tuple[str, str, float]] | None = None,
    ):
        spec = spec or BoardSpec()
        items = items if items is not None else sample_items()
        positions = legalize(
            items,
            spec,
            net_adjacency(),
            keepouts or [],
            near_pairs=near_pairs,
        )
        sizes = sizes_for(items, positions)
        return items, positions, sizes

    def outline_for(self, items, positions, spec: BoardSpec) -> dict:
        """Outline for a placement, applying re-packed positions when needed."""
        sizes = sizes_for(items, positions)
        outline = board_outline(positions, sizes, spec)
        moved = outline.get("positions")
        if moved:
            positions = {
                ref: (moved[ref][0], moved[ref][1], positions[ref][2])
                for ref in positions
                if ref in moved
            }
            outline = board_outline(positions, sizes, spec)
        return outline


class LegalizeTests(PlacementTestBase):
    def test_every_ref_is_placed_exactly_once(self) -> None:
        items, positions, _ = self.place()
        self.assertEqual(set(positions), {item.ref for item in items})

    def test_no_two_parts_overlap(self) -> None:
        _items, positions, sizes = self.place()
        boxes = boxes_for(sizes, positions)
        names = sorted(boxes)
        for index, first in enumerate(names):
            for second in names[index + 1 :]:
                self.assertFalse(
                    overlaps(boxes[first], boxes[second]),
                    f"{first} overlaps {second}",
                )

    def test_every_part_is_inside_the_outline(self) -> None:
        items, positions, sizes = self.place()
        outline = board_outline(positions, sizes, BoardSpec())
        boxes = boxes_for(sizes, positions)
        for ref, box in boxes.items():
            self.assertGreaterEqual(box[0], outline["x0"] - 0.05, ref)
            self.assertGreaterEqual(box[1], outline["y0"] - 0.05, ref)
            self.assertLessEqual(box[2], outline["x1"] + 0.05, ref)
            self.assertLessEqual(box[3], outline["y1"] + 0.05, ref)

    def test_connector_sits_on_the_edge_by_default(self) -> None:
        spec = BoardSpec()
        items, positions, sizes = self.place(spec)
        outline = board_outline(positions, sizes, spec)
        j1 = boxes_for(sizes, positions)["J1"]
        # 贴边 = 距板框不超过 connector_edge_mm（默认不再禁用 edge 约束）
        self.assertLessEqual(j1[0] - outline["x0"], spec.connector_edge_mm + 0.05)

    def test_keepout_is_a_hard_obstacle(self) -> None:
        spec = BoardSpec(keepouts=[{"x": 0, "y": 0, "w": 25, "h": 20}])
        _items, positions, sizes = self.place(spec)
        keepout = (0.0, 0.0, 25.0, 20.0)
        for ref, box in boxes_for(sizes, positions).items():
            self.assertFalse(overlaps(box, keepout), f"{ref} intrudes into keepout")

    def test_fixed_part_keeps_its_pose(self) -> None:
        items = sample_items()
        for item in items:
            if item.ref == "D1":
                item.fixed = (50.0, 30.0, 90)
        _items, positions, sizes = self.place(items=items)
        self.assertEqual(positions["D1"], (50.0, 30.0, 90))
        self.assertEqual(sizes["D1"], (2.0, 3.0))  # rotated 90 -> swapped bbox

    def test_placement_is_deterministic(self) -> None:
        _items, first, _sizes = self.place()
        _items, second, _sizes = self.place()
        self.assertEqual(first, second)

    def test_edge_part_is_not_overlapped_by_interior(self) -> None:
        _items, positions, sizes = self.place()
        boxes = boxes_for(sizes, positions)
        for ref, box in boxes.items():
            if ref == "J1":
                continue
            self.assertFalse(overlaps(box, boxes["J1"]), ref)

    def test_board_area_limit_is_enforced_by_outline(self) -> None:
        spec = BoardSpec(max_area_mm2=1500.0)
        items = sample_items()
        positions = legalize(items, spec, net_adjacency())
        outline = self.outline_for(items, positions, spec)
        self.assertLessEqual(outline["area_mm2"], spec.max_area_mm2)
        self.assertEqual(outline["area_mm2"], outline["width_mm"] * outline["height_mm"])

    def test_explicit_board_size_is_respected(self) -> None:
        spec = BoardSpec(width_mm=90, height_mm=70, max_area_mm2=8000.0)
        items, positions, sizes = self.place(spec)
        outline = board_outline(positions, sizes, spec)
        self.assertGreaterEqual(outline["width_mm"], 90)
        self.assertGreaterEqual(outline["height_mm"], 70)
        for ref, box in boxes_for(sizes, positions).items():
            self.assertGreaterEqual(box[0], outline["x0"] - 0.05, ref)
            self.assertLessEqual(box[2], outline["x1"] + 0.05, ref)

    def test_near_pairs_are_pulled_together(self) -> None:
        items = sample_items()
        # R1/D1 已在同一组；用跨组的 U2 与 C3 验证 near 约束被使用。
        positions = legalize(
            items,
            BoardSpec(),
            net_adjacency(),
            near_pairs=[("U2", "C3", 6.0)],
        )
        u2 = positions["U2"]
        c3 = positions["C3"]
        self.assertLess(
            math.hypot(u2[0] - c3[0], u2[1] - c3[1]),
            25.0,
            "near pair not pulled together",
        )


class BoardOutlineTests(PlacementTestBase):
    def test_outline_uses_one_millimetre_grid(self) -> None:
        spec = BoardSpec()
        items, positions, sizes = self.place(spec)
        outline = board_outline(positions, sizes, spec)
        for key in ("width_mm", "height_mm"):
            self.assertIsInstance(outline[key], int, key)
        self.assertAlmostEqual(
            outline["x1"] - outline["x0"], outline["width_mm"], places=6
        )

    def test_outline_includes_keepout_area(self) -> None:
        # keepout 是板上的真实区域（如天线净空），板框必须把它包进去。
        keepout = {"x": 0, "y": 0, "w": 25, "h": 18}
        spec = BoardSpec(keepouts=[keepout])
        items, positions, sizes = self.place(spec)
        outline = board_outline(positions, sizes, spec)
        self.assertLessEqual(outline["x0"], keepout["x"])
        self.assertLessEqual(outline["y0"], keepout["y"])
        self.assertGreaterEqual(outline["x1"], keepout["x"] + keepout["w"] - 1e-6)
        self.assertGreaterEqual(outline["y1"], keepout["y"] + keepout["h"] - 1e-6)

    def test_mounting_holes_do_not_collide_with_parts(self) -> None:
        spec = BoardSpec()
        items, positions, sizes = self.place(spec)
        outline = board_outline(positions, sizes, spec)
        obstacles = list(boxes_for(sizes, positions).values())
        holes = mounting_holes(spec, outline, obstacles)
        self.assertEqual(len(holes), 4)
        for hole in holes:
            radius = hole["d_mm"] / 2.0
            for box in obstacles:
                collides = (
                    hole["x"] + radius > box[0]
                    and hole["x"] - radius < box[2]
                    and hole["y"] + radius > box[1]
                    and hole["y"] - radius < box[3]
                )
                self.assertFalse(collides, f"{hole['ref']} collides with a part")

    def test_fiducials_are_inside_the_board(self) -> None:
        spec = BoardSpec()
        items, positions, sizes = self.place(spec)
        outline = board_outline(positions, sizes, spec)
        marks = fiducials(spec, outline)
        self.assertEqual(len(marks), 3)
        for mark in marks:
            self.assertGreaterEqual(mark["x"], outline["x0"])
            self.assertLessEqual(mark["x"], outline["x1"])
            self.assertGreaterEqual(mark["y"], outline["y0"])
            self.assertLessEqual(mark["y"], outline["y1"])


if __name__ == "__main__":
    unittest.main()
