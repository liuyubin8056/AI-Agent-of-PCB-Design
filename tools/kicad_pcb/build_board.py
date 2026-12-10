"""Build a .kicad_pcb from a small JSON plan using KiCad's own Python API.

    F:/KiCard/bin/python.exe tools/kicad_pcb/build_board.py plan.json out.kicad_pcb

The plan is produced by ``kicad_pcb_agent.pcb`` and carries only intent (which
footprint, which pads belong to which net, which functional group), while this
script does the geometry: it loads the real library footprints, legalises the
placement against the board contract (net adjacency, keep-outs, edge intent),
sizes the board outline, drops mounting holes and fiducials, routes every net with an orthogonal
A* on two copper layers (vias where it changes layer) and reports statistics as
JSON on stdout.

Doing placement and routing here (instead of in system Python) means all pad
coordinates come from KiCad itself, so tracks land exactly on pads.
"""

from __future__ import annotations

import heapq
import json
import math
import os
import sys
from pathlib import Path

import pcbnew

_SRC_DIR = Path(__file__).resolve().parents[2] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from kicad_pcb_agent.board_contract import BoardSpec  # noqa: E402
from kicad_pcb_agent.constraints import (  # noqa: E402
    PlacementItem,
    board_outline,
    fiducials,
    legalize,
    mounting_holes,
)


LAYERS = {0: pcbnew.F_Cu, 1: pcbnew.B_Cu}
LAYER_NAMES = {pcbnew.F_Cu: "F.Cu", pcbnew.B_Cu: "B.Cu"}


def _mm(value: float) -> int:
    return pcbnew.FromMM(float(value))


def _to_mm(value: int) -> float:
    return round(pcbnew.ToMM(value), 3)


