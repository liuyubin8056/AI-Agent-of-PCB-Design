"""Build a .kicad_pcb from a small JSON plan using KiCad's own Python API.

    F:/KiCard/bin/python.exe tools/kicad_pcb/build_board.py plan.json out.kicad_pcb

The plan is produced by ``nl2board.pcb`` and carries only intent (which
footprint, which pads belong to which net, which functional group), while this
script does the geometry: it loads the real library footprints, lays the groups
out in rows, sizes the board outline, routes every net with an orthogonal
A* on two copper layers (vias where it changes layer) and reports statistics as
JSON on stdout.

Doing placement and routing here (instead of in system Python) means all pad
coordinates come from KiCad itself, so tracks land exactly on pads.
"""

from __future__ import annotations

import heapq
import json
import sys
from pathlib import Path

import pcbnew


LAYERS = {0: pcbnew.F_Cu, 1: pcbnew.B_Cu}
LAYER_NAMES = {pcbnew.F_Cu: "F.Cu", pcbnew.B_Cu: "B.Cu"}


def _mm(value: float) -> int:
    return pcbnew.FromMM(float(value))


def _to_mm(value: int) -> float:
    return round(pcbnew.ToMM(value), 3)



class GridRouter:
    """Two-layer orthogonal A* over a coarse grid.

    The candidate-path approach cannot see its way around a growing pile of
    tracks; a real router can.  Cells are 0.635 mm (half the routing grid), the
    board extent comes from the placed footprints, and a layer change costs the
    same as a 20-cell detour so vias stay rare.
    """

    CELL = 0.5

    def __init__(self, bounds: tuple[float, float, float, float]) -> None:
        self.x0, self.y0, self.x1, self.y1 = bounds
        self.nx = int((self.x1 - self.x0) / self.CELL) + 2
        self.ny = int((self.y1 - self.y0) / self.CELL) + 2
        self.blocked = [set(), set()]

    def cell(self, x: float, y: float) -> tuple[int, int]:
        return (
            int(round((x - self.x0) / self.CELL)),
            int(round((y - self.y0) / self.CELL)),
        )

    def point(self, ix: int, iy: int) -> tuple[float, float]:
        return (round(self.x0 + ix * self.CELL, 3), round(self.y0 + iy * self.CELL, 3))

    def _range(self, a: float, b: float, low: int, high: int) -> range:
        start = max(0, low)
        stop = min(high, high)
        return range(start, stop)

    def block_box(self, box: tuple[float, float, float, float], layers=(0, 1)) -> None:
        x1, y1, x2, y2 = box
        i1, j1 = self.cell(x1, y1)
        i2, j2 = self.cell(x2, y2)
        for layer in layers:
            for ix in range(max(0, i1), min(self.nx, i2 + 1)):
                for iy in range(max(0, j1), min(self.ny, j2 + 1)):
                    self.blocked[layer].add((ix, iy))

    def clear_box(self, box: tuple[float, float, float, float], layers=(0, 1)) -> None:
        x1, y1, x2, y2 = box
        i1, j1 = self.cell(x1, y1)
        i2, j2 = self.cell(x2, y2)
        for layer in layers:
            for ix in range(max(0, i1), min(self.nx, i2 + 1)):
                for iy in range(max(0, j1), min(self.ny, j2 + 1)):
                    self.blocked[layer].discard((ix, iy))

    def find(
        self,
        start: tuple[float, float],
        end: tuple[float, float],
        start_layer: int = 0,
        end_layer: int = 0,
        limit: int = 400_000,
    ) -> list[tuple[float, float, int]] | None:
        sx, sy = self.cell(*start)
        ex, ey = self.cell(*end)
        if not (0 <= sx < self.nx and 0 <= sy < self.ny):
            return None
        if not (0 <= ex < self.nx and 0 <= ey < self.ny):
            return None
        start_state = (sx, sy, start_layer, 0)
        heap = [(0.0, 0.0, start_state)]
        best: dict[tuple[int, int, int, int], float] = {start_state: 0.0}
        parent: dict[tuple[int, int, int, int], tuple[int, int, int, int] | None] = {
            start_state: None
        }
        moves = ((1, 0), (-1, 0), (0, 1), (0, -1))
        seen = 0
        while heap:
            _, cost, state = heapq.heappop(heap)
            if cost > best.get(state, 1e18):
                continue
            ix, iy, layer, direction = state
            if (ix, iy, layer) == (ex, ey, end_layer):
                path = []
                cursor = state
                while cursor is not None:
                    path.append(cursor)
                    cursor = parent[cursor]
                path.reverse()
                return [(self.point(px, py)[0], self.point(px, py)[1], pl)
                        for px, py, pl, _ in path]
            seen += 1
            if seen > limit:
                return None
            for index, (dx, dy) in enumerate(moves):
                nx, ny = ix + dx, iy + dy
                if not (0 <= nx < self.nx and 0 <= ny < self.ny):
                    continue
                if (nx, ny) in self.blocked[layer]:
                    continue
                step = 1.0 + (2.5 if direction and index != direction - 1 else 0.0)
                nstate = (nx, ny, layer, index + 1)
                ncost = cost + step
                if ncost < best.get(nstate, 1e18):
                    best[nstate] = ncost
                    parent[nstate] = state
                    heapq.heappush(heap, (ncost, ncost, nstate))
            other = 1 - layer
            if (ix, iy) not in self.blocked[other]:
                nstate = (ix, iy, other, 0)
                ncost = cost + 20.0
                if ncost < best.get(nstate, 1e18):
                    best[nstate] = ncost
                    parent[nstate] = state
                    heapq.heappush(heap, (ncost, ncost, nstate))
        return None

    @staticmethod
    def compress(run: list[tuple[float, float, int]]) -> list[tuple[float, float, int]]:
        if len(run) <= 2:
            return run
        out = [run[0]]
        for index in range(1, len(run) - 1):
            x0, y0, _ = out[-1]
            x1, y1, _ = run[index]
            x2, y2, _ = run[index + 1]
            if (x0 == x1 == x2) or (y0 == y1 == y2):
                continue
            out.append(run[index])
        out.append(run[-1])
        return out

    @staticmethod
    def simplify(path: list[tuple[float, float, int]]) -> list[list[tuple[float, float, int]]]:
        runs: list[list[tuple[float, float, int]]] = []
        for point in path:
            if runs and runs[-1][-1][2] == point[2]:
                runs[-1].append(point)
            else:
                if runs:
                    runs[-1].append(point)
                runs.append([point])
        return runs


class Board:
    def __init__(self, plan: dict) -> None:
        self.plan = plan
        self.board = pcbnew.BOARD()
        self.board.SetCopperLayerCount(2)
        self.footprints: dict[str, pcbnew.FOOTPRINT] = {}
        self.nets: dict[str, pcbnew.NETINFO_ITEM] = {}
        self.grid = 1.27
        self.origin = (10.0, 10.0)
        #: bounding boxes of already-routed segments (keep later tracks out)
        self.routed_boxes: list[tuple[tuple[float, float, float, float], str]] = []
        self.routed_boxes_b: list[tuple[tuple[float, float, float, float], str]] = []
        self.via_points: list[tuple[float, float]] = []

    # ------------------------------------------------------------------ nets
    def _nets(self) -> None:
        names = [net["name"] for net in self.plan.get("nets", [])]
        for name in names:
            item = pcbnew.NETINFO_ITEM(self.board, name)
            self.board.Add(item)
            self.nets[name] = item

    # ------------------------------------------------------------ footprints
    def load(self) -> None:
        lib_root = Path(self.plan["footprint_dir"])
        for entry in self.plan["footprints"]:
            lib = lib_root / f"{entry['lib']}.pretty"
            fp = pcbnew.FootprintLoad(str(lib), entry["name"])
            if fp is None:
                raise SystemExit(f"footprint not found: {entry['lib']}:{entry['name']}")
            fp.SetReference(entry["ref"])
            fp.SetValue(entry.get("value") or entry["ref"])
            fp.SetOrientationDegrees(float(entry.get("rot") or 0))
            self.board.Add(fp)
            self.footprints[entry["ref"]] = fp

    def _assign_net(self, ref: str, pin: str, net: str) -> None:
        fp = self.footprints.get(ref)
        if fp is None:
            return
        item = self.nets[net]
        for pad in fp.Pads():
            if pad.GetNumber() == pin:
                pad.SetNet(item)

    def bind_nets(self) -> None:
        self._nets()
        for net in self.plan.get("nets", []):
            for token in net["pads"]:
                ref, _, pin = token.partition(":")
                self._assign_net(ref, pin, net["name"])

    # ------------------------------------------------------------- placement
    def _bbox(self, fp: pcbnew.FOOTPRINT) -> tuple[float, float, float, float]:
        box = fp.GetBoundingBox(False, False)
        return (
            _to_mm(box.GetLeft()),
            _to_mm(box.GetTop()),
            _to_mm(box.GetRight()),
            _to_mm(box.GetBottom()),
        )

    def place(self) -> None:
        groups = self.plan.get("groups") or [
            {"name": "main", "refs": list(self.footprints)}
        ]
        cursor_y = self.origin[1]
        max_x = self.origin[0]
        max_y = self.origin[1]
        margin, gap_x, gap_y = 8.0, 7.0, 9.0
        for group in groups:
            refs = [r for r in group.get("refs", []) if r in self.footprints]
            if not refs:
                continue
            row_x = self.origin[0]
            row_h = 0.0
            row_max_y = cursor_y
            max_width = float(self.plan.get("row_width", 75.0))
            for ref in refs:
                fp = self.footprints[ref]
                fp.SetPosition(pcbnew.VECTOR2I(_mm(row_x), _mm(cursor_y)))
                fp.SetOrientationDegrees(0)
                left, top, right, bottom = self._bbox(fp)
                width = right - left
                height = bottom - top
                # shift so the bbox starts at the cursor
                fp.SetPosition(
                    pcbnew.VECTOR2I(
                        fp.GetPosition().x - _mm(left - row_x),
                        fp.GetPosition().y - _mm(top - cursor_y),
                    )
                )
                if row_x + width - self.origin[0] > max_width and row_x > self.origin[0]:
                    cursor_y += row_h + gap_y
                    row_x = self.origin[0]
                    row_h = 0.0
                    fp.SetPosition(pcbnew.VECTOR2I(_mm(row_x), _mm(cursor_y)))
                    left, top, right, bottom = self._bbox(fp)
                    fp.SetPosition(
                        pcbnew.VECTOR2I(
                            fp.GetPosition().x - _mm(left - row_x),
                            fp.GetPosition().y - _mm(top - cursor_y),
                        )
                    )
                    width = right - left
                    height = bottom - top
                row_x += width + gap_x
                row_h = max(row_h, height)
                max_x = max(max_x, row_x)
                max_y = max(max_y, row_max_y)
                row_max_y = max(row_max_y, cursor_y + height)
                left2, top2, right2, bottom2 = self._bbox(fp)
                max_y = max(max_y, bottom2)
            cursor_y = row_max_y + gap_y
        self.content = (
            self.origin[0] - margin,
            self.origin[1] - margin,
            max_x + margin,
            max_y + margin,
        )


    def _relax(self) -> None:
        """Force-directed placement: springs on nets, repulsion on overlaps.

        Rows are a starting point, but they ignore the netlist; pulling
        connected footprints together (and pushing overlapping ones apart)
        shortens tracks and removes most of the routing failures.
        """
        refs = list(self.footprints)
        if len(refs) < 3:
            return
        sizes = {}
        for ref in refs:
            left, top, right, bottom = self._bbox(self.footprints[ref])
            sizes[ref] = (right - left, bottom - top)
        area = sum(w * h for w, h in sizes.values()) * 4.0
        side = max(30.0, area ** 0.5)
        x0, y0 = self.origin
        x1 = x0 + side
        y1 = y0 + side

        net_members: list[list[str]] = []
        for net in self.plan.get("nets", []):
            members = []
            for token in net["pads"]:
                ref = token.split(":", 1)[0]
                if ref in self.footprints and ref not in members:
                    members.append(ref)
            if len(members) >= 2:
                net_members.append(members)

        pos = {
            ref: [
                _to_mm(self.footprints[ref].GetPosition().x),
                _to_mm(self.footprints[ref].GetPosition().y),
            ]
            for ref in refs
        }
        for step in range(240):
            force = {ref: [0.0, 0.0] for ref in refs}
            for members in net_members:
                for i, a in enumerate(members):
                    for b in members[i + 1:]:
                        dx = pos[b][0] - pos[a][0]
                        dy = pos[b][1] - pos[a][1]
                        dist = max(0.1, (dx * dx + dy * dy) ** 0.5)
                        ideal = (sizes[a][0] + sizes[b][0]) / 2 + 3.0
                        pull = (dist - ideal) * 0.08
                        ux, uy = dx / dist, dy / dist
                        force[a][0] += ux * pull
                        force[a][1] += uy * pull
                        force[b][0] -= ux * pull
                        force[b][1] -= uy * pull
            for i, a in enumerate(refs):
                for b in refs[i + 1:]:
                    dx = pos[b][0] - pos[a][0]
                    dy = pos[b][1] - pos[a][1]
                    min_dx = (sizes[a][0] + sizes[b][0]) / 2 + 2.0
                    min_dy = (sizes[a][1] + sizes[b][1]) / 2 + 2.0
                    if abs(dx) < min_dx and abs(dy) < min_dy:
                        push_x = (min_dx - abs(dx)) * (0.5 if dx >= 0 else -0.5)
                        push_y = (min_dy - abs(dy)) * (0.5 if dy >= 0 else -0.5)
                        if abs(push_x) < abs(push_y):
                            force[a][0] -= push_x
                            force[b][0] += push_x
                        else:
                            force[a][1] -= push_y
                            force[b][1] += push_y
            cooling = max(0.08, 0.6 * (1.0 - step / 240.0))
            for ref in refs:
                half_w, half_h = sizes[ref][0] / 2, sizes[ref][1] / 2
                nx = pos[ref][0] + force[ref][0] * cooling
                ny = pos[ref][1] + force[ref][1] * cooling
                pos[ref][0] = min(max(nx, x0 + half_w), x1 - half_w)
                pos[ref][1] = min(max(ny, y0 + half_h), y1 - half_h)
        for ref in refs:
            self.footprints[ref].SetPosition(
                pcbnew.VECTOR2I(_mm(pos[ref][0]), _mm(pos[ref][1]))
            )
        right = max(self._bbox(fp)[2] for fp in self.footprints.values())
        bottom = max(self._bbox(fp)[3] for fp in self.footprints.values())
        self.content = (
            min(self._bbox(fp)[0] for fp in self.footprints.values()) - 6.0,
            min(self._bbox(fp)[1] for fp in self.footprints.values()) - 6.0,
            right + 6.0,
            bottom + 6.0,
        )

    def outline(self) -> None:
        x1, y1, x2, y2 = self.content
        for start, end in (
            ((x1, y1), (x2, y1)),
            ((x2, y1), (x2, y2)),
            ((x2, y2), (x1, y2)),
            ((x1, y2), (x1, y1)),
        ):
            shape = pcbnew.PCB_SHAPE(self.board)
            shape.SetShape(pcbnew.SHAPE_T_SEGMENT)
            shape.SetStart(pcbnew.VECTOR2I(_mm(start[0]), _mm(start[1])))
            shape.SetEnd(pcbnew.VECTOR2I(_mm(end[0]), _mm(end[1])))
            shape.SetLayer(pcbnew.Edge_Cuts)
            shape.SetWidth(_mm(0.1))
            self.board.Add(shape)

    # -------------------------------------------------------------- routing
    def _pad_points(self, net: str) -> list[tuple[float, float, str, str]]:
        points = []
        for net_entry in self.plan.get("nets", []):
            if net_entry["name"] != net:
                continue
            for token in net_entry["pads"]:
                ref, _, pin = token.partition(":")
                fp = self.footprints.get(ref)
                if fp is None:
                    continue
                for pad in fp.Pads():
                    if pad.GetNumber() == pin:
                        pos = pad.GetPosition()
                        points.append((_to_mm(pos.x), _to_mm(pos.y), ref, pin))
        return points

    def _obstacles(
        self, skip_pads: set[tuple[str, str]], skip_refs: set[str]
    ) -> list[tuple[float, float, float, float]]:
        """Bodies and pads the router must keep away from.

        ``skip_pads`` are the two pads being connected (a track may land on
        them); ``skip_refs`` are footprints whose body can be crossed because
        one of their pads is an endpoint.
        """
        boxes = []
        for ref, fp in self.footprints.items():
            if ref not in skip_refs:
                left, top, right, bottom = self._bbox(fp)
                boxes.append((left - 0.2, top - 0.2, right + 0.2, bottom + 0.2))
            for pad in fp.Pads():
                if (ref, pad.GetNumber()) in skip_pads:
                    continue
                pos = pad.GetPosition()
                size = pad.GetSize()
                half_x = _to_mm(size.x) / 2 + 0.3
                half_y = _to_mm(size.y) / 2 + 0.3
                boxes.append(
                    (
                        _to_mm(pos.x) - half_x,
                        _to_mm(pos.y) - half_y,
                        _to_mm(pos.x) + half_x,
                        _to_mm(pos.y) + half_y,
                    )
                )
        return boxes

    @staticmethod
    def _seg_hits(
        a: tuple[float, float],
        b: tuple[float, float],
        boxes: list[tuple[float, float, float, float]],
        clearance: float = 0.3,
    ) -> bool:
        (x1, y1), (x2, y2) = a, b
        lo_x, hi_x = min(x1, x2) - clearance, max(x1, x2) + clearance
        lo_y, hi_y = min(y1, y2) - clearance, max(y1, y2) + clearance
        for left, top, right, bottom in boxes:
            if hi_x < left or lo_x > right or hi_y < top or lo_y > bottom:
                continue
            if abs(y1 - y2) < 1e-6:
                if top - clearance <= y1 <= bottom + clearance:
                    return True
            elif lo_x <= right and hi_x >= left:
                return True
        return False

    def _route_pair(
        self,
        net: str,
        a: tuple[float, float],
        b: tuple[float, float],
        skip: set[tuple[str, str]],
        boxes: list[tuple[float, float, float, float]],
    ) -> list[tuple[tuple[float, float], ...]] | None:
        ax, ay = a
        bx, by = b
        top = max(1.0, self.content[1] + 1.2)
        bottom = max(top, self.content[3] - 1.2)
        lanes = [
            min(max(min(y for _, y, _, _ in boxes) - 3.0, top), bottom)
            if boxes else max(ay - 3.0, top),
            min(max(max(y for _, _, _, y in boxes) + 3.0, top), bottom)
            if boxes else min(ay + 3.0, bottom),
        ]
        candidates = [
            [(ax, ay), (bx, ay), (bx, by)],
            [(ax, ay), (ax, by), (bx, by)],
            [(ax, ay), (ax, (ay + by) / 2), (bx, (ay + by) / 2), (bx, by)],
            [(ax, ay), ((ax + bx) / 2, ay), ((ax + bx) / 2, by), (bx, by)],
        ]
        spans = [3.0, 6.0, 10.0]
        for offset in spans:
            for lane in (
                max(top, min(ay, by) - offset),
                min(bottom, max(ay, by) + offset),
            ):
                candidates.append([(ax, ay), (ax, lane), (bx, lane), (bx, by)])
                candidates.append(
                    [(ax, ay), (ax, lane), ((ax + bx) / 2, lane), ((ax + bx) / 2, by), (bx, by)]
                )
        for path in candidates:
            if all(
                not self._seg_hits(p, q, boxes) for p, q in zip(path, path[1:])
            ):
                return [tuple(path)]
        return None

    def _build_grid(self) -> GridRouter:
        x1, y1, x2, y2 = self.content
        grid = GridRouter((x1 - 1.0, y1 - 1.0, x2 + 1.0, y2 + 1.0))
        for ref, fp in self.footprints.items():
            # Bodies are not blocked: routing under a package is legal on a
            # two-layer board and blocking them walls off DIP pad rows.
            for pad in fp.Pads():
                pos = pad.GetPosition()
                size = pad.GetSize()
                half_x = _to_mm(size.x) / 2 + 0.4
                half_y = _to_mm(size.y) / 2 + 0.4
                box = (
                    _to_mm(pos.x) - half_x,
                    _to_mm(pos.y) - half_y,
                    _to_mm(pos.x) + half_x,
                    _to_mm(pos.y) + half_y,
                )
                layers = (0, 1) if pad.GetAttribute() == pcbnew.PAD_ATTRIB_PTH else (0,)
                grid.block_box(box, layers)
        return grid

    def _pad_box(self, ref: str, pin: str) -> tuple | None:
        fp = self.footprints.get(ref)
        if fp is None:
            return None
        for pad in fp.Pads():
            if pad.GetNumber() != pin:
                continue
            pos = pad.GetPosition()
            size = pad.GetSize()
            return (
                _to_mm(pos.x) - _to_mm(size.x) / 2 - 0.2,
                _to_mm(pos.y) - _to_mm(size.y) / 2 - 0.2,
                _to_mm(pos.x) + _to_mm(size.x) / 2 + 0.2,
                _to_mm(pos.y) + _to_mm(size.y) / 2 + 0.2,
            )
        return None

    def _pad_is_pth(self, ref: str, pin: str) -> bool:
        fp = self.footprints.get(ref)
        if fp is None:
            return False
        for pad in fp.Pads():
            if pad.GetNumber() == pin:
                return pad.GetAttribute() == pcbnew.PAD_ATTRIB_PTH
        return False

    def _route_leg(
        self, name: str, start: tuple, end: tuple, grid: GridRouter
    ) -> bool:
        box_a = self._pad_box(start[2], start[3])
        box_b = self._pad_box(end[2], end[3])
        for box in (box_a, box_b):
            if box:
                grid.clear_box(box)
        path = grid.find((start[0], start[1]), (end[0], end[1]), 0, 0)
        for box in (box_a, box_b):
            if box:
                grid.block_box(box)
        if not path:
            return False
        # Snap the first/last vertices onto the real pad centres.
        path[0] = (start[0], start[1], path[0][2])
        path[-1] = (end[0], end[1], path[-1][2])
        runs = [r for r in GridRouter.simplify(path) if len(r) >= 2]
        last_layer = None
        last_point = None
        for run in runs:
            layer_index = run[0][2]
            layer = "F.Cu" if layer_index == 0 else "B.Cu"
            run = GridRouter.compress(run)
            if last_layer is not None and layer_index != last_layer:
                self._add_via(name, run[0][0], run[0][1])
                grid.block_box(
                    (run[0][0] - 1.2, run[0][1] - 1.2,
                     run[0][0] + 1.2, run[0][1] + 1.2)
                )
            last_layer = layer_index
            for a, b in zip(run, run[1:]):
                if (round(a[0], 3), round(a[1], 3)) == (round(b[0], 3), round(b[1], 3)):
                    continue
                self._add_track(name, (a[0], a[1]), (b[0], b[1]), layer=layer)
                grid.block_box(
                    (min(a[0], b[0]) - 0.45, min(a[1], b[1]) - 0.45,
                     max(a[0], b[0]) + 0.45, max(a[1], b[1]) + 0.45),
                    (layer_index,),
                )
        return True

    def route(self) -> tuple[int, int]:
        grid = self._build_grid()
        routed = 0
        left = 0
        for net_entry in self.plan.get("nets", []):
            name = net_entry["name"]
            points = self._pad_points(name)
            if len(points) < 2:
                continue
            connected = [points[0]]
            remaining = points[1:]
            while remaining:
                pairs = sorted(
                    (
                        (
                            abs(a[0] - b[0]) + abs(a[1] - b[1]),
                            ai,
                            bi,
                        )
                        for ai, a in enumerate(connected)
                        for bi, b in enumerate(remaining)
                    )
                )
                done = False
                for _, ai, bi in pairs:
                    if self._route_leg(name, connected[ai], remaining[bi], grid):
                        connected.append(remaining.pop(bi))
                        routed += 1
                        done = True
                        break
                if not done:
                    left += 1
                    connected.append(remaining.pop(0))
        return routed, left

    def _add_via_at_pad(self, net: str, point: tuple, anchored: tuple[float, float]) -> None:
        _, _, ref, pin = point
        if self._pad_is_pth(ref, pin):
            return
        self._add_via(net, anchored[0], anchored[1])

    def _add_stub(self, net: str, a: tuple[float, float], b: tuple[float, float]) -> None:
        if abs(a[0] - b[0]) < 1e-6 and abs(a[1] - b[1]) < 1e-6:
            return
        self._add_track(net, a, b)

    def _add_via(self, net: str, x: float, y: float) -> None:
        self.via_points.append((x, y))
        via = pcbnew.PCB_VIA(self.board)
        via.SetPosition(pcbnew.VECTOR2I(_mm(x), _mm(y)))
        via.SetViaType(pcbnew.VIATYPE_THROUGH)
        via.SetWidth(_mm(0.6))
        via.SetDrill(_mm(0.3))
        via.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
        via.SetNet(self.nets[net])
        self.board.Add(via)

    def _add_track(
        self, net: str, a: tuple[float, float], b: tuple[float, float], layer: str = "F.Cu"
    ) -> None:
        (self.routed_boxes if layer == "F.Cu" else self.routed_boxes_b).append(
            (
                (
                    min(a[0], b[0]) - 0.5,
                    min(a[1], b[1]) - 0.5,
                    max(a[0], b[0]) + 0.5,
                    max(a[1], b[1]) + 0.5,
                ),
                net,
            )
        )
        seg = pcbnew.PCB_TRACK(self.board)
        seg.SetStart(pcbnew.VECTOR2I(_mm(a[0]), _mm(a[1])))
        seg.SetEnd(pcbnew.VECTOR2I(_mm(b[0]), _mm(b[1])))
        seg.SetWidth(_mm(0.25))
        seg.SetLayer(LAYERS[0 if layer == "F.Cu" else 1])
        seg.SetNet(self.nets[net])
        self.board.Add(seg)

    # ------------------------------------------------------------------ save
    def save(self, path: Path) -> dict:
        path.parent.mkdir(parents=True, exist_ok=True)
        pcbnew.SaveBoard(str(path), self.board)
        return {
            "footprints": len(self.footprints),
            "tracks": sum(1 for it in self.board.GetTracks()),
            "nets": len(self.nets),
            "outline": [round(v, 2) for v in self.content],
        }


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: build_board.py plan.json out.kicad_pcb")
        return 2
    plan = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    board = Board(plan)
    board.load()
    board.bind_nets()
    board.place()
    board.outline()
    routed, failed = board.route()
    stats = board.save(Path(argv[2]))
    stats["routed_legs"] = routed
    stats["unrouted_legs"] = failed
    print(json.dumps(stats))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