def _point_seg_dist(
    p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    if dx == 0.0 and dy == 0.0:
        return ((p[0] - a[0]) ** 2 + (p[1] - a[1]) ** 2) ** 0.5
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return ((p[0] - (a[0] + t * dx)) ** 2 + (p[1] - (a[1] + t * dy)) ** 2) ** 0.5


def _expand_rect(
    box: tuple[float, float, float, float], margin: float
) -> tuple[float, float, float, float]:
    """Grow a ``(x0, y0, x1, y1)`` box by ``margin`` on every side."""
    return (box[0] - margin, box[1] - margin, box[2] + margin, box[3] + margin)


def _rects_overlap(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> bool:
    """True when two ``(x0, y0, x1, y1)`` boxes share interior area."""
    return a[0] < b[2] - 1e-6 and a[2] > b[0] + 1e-6 and a[1] < b[3] - 1e-6 and a[3] > b[1] + 1e-6


def _seg_dist(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
) -> float:
    """Shortest distance between two axis-aligned or arbitrary segments."""

    def point_seg(p, s1, s2):
        dx, dy = s2[0] - s1[0], s2[1] - s1[1]
        if dx == 0.0 and dy == 0.0:
            return ((p[0] - s1[0]) ** 2 + (p[1] - s1[1]) ** 2) ** 0.5
        t = ((p[0] - s1[0]) * dx + (p[1] - s1[1]) * dy) / (dx * dx + dy * dy)
        t = max(0.0, min(1.0, t))
        return ((p[0] - (s1[0] + t * dx)) ** 2 + (p[1] - (s1[1] + t * dy)) ** 2) ** 0.5

    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    o1, o2 = orient(a, b, c), orient(a, b, d)
    o3, o4 = orient(c, d, a), orient(c, d, b)
    # Disjoint bounding boxes cannot intersect.  Checking this first is not just
    # an optimisation: the orientation test below reports collinear-but-disjoint
    # segments (a vertical stub beside a pad edge) as touching, which poisoned
    # every escape score along a fine-pitch pad row.
    eps = 1e-9
    if (
        max(a[0], b[0]) < min(c[0], d[0]) - eps
        or min(a[0], b[0]) > max(c[0], d[0]) + eps
        or max(a[1], b[1]) < min(c[1], d[1]) - eps
        or min(a[1], b[1]) > max(c[1], d[1]) + eps
    ):
        return min(
            point_seg(a, c, d),
            point_seg(b, c, d),
            point_seg(c, a, b),
            point_seg(d, a, b),
        )
    if o1 * o2 <= 0.0 and o3 * o4 <= 0.0:
        return 0.0
    return min(
        point_seg(a, c, d),
        point_seg(b, c, d),
        point_seg(c, a, b),
        point_seg(d, a, b),
    )


def _seg_rect_dist(
    a: tuple[float, float], b: tuple[float, float], rect: tuple[float, float, float, float]
) -> float:
    left, top, right, bottom = rect
    if (left <= a[0] <= right and top <= a[1] <= bottom) or (
        left <= b[0] <= right and top <= b[1] <= bottom
    ):
        return 0.0
    if (
        min(a[0], b[0]) <= right
        and max(a[0], b[0]) >= left
        and min(a[1], b[1]) <= bottom
        and max(a[1], b[1]) >= top
    ):
        # Touching the bounding box: test the four rect edges for a crossing.
        edges = (
            ((left, top), (right, top)),
            ((right, top), (right, bottom)),
            ((right, bottom), (left, bottom)),
            ((left, bottom), (left, top)),
        )
        if any(_seg_dist(a, b, c, d) == 0.0 for c, d in edges):
            return 0.0
    return min(
        _seg_dist(a, b, c, d)
        for c, d in (
            ((left, top), (right, top)),
            ((right, top), (right, bottom)),
            ((right, bottom), (left, bottom)),
            ((left, bottom), (left, top)),
        )
    )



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
        self.via_ok = None

    def cell(self, x: float, y: float) -> tuple[int, int]:
        return (
            int(round((x - self.x0) / self.CELL)),
            int(round((y - self.y0) / self.CELL)),
        )

    def point(self, ix: int, iy: int) -> tuple[float, float]:
        return (self.x0 + ix * self.CELL, self.y0 + iy * self.CELL)

    def inside(self, ix: int, iy: int) -> bool:
        return 0 <= ix < self.nx and 0 <= iy < self.ny

    def _range(self, a: float, b: float, low: int, high: int) -> range:
        start = max(0, low)
        stop = min(high, high)
        return range(start, stop)

    def block_box(self, box: tuple[float, float, float, float], layers=(0, 1)) -> None:
        x1, y1, x2, y2 = box
        # floor/ceil (plus one cell of slack) blocks every cell a track could
        # touch, instead of only cells whose centre happens to fall in the box.
        i1 = int(math.floor((x1 - self.x0) / self.CELL)) - 1
        j1 = int(math.floor((y1 - self.y0) / self.CELL)) - 1
        i2 = int(math.ceil((x2 - self.x0) / self.CELL)) + 1
        j2 = int(math.ceil((y2 - self.y0) / self.CELL)) + 1
        for layer in layers:
            for ix in range(max(0, i1), min(self.nx, i2 + 1)):
                for iy in range(max(0, j1), min(self.ny, j2 + 1)):
                    self.blocked[layer].add((ix, iy))

    def clear_box(self, box: tuple[float, float, float, float], layers=(0, 1)) -> None:
        x1, y1, x2, y2 = box
        i1 = int(math.floor((x1 - self.x0) / self.CELL)) - 1
        j1 = int(math.floor((y1 - self.y0) / self.CELL)) - 1
        i2 = int(math.ceil((x2 - self.x0) / self.CELL)) + 1
        j2 = int(math.ceil((y2 - self.y0) / self.CELL)) + 1
        for layer in layers:
            for ix in range(max(0, i1), min(self.nx, i2 + 1)):
                for iy in range(max(0, j1), min(self.ny, j2 + 1)):
                    self.blocked[layer].discard((ix, iy))

    def component_size(self, cell: tuple[int, int], layer: int, cap: int = 20000) -> int:
        """Free-cell count reachable from ``cell`` (diagnostics only)."""
        seen = {cell}
        stack = [cell]
        while stack and len(seen) < cap:
            ix, iy = stack.pop()
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nxt = (ix + dx, iy + dy)
                if not self.inside(*nxt) or nxt in seen or nxt in self.blocked[layer]:
                    continue
                seen.add(nxt)
                stack.append(nxt)
        return len(seen)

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
        def heuristic(cx: int, cy: int) -> float:
            return abs(cx - ex) + abs(cy - ey)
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
                if os.environ.get("KICAD_PCB_AGENT_DEBUG"):
                    print(f"[grid] limit {limit} start={(sx,sy,start_layer)} end={(ex,ey,end_layer)}", flush=True)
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
                    heapq.heappush(heap, (ncost + heuristic(nx, ny), ncost, nstate))
            other = 1 - layer
            if (ix, iy) in self.blocked[other]:
                continue
            if self.via_ok is not None:
                vx, vy = self.point(ix, iy)
                if not self.via_ok(vx, vy):
                    continue
            nstate = (ix, iy, other, 0)
            ncost = cost + 20.0
            if ncost < best.get(nstate, 1e18):
                best[nstate] = ncost
                parent[nstate] = state
                heapq.heappush(heap, (ncost + heuristic(ix, iy), ncost, nstate))
        if os.environ.get("KICAD_PCB_AGENT_DEBUG"):
            print(f"[grid] exhausted seen={seen} start={(sx,sy,start_layer)} end={(ex,ey,end_layer)}", flush=True)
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
        self.widths = {
            str(name): float(width)
            for name, width in (plan.get("power_widths") or {}).items()
        }
        self.layout = plan.get("layout") or {}
        # Board-level contract.  Plans written before P1 have no "board" key,
        # so the builder keeps working with the documented defaults.
        self.spec = BoardSpec.from_dict(plan.get("board"))
        self.net_hints = {
            str(h.get("name")): h
            for h in (self.layout.get("nets") or {}).values()
            if isinstance(h, dict) and h.get("name")
        }
        self.intent_failures: list[str] = []
        #: (x, y, radius) of NPTH mounting holes -- copper must clear these on
        #: every layer, unlike a numbered pad which is only an obstacle on its
        #: own copper layer.
        self.mechanical_holes: list[tuple[float, float, float]] = []
        # Fine-pitch parts (USB-C at 0.5 mm, QFN at 0.5 mm) have a 0.25 mm
        # mask web; the stock 0.25 mm minimum web reports every adjacent pad
        # pair as a solder-mask bridge even though the part is manufacturable.
        try:
            settings = self.board.GetDesignSettings()
            settings.m_SolderMaskMinWidth = _mm(0.1)
            settings.m_SolderMaskExpansion = _mm(0.05)
        except Exception:
            pass
        self.footprints: dict[str, pcbnew.FOOTPRINT] = {}
        self.nets: dict[str, pcbnew.NETINFO_ITEM] = {}
        self.grid = 1.27
        self.origin = (10.0, 10.0)
        #: bounding boxes of already-routed segments (keep later tracks out)
        self.routed_boxes: list[tuple[tuple[float, float, float, float], str]] = []
        self.routed_boxes_b: list[tuple[tuple[float, float, float, float], str]] = []
        self.via_points: list[tuple[float, float]] = []
        self.pads: list[dict] = []
        self.tracks: list[dict] = []
        self.vias: list[tuple[float, float, str]] = []
        self.via_net = ""
        self.grid_router: GridRouter | None = None
        self.placement: dict[str, tuple[float, float, int]] = {}
        self.mechanical: dict[str, tuple[float, float, float, float]] = {}
        #: Legs the router could not complete.  Reported in stats and audited as
        #: CONN-003 instead of being silently treated as connected.
        self.unrouted: list[dict] = []
        self.fp_keepouts: list[tuple[float, float, float, float]] = []
        self._fixed_refs: set[str] = set()
        # Keep the copper-to-copper rule the router actually uses in the
        # board itself, so DRC and routing cannot drift apart.
        try:
            netclass = self.board.GetDesignSettings().GetDefaultNetclass()
            if netclass is not None:
                netclass.SetClearance(_mm(self.CLR))
                netclass.SetTrackWidth(_mm(0.25))
                netclass.SetViaDiameter(_mm(self.VIA_W))
                netclass.SetViaDrill(_mm(self.VIA_D))
            ds = self.board.GetDesignSettings()
            # JLC 4/4mil 档：设计规则本身也要降到对应能力，否则 DRC 仍按 0.3 钻孔/0.5 via 报错。
            ds.m_MinClearance = _mm(self.CLR)
            ds.m_TrackMinWidth = _mm(0.10)
            ds.m_ViasMinSize = _mm(self.VIA_W)
            ds.m_MinThroughDrill = _mm(self.VIA_D)
            ds.m_HoleClearance = _mm(0.15)
            ds.m_CopperEdgeClearance = _mm(0.30)
        except Exception:
            pass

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
        self._merge_stacked_pads()
        self.board.BuildConnectivity()

    def _merge_stacked_pads(self) -> None:
        """Collapse duplicate pads that share one physical contact.

        USB-C footprints stack two pin numbers on a single copper land
        (A1/B12, A4/B9, A9/B4, A12/B1).  They are one pad electrically, but
        leaving both makes DRC report a 0.000 mm clearance between them even
        when neither has a net.  Keep the netted pad and drop the alias.
        """
        for fp in self.footprints.values():
            groups: dict[tuple, list] = {}
            for pad in fp.Pads():
                pos = pad.GetPosition()
                size = pad.GetSize()
                groups.setdefault((pos.x, pos.y, size.x, size.y), []).append(pad)
            for pads in groups.values():
                if len(pads) < 2:
                    continue
                keeper = next((p for p in pads if p.GetNetname()), pads[0])
                for pad in pads:
                    if pad is keeper:
                        continue
                    try:
                        fp.Remove(pad)
                    except Exception:
                        pass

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
        """Legalise the placement and derive the board frame from the contract.

        Intents come from ``plan["layout"]["constraints"]`` (fixed / edge /
        keepout / near); the contract comes from ``plan["board"]``.  The
        legalizer is deterministic, so the same plan always yields the same
        board.
        """
        if not self.footprints:
            width = float(self.spec.width_mm or 50.0)
            height = float(self.spec.height_mm or 50.0)
            self.content = (0.0, 0.0, width, height)
            return
        groups = self.plan.get("groups") or [
            {"name": "main", "refs": list(self.footprints)}
        ]
        order = {
            str(b.get("name")): int(b.get("order") or 0)
            for b in (self.layout.get("blocks") or [])
            if isinstance(b, dict) and b.get("name")
        }
        if order:
            groups = sorted(groups, key=lambda g: order.get(str(g.get("name")), 999))
        group_of: dict[str, str] = {}
        for group in groups:
            for ref in group.get("refs", []):
                if ref in self.footprints:
                    group_of.setdefault(ref, str(group.get("name") or ""))
        sizes = self._probe_sizes()
        fixed, edge, near, keepouts = self._parse_intents(group_of)
        # Fix the pack frame to a plausible board size; mounting holes and
        # fiducials are placed afterwards and nudge away from the bodies.
        pack_spec = self._pack_spec(sizes)
        items = [
            PlacementItem(
                ref=ref,
                w=sizes[ref][0],
                h=sizes[ref][1],
                group=group_of.get(ref, ""),
                fixed=fixed.get(ref),
                edge=edge.get(ref, ""),
            )
            for ref in self.footprints
        ]
        positions = legalize(
            items,
            pack_spec,
            self._net_adjacency(),
            keepouts,
            near_pairs=near,
            warnings=self.intent_failures,
        )
        if not positions:
            print("[place] legalize produced no placement", flush=True)
            return
        if os.environ.get("KICAD_PCB_AGENT_DEBUG_PLACE"):
            for _r in sorted(positions):
                if _r in ("J1", "J2", "J3", "U1"):
                    print(f"[place-debug] {_r} {positions[_r]}", flush=True)
        self._apply_legal_positions(positions)
        geometry = self._geometry_from_positions(positions, sizes)
        outline = self._placement_outline(geometry, pack_spec)
        self._snap_edge_items(geometry, outline, edge)
        for ref, side in edge.items():
            geo = geometry.get(ref)
            if geo is None:
                continue
            left, top = geo[0] - geo[2] / 2.0, geo[1] - geo[3] / 2.0
            right, bottom = geo[0] + geo[2] / 2.0, geo[1] + geo[3] / 2.0
            gaps = {
                "left": left - outline["x0"],
                "right": outline["x1"] - right,
                "top": top - outline["y0"],
                "bottom": outline["y1"] - bottom,
            }
            if gaps.get(side, 0.0) > self.spec.connector_edge_mm + 1e-6:
                self.intent_failures.append(
                    f"{ref} is {gaps.get(side, 0.0):.1f} mm from the {side} edge"
                )
        self.content = (
            float(outline["x0"]),
            float(outline["y0"]),
            float(outline["x1"]),
            float(outline["y1"]),
        )
        self._place_mechanical(outline)
        self._collect_fp_keepouts()
        self._repair_keepout_overlaps(geometry, outline, fixed)
        self._collect_pads()
        self.placement = {
            ref: (round(geo[0], 2), round(geo[1], 2), geo[4])
            for ref, geo in geometry.items()
        }
        print(
            "[place] {} parts on {:.0f}x{:.0f} mm".format(
                len(positions),
                self.content[2] - self.content[0],
                self.content[3] - self.content[1],
            ),
            flush=True,
        )

    def _geometry_from_positions(
        self,
        positions: dict[str, tuple[float, float, int]],
        sizes: dict[str, tuple[float, float]],
    ) -> dict[str, list[float]]:
        """Board-space body boxes from legalizer centres, rotating sizes."""
        geometry: dict[str, list[float]] = {}
        for ref, (cx, cy, rot) in positions.items():
            w, h = sizes.get(ref, (0.0, 0.0))
            if int(rot) % 180 == 90:
                w, h = h, w
            geometry[ref] = [float(cx), float(cy), float(w), float(h), int(rot)]
        return geometry

    def _snap_edge_items(
        self, geometry: dict[str, list[float]], outline: dict, edge: dict[str, str]
    ) -> bool:
        """Pull connector bodies flush to the board edge when the move is free."""
        snapped = False
        for ref, side in edge.items():
            fp = self.footprints.get(ref)
            geo = geometry.get(ref)
            if fp is None or geo is None:
                continue
            cx, cy, w, h = geo[0], geo[1], geo[2], geo[3]
            # Use the pad-inclusive footprint bbox: a USB-C receptacle's pads
            # stick out past its body, so snapping the body to the edge leaves
            # the pads 0.2-0.3 mm inside and DRC still flags them.
            bb = fp.GetBoundingBox(False, False)
            box = (
                _to_mm(bb.GetLeft()),
                _to_mm(bb.GetTop()),
                _to_mm(bb.GetRight()),
                _to_mm(bb.GetBottom()),
            )
            cx = (box[0] + box[2]) / 2.0
            cy = (box[1] + box[3]) / 2.0
            w = box[2] - box[0]
            h = box[3] - box[1]
            pad = 0.2
            if side == "auto":
                # Let the packed position decide the rim: assigning a fixed
                # side before packing made a USB-C on the right try to snap
                # left and stay 49 mm inland.
                distances = {
                    "left": box[0] - outline["x0"],
                    "right": outline["x1"] - box[2],
                    "top": box[1] - outline["y0"],
                    "bottom": outline["y1"] - box[3],
                }
                side = min(distances, key=distances.get)
            dx = dy = 0.0
            if side == "left":
                dx = (outline["x0"] + pad) - box[0]
            elif side == "right":
                dx = (outline["x1"] - pad) - box[2]
            elif side == "top":
                dy = (outline["y0"] + pad) - box[1]
            elif side == "bottom":
                dy = (outline["y1"] - pad) - box[3]
            if abs(dx) < 0.01 and abs(dy) < 0.01:
                continue
            moved = (box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy)
            clash = False
            for name, other in geometry.items():
                if name == ref:
                    continue
                other_box = (
                    other[0] - other[2] / 2.0,
                    other[1] - other[3] / 2.0,
                    other[0] + other[2] / 2.0,
                    other[1] + other[3] / 2.0,
                )
                if _rects_overlap(moved, other_box):
                    clash = True
                    break
            if clash:
                self.intent_failures.append(f"{ref} could not snap to the {side} edge")
                continue
            position = fp.GetPosition()
            fp.SetPosition(pcbnew.VECTOR2I(position.x + _mm(dx), position.y + _mm(dy)))
            geo[0], geo[1] = cx + dx, cy + dy
            snapped = True
        return snapped

    def _pack_spec(self, sizes: dict[str, tuple[float, float]]) -> BoardSpec:
        """Board spec for packing: fixed provisional frame."""
        data = self.spec.to_dict()
        frame = self._provisional_frame(sizes)
        data["width_mm"] = frame["width_mm"]
        data["height_mm"] = frame["height_mm"]
        return BoardSpec.from_dict(data)

    def _provisional_frame(self, sizes: dict[str, tuple[float, float]]) -> dict:
        """Rough frame used to reserve mounting-hole corners before packing.

        The exact outline is derived later from the placed bodies; this frame
        only has to be a plausible board, so the corner reservations land where
        the final corners will be.
        """
        if self.spec.width_mm > 0 and self.spec.height_mm > 0:
            width = float(self.spec.width_mm)
            height = float(self.spec.height_mm)
        else:
            total = sum(w * h for w, h in sizes.values())
            target = max(total * 3.2, 1400.0)
            if self.spec.max_area_mm2 > 0:
                target = min(target, self.spec.max_area_mm2 * 0.95)
            width = math.sqrt(max(target * 1.35, 1.0))
            height = max(target / max(width, 1.0), 1.0)
            widest = max((w for w, _ in sizes.values()), default=10.0)
            tallest = max((h for _, h in sizes.values()), default=10.0)
            width = max(width, widest + 8.0)
            height = max(height, tallest + 8.0)
        width = float(math.ceil(width))
        height = float(math.ceil(height))
        return {
            "x0": 0.0,
            "y0": 0.0,
            "x1": width,
            "y1": height,
            "width_mm": width,
            "height_mm": height,
            "area_mm2": width * height,
        }

    def _probe_sizes(self) -> dict[str, tuple[float, float]]:
        """Axis-aligned body size of every footprint at rotation 0."""
        sizes: dict[str, tuple[float, float]] = {}
        for ref, fp in self.footprints.items():
            fp.SetOrientationDegrees(0)
            fp.SetPosition(pcbnew.VECTOR2I(0, 0))
            left, top, right, bottom = self._bbox(fp)
            sizes[ref] = (max(right - left, 0.1), max(bottom - top, 0.1))
        return sizes

    def _anchor_offset(self, ref: str, rot: int) -> tuple[float, float]:
        """Bounding-box centre minus footprint anchor at ``rot`` degrees."""
        fp = self.footprints[ref]
        fp.SetOrientationDegrees(rot)
        fp.SetPosition(pcbnew.VECTOR2I(0, 0))
        left, top, right, bottom = self._bbox(fp)
        return ((left + right) / 2.0, (top + bottom) / 2.0)

    def _parse_intents(
        self, group_of: dict[str, str]
    ) -> tuple[
        dict[str, tuple[float, float, int]],
        dict[str, str],
        list[tuple[str, str, float]],
        list[tuple[float, float, float, float]],
    ]:
        """Read the layout intent hints and derive connector edge intent.

        ``fixed`` hints are footprint anchors, so they are converted to the
        bounding-box centres that :func:`legalize` pins.  Connectors that no
        hint names are attached to a side deterministically.
        """
        fixed: dict[str, tuple[float, float, int]] = {}
        edge: dict[str, str] = {}
        near: list[tuple[str, str, float]] = []
        keepouts: list[tuple[float, float, float, float]] = []
        sides = ("left", "bottom", "right", "top")
        edge_index = 0
        for hint in self.layout.get("constraints") or []:
            if not isinstance(hint, dict):
                continue
            kind = str(hint.get("type", "")).lower()
            ref = str(hint.get("ref") or "")
            if kind == "fixed" and ref in self.footprints:
                try:
                    x, y = float(hint["x"]), float(hint["y"])
                    rot = int(hint.get("rot") or 0)
                except (KeyError, TypeError, ValueError):
                    continue
                ox, oy = self._anchor_offset(ref, rot)
                fixed[ref] = (x - ox, y - oy, rot)
                self._fixed_refs.add(ref)
            elif kind == "edge" and ref in self.footprints:
                side = str(hint.get("side") or "").lower()
                edge[ref] = side if side in sides else "left"
            elif kind == "keepout":
                try:
                    keepouts.append(
                        (
                            float(hint["x"]),
                            float(hint["y"]),
                            float(hint["x"]) + float(hint["w"]),
                            float(hint["y"]) + float(hint["h"]),
                        )
                    )
                except (KeyError, TypeError, ValueError):
                    continue
            elif kind == "near":
                a = str(hint.get("a") or "")
                b = str(hint.get("b") or "")
                if a in self.footprints and b in self.footprints:
                    try:
                        near.append((a, b, float(hint.get("max_mm") or 5.0)))
                    except (TypeError, ValueError):
                        near.append((a, b, 5.0))
        for ref in sorted(self.footprints):
            if ref in edge or ref in fixed:
                continue
            # Only real board-edge connectors get an implicit edge constraint.
            # Treating every ``J*`` reference as an edge part pushes internal
            # 2.54 mm headers (J2/J3) onto the rim, where they collide with
            # each other and leave their nets unroutable.
            fp = self.footprints.get(ref)
            name = ""
            if fp is not None:
                try:
                    name = str(fp.GetFPID().GetLibItemName()).upper()
                except Exception:
                    name = ""
            is_edge_connector = any(
                token in name
                for token in ("USB_C", "USB_A", "USB_B", "BARREL", "RJ45", "HDMI", "DISPLAYPORT")
            )
            if is_edge_connector:
                edge[ref] = "auto"
                edge_index += 1
        return fixed, edge, near, keepouts

    def _net_adjacency(self) -> dict[str, list[str]]:
        """Refs that share a net, so connected parts cluster together."""
        adjacency: dict[str, list[str]] = {ref: [] for ref in self.footprints}
        for net in self.plan.get("nets", []):
            members: list[str] = []
            for token in net.get("pads", []):
                ref = str(token).split(":", 1)[0]
                if ref in self.footprints and ref not in members:
                    members.append(ref)
            for ref in members:
                bucket = adjacency[ref]
                bucket.extend(other for other in members if other != ref and other not in bucket)
        return adjacency

    def _apply_legal_positions(
        self, positions: dict[str, tuple[float, float, int]]
    ) -> None:
        """Move each footprint so its bounding-box centre hits the legalizer."""
        for ref, (cx, cy, rot) in positions.items():
            fp = self.footprints.get(ref)
            if fp is None:
                continue
            fp.SetOrientationDegrees(int(rot) % 360)
            left, top, right, bottom = self._bbox(fp)
            cur_x = (left + right) / 2.0
            cur_y = (top + bottom) / 2.0
            pos = fp.GetPosition()
            fp.SetPosition(
                pcbnew.VECTOR2I(
                    pos.x + _mm(cx - cur_x),
                    pos.y + _mm(cy - cur_y),
                )
            )

    def _placement_outline(
        self, geometry: dict[str, list[float]], spec: BoardSpec
    ) -> dict:
        """Return the board frame; honour an explicit width/height contract.

        A user-confirmed outline is a requirement, not a suggestion.  Packing
        inside it may leave empty area; it must never silently shrink to the
        component bbox (that was the old 21x15 mm behaviour for a 50x40 mm
        request).  ``width_mm == 0`` keeps the derived-frame path.
        """
        if spec.width_mm > 0 and spec.height_mm > 0:
            width = float(spec.width_mm)
            height = float(spec.height_mm)
            margin = 2.0
            left = min(geo[0] - geo[2] / 2.0 for geo in geometry.values())
            right = max(geo[0] + geo[2] / 2.0 for geo in geometry.values())
            top = min(geo[1] - geo[3] / 2.0 for geo in geometry.values())
            bottom = max(geo[1] + geo[3] / 2.0 for geo in geometry.values())
            span_x = max(0.0, right - left)
            span_y = max(0.0, bottom - top)
            if span_x > width - 2 * margin or span_y > height - 2 * margin:
                self.intent_failures.append(
                    "components ({:.1f}x{:.1f} mm) do not fit the requested "
                    "{:.0f}x{:.0f} mm board".format(span_x, span_y, width, height)
                )
            dx = ((width - span_x) / 2.0 if span_x <= width - 2 * margin else margin) - left
            dy = ((height - span_y) / 2.0 if span_y <= height - 2 * margin else margin) - top
            if abs(dx) > 1e-9 or abs(dy) > 1e-9:
                for ref, geo in geometry.items():
                    fp = self.footprints.get(ref)
                    if fp is None:
                        continue
                    position = fp.GetPosition()
                    fp.SetPosition(
                        pcbnew.VECTOR2I(position.x + _mm(dx), position.y + _mm(dy))
                    )
                    geo[0] += dx
                    geo[1] += dy
            return {
                "x0": 0.0,
                "y0": 0.0,
                "x1": width,
                "y1": height,
                "width_mm": width,
                "height_mm": height,
                "area_mm2": width * height,
            }

        data = spec.to_dict()
        data["width_mm"] = 0.0
        data["height_mm"] = 0.0
        natural = BoardSpec.from_dict(data)
        positions = {ref: (geo[0], geo[1]) for ref, geo in geometry.items()}
        sizes = {ref: (geo[2], geo[3]) for ref, geo in geometry.items()}
        outline = board_outline(positions, sizes, natural, locked=self._fixed_refs)
        packed = outline.get("positions")
        if isinstance(packed, dict):
            for ref, value in packed.items():
                geo = geometry.get(ref)
                fp = self.footprints.get(ref)
                if geo is None or fp is None:
                    continue
                cx, cy = float(value[0]), float(value[1])
                position = fp.GetPosition()
                fp.SetPosition(
                    pcbnew.VECTOR2I(
                        position.x + _mm(cx - geo[0]),
                        position.y + _mm(cy - geo[1]),
                    )
                )
                geo[0], geo[1] = cx, cy
            outline = board_outline(
                {ref: (geo[0], geo[1]) for ref, geo in geometry.items()},
                {ref: (geo[2], geo[3]) for ref, geo in geometry.items()},
                natural,
                locked=self._fixed_refs,
            )
        if outline["area_mm2"] > self.spec.max_area_mm2 + 1e-6:
            self.intent_failures.append(
                "board area {:.0f} mm^2 exceeds the {:.0f} mm^2 limit after "
                "compression".format(outline["area_mm2"], self.spec.max_area_mm2)
            )
        return outline

    def _place_mechanical(self, outline: dict) -> None:
        """Load the mounting holes and fiducials into the board frame."""
        component_boxes = [self._bbox(fp) for fp in self.footprints.values()]
        boxes = [_expand_rect(box, 2.2) for box in component_boxes]
        root = Path(self.plan["footprint_dir"])
        d = float(self.spec.mounting_hole_mm)
        hole_names = [f"MountingHole_{d:g}mm_M3", f"MountingHole_{d:g}mm"]
        hole_radius = float(self.spec.mounting_hole_mm) / 2.0 + 3.1
        holes = mounting_holes(self.spec, outline, boxes)
        hole_drill_radius = float(self.spec.mounting_hole_mm) / 2.0
        self.mechanical_holes = [
            (float(hole["x"]), float(hole["y"]), hole_drill_radius) for hole in holes
        ]
        hole_boxes = [
            _expand_rect(
                (hole["x"] - hole_radius, hole["y"] - hole_radius,
                 hole["x"] + hole_radius, hole["y"] + hole_radius),
                0.5,
            )
            for hole in holes
        ]
        d = float(self.spec.fiducial_mm)
        fid_names = [f"Fiducial_{d:g}mm_Mask2mm", f"Fiducial_{d:g}mm"]
        marks = fiducials(
            self.spec,
            outline,
            [_expand_rect(box, 1.2) for box in component_boxes] + hole_boxes,
        )
        for entries, lib, names in (
            (holes, "MountingHole", hole_names),
            (marks, "Fiducial", fid_names),
        ):
            directory = root / f"{lib}.pretty"
            for entry in entries:
                name = next(
                    (n for n in names if (directory / f"{n}.kicad_mod").exists()),
                    "",
                )
                fp = pcbnew.FootprintLoad(str(directory), name) if name else None
                if fp is None:
                    self.intent_failures.append(f"mechanical footprint missing: {lib}:{names[0]}")
                    continue
                fp.SetReference(entry["ref"])
                fp.SetValue(entry["ref"])
                fp.SetPosition(pcbnew.VECTOR2I(_mm(entry["x"]), _mm(entry["y"])))
                box = self._bbox(fp)
                dx = dy = 0.0
                if box[0] < outline["x0"] + 0.2:
                    dx = outline["x0"] + 0.2 - box[0]
                elif box[2] > outline["x1"] - 0.2:
                    dx = outline["x1"] - 0.2 - box[2]
                if box[1] < outline["y0"] + 0.2:
                    dy = outline["y0"] + 0.2 - box[1]
                elif box[3] > outline["y1"] - 0.2:
                    dy = outline["y1"] - 0.2 - box[3]
                if dx or dy:
                    position = fp.GetPosition()
                    fp.SetPosition(
                        pcbnew.VECTOR2I(
                            position.x + _mm(dx), position.y + _mm(dy)
                        )
                    )
                    box = self._bbox(fp)
                if lib == "MountingHole" and any(
                    _rects_overlap(box, component) for component in component_boxes
                ):
                    self.intent_failures.append(
                        f"{entry['ref']} skipped: overlaps a component"
                    )
                    continue
                if any(_rects_overlap(box, other) for other in self.mechanical.values()):
                    self.intent_failures.append(
                        f"{entry['ref']} skipped: overlaps another mechanical part"
                    )
                    continue
                self.board.Add(fp)
                self.footprints[entry["ref"]] = fp
                self.mechanical[entry["ref"]] = box

    def _repair_keepout_overlaps(
        self,
        geometry: dict[str, tuple[float, float, float, float, int]],
        outline: dict[str, float],
        fixed: dict[str, tuple[float, float, int]],
    ) -> None:
        """Move parts that the packer dropped inside a footprint rule area.

        ``GetBoundingBox`` reserves the antenna keep-out for the module itself,
        but the packer does not know that the region moves with the module; a
        connector can land inside it.  DRC reports ``items_not_allowed`` for
        every pad and track there.  A bounded local search moves the offenders
        out without re-running the global pack.
        """
        if not self.fp_keepouts:
            return

        owners = set()
        for ref, fp in self.footprints.items():
            try:
                if any(zone.GetIsRuleArea() for zone in fp.Zones()):
                    owners.add(ref)
            except Exception:
                pass

        def rect(ref: str) -> tuple[float, float, float, float]:
            # Use the live footprint bbox: the legalizer's w/h are unrotated,
            # so a 90-degree 2-pin header can otherwise be treated as 5 mm wide
            # and two headers land on top of each other.
            return self._bbox(self.footprints[ref])

        def blocked(box: tuple[float, float, float, float], ref: str) -> bool:
            for left, top, right, bottom in self.fp_keepouts:
                if _rects_overlap(box, (left - 0.3, top - 0.3, right + 0.3, bottom + 0.3)):
                    return True
            for other, _geo in geometry.items():
                if other == ref or other in offenders:
                    continue
                if _rects_overlap(box, rect(other)):
                    return True
            return False

        offenders = {
            ref
            for ref in geometry
            if ref not in fixed
            and ref not in owners
            and any(
                _rects_overlap(rect(ref), (l - 0.3, t - 0.3, r + 0.3, b + 0.3))
                for l, t, r, b in self.fp_keepouts
            )
        }

        for _round in range(3):
            moved = 0
            for ref in list(geometry):
                if ref in fixed or ref in owners:
                    continue
                box = rect(ref)
                if not any(
                    _rects_overlap(box, (l - 0.3, t - 0.3, r + 0.3, b + 0.3))
                    for l, t, r, b in self.fp_keepouts
                ):
                    continue
                cx, cy, w, h, rot = geometry[ref]
                best: tuple[float, float] | None = None
                best_cost = float("inf")
                y = outline["y0"] + h / 2.0 + 0.5
                while y <= outline["y1"] - h / 2.0 - 0.5:
                    x = outline["x0"] + w / 2.0 + 0.5
                    while x <= outline["x1"] - w / 2.0 - 0.5:
                        cand = (x - w / 2.0, y - h / 2.0, x + w / 2.0, y + h / 2.0)
                        if not blocked(cand, ref):
                            cost = (x - cx) ** 2 + (y - cy) ** 2
                            if cost < best_cost:
                                best_cost, best = cost, (x, y)
                        x += 1.0
                    y += 1.0
                if best is None:
                    self.intent_failures.append(
                        f"{ref} is inside a footprint keep-out and no free spot was found"
                    )
                    continue
                fp = self.footprints[ref]
                pos = fp.GetPosition()
                fp.SetPosition(
                    pcbnew.VECTOR2I(
                        pos.x + _mm(best[0] - cx), pos.y + _mm(best[1] - cy)
                    )
                )
                left, top, right, bottom = self._bbox(fp)
                geometry[ref] = (
                    (left + right) / 2.0,
                    (top + bottom) / 2.0,
                    right - left,
                    bottom - top,
                    rot,
                )
                moved += 1
            if not moved:
                break

    def _separate_overlaps(
        self,
        geometry: dict[str, tuple[float, float, float, float, int]],
        outline: dict[str, float],
        fixed: dict[str, tuple[float, float, int]],
    ) -> None:
        """Deterministically nudge overlapping packages apart.

        The shelf packer can place a rotated 2-pin header with the unrotated
        width, leaving two headers on the same spot.  A local search after the
        global pack fixes those pairs without perturbing the rest of the board.
        """

        def box(ref: str) -> tuple[float, float, float, float]:
            return self._bbox(self.footprints[ref])

        def free(cand: tuple[float, float, float, float], ref: str) -> bool:
            for other in geometry:
                if other == ref:
                    continue
                if _rects_overlap(cand, box(other)):
                    return False
            for left, top, right, bottom in self.fp_keepouts:
                if _rects_overlap(cand, (left, top, right, bottom)):
                    return False
            return True

        for _round in range(3):
            refs = list(geometry)
            secondary: set[str] = set()
            for index, ref in enumerate(refs):
                if ref in fixed:
                    continue
                rb = box(ref)
                for other in refs[index + 1 :]:
                    if other in fixed:
                        continue
                    if _rects_overlap(rb, box(other)):
                        secondary.add(other)
            if not secondary:
                return
            for ref in sorted(secondary):
                left, top, right, bottom = box(ref)
                w, h = right - left, bottom - top
                cx, cy = (left + right) / 2.0, (top + bottom) / 2.0
                best: tuple[float, float] | None = None
                best_cost = float("inf")
                y = outline["y0"] + h / 2.0 + 0.5
                while y <= outline["y1"] - h / 2.0 - 0.5:
                    x = outline["x0"] + w / 2.0 + 0.5
                    while x <= outline["x1"] - w / 2.0 - 0.5:
                        cand = (x - w / 2.0, y - h / 2.0, x + w / 2.0, y + h / 2.0)
                        if free(cand, ref):
                            cost = (x - cx) ** 2 + (y - cy) ** 2
                            if cost < best_cost:
                                best_cost, best = cost, (x, y)
                        x += 1.0
                    y += 1.0
                if best is None:
                    continue
                fp = self.footprints[ref]
                pos = fp.GetPosition()
                fp.SetPosition(
                    pcbnew.VECTOR2I(
                        pos.x + _mm(best[0] - cx), pos.y + _mm(best[1] - cy)
                    )
                )
                nl, nt, nr, nb = self._bbox(fp)
                geometry[ref] = (
                    (nl + nr) / 2.0,
                    (nt + nb) / 2.0,
                    nr - nl,
                    nb - nt,
                    geometry[ref][4],
                )

    def _collect_fp_keepouts(self) -> None:
        """Board-space boxes of rule areas owned by footprints or the board.

        Antenna and connector footprints carry ``zone ... keepout`` polygons.
        KiCad returns their outlines already in board coordinates once the
        footprint sits in the board, so they can be blocked verbatim.  Board-
        level rule areas (a user-drawn no-route region) must be included too;
        otherwise the router happily crosses them because they are not pads.
        """
        self.fp_keepouts = []

        def add(zone: Any) -> None:
            try:
                if not zone.GetIsRuleArea():
                    return
                poly = zone.Outline()
            except Exception:
                return
            for index in range(poly.OutlineCount()):
                try:
                    chain = poly.Outline(index)
                    points = [
                        (_to_mm(chain.CPoint(k).x), _to_mm(chain.CPoint(k).y))
                        for k in range(chain.PointCount())
                    ]
                except Exception:
                    continue
                if not points:
                    continue
                xs = [point[0] for point in points]
                ys = [point[1] for point in points]
                self.fp_keepouts.append((min(xs), min(ys), max(xs), max(ys)))

        for fp in self.footprints.values():
            try:
                zones = list(fp.Zones())
            except Exception:
                continue
            for zone in zones:
                add(zone)
        try:
            for zone in self.board.Zones():
                add(zone)
        except Exception:
            pass

    def _snapshot_positions(self) -> dict:
        return {
            ref: (fp.GetPosition().x, fp.GetPosition().y, fp.GetOrientationDegrees())
            for ref, fp in self.footprints.items()
        }

    def _restore_positions(self, snap: dict) -> None:
        for ref, (x, y, rot) in snap.items():
            fp = self.footprints.get(ref)
            if fp is not None:
                fp.SetPosition(pcbnew.VECTOR2I(x, y))
                fp.SetOrientationDegrees(rot)

    def _overlap_pairs(self) -> int:
        boxes = [(ref, self._bbox(fp)) for ref, fp in self.footprints.items()]
        count = 0
        for i, (ra, a) in enumerate(boxes):
            for rb, b in boxes[i + 1:]:
                if a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]:
                    count += 1
        return count

    def _apply_placement_intent(self) -> None:
        """Apply route-B placement intent after the deterministic row layout.

        Every hint is advisory: a move that creates a new courtyard overlap is
        rolled back and recorded, so a bad hint can never make the board worse.
        """
        for c in self.layout.get("constraints") or []:
            if not isinstance(c, dict):
                continue
            kind = str(c.get("type", "")).lower()
            before = self._snapshot_positions()
            bad_before = self._overlap_pairs()
            if kind == "fixed":
                fp = self.footprints.get(str(c.get("ref")))
                if fp is None:
                    self.intent_failures.append(f"fixed {c.get('ref')}: unknown component")
                    continue
                fp.SetPosition(pcbnew.VECTOR2I(_mm(float(c.get("x", 0))), _mm(float(c.get("y", 0)))))
                fp.SetOrientationDegrees(int(c.get("rot", 0) or 0))
            elif kind == "edge":
                ref = str(c.get("ref"))
                fp = self.footprints.get(ref)
                if fp is None:
                    self.intent_failures.append(f"edge {ref}: unknown component")
                    continue
                # Moving a routed connector after placement changes every pad
                # escape and can short a neighbouring net.  Keep the hint for
                # the schematic sheet; on the PCB it is opt-in only.
                if not os.environ.get("KICAD_PCB_AGENT_ALLOW_PCB_EDGE"):
                    self.intent_failures.append(
                        f"edge {ref}: skipped on PCB (set KICAD_PCB_AGENT_ALLOW_PCB_EDGE=1 to force)")
                    continue
                side = str(c.get("side", "left"))
                left, top, right, bottom = self._bbox(fp)
                x, y = _to_mm(fp.GetPosition().x), _to_mm(fp.GetPosition().y)
                boxes = self._all_bboxes()
                if side == "left":
                    x += max(0.0, 8.0 - left)
                elif side == "right":
                    target = (max((b[2] for b in boxes), default=right) + 8.0)
                    x += target - right
                elif side == "top":
                    y += max(0.0, 8.0 - top)
                elif side == "bottom":
                    target = (max((b[3] for b in boxes), default=bottom) + 8.0)
                    y += target - bottom
                fp.SetPosition(pcbnew.VECTOR2I(_mm(x), _mm(y)))
            elif kind == "keepout":
                box = (float(c.get("x", 0)), float(c.get("y", 0)),
                       float(c.get("x", 0)) + float(c.get("w", 0)),
                       float(c.get("y", 0)) + float(c.get("h", 0)))
                for ref, fp in self.footprints.items():
                    b = self._bbox(fp)
                    if not (b[0] < box[2] and b[2] > box[0] and b[1] < box[3] and b[3] > box[1]):
                        continue
                    moved = False
                    for dy in (box[3] - box[1] + 4.0, -(box[3] - box[1] + 4.0)):
                        for dx in (0.0, box[2] - box[0] + 4.0, -(box[2] - box[0] + 4.0)):
                            nx, ny = b[0] + dx, b[1] + dy
                            if nx < 2.0 or ny < 2.0:
                                continue
                            pos = fp.GetPosition()
                            fp.SetPosition(pcbnew.VECTOR2I(pos.x + _mm(dx), pos.y + _mm(dy)))
                            moved = True
                            break
                        if moved:
                            break
                    if not moved:
                        self.intent_failures.append(f"keepout: no room for {ref}")
            elif kind == "near":
                a = self.footprints.get(str(c.get("a")))
                b = self.footprints.get(str(c.get("b")))
                if a is None or b is None:
                    self.intent_failures.append(f"near {c.get('a')}/{c.get('b')}: unknown component")
                    continue
                max_mm = float(c.get("max_mm", 10.0))
                ax, ay = _to_mm(a.GetPosition().x), _to_mm(a.GetPosition().y)
                bx, by = _to_mm(b.GetPosition().x), _to_mm(b.GetPosition().y)
                if ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5 <= max_mm:
                    continue
                fp = b
                moved = False
                for dx, dy in ((max_mm * 0.75, 0.0), (-max_mm * 0.75, 0.0),
                               (0.0, max_mm * 0.75), (0.0, -max_mm * 0.75)):
                    nx, ny = ax + dx, ay + dy
                    if nx < 4.0 or ny < 4.0:
                        continue
                    pos = fp.GetPosition()
                    fp.SetPosition(pcbnew.VECTOR2I(_mm(nx), _mm(ny)))
                    moved = True
                    break
                if not moved:
                    self.intent_failures.append(
                        f"near {c.get('a')}/{c.get('b')}: no room within {max_mm}mm")
            else:
                self.intent_failures.append(f"{kind}: unsupported constraint")
            if self._overlap_pairs() > bad_before:
                self._restore_positions(before)
                self.intent_failures.append(f"{kind}: reverted (would overlap a neighbour)")

    def _all_bboxes(self):
        if not self.footprints:
            return []
        return [self._bbox(fp) for fp in self.footprints.values()]

    def _nudge_config_parts(self) -> None:
        """Pull two-pin config parts next to the IC pins they set.

        A 0.5 mm-pitch QFN has no room for a 0.5 mm grid escape, but a 2 mm
        pad-to-pad track is legal.  Moving R3..R6 (ILIM/ISET/TMR/TS) beside
        their U1 pins turns an unroutable fine-pitch escape into a short
        direct connection.
        """
        self._collect_pads()
        u1 = "U1"
        if u1 not in self.footprints:
            return
        u1_pos = self.footprints[u1].GetPosition()
        cx, cy = _to_mm(u1_pos.x), _to_mm(u1_pos.y)
        u1_pads: dict[str, dict] = {}
        for pad in self.pads:
            if pad["ref"] == u1:
                u1_pads.setdefault(pad["net"], pad)
        lanes: dict[tuple[int, int], int] = {}
        for ref in ("R3", "R4", "R5", "R6"):
            fp = self.footprints.get(ref)
            if fp is None:
                continue
            shared = None
            for pad in self.pads:
                if pad["ref"] == ref and pad["net"] in u1_pads:
                    shared = pad
                    break
            if shared is None:
                continue
            upad = u1_pads[shared["net"]]
            ux, uy = upad["center"]
            if abs(ux - cx) >= abs(uy - cy):
                dx, dy = (1, 0) if ux >= cx else (-1, 0)
            else:
                dx, dy = (0, 1) if uy >= cy else (0, -1)
            lane = lanes.get((dx, dy), 0)
            lanes[(dx, dy)] = lane + 1
            # Two millimetres of lead, then fan the four parts sideways so
            # their bodies and courtyards stay clear of each other.
            tx = ux + dx * 2.2 - dy * lane * 2.0
            ty = uy + dy * 2.2 + dx * lane * 2.0
            rx, ry = shared["center"]
            pos = fp.GetPosition()
            fp.SetPosition(pcbnew.VECTOR2I(pos.x + _mm(tx - rx), pos.y + _mm(ty - ry)))
        self._collect_pads()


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

    def _pad_by(self, ref: str, pin: str) -> dict | None:
        for pad in getattr(self, "pads", []):
            if pad["ref"] == ref and pad["pin"] == pin:
                return pad
        return None

    def _collect_pads(self) -> None:
        self.pads = []
        for ref, fp in self.footprints.items():
            for pad in fp.Pads():
                box = pad.GetBoundingBox()
                pos = pad.GetPosition()
                pth = pad.GetAttribute() == pcbnew.PAD_ATTRIB_PTH
                drill = pad.GetDrillSize()
                self.pads.append(
                    {
                        "ref": ref,
                        "pin": pad.GetNumber(),
                        "net": pad.GetNetname(),
                        "rect": (
                            _to_mm(box.GetLeft()),
                            _to_mm(box.GetTop()),
                            _to_mm(box.GetRight()),
                            _to_mm(box.GetBottom()),
                        ),
                        "center": (_to_mm(pos.x), _to_mm(pos.y)),
                        "layer": None if pth else 0,
                        "drill": _to_mm(drill.x) if pth else 0.0,
                        "smd": not pth,
                    }
                )

    def _is_gnd(self, net: str) -> bool:
        return str(net).upper() in {"GND", "GNDA", "GNDD", "AGND", "PGND", "VSS"}

    #: DRC netclass clearance is 0.2mm; keep margin so grid rounding passes.
    CLR = 0.10
    VIA_W = 0.45
    VIA_D = 0.2

    def _build_grid(self) -> GridRouter:
        self._collect_pads()
        x1, y1, x2, y2 = self.content
        # Keep the routing grid inside the copper-to-edge clearance so tracks
        # cannot leave the board outline at the rounded corners.
        inset = max(float(self.spec.edge_clearance_mm), 0.3) + 0.15
        grid = GridRouter((x1 + inset, y1 + inset, x2 - inset, y2 - inset))
        self.grid_router = grid
        for c in self.layout.get("constraints") or []:
            if isinstance(c, dict) and str(c.get("type", "")).lower() == "keepout":
                try:
                    grid.block_box(
                        (float(c["x"]), float(c["y"]),
                         float(c["x"]) + float(c["w"]), float(c["y"]) + float(c["h"])),
                        (0, 1),
                    )
                except (KeyError, TypeError, ValueError):
                    pass
        # Rule areas owned by footprints (antenna/connector keep-outs) are hard
        # obstacles too; their outlines are already in board coordinates.
        for left, top, right, bottom in self.fp_keepouts:
            grid.block_box((left, top, right, bottom), (0, 1))
        # Pads keep every track at (clearance + half of the widest track) away.
        expand = self.CLR + 0.15
        for pad in self.pads:
            layers = (0, 1) if pad["layer"] is None else (pad["layer"],)
            left, top, right, bottom = pad["rect"]
            grid.block_box(
                (left - expand, top - expand, right + expand, bottom + expand), layers
            )
        # Mounting holes are NPTH: they remove copper on both layers.  Numbered
        # pads are blocked per layer; a bare pad-without-number heuristic would
        # also block fiducials (F.Cu only) and cut the board in half.
        for hx, hy, hr in self.mechanical_holes:
            grid.block_box((hx - hr - self.CLR, hy - hr - self.CLR,
                            hx + hr + self.CLR, hy + hr + self.CLR), (0, 1))
        # Vias are checked once per lattice point and geometry version; the
        # legality scan walks every pad/track, so doing it for each A* relax
        # made the 24-part board take minutes.  The cache is keyed by the
        # active net and the current track/via count, so it is invalidated
        # automatically whenever copper is added.
        via_cache: dict[tuple, bool] = {}

        def _via_ok(x: float, y: float) -> bool:
            key = (self.via_net, round(x, 3), round(y, 3),
                   len(self.tracks), len(self.vias))
            hit = via_cache.get(key)
            if hit is None:
                hit = self._via_legal(x, y)
                via_cache[key] = hit
            return hit

        grid.via_ok = _via_ok
        return grid

    STUB_CLR = 0.09

    def _stub_score(
        self,
        net: str,
        a: tuple[float, float],
        b: tuple[float, float],
        width: float,
        layer: str = "F.Cu",
    ) -> float:
        """Smallest copper gap between one stub and everything on that layer."""
        half = width / 2 + self.STUB_CLR
        best = 1e9
        for track in self.tracks:
            if track["net"] == net or track["layer"] != layer:
                continue
            gap = _seg_dist(a, b, track["a"], track["b"]) - half - track["width"] / 2
            best = min(best, gap)
        for pad in self.pads:
            if pad["net"] == net:
                continue
            layer_no = 0 if layer == "F.Cu" else 1
            if pad["layer"] is not None and pad["layer"] != layer_no:
                continue
            gap = _seg_rect_dist(a, b, pad["rect"]) - half
            best = min(best, gap)
        for vx, vy, vnet in self.vias:
            if vnet == net:
                continue
            gap = _point_seg_dist((vx, vy), a, b) - half - self.VIA_W / 2
            best = min(best, gap)
        return best

    def _escape(
        self, point: tuple[float, float, str, str], net: str
    ) -> tuple[float, float] | None:
        x, y, ref, pin = point
        pad = self._pad_by(ref, pin)
        fp = self.footprints.get(ref)
        if pad is None or fp is None:
            return None
        fpos = fp.GetPosition()
        ox, oy = _to_mm(fpos.x), _to_mm(fpos.y)
        # The footprint origin is often a mechanical corner (for modules with an
        # antenna keep-out it can sit far outside the pad field), so the vector
        # from the origin to a pad is not an outward direction.  Use the centre
        # of the pad field instead: every pad on a package edge then points
        # away from the package, which is what an escape stub needs.
        centres = [pad["center"] for pad in self.pads if pad["ref"] == ref]
        if centres:
            ox = sum(c[0] for c in centres) / len(centres)
            oy = sum(c[1] for c in centres) / len(centres)
        dx, dy = x - ox, y - oy
        length = (dx * dx + dy * dy) ** 0.5 or 1.0
        out = (dx / length, dy / length)
        left, top, right, bottom = pad["rect"]
        width = min(self._width(net), 0.3)
        half = max(right - left, bottom - top) / 2 + self.CLR + width / 2
        base = math.atan2(out[1], out[0])
        best: tuple[float, float] | None = None
        best_key = (-1e9, -1e9, -1e9, -1e9)
        # Generic fan-out search: try a fan of directions around the outward
        # normal and several distances.  A single fixed-distance probe fails at
        # 0.5 mm pitch because the first legal point is still inside the
        # neighbouring pad's clearance ring; the corridor only opens further
        # out.  Requiring the whole stub to be clear (via _stub_score) keeps
        # this from cutting through the adjacent row.
        for step in range(-4, 5):
            angle = base + step * (math.pi / 8.0)
            ux, uy = math.cos(angle), math.sin(angle)
            for extra in (0.30, 0.50, 0.75, 1.00, 1.30, 1.70, 2.20):
                dist = half + extra
                ex, ey = x + ux * dist, y + uy * dist
                if not (
                    self.content[0] + 0.35 <= ex <= self.content[2] - 0.35
                    and self.content[1] + 0.35 <= ey <= self.content[3] - 0.35
                ):
                    continue
                gap = self._stub_score(net, (x, y), (ex, ey), width)
                if gap < 0.015:
                    continue
                align = ux * out[0] + uy * out[1]
                key = (align, gap, -dist)
                if key > best_key:
                    best_key = key
                    best = (ex, ey)
        return best

    def _grid_start(
        self, point: tuple[float, float], net: str, width: float, layer: int = 0
    ) -> tuple[int, int, float, float] | None:
        """Nearest free lattice cell reachable from an off-lattice escape point.

        Fine-pitch pads (0.5 mm) sit between pads of the other row, so the ideal
        escape point is legal while every 0.5 mm lattice point is inside a
        neighbour's clearance ring.  A short connector below the pad row bridges
        the two.
        """
        grid = self.grid_router
        ix, iy = grid.cell(point[0], point[1])
        best = None
        best_dist = 1e9
        for ox in range(-12, 13):
            for oy in range(-12, 13):
                cx, cy = ix + ox, iy + oy
                if (cx, cy) in grid.blocked[layer] or not grid.inside(cx, cy):
                    continue
                # A free cell in a one-cell pocket is useless: A* exhausts after
                # one expansion.  Require at least two free orthogonal
                # neighbours so the search can actually leave the pad field.
                free_neighbours = sum(
                    1
                    for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1))
                    if grid.inside(nx, ny) and (nx, ny) not in grid.blocked[layer]
                )
                if free_neighbours < 2:
                    continue
                gx, gy = grid.point(cx, cy)
                dist = ((gx - point[0]) ** 2 + (gy - point[1]) ** 2) ** 0.5
                if dist >= best_dist:
                    continue
                if self._stub_score(
                    net, point, (gx, gy), width, "B.Cu" if layer else "F.Cu"
                ) < 0.0:
                    continue
                best = (cx, cy, gx, gy)
                best_dist = dist
        if best is None and os.environ.get("KICAD_PCB_AGENT_DEBUG"):
            nearest = None
            for ox in range(-25, 26):
                for oy in range(-25, 26):
                    cx, cy = ix + ox, iy + oy
                    if (cx, cy) in grid.blocked[layer] or not grid.inside(cx, cy):
                        continue
                    gx, gy = grid.point(cx, cy)
                    dist = ((gx - point[0]) ** 2 + (gy - point[1]) ** 2) ** 0.5
                    if nearest is None or dist < nearest[0]:
                        nearest = (dist, gx, gy, self._stub_score(net, point, (gx, gy), width))
            print(f"[grid] {net} layer={layer} point={point} nearest_free={nearest}", flush=True)
        return best

    def _clear_stub_cells(
        self,
        grid: GridRouter,
        a: tuple[float, float],
        b: tuple[float, float],
        net: str,
    ) -> None:
        dx, dy = b[0] - a[0], b[1] - a[1]
        steps = max(1, int(max(abs(dx), abs(dy)) / (grid.CELL / 4)) + 1)
        for index in range(steps + 1):
            t = index / steps
            ix, iy = grid.cell(a[0] + dx * t, a[1] + dy * t)
            px, py = grid.point(ix, iy)
            # Never unblock a neighbouring pad's keepout: the stub corridor is
            # narrow, but a 0.5 mm cell is not.
            blocked_by_pad = False
            for pad in self.pads:
                if pad["net"] == net:
                    continue
                left, top, right, bottom = pad["rect"]
                if (
                    left - 0.19 <= px <= right + 0.19
                    and top - 0.19 <= py <= bottom + 0.19
                ):
                    blocked_by_pad = True
                    break
            if not blocked_by_pad:
                grid.blocked[0].discard((ix, iy))

    def _via_legal(self, x: float, y: float) -> bool:
        net = self.via_net
        need_pad = self.VIA_W / 2 + self.CLR
        for pad in self.pads:
            if pad["net"] == net:
                continue
            need = need_pad
            if pad["drill"]:
                need = max(need, pad["drill"] / 2 + 0.15 + 0.27)
            else:
                # SMD pad: the via only has to clear the pad copper plus the
                # board clearance.  The old 1.2 mm value made a via physically
                # impossible beside a 0.5 mm-pitch connector, which is exactly
                # where fanout is needed.
                need = max(need, self.VIA_W / 2 + self.CLR + 0.1)
            left, top, right, bottom = pad["rect"]
            ddx = max(left - x, 0.0, x - right)
            ddy = max(top - y, 0.0, y - bottom)
            if (ddx * ddx + ddy * ddy) ** 0.5 < need:
                return False
        for track in self.tracks:
            if track["net"] == net:
                continue
            ax, ay = track["a"]
            bx, by = track["b"]
            ddx, ddy = bx - ax, by - ay
            if abs(ddx) < 1e-9 and abs(ddy) < 1e-9:
                dist = ((x - ax) ** 2 + (y - ay) ** 2) ** 0.5
            else:
                t = ((x - ax) * ddx + (y - ay) * ddy) / (ddx * ddx + ddy * ddy)
                t = max(0.0, min(1.0, t))
                dist = ((x - (ax + t * ddx)) ** 2 + (y - (ay + t * ddy)) ** 2) ** 0.5
            if dist < self.VIA_W / 2 + self.CLR + track["width"] / 2 + 0.03:
                return False
        for vx, vy, vnet in self.vias:
            if vnet == net:
                continue
            if ((x - vx) ** 2 + (y - vy) ** 2) ** 0.5 < self.VIA_W + 0.2 + 0.03:
                return False
        left, top, right, bottom = self.content
        return left + 0.6 <= x <= right - 0.6 and top + 0.6 <= y <= bottom - 0.6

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

    def seal_dangling(self) -> int:
        """Close layer-split track ends that share a point by moving the via."""
        ends: dict[tuple, int] = {}
        for track in self.tracks:
            for p in (track["a"], track["b"]):
                key = (track["net"], round(p[0], 2), round(p[1], 2), track["layer"])
                ends[key] = ends.get(key, 0) + 1
        groups: dict[tuple, set[int]] = {}
        for (net, x, y, layer), count in ends.items():
            if count == 1:
                groups.setdefault((net, x, y), set()).add(layer)
        added = 0
        for (net, x, y), layers in groups.items():
            if len(layers) < 2:
                continue
            width = self._width(net)
            done = False
            for radius in (0.6, 0.9, 1.2, 1.6, 2.0, 2.6):
                for ux, uy in ((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0),
                               (0.7071, 0.7071), (-0.7071, 0.7071),
                               (0.7071, -0.7071), (-0.7071, -0.7071)):
                    cx, cy = x + ux * radius, y + uy * radius
                    if not self._via_legal(cx, cy):
                        continue
                    ok = True
                    for layer in layers:
                        name = "F.Cu" if layer == 0 else "B.Cu"
                        if self._stub_score(net, (x, y), (cx, cy), width, name) < 0.0:
                            ok = False
                            break
                    if not ok:
                        continue
                    self.via_net = net
                    if not self._add_via(net, cx, cy):
                        continue
                    for layer in layers:
                        name = "F.Cu" if layer == 0 else "B.Cu"
                        self._add_track(net, (x, y), (cx, cy), layer=name, width=width)
                    added += 1
                    done = True
                    break
                if done:
                    break
        return added

    def stitch_open_ends(self) -> int:
        """Join same-net track ends that routing left split across layers."""
        ends = []
        for track in self.tracks:
            ends.append((track["net"], track["a"], track["layer"]))
            ends.append((track["net"], track["b"], track["layer"]))
        counts: dict[tuple, int] = {}
        for net, p, layer in ends:
            key = (net, round(p[0], 2), round(p[1], 2), layer)
            counts[key] = counts.get(key, 0) + 1
        dangling = [
            e for e in ends
            if counts[(e[0], round(e[1][0], 2), round(e[1][1], 2), e[2])] == 1
        ]
        added = 0
        used: set[int] = set()
        for index, (net, p, layer) in enumerate(dangling):
            if index in used:
                continue
            for other, (net2, q, layer2) in enumerate(dangling[index + 1:], index + 1):
                if other in used or net != net2:
                    continue
                gap = ((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2) ** 0.5
                if gap > 1.0:
                    continue
                if any(
                    abs(vx - q[0]) < 0.05 and abs(vy - q[1]) < 0.05
                    for vx, vy, _vnet in self.vias
                ):
                    used.add(index)
                    used.add(other)
                    break
                if layer != layer2:
                    if not self._add_via_stitched(net, q[0], q[1], p):
                        continue
                elif gap < 1e-6:
                    continue
                elif gap <= 0.25 and self._stub_score(net, p, q, 0.15, layer) >= 0.0:
                    self._add_track(net, p, q, layer=layer, width=0.15)
                else:
                    continue
                used.add(index)
                used.add(other)
                added += 1
                break
        return added

    def _add_via_stitched(
        self, net: str, x: float, y: float, from_point: tuple[float, float]
    ) -> bool:
        """Place a via at (x, y); if blocked, nudge and stitch both layers."""
        dirs = (
            (1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0),
            (0.7071, 0.7071), (-0.7071, 0.7071),
            (0.7071, -0.7071), (-0.7071, -0.7071),
        )
        candidates = [(x, y)]
        for radius in (0.15, 0.25, 0.4, 0.6, 0.8, 1.2, 1.6, 2.0):
            for ux, uy in dirs:
                candidates.append((x + ux * radius, y + uy * radius))
        for vx, vy in candidates:
            if any(
                abs(vx - vx0) < 0.5 and abs(vy - vy0) < 0.5
                for vx0, vy0, _vnet in self.vias
            ):
                continue
            if not self._add_via(net, vx, vy):
                continue
            if abs(vx - from_point[0]) + abs(vy - from_point[1]) > 1e-6:
                for layer in ("F.Cu", "B.Cu"):
                    if self._stub_score(
                        net, from_point, (vx, vy), 0.15, layer
                    ) >= 0.02:
                        self._add_track(
                            net, from_point, (vx, vy), layer=layer, width=0.15
                        )
                        if self.grid_router is not None:
                            half = 0.15 / 2 + self.CLR + 0.05
                            self.grid_router.block_box(
                                (
                                    min(from_point[0], vx) - half,
                                    min(from_point[1], vy) - half,
                                    max(from_point[0], vx) + half,
                                    max(from_point[1], vy) + half,
                                ),
                                (0,) if layer == "F.Cu" else (1,),
                            )
            return True
        return False

    def _route_leg(
        self, name: str, start: tuple, end: tuple, grid: GridRouter
    ) -> bool:
        before_items = len(list(self.board.GetTracks()))
        before_tracks = len(self.tracks)
        before_vias = len(self.vias)
        before_points = len(self.via_points)
        before_boxes = len(self.routed_boxes)
        before_boxes_b = len(self.routed_boxes_b)

        def fail() -> bool:
            items = list(self.board.GetTracks())
            for item in items[before_items:]:
                self.board.Remove(item)
            del self.tracks[before_tracks:]
            del self.vias[before_vias:]
            del self.via_points[before_points:]
            del self.routed_boxes[before_boxes:]
            del self.routed_boxes_b[before_boxes_b:]
            return False

        a = self._escape(start, name)
        b = self._escape(end, name)
        stub_width = min(self._width(name), 0.3)
        p0, p1 = (start[0], start[1]), (end[0], end[1])
        # Adjacent pads on the same net (stacked connector pins, a bypass
        # capacitor across a pin pair) are best joined directly.  Doing this
        # before escape generation also covers pads whose escape ring is
        # walled in by the neighbouring 0.5 mm-pitch pads.
        direct = ((p0[0] - p1[0]) ** 2 + (p0[1] - p1[1]) ** 2) ** 0.5
        if direct <= 2.0 and direct > 0.05 and self._stub_score(
            name, p0, p1, stub_width
        ) >= 0.02:
            self._add_track(name, p0, p1, width=stub_width)
            margin = stub_width / 2 + self.CLR + 0.05
            grid.block_box(
                (min(p0[0], p1[0]) - margin, min(p0[1], p1[1]) - margin,
                 max(p0[0], p1[0]) + margin, max(p0[1], p1[1]) + margin),
                (0,),
            )
            return True
        if a is None or b is None:
            if os.environ.get("KICAD_PCB_AGENT_DEBUG"):
                print(f"[route] {name}: escape failed start={start} end={end}", flush=True)
            return fail()
        if direct > 0.15 and self._stub_score(
            name, p0, p1, stub_width
        ) >= 0.02 and self._stub_score(name, p0, a, stub_width) >= 0.02 and (
            self._stub_score(name, a, b, stub_width) >= 0.02
        ) and (
            self._stub_score(name, b, p1, stub_width) >= 0.02
        ):
            self._add_track(name, p0, a, width=stub_width)
            self._add_track(name, a, b, width=stub_width)
            self._add_track(name, b, p1, width=stub_width)
            margin = stub_width / 2 + self.CLR + 0.05
            for pa, pb in ((p0, a), (a, b), (b, p1)):
                grid.block_box(
                    (min(pa[0], pb[0]) - margin, min(pa[1], pb[1]) - margin,
                     max(pa[0], pb[0]) + margin, max(pa[1], pb[1]) + margin),
                    (0,),
                )
            return True
        start_cell = self._grid_start(a, name, stub_width)
        end_cell = self._grid_start(b, name, stub_width)
        start_hint = 0
        if start_cell is None:
            start_cell = self._grid_start(a, name, stub_width, layer=1)
            start_hint = 1
        end_hint = 0
        if end_cell is None:
            end_cell = self._grid_start(b, name, stub_width, layer=1)
            end_hint = 1
        if start_cell is None or end_cell is None:
            if os.environ.get("KICAD_PCB_AGENT_DEBUG"):
                print(f"[route] {name}: grid cell missing start={start_cell} end={end_cell}", flush=True)
            return fail()
        for cell in (start_cell, end_cell):
            grid.blocked[0].discard((cell[0], cell[1]))
            grid.blocked[1].discard((cell[0], cell[1]))
        self.via_net = name
        # Try F.Cu first, then the other layer combinations: a pad whose F.Cu
        # escape is walled in can still leave through a via at the escape point.
        path = None
        start_layer = end_layer = 0
        ga = (start_cell[2], start_cell[3])
        gb = (end_cell[2], end_cell[3])
        combos = ((1, 1), (1, 0), (0, 0), (0, 1)) if start_hint else (
            (0, 0), (1, 1), (0, 1), (1, 0)
        )
        if end_hint and not start_hint:
            combos = ((0, 1), (1, 1), (0, 0), (1, 0))
        hint_layer = str(self.net_hints.get(name, {}).get("layer", ""))
        if hint_layer == "B.Cu":
            combos = tuple(sorted(combos, key=lambda ab: 0 if 1 in ab else 1))
        elif hint_layer == "F.Cu":
            combos = tuple(sorted(combos, key=lambda ab: 0 if 0 in ab else 1))
        for sl, el in combos:
            found = grid.find(ga, gb, sl, el)
            if found:
                path = found
                start_layer, end_layer = sl, el
                break
        if not path:
            if os.environ.get("KICAD_PCB_AGENT_DEBUG"):
                try:
                    sa = grid.component_size(ga, start_layer)
                    sb = grid.component_size(gb, end_layer)
                except Exception:
                    sa = sb = -1
                print(f"[route] {name}: no path {ga}->{gb} hints={start_hint}/{end_hint} "
                      f"free={sa}/{sb}", flush=True)
            return fail()
        # Snap the first/last vertices onto the lattice start/end cells.
        path[0] = (ga[0], ga[1], start_layer)
        path[-1] = (gb[0], gb[1], end_layer)
        # Add the layer-change vias before any copper.  If a via cannot be
        # stitched the leg must fail cleanly; adding stubs first would leave a
        # dangling track that DRC reports as an unconnected item.
        # A fine-pitch pin that cannot reach the lattice escapes through a
        # via at the escape point and continues on B.Cu.  Add the via before
        # any copper so a rejected via leaves no dangling stub.
        p0 = (start[0], start[1])
        p1 = (end[0], end[1])
        if start_hint:
            if not self._add_via_stitched(name, a[0], a[1], a):
                return fail()
            self._add_track(name, p0, a, width=stub_width)
            if ((ga[0] - a[0]) ** 2 + (ga[1] - a[1]) ** 2) ** 0.5 > 1e-6:
                self._add_track(name, a, ga, layer="B.Cu", width=stub_width)
        else:
            if start_layer != 0 and not self._add_via_stitched(
                name, ga[0], ga[1], (ga[0], ga[1])
            ):
                return fail()
            self._add_track(name, p0, a, width=stub_width)
            if ((ga[0] - a[0]) ** 2 + (ga[1] - a[1]) ** 2) ** 0.5 > 1e-6:
                self._add_track(name, a, ga, width=stub_width)
        if end_hint:
            if not self._add_via_stitched(name, b[0], b[1], b):
                return fail()
            self._add_track(name, b, p1, width=stub_width)
            if ((gb[0] - b[0]) ** 2 + (gb[1] - b[1]) ** 2) ** 0.5 > 1e-6:
                self._add_track(name, gb, b, layer="B.Cu", width=stub_width)
        else:
            if end_layer != 0 and not self._add_via_stitched(
                name, gb[0], gb[1], (gb[0], gb[1])
            ):
                return fail()
            self._add_track(name, p1, b, width=stub_width)
            if ((gb[0] - b[0]) ** 2 + (gb[1] - b[1]) ** 2) ** 0.5 > 1e-6:
                self._add_track(name, b, gb, width=stub_width)
        last_layer = None
        for run in GridRouter.simplify(path):
            run = GridRouter.compress(run)
            if len(run) < 2:
                continue
            layer_index = run[0][2]
            layer = "F.Cu" if layer_index == 0 else "B.Cu"
            if last_layer is not None and layer_index != last_layer:
                vx, vy = run[0][0], run[0][1]
                if not self._add_via_stitched(name, vx, vy, (vx, vy)):
                    return fail()
                grid.block_box(
                    (vx - 0.7, vy - 0.7, vx + 0.7, vy + 0.7)
                )
            last_layer = layer_index
            width = self._width(name)
            half = width / 2 + self.CLR + 0.05
            for a2, b2 in zip(run, run[1:]):
                if (round(a2[0], 3), round(a2[1], 3)) == (round(b2[0], 3), round(b2[1], 3)):
                    continue
                # The lattice blocks pad/via *points*, so a diagonal segment can
                # still shave a corner and end up a few microns inside the DRC
                # clearance.  Re-check the real segment against existing copper
                # before committing it; a failed leg is rolled back as a whole.
                if self._stub_score(name, a2, b2, width, layer) < 0.02:
                    if os.environ.get("KICAD_PCB_AGENT_DEBUG"):
                        print(f"[route] {name}: segment clearance reject "
                              f"{a2}->{b2}", flush=True)
                    return fail()
                self._add_track(name, (a2[0], a2[1]), (b2[0], b2[1]), layer=layer)
                grid.block_box(
                    (min(a2[0], b2[0]) - half, min(a2[1], b2[1]) - half,
                     max(a2[0], b2[0]) + half, max(a2[1], b2[1]) + half),
                    (layer_index,),
                )
        return True

    def route(self, first_nets: set[str] | None = None) -> tuple[int, int]:
        grid = self._build_grid()
        routed = 0
        left = 0
        retry = set(first_nets or ())
        # Ground is a plane on B.Cu; only the remaining nets need tracks.
        nets = [e for e in self.plan.get("nets", []) if not self._is_gnd(e["name"])]
        # Generic ordering: explicit route_first hints, then the widest power
        # net (hardest to squeeze later), then the most pads, then name.  No
        # product- or net-name special cases: a new design gets the same rule.
        first = {
            name for name, hint in self.net_hints.items() if hint.get("route_first")
        }
        order = os.environ.get("KICAD_PCB_AGENT_ROUTE_ORDER", "width").strip().lower()

        def order_key(entry):
            pads = self._pad_points(entry["name"])
            xs = [p[0] for p in pads] or [0.0]
            ys = [p[1] for p in pads] or [0.0]
            span = (max(xs) - min(xs)) + (max(ys) - min(ys))
            if order == "pads":
                return (0 if entry["name"] in first else 1, -len(pads), -span, entry["name"])
            if order == "name":
                return (0 if entry["name"] in first else 1, entry["name"])
            if order == "span":
                return (0 if entry["name"] in first else 1, span, -len(pads), entry["name"])
            return (0 if entry["name"] in first else 1,
                    -self._width(entry["name"]), -len(pads), entry["name"])

        nets.sort(key=lambda entry: (0 if entry["name"] in retry else 1, order_key(entry)))
        for net_entry in nets:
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
                    # Do not append the unreachable pad to ``connected``: that
                    # made a failed leg look routed and hid it from stats/DRC.
                    self.unrouted.append({
                        "net": name,
                        "from": [round(remaining[0][0], 2), round(remaining[0][1], 2)],
                        "reason": "no legal leg to the connected component",
                    })
                    remaining.pop(0)
        return routed, left

    def ground_vias(self) -> int:
        """Stitch SMD ground pads to the B.Cu plane."""
        if self.grid_router is None:
            self._build_grid()
        added = 0
        for pad in self.pads:
            if not self._is_gnd(pad["net"]) or not pad["smd"]:
                continue
            cx, cy = pad["center"]
            if any(
                vnet == "GND" and ((vx - cx) ** 2 + (vy - cy) ** 2) ** 0.5 < 0.05
                for vx, vy, vnet in self.vias
            ):
                continue
            fp = self.footprints.get(pad["ref"])
            fpos = fp.GetPosition()
            dx, dy = cx - _to_mm(fpos.x), cy - _to_mm(fpos.y)
            dirs = (
                (1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0),
                (0.7071, 0.7071), (-0.7071, 0.7071),
                (0.7071, -0.7071), (-0.7071, -0.7071),
            )
            if abs(dx) >= abs(dy):
                dirs = ((1.0 if dx >= 0 else -1.0, 0.0),) + dirs
            else:
                dirs = ((0.0, 1.0 if dy >= 0 else -1.0),) + dirs
            # A large exposed pad (QFN EP) cannot always exit sideways; put a
            # via directly in the pad instead.
            big_pad = (pad["rect"][2] - pad["rect"][0]) >= 1.2 and (
                pad["rect"][3] - pad["rect"][1]
            ) >= 1.2
            if self._add_via("GND", cx, cy, ignore_tracks=big_pad):
                added += 1
                continue
            done = False
            for ux, uy in dirs:
                for dist in (0.8, 1.0, 1.3, 1.6, 2.0, 2.5):
                    vx, vy = cx + ux * dist, cy + uy * dist
                    if self._stub_score("GND", (cx, cy), (vx, vy), 0.25) < 0:
                        continue
                    if self._add_via("GND", vx, vy):
                        self._add_track("GND", (cx, cy), (vx, vy), width=0.25)
                        added += 1
                        done = True
                        break
                if done:
                    break
            if done:
                continue
            # Last resort: tie the pad straight to the nearest existing GND via.
            nearest = None
            best = 8.0
            for vx, vy, vnet in self.vias:
                if vnet != "GND":
                    continue
                dist = ((vx - cx) ** 2 + (vy - cy) ** 2) ** 0.5
                if dist < best and self._stub_score("GND", (cx, cy), (vx, vy), 0.25) >= 0:
                    best = dist
                    nearest = (vx, vy)
            if nearest is not None:
                self._add_track("GND", (cx, cy), nearest, width=0.25)
                added += 1
        return added

    def add_ground_zone(self) -> bool:
        """Pour a B.Cu ground plane inside the board outline."""
        if "GND" not in self.nets:
            return False
        x1, y1, x2, y2 = self.content
        inset = 0.7
        corners = [
            (x1 + inset, y1 + inset),
            (x2 - inset, y1 + inset),
            (x2 - inset, y2 - inset),
            (x1 + inset, y2 - inset),
        ]
        zone = pcbnew.ZONE(self.board)
        zone.SetLayer(pcbnew.B_Cu)
        zone.SetNet(self.nets["GND"])
        zone.SetLocalClearance(_mm(0.15))
        zone.SetMinThickness(_mm(0.15))
        try:
            # Delete copper islands not connected to the net (the KiCad enum is
            # ALWAYS=0; NEVER=1 keeps them).
            zone.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)
        except (AttributeError, TypeError):
            pass
        zone.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL)
        zone.SetIsFilled(False)
        outline = zone.Outline()
        outline.NewOutline()
        for x, y in corners:
            outline.Append(_mm(x), _mm(y))
        self.board.Add(zone)
        self.refill_zones()
        return True

    def refill_zones(self) -> None:
        """Solid-connect pads to the ground pour and refill."""
        zones = self.board.Zones()
        if not zones:
            return
        for zone in zones:
            zone.SetLocalClearance(_mm(0.15))
            zone.SetMinThickness(_mm(0.15))
            try:
                zone.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL)
            except AttributeError:
                pass
        pcbnew.ZONE_FILLER(self.board).Fill(zones)

    def _add_via(
        self, net: str, x: float, y: float, ignore_tracks: bool = False
    ) -> bool:
        self.via_net = net
        saved = self.tracks
        if ignore_tracks:
            # Used for via-in-pad on large exposed pads: the via sits inside the
            # pad copper, so only pad/via/edge clearance matters.
            self.tracks = [t for t in saved if t["net"] == net]
        try:
            legal = self._via_legal(x, y)
            if net == "VBUS":
                print(f"[via] VBUS {x:.2f},{y:.2f} legal={legal}", flush=True)
        finally:
            self.tracks = saved
        if not legal:
            return False
        self.via_points.append((x, y))
        self.vias.append((x, y, net))
        via = pcbnew.PCB_VIA(self.board)
        via.SetPosition(pcbnew.VECTOR2I(_mm(x), _mm(y)))
        via.SetViaType(pcbnew.VIATYPE_THROUGH)
        via.SetWidth(_mm(self.VIA_W))
        via.SetDrill(_mm(self.VIA_D))
        via.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
        via.SetNet(self.nets[net])
        self.board.Add(via)
        # A via is an obstacle on both layers for every later net: without this
        # the A* grid can route straight over it (tracks_crossing / short).
        if self.grid_router is not None:
            radius = self.VIA_W / 2 + self.CLR + 0.2
            self.grid_router.block_box(
                (x - radius, y - radius, x + radius, y + radius), (0, 1)
            )
        return True

    def _width(self, net: str) -> float:
        """Copper width: signal 0.15mm, power capped at 0.4mm (4/4mil class)."""
        budget = self.widths.get(net, 0.0)
        hint = float(self.net_hints.get(net, {}).get("width_mm", 0.0) or 0.0)
        width = max(budget, hint) if (budget > 0 or hint > 0) else 0.15
        return max(0.15, min(0.4, width))

    def reset_routing(self) -> None:
        """Remove routed copper but keep placement, so a failed net can be
        promoted to the front of a fresh pass.  This is a bounded, generic
        rip-up: the whole routing is redone with the failed nets first, rather
        than enumerating which existing track blocks which pin."""
        for item in list(self.board.GetTracks()):
            self.board.Remove(item)
        self.tracks.clear()
        self.vias.clear()
        self.via_points.clear()
        self.routed_boxes.clear()
        self.routed_boxes_b.clear()
        self.unrouted.clear()
        self.grid_router = None

    def _add_track(
        self,
        net: str,
        a: tuple[float, float],
        b: tuple[float, float],
        layer: str = "F.Cu",
        width: float | None = None,
    ) -> None:
        width = self._width(net) if width is None else width
        margin = width / 2 + self.CLR
        self.tracks.append({"a": a, "b": b, "width": width, "layer": layer, "net": net})
        (self.routed_boxes if layer == "F.Cu" else self.routed_boxes_b).append(
            (
                (
                    min(a[0], b[0]) - margin,
                    min(a[1], b[1]) - margin,
                    max(a[0], b[0]) + margin,
                    max(a[1], b[1]) + margin,
                ),
                net,
            )
        )
        seg = pcbnew.PCB_TRACK(self.board)
        seg.SetStart(pcbnew.VECTOR2I(_mm(a[0]), _mm(a[1])))
        seg.SetEnd(pcbnew.VECTOR2I(_mm(b[0]), _mm(b[1])))
        seg.SetWidth(_mm(width))
        seg.SetLayer(LAYERS[0 if layer == "F.Cu" else 1])
        seg.SetNet(self.nets[net])
        self.board.Add(seg)

    # ------------------------------------------------------------------ save
    def _clip_tracks(self) -> None:
        """Clamp track end points to the copper-to-edge safe area.

        Legalizer-placed parts can sit closer to the outline than the routing
        grid, so a pad stub may poke past the board edge by a few tenths of a
        millimetre.  Clamping keeps the copper inside the edge clearance.
        """
        base = max(float(self.spec.edge_clearance_mm), 0.3) + 0.05
        x0, y0, x1, y1 = self.content
        for seg in self.board.GetTracks():
            if seg.Type() != pcbnew.PCB_TRACE_T:
                continue
            # The clearance is from copper to edge, not from centreline: a
            # 0.25 mm trace clamped at 0.35 mm leaves only 0.225 mm of copper
            # clearance, which DRC correctly rejects.
            inset = base + _to_mm(seg.GetWidth()) / 2.0
            low_x, high_x = x0 + inset, x1 - inset
            low_y, high_y = y0 + inset, y1 - inset
            a = (_to_mm(seg.GetStart().x), _to_mm(seg.GetStart().y))
            b = (_to_mm(seg.GetEnd().x), _to_mm(seg.GetEnd().y))
            clamped = (
                (min(max(a[0], low_x), high_x), min(max(a[1], low_y), high_y)),
                (min(max(b[0], low_x), high_x), min(max(b[1], low_y), high_y)),
            )
            if clamped[0] == a and clamped[1] == b:
                continue
            seg.SetStart(pcbnew.VECTOR2I(_mm(clamped[0][0]), _mm(clamped[0][1])))
            seg.SetEnd(pcbnew.VECTOR2I(_mm(clamped[1][0]), _mm(clamped[1][1])))

    def nudge_vias_clear(self) -> int:
        """Move vias a few tenths of a mm when a later track crowded them.

        The A* grid is built once before routing, so a via placed by an early
        net is invisible to a later net's search.  The final segment check
        catches most cases, but a diagonal can still shave a lattice corner by
        a few microns.  This pass is a generic DFM cleanup: it never changes
        nets or topology, only a via position, and only when the move strictly
        improves clearance.
        """
        vias = [t for t in self.board.GetTracks() if t.Type() == pcbnew.PCB_VIA_T]
        tracks = [t for t in self.board.GetTracks() if t.Type() == pcbnew.PCB_TRACE_T]
        moved = 0
        for via in vias:
            pos = via.GetPosition()
            vx, vy = _to_mm(pos.x), _to_mm(pos.y)
            half = _to_mm(via.GetWidth(pcbnew.F_Cu)) / 2
            net = via.GetNetCode()

            def gap_at(x: float, y: float) -> float:
                worst = 1e9
                for tr in tracks:
                    if tr.GetNetCode() == net:
                        continue
                    a = (_to_mm(tr.GetStart().x), _to_mm(tr.GetStart().y))
                    b = (_to_mm(tr.GetEnd().x), _to_mm(tr.GetEnd().y))
                    gap = _point_seg_dist((x, y), a, b) - half - _to_mm(tr.GetWidth()) / 2
                    worst = min(worst, gap)
                for other in vias:
                    if other is via or other.GetNetCode() == net:
                        continue
                    p = other.GetPosition()
                    gap = ((x - _to_mm(p.x)) ** 2 + (y - _to_mm(p.y)) ** 2) ** 0.5
                    gap -= half + _to_mm(other.GetWidth(pcbnew.F_Cu)) / 2
                    worst = min(worst, gap)
                return worst

            if gap_at(vx, vy) >= 0.11:
                continue
            best = None
            for radius in (0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.4):
                for ux, uy in ((1, 0), (-1, 0), (0, 1), (0, -1),
                               (0.7071, 0.7071), (-0.7071, 0.7071),
                               (0.7071, -0.7071), (-0.7071, -0.7071)):
                    nx, ny = vx + ux * radius, vy + uy * radius
                    gap = gap_at(nx, ny)
                    if gap >= 0.12:
                        best = (nx, ny)
                        break
                if best:
                    break
            if best:
                via.SetPosition(pcbnew.VECTOR2I(_mm(best[0]), _mm(best[1])))
                moved += 1
        return moved

    def save(self, path: Path) -> dict:
        try:
            ds = self.board.GetDesignSettings()
            # Vendor footprints (USB-C, fine-pitch QFN) legitimately have
            # mask webs below the board-level minimum; the flag keeps the
            # check for bridges *between* footprints while allowing the
            # footprint's own pad array.  Edge clearance follows the
            # contract rather than KiCad's 0.5 mm default.
            ds.m_AllowSoldermaskBridgesInFPs = True
            ds.m_CopperEdgeClearance = _mm(float(self.spec.edge_clearance_mm))
            ds.m_SolderMaskMinWidth = _mm(0.1)
        except Exception:
            pass
        self._clip_tracks()
        path.parent.mkdir(parents=True, exist_ok=True)
        # KiCad 10's SaveBoard refuses to overwrite an existing board (it
        # returns False and leaves the old file), so write a fresh sibling and
        # swap it in atomically.  Without this the run keeps analysing the
        # previous build's geometry.
        staging = path.with_name(f".{path.stem}.tmp-{os.getpid()}.kicad_pcb")
        try:
            staging.unlink()
        except FileNotFoundError:
            pass
        ok = pcbnew.SaveBoard(str(staging), self.board)
        if not staging.exists() or staging.stat().st_size == 0:
            raise SystemExit(
                f"SaveBoard failed ({ok!r}); no board written to {staging}"
            )
        os.replace(staging, path)
        return {
            "footprints": len(self.footprints),
            "tracks": sum(1 for it in self.board.GetTracks()),
            "nets": len(self.nets),
            "outline": [round(v, 2) for v in self.content],
        }


def main(argv: list[str]) -> int:
    grid_override = os.environ.get("KICAD_PCB_AGENT_GRID_MM", "").strip()
    if grid_override:
        # Diagnostic/quality knob: finer grids can squeeze through 0.5 mm
        # pitch connector fields at the cost of search time.
        GridRouter.CELL = float(grid_override)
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
    stitched = board.stitch_open_ends()
    ground_vias = board.ground_vias()
    moved_vias = board.nudge_vias_clear()
    board.add_ground_zone()
    board.refill_zones()
    stats = board.save(Path(argv[2]))
    stats["routed_legs"] = routed
    stats["unrouted_legs"] = failed
    stats["ground_vias"] = ground_vias
    stats["moved_vias"] = moved_vias
    stats["stitched_ends"] = stitched
    stats["zones"] = len(board.board.Zones())
    stats["intent_failures"] = board.intent_failures
    stats["board_mm"] = [
        round(board.content[2] - board.content[0], 1),
        round(board.content[3] - board.content[1], 1),
    ]
    stats["mechanical"] = sorted(board.mechanical)
    stats["unrouted"] = list(board.unrouted)
    stats["mechanical_counts"] = {
        "mounting_holes": sum(1 for ref in board.mechanical if ref.startswith("H")),
        "fiducials": sum(1 for ref in board.mechanical if ref.startswith("FID")),
        "requested_holes": int(board.spec.mounting_holes),
        "requested_fiducials": int(board.spec.fiducials),
    }
    stats["fp_keepouts"] = len(board.fp_keepouts)
    print(json.dumps(stats))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

# slot: router patch marker
