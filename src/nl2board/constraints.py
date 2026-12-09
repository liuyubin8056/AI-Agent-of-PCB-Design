"""Constraint-graph legalisation and board outlining for the PCB stage.

This module is the geometric brain of the PCB pipeline.  It is pure Python on
purpose: no ``pcbnew`` import, no filesystem, no randomness.  The same call must
produce the same placement on every machine, because the generated board is
committed together with its plan and reviewed by a human.

Conventions
-----------
* All coordinates are millimetres in KiCad's board frame (y grows downwards).
* A placement value ``(cx, cy, rot)`` is the centre of the footprint's
  axis-aligned bounding box, not its origin.  The builder converts to a
  footprint origin because library footprints are rarely origin-centred.
* Rotations are 0 or 90 degrees only.  Right angles keep the bounding boxes
  exact, which is what the overlap tests rely on.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Sequence

from .board_contract import BoardSpec

#: Items smaller than this are clamped; a zero-sized item cannot be packed.
MIN_SIZE_MM = 0.5

#: Spacing between parts is relaxed step by step until the board area fits.
_GAP_SCHEDULE: tuple[float, ...] = (4.0, 3.0, 2.0, 1.5, 1.0, 0.7, 0.5)

#: Coarse search step around a cluster seed, in mm.
_GRID_STEP_MM = 2.0

#: Keep-out regions are hard obstacles with their own small safety gap.
_KEEP_OUT_GAP_MM = 0.5

#: Recognised edge sides for connectors, antennas and other edge-bound parts.
_EDGE_SIDES = ("left", "right", "top", "bottom")


# --------------------------------------------------------------------------- data
@dataclass
class PlacementItem:
    """One part to place.

    ``fixed`` is ``(x, y, rot)`` with ``(x, y)`` the *bounding-box centre* the
    caller already resolved from the footprint origin (see the builder).
    ``edge`` is one of ``left/right/top/bottom``; such parts are attached to
    the outline after the interior has been packed, which keeps connectors and
    antennas on the board edge without a row-style layout.
    """

    ref: str
    w: float
    h: float
    group: str = ""
    fixed: tuple[float, float, int] | None = None
    edge: str = ""
    nets: list[str] = field(default_factory=list)


@dataclass
class _Box:
    """Internal axis-aligned box with its centre and rotation."""

    ref: str
    cx: float
    cy: float
    w: float
    h: float
    rot: int = 0

    @property
    def x0(self) -> float:
        return self.cx - self.w / 2.0

    @property
    def x1(self) -> float:
        return self.cx + self.w / 2.0

    @property
    def y0(self) -> float:
        return self.cy - self.h / 2.0

    @property
    def y1(self) -> float:
        return self.cy + self.h / 2.0


@dataclass
class _Member:
    """A :class:`PlacementItem` with its rotation already resolved."""

    item: PlacementItem
    rot: int
    w: float
    h: float


# ------------------------------------------------------------------------ helpers
def _margin(spec: BoardSpec) -> float:
    """Minimum distance from a part to the outline."""
    return max(float(spec.edge_clearance_mm), 0.3)


def _overlap(a: _Box, b: _Box, gap: float) -> bool:
    """True when two boxes are closer than ``gap`` on both axes."""
    return (
        abs(a.cx - b.cx) * 2.0 < a.w + b.w + 2.0 * gap
        and abs(a.cy - b.cy) * 2.0 < a.h + b.h + 2.0 * gap
    )


def _overlap_rect(box: _Box, rect: tuple[float, float, float, float], gap: float) -> bool:
    """True when ``box`` intrudes into ``rect`` (``x0, y0, x1, y1``)."""
    return (
        box.x0 < rect[2] + gap
        and box.x1 > rect[0] - gap
        and box.y0 < rect[3] + gap
        and box.y1 > rect[1] - gap
    )


def _rect_near(
    rect: tuple[float, float, float, float],
    box: tuple[float, float, float, float],
    distance: float,
) -> bool:
    """True when ``rect`` is within ``distance`` of ``box``."""
    return not (
        rect[0] > box[2] + distance
        or rect[2] < box[0] - distance
        or rect[1] > box[3] + distance
        or rect[3] < box[1] - distance
    )


def _norm_keepouts(raw: Iterable | None) -> list[tuple[float, float, float, float]]:
    """Normalise dicts / 4-tuples to ``(x0, y0, x1, y1)`` rectangles."""
    rects: list[tuple[float, float, float, float]] = []
    for entry in raw or ():
        if isinstance(entry, dict):
            try:
                x = float(entry.get("x", 0.0))
                y = float(entry.get("y", 0.0))
                w = float(entry.get("w", 0.0))
                h = float(entry.get("h", 0.0))
            except (TypeError, ValueError):
                continue
        elif isinstance(entry, (tuple, list)) and len(entry) >= 4:
            try:
                x, y, x1, y1 = (float(entry[0]), float(entry[1]), float(entry[2]), float(entry[3]))
            except (TypeError, ValueError):
                continue
            w, h = x1 - x, y1 - y
        else:
            continue
        if w > 0 and h > 0:
            rects.append((x, y, x + w, y + h))
    return rects


def _resolve_members(items: Sequence[PlacementItem]) -> list[_Member]:
    """Clamp sizes and resolve the footprint rotation for every item."""
    members: list[_Member] = []
    for item in items:
        w = max(float(item.w or 0.0), MIN_SIZE_MM)
        h = max(float(item.h or 0.0), MIN_SIZE_MM)
        rot = 0
        fixed = item.fixed
        if isinstance(fixed, (tuple, list)) and len(fixed) >= 3:
            try:
                rot = int(round(float(fixed[2]))) % 360
            except (TypeError, ValueError):
                rot = 0
        elif item.edge in ("left", "right") and w > h:
            rot = 90
        if rot % 180 == 90:
            w, h = h, w
        members.append(_Member(item, rot, w, h))
    return members


def _build_adjacency(
    items: Sequence[PlacementItem],
    net_adjacency: Mapping[str, Iterable[str]] | None,
    near_pairs: Iterable[Sequence] | None,
) -> dict[str, dict[str, float]]:
    """Symmetric weighted adjacency: shared nets (1.0), explicit near (2.5)."""
    adjacency: dict[str, dict[str, float]] = {}
    refs = {item.ref for item in items}

    def link(a: str, b: str, weight: float) -> None:
        if a == b or a not in refs or b not in refs:
            return
        bucket = adjacency.setdefault(a, {})
        bucket[b] = max(bucket.get(b, 0.0), weight)
        bucket = adjacency.setdefault(b, {})
        bucket[a] = max(bucket.get(a, 0.0), weight)

    for ref, neighbours in (net_adjacency or {}).items():
        for other in neighbours or ():
            link(str(ref), str(other), 1.0)
    for pair in near_pairs or ():
        if isinstance(pair, (tuple, list)) and len(pair) >= 2:
            link(str(pair[0]), str(pair[1]), 2.5)
    return adjacency


def _chain_order(refs: Sequence[str], adjacency: Mapping[str, Mapping[str, float]]) -> list[str]:
    """Greedy net-adjacency order, so a functional block packs contiguously."""
    remaining = set(refs)
    if not remaining:
        return []
    seed = min(remaining, key=lambda ref: (-len(adjacency.get(ref, {})), ref))
    order: list[str] = []
    queue = [seed]
    seen = {seed}
    while queue:
        current = queue.pop(0)
        order.append(current)
        for neighbour in sorted(
            adjacency.get(current, {}), key=lambda ref: (-adjacency[current][ref], ref)
        ):
            if neighbour in remaining and neighbour not in seen:
                seen.add(neighbour)
                queue.append(neighbour)
    order.extend(sorted(remaining - set(order)))
    return order


def _line_offsets(step: float) -> Iterable[float]:
    """Yield 0, +step, -step, +2step, ... up to 60 mm."""
    step = max(float(step), 1.0)
    yield 0.0
    index = 1
    while index * step <= 60.0:
        yield index * step
        yield -index * step
        index += 1


def _candidate_points(
    placed: Iterable[_Box], seed: tuple[float, float], w: float, h: float, gap: float
) -> list[tuple[float, float]]:
    """Candidate centres adjacent to already placed boxes plus a seed grid."""
    points: dict[tuple[float, float], None] = {}

    def add(x: float, y: float) -> None:
        points[(round(x, 3), round(y, 3))] = None

    for box in placed:
        dx = (box.w + w) / 2.0 + gap
        dy = (box.h + h) / 2.0 + gap
        add(box.cx + dx, box.cy)
        add(box.cx - dx, box.cy)
        add(box.cx, box.cy + dy)
        add(box.cx, box.cy - dy)
        add(box.cx + dx, box.cy + dy)
        add(box.cx + dx, box.cy - dy)
        add(box.cx - dx, box.cy + dy)
        add(box.cx - dx, box.cy - dy)
    for ix in range(-8, 9):
        for iy in range(-8, 9):
            add(seed[0] + ix * _GRID_STEP_MM, seed[1] + iy * _GRID_STEP_MM)
    result = list(points)
    result.sort(
        key=lambda point: (
            round(math.hypot(point[0] - seed[0], point[1] - seed[1]), 6),
            point[0],
            point[1],
        )
    )
    return result


def _fits(
    member: _Member,
    cx: float,
    cy: float,
    placed: Mapping[str, _Box],
    keepouts: Sequence[tuple[float, float, float, float]],
    gap: float,
) -> bool:
    """True when the box can be placed without overlaps or keep-out hits."""
    box = _Box(member.item.ref, cx, cy, member.w, member.h, member.rot)
    for other in placed.values():
        if _overlap(box, other, gap):
            return False
    for rect in keepouts:
        if _overlap_rect(box, rect, _KEEP_OUT_GAP_MM):
            return False
    return True


def _growth(placed: Iterable[_Box], cx: float, cy: float, w: float, h: float) -> float:
    """Growth of the placement's bounding-box area if the box is added."""
    boxes = list(placed)
    if not boxes:
        return w * h
    x0 = min([box.x0 for box in boxes] + [cx - w / 2.0])
    x1 = max([box.x1 for box in boxes] + [cx + w / 2.0])
    y0 = min([box.y0 for box in boxes] + [cy - h / 2.0])
    y1 = max([box.y1 for box in boxes] + [cy + h / 2.0])
    return max(0.0, (x1 - x0) * (y1 - y0))


def _ring_points(seed: tuple[float, float], radius: int) -> list[tuple[float, float]]:
    """Perimeter points of a square ring, used by the emergency fallback."""
    sx, sy = seed
    if radius == 0:
        return [(sx, sy)]
    points: list[tuple[float, float]] = []
    for offset in range(-radius, radius + 1):
        points.append((sx + offset, sy - radius))
        points.append((sx + offset, sy + radius))
    for offset in range(-radius + 1, radius):
        points.append((sx - radius, sy + offset))
        points.append((sx + radius, sy + offset))
    return points


def _best_candidate(
    member: _Member,
    seed: tuple[float, float],
    placed: Mapping[str, _Box],
    keepouts: Sequence[tuple[float, float, float, float]],
    gap: float,
    spec: BoardSpec,
    adjacency: Mapping[str, Mapping[str, float]],
) -> _Box:
    """Pick the cheapest valid candidate; always returns a box."""
    ref = member.item.ref
    best_key: tuple | None = None
    best_box: _Box | None = None
    for cx, cy in _candidate_points(placed.values(), seed, member.w, member.h, gap):
        if not _fits(member, cx, cy, placed, keepouts, gap):
            continue
        score = math.hypot(cx - seed[0], cy - seed[1])
        for neighbour, weight in adjacency.get(ref, {}).items():
            other = placed.get(neighbour)
            if other is not None:
                score += 0.8 * min(math.hypot(cx - other.cx, cy - other.cy), 20.0)
        score += 0.02 * _growth(placed.values(), cx, cy, member.w, member.h)
        margin = _margin(spec)
        if spec.width_mm > 0:
            inside = (
                cx - member.w / 2.0 >= margin - 1e-9
                and cx + member.w / 2.0 <= spec.width_mm - margin + 1e-9
                and cy - member.h / 2.0 >= margin - 1e-9
                and cy + member.h / 2.0 <= spec.height_mm - margin + 1e-9
            )
            if not inside:
                # Prefer candidates inside an explicitly sized board, but do not
                # hard-fail when the requested outline is too small.
                score += 500.0
        key = (round(score, 6), round(cx, 3), round(cy, 3))
        if best_key is None or key < best_key:
            best_key = key
            best_box = _Box(ref, cx, cy, member.w, member.h, member.rot)
    if best_box is not None:
        return best_box

    # Fallback: square spiral with 1 mm resolution.  Terminates for sane sizes.
    for radius in range(0, 121):
        for cx, cy in _ring_points(seed, radius):
            if _fits(member, cx, cy, placed, keepouts, gap):
                return _Box(ref, cx, cy, member.w, member.h, member.rot)
    right = max((box.x1 for box in placed.values()), default=0.0)
    return _Box(ref, right + gap + member.w / 2.0, seed[1], member.w, member.h, member.rot)


def _seed_for(
    member: _Member,
    cluster: str,
    placed: Mapping[str, _Box],
    cluster_of: Mapping[str, str],
    adjacency: Mapping[str, Mapping[str, float]],
    margin: float,
    gap: float,
) -> tuple[float, float]:
    """Seed point for a cluster: its own parts, then net-linked parts."""
    same = [box for box in placed.values() if cluster_of.get(box.ref) == cluster]
    if same:
        return (
            sum(box.cx for box in same) / len(same),
            sum(box.cy for box in same) / len(same),
        )
    linked = [
        (adjacency[member.item.ref][neighbour], placed[neighbour])
        for neighbour in adjacency.get(member.item.ref, {})
        if neighbour in placed
    ]
    if linked:
        total = sum(weight for weight, _ in linked)
        return (
            sum(weight * box.cx for weight, box in linked) / total,
            sum(weight * box.cy for weight, box in linked) / total,
        )
    if placed:
        right = max(box.x1 for box in placed.values())
        return (
            right + gap + member.w / 2.0,
            sum(box.cy for box in placed.values()) / len(placed),
        )
    return (margin + member.w / 2.0, margin + member.h / 2.0)


def _place_edge(
    member: _Member,
    side: str,
    placed: Mapping[str, _Box],
    keepouts: Sequence[tuple[float, float, float, float]],
    gap: float,
    spec: BoardSpec,
    adjacency: Mapping[str, Mapping[str, float]],
    margin: float,
    warnings: list[str],
) -> _Box:
    """Attach an edge part flush to the current content edge."""
    ref = member.item.ref
    w, h = member.w, member.h
    boxes = list(placed.values())
    if boxes:
        x0 = min(box.x0 for box in boxes)
        x1 = max(box.x1 for box in boxes)
        y0 = min(box.y0 for box in boxes)
        y1 = max(box.y1 for box in boxes)
    else:
        x0 = y0 = margin
        x1, y1 = margin + w, margin + h
    linked = [
        placed[neighbour]
        for neighbour in adjacency.get(ref, {})
        if neighbour in placed
    ]
    if side in ("left", "right"):
        target = sum(box.cy for box in linked) / len(linked) if linked else (y0 + y1) / 2.0
        cx = x0 + w / 2.0 if side == "left" else x1 - w / 2.0
        for offset in _line_offsets(max(h, 2.0)):
            cy = target + offset
            if _fits(member, cx, cy, placed, keepouts, gap):
                return _Box(ref, cx, cy, w, h, member.rot)
    else:
        target = sum(box.cx for box in linked) / len(linked) if linked else (x0 + x1) / 2.0
        cy = y0 + h / 2.0 if side == "top" else y1 - h / 2.0
        for offset in _line_offsets(max(w, 2.0)):
            cx = target + offset
            if _fits(member, cx, cy, placed, keepouts, gap):
                return _Box(ref, cx, cy, w, h, member.rot)
    warnings.append(
        f"edge item {ref} could not be attached to {side}; placed inside the board"
    )
    seed = (x0 + w / 2.0, (y0 + y1) / 2.0) if side in ("left", "right") else (
        (x0 + x1) / 2.0,
        y0 + h / 2.0,
    )
    return _best_candidate(member, seed, placed, keepouts, gap, spec, adjacency)


def _pack(
    members: Sequence[_Member],
    spec: BoardSpec,
    adjacency: Mapping[str, Mapping[str, float]],
    keepouts: Sequence[tuple[float, float, float, float]],
    gap: float,
    warnings: list[str],
) -> dict[str, tuple[float, float, int]]:
    """Pack all members with a fixed inter-part gap; deterministic."""
    margin = _margin(spec)
    cluster_of = {
        member.item.ref: (member.item.group.strip() or "main") for member in members
    }
    by_ref = {member.item.ref: member for member in members}
    placed: dict[str, _Box] = {}

    # Fixed parts are immovable obstacles for everything else.
    for member in members:
        fixed = member.item.fixed
        if not isinstance(fixed, (tuple, list)) or len(fixed) < 2:
            continue
        try:
            cx = float(fixed[0])
            cy = float(fixed[1])
        except (TypeError, ValueError):
            continue
        placed[member.item.ref] = _Box(
            member.item.ref, cx, cy, member.w, member.h, member.rot
        )

    # Clusters: biggest functional block first, ties broken by name.
    clusters: list[tuple[str, float, list[str]]] = []
    for name in sorted({cluster_of[member.item.ref] for member in members}):
        refs = [
            member.item.ref
            for member in members
            if cluster_of[member.item.ref] == name and member.item.ref not in placed
        ]
        if not refs:
            continue
        area = sum(by_ref[ref].w * by_ref[ref].h for ref in refs)
        clusters.append((name, area, _chain_order(refs, adjacency)))
    clusters.sort(key=lambda entry: (-entry[1], entry[0]))

    edge_members: list[_Member] = []
    for name, _area, refs in clusters:
        for ref in refs:
            member = by_ref[ref]
            if member.item.edge in _EDGE_SIDES:
                edge_members.append(member)
                continue
            seed = _seed_for(member, name, placed, cluster_of, adjacency, margin, gap)
            placed[ref] = _best_candidate(
                member, seed, placed, keepouts, gap, spec, adjacency
            )

    # Edge-bound parts are attached last, so they see the final content edge.
    for member in edge_members:
        side = member.item.edge
        placed[member.item.ref] = _place_edge(
            member, side, placed, keepouts, gap, spec, adjacency, margin, warnings
        )

    return {
        ref: (round(box.cx, 2), round(box.cy, 2), box.rot)
        for ref, box in placed.items()
    }


# ------------------------------------------------------------------- board frame
def _frame_of_boxes(
    boxes: Sequence[_Box],
    keepout_rects: Sequence[tuple[float, float, float, float]],
    spec: BoardSpec,
) -> tuple[float, float, int, int]:
    """Outline ``(x0, y0, width, height)`` with integer width/height.

    Keep-outs are included only when they are close to the populated area, so a
    stray keep-out far away cannot blow up the board.
    """
    margin = _margin(spec)
    if boxes:
        x0 = min(box.x0 for box in boxes)
        x1 = max(box.x1 for box in boxes)
        y0 = min(box.y0 for box in boxes)
        y1 = max(box.y1 for box in boxes)
    else:
        x0 = y0 = 0.0
        x1 = max(1.0, float(spec.width_mm or 20.0))
        y1 = max(1.0, float(spec.height_mm or 20.0))
    content = (x0, y0, x1, y1)
    for rect in keepout_rects:
        if _rect_near(rect, content, 5.0):
            x0 = min(x0, rect[0])
            y0 = min(y0, rect[1])
            x1 = max(x1, rect[2])
            y1 = max(y1, rect[3])
    x0 -= margin
    y0 -= margin
    x1 += margin
    y1 += margin
    width = max(1, int(math.ceil(x1 - x0)))
    height = max(1, int(math.ceil(y1 - y0)))
    if spec.width_mm > 0 and spec.height_mm > 0:
        width = max(width, int(math.ceil(spec.width_mm)))
        height = max(height, int(math.ceil(spec.height_mm)))
    return x0, y0, width, height


def _frame_for(
    positions: Mapping[str, tuple[float, float]],
    sizes: Mapping[str, tuple[float, float]],
    spec: BoardSpec,
) -> tuple[float, float, int, int]:
    """Frame of a placement, including keep-outs and the edge margin."""
    boxes = [
        _Box(ref, float(value[0]), float(value[1]), sizes[ref][0], sizes[ref][1])
        for ref, value in positions.items()
    ]
    return _frame_of_boxes(boxes, spec.keepout_rects(), spec)


def _outline_dict(
    frame: tuple[float, float, int, int],
    positions: Mapping[str, tuple[float, float]] | None = None,
) -> dict:
    """Serialise a frame; ``positions`` is present only after a re-pack."""
    x0, y0, width, height = frame
    outline = {
        "x0": round(x0, 3),
        "y0": round(y0, 3),
        "x1": round(x0 + width, 3),
        "y1": round(y0 + height, 3),
        "width_mm": int(width),
        "height_mm": int(height),
        "area_mm2": int(width) * int(height),
    }
    if positions is not None:
        outline["positions"] = {
            ref: (round(cx, 2), round(cy, 2)) for ref, (cx, cy) in positions.items()
        }
    return outline


def _width_targets(movers: Sequence[_Box], gap: float) -> list[int]:
    """Candidate shelf widths, from tight to roomy, for the compression pass."""
    if not movers:
        return [10]
    widest = max(box.w for box in movers)
    total = sum((box.w + gap) * (box.h + gap) for box in movers)
    base = max(widest, math.sqrt(total))
    widths = {
        int(math.ceil(max(widest, base * factor)))
        for factor in (0.75, 0.85, 0.95, 1.0, 1.1, 1.25, 1.45, 1.7, 2.0)
    }
    return sorted(widths)


def _shelf_pack(
    movers: Sequence[_Box],
    fixed: Sequence[_Box],
    keepouts: Sequence[tuple[float, float, float, float]],
    gap: float,
    width: int,
) -> list[_Box] | None:
    """Row packing used only to squeeze an oversized board."""
    if not movers:
        return []
    base_x = min((box.x0 for box in fixed), default=0.0)
    base_y = max((box.y1 for box in fixed), default=0.0) + gap if fixed else 0.0
    obstacles = list(fixed)
    order = sorted(
        movers, key=lambda box: (-max(box.w, box.h), -min(box.w, box.h), box.ref)
    )
    cursor_x, cursor_y, row_h = base_x, base_y, 0.0
    packed: list[_Box] = []
    for box in order:
        candidate: _Box | None = None
        attempts = 0
        while attempts < 2000:
            attempts += 1
            if cursor_x > base_x and cursor_x + box.w > base_x + width + 1e-9:
                cursor_x = base_x
                cursor_y += row_h + gap
                row_h = 0.0
            trial = _Box(box.ref, cursor_x + box.w / 2.0, cursor_y + box.h / 2.0, box.w, box.h, box.rot)
            blocked = any(_overlap(trial, other, gap) for other in packed + obstacles)
            blocked = blocked or any(
                _overlap_rect(trial, rect, _KEEP_OUT_GAP_MM) for rect in keepouts
            )
            if not blocked:
                candidate = trial
                break
            cursor_x += 1.0
        if candidate is None:
            return None
        packed.append(candidate)
        cursor_x += box.w + gap
        row_h = max(row_h, box.h)
    return packed


# ---------------------------------------------------------------------- public API
def _enforce_near(
    positions: dict[str, tuple[float, float, int]],
    sizes: Mapping[str, tuple[float, float]],
    near_pairs: Iterable[Sequence] | None,
    fixed: set[str],
    frame: tuple[float, float, float, float],
    keepouts: Sequence[tuple[float, float, float, float]],
    warnings: list[str],
) -> None:
    """Pull explicitly-near parts within their maximum distance.

    The packing adjacency only *attracts* neighbours; a ``near`` intent is a
    hard maximum, so a 100 nF that ends up 40 mm from its pin must be reported.
    We move the cheaper endpoint a bounded distance, refuse a move that
    collides with another part/keep-out/frame, and record a warning when no
    legal position is reachable.
    """
    for pair in near_pairs or ():
        if not isinstance(pair, (tuple, list)) or len(pair) < 3:
            continue
        a, b = str(pair[0]), str(pair[1])
        try:
            limit = float(pair[2])
        except (TypeError, ValueError):
            continue
        if a not in positions or b not in positions or limit <= 0:
            continue
        ax, ay, _ = positions[a]
        bx, by, _ = positions[b]
        dx, dy = bx - ax, by - ay
        dist = (dx * dx + dy * dy) ** 0.5
        if dist <= limit + 1e-6:
            continue
        ux, uy = (dx / dist, dy / dist) if dist > 1e-9 else (1.0, 0.0)
        target = max(0.0, limit - 0.1)

        def box_of(ref: str, x: float, y: float):
            w, h = sizes.get(ref, (1.0, 1.0))
            return _Box(ref, x, y, w, h, 0)

        def legal(ref: str, x: float, y: float) -> bool:
            trial = box_of(ref, x, y)
            if not (
                frame[0] + trial.w / 2 <= x <= frame[2] - trial.w / 2
                and frame[1] + trial.h / 2 <= y <= frame[3] - trial.h / 2
            ):
                return False
            for other, (ox, oy, _) in positions.items():
                if other == ref:
                    continue
                if _overlap(trial, box_of(other, ox, oy), 0.3):
                    return False
            return not any(_overlap_rect(trial, rect, 0.3) for rect in keepouts)

        moved = False
        for ref, anchor in ((b, (ax, ay)), (a, (bx, by))):
            if ref in fixed:
                continue
            sx, sy = anchor
            tx, ty = sx + ux * target, sy + uy * target
            if ref == a:
                tx, ty = sx - ux * target, sy - uy * target
            if legal(ref, tx, ty):
                positions[ref] = (tx, ty, positions[ref][2])
                moved = True
                break
        if not moved:
            warnings.append(
                f"near constraint {a}<->{b}<={limit:g}mm cannot be met "
                f"(current {dist:.1f}mm)"
            )


def legalize(
    items: Iterable[PlacementItem],
    spec: BoardSpec,
    net_adjacency: Mapping[str, Iterable[str]] | None = None,
    keepouts: Iterable | None = None,
    *,
    near_pairs: Iterable[Sequence] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, tuple[float, float, int]]:
    """Place every item deterministically and return ``ref -> (cx, cy, rot)``.

    The search is constraint-graph based: parts are grouped by functional block
    (``group``) and packed along shared nets, with fixed parts as immovable
    anchors, keep-outs as hard obstacles and edge parts attached to the outline
    at the end.  If the resulting frame exceeds ``spec.max_area_mm2`` the
    inter-part gap is relaxed step by step (5 mm down to 0.5 mm) and the whole
    placement is re-run; the last attempt wins when the board simply cannot be
    small enough.
    """
    warn = warnings if warnings is not None else []
    if not isinstance(spec, BoardSpec):
        spec = BoardSpec.from_dict(spec)
    clean: list[PlacementItem] = []
    seen: set[str] = set()
    for item in items or ():
        ref = str(getattr(item, "ref", "") or "")
        if not ref or ref in seen:
            continue
        seen.add(ref)
        clean.append(item)
    if not clean:
        return {}

    members = _resolve_members(clean)
    sizes = {member.item.ref: (member.w, member.h) for member in members}
    adjacency = _build_adjacency(clean, net_adjacency, near_pairs)
    keepout_rects = list(spec.keepout_rects()) + _norm_keepouts(keepouts)

    positions: dict[str, tuple[float, float, int]] = {}
    for gap in _GAP_SCHEDULE:
        positions = _pack(members, spec, adjacency, keepout_rects, gap, warn)
        _x0, _y0, width, height = _frame_for(positions, sizes, spec)
        if width * height <= spec.max_area_mm2 + 1e-6:
            _enforce_near(
                positions, sizes, near_pairs, _fixed_refs(members),
                (_x0, _y0, _x0 + width, _y0 + height), keepout_rects, warn,
            )
            return positions
    # Still too large: let the outline pass re-pack with tighter gaps.
    outline = board_outline(positions, sizes, spec, locked=_fixed_refs(members))
    packed = outline.get("positions")
    if isinstance(packed, dict):
        positions = {
            ref: (float(packed[ref][0]), float(packed[ref][1]), positions[ref][2])
            for ref in positions
            if ref in packed
        }
    warn.append(
        "board area exceeds max_area_mm2; outline compressed to "
        f"{outline.get('area_mm2', 0)} mm^2 (limit {spec.max_area_mm2:g})"
    )
    _x0, _y0, width, height = _frame_for(positions, sizes, spec)
    _enforce_near(
        positions, sizes, near_pairs, _fixed_refs(members),
        (_x0, _y0, _x0 + width, _y0 + height), keepout_rects, warn,
    )
    return positions


def board_outline(
    positions: Mapping[str, tuple[float, float]],
    sizes: Mapping[str, tuple[float, float]],
    spec: BoardSpec,
    *,
    locked: Iterable[str] | None = None,
) -> dict:
    """Return the board frame for ``positions``.

    Keys: ``x0, y0, x1, y1, width_mm, height_mm, area_mm2``.  Width and height
    are integers (1 mm grid).  When the frame exceeds ``spec.max_area_mm2`` the
    interior is re-packed with shrinking gaps; in that case the result also
    carries ``positions`` (``ref -> (cx, cy)``) and the caller **must** apply
    them, because the outline alone no longer matches the input coordinates.
    ``locked`` refs stay where they are during the re-pack.
    """
    if not isinstance(spec, BoardSpec):
        spec = BoardSpec.from_dict(spec)
    keepout_rects = spec.keepout_rects()
    boxes = [
        _Box(ref, float(value[0]), float(value[1]), sizes[ref][0], sizes[ref][1])
        for ref, value in positions.items()
    ]
    frame = _frame_of_boxes(boxes, keepout_rects, spec)
    if frame[2] * frame[3] <= spec.max_area_mm2 + 1e-6:
        return _outline_dict(frame)

    locked_refs = set(locked or ())
    fixed = [box for box in boxes if box.ref in locked_refs]
    movers = [box for box in boxes if box.ref not in locked_refs]
    best: tuple[int, dict] | None = None
    for gap in (1.2, 0.9, 0.6, 0.4, 0.25):
        for width in _width_targets(movers, gap):
            packed = _shelf_pack(movers, fixed, keepout_rects, gap, width)
            if packed is None:
                continue
            fx0, fy0, fw, fh = _frame_of_boxes(packed + fixed, keepout_rects, spec)
            area = fw * fh
            moved = {box.ref: (box.cx, box.cy) for box in packed}
            result = {
                **_outline_dict((fx0, fy0, fw, fh), moved),
            }
            if best is None or area < best[0]:
                best = (area, result)
            if area <= spec.max_area_mm2 + 1e-6:
                return result
    if best is not None:
        return best[1]
    return _outline_dict(frame)


def _fixed_refs(members: Sequence[_Member]) -> set[str]:
    """Refs pinned by an explicit fixed intent."""
    return {
        member.item.ref
        for member in members
        if isinstance(member.item.fixed, (tuple, list)) and len(member.item.fixed) >= 2
    }


def mounting_holes(
    spec: BoardSpec,
    outline: Mapping[str, float],
    obstacles: Iterable[Sequence[float]] | None = None,
) -> list[dict]:
    """Nominal mounting-hole centres, nudged away from components.

    ``outline`` is the dict returned by :func:`board_outline`; ``obstacles`` are
    ``(x0, y0, x1, y1)`` boxes (component bodies).  A hole that would collide
    with a body is shifted along the board edge in 1 mm steps, which keeps the
    mechanical intent (corners) while never overlapping a part.
    """
    count = int(spec.mounting_holes)
    if count <= 0:
        return []
    x0 = float(outline["x0"])
    y0 = float(outline["y0"])
    x1 = float(outline["x1"])
    y1 = float(outline["y1"])
    offset = max(float(spec.mounting_hole_offset_mm), spec.mounting_hole_mm / 2.0 + 0.5)
    radius = float(spec.mounting_hole_mm) / 2.0
    boxes = _norm_boxes(obstacles)
    holes: list[dict] = []
    for index, (cx, cy) in enumerate(
        _corner_points(count, x0, y0, x1, y1, offset)
    ):
        placed = _free_point(
            cx,
            cy,
            radius,
            (x0, y0, x1, y1),
            boxes,
            max(float(spec.edge_clearance_mm), 0.3),
        )
        if placed is None:
            continue
        holes.append(
            {
                "ref": f"H{index + 1}",
                "x": round(placed[0], 2),
                "y": round(placed[1], 2),
                "d_mm": float(spec.mounting_hole_mm),
            }
        )
    return holes


def fiducials(
    spec: BoardSpec,
    outline: Mapping[str, float],
    obstacles: Iterable[Sequence[float]] | None = None,
) -> list[dict]:
    """Fiducial centres (three by default) at the board corners."""
    count = int(spec.fiducials)
    if count <= 0:
        return []
    x0 = float(outline["x0"])
    y0 = float(outline["y0"])
    x1 = float(outline["x1"])
    y1 = float(outline["y1"])
    offset = max(2.0, float(spec.fiducial_mm) * 1.5)
    radius = float(spec.fiducial_mm) / 2.0
    boxes = _norm_boxes(obstacles)
    marks: list[dict] = []
    for index, (cx, cy) in enumerate(_corner_points(count, x0, y0, x1, y1, offset)):
        placed = _free_point(
            cx,
            cy,
            radius,
            (x0, y0, x1, y1),
            boxes,
            max(float(spec.edge_clearance_mm), 0.3),
        )
        if placed is None:
            continue
        marks.append(
            {
                "ref": f"FID{index + 1}",
                "x": round(placed[0], 2),
                "y": round(placed[1], 2),
                "d_mm": float(spec.fiducial_mm),
            }
        )
    return marks


def _norm_boxes(raw: Iterable | None) -> list[tuple[float, float, float, float]]:
    """Normalise ``(x0, y0, x1, y1)`` obstacle boxes."""
    boxes: list[tuple[float, float, float, float]] = []
    for entry in raw or ():
        if isinstance(entry, (tuple, list)) and len(entry) >= 4:
            try:
                x0, y0, x1, y1 = (float(entry[0]), float(entry[1]), float(entry[2]), float(entry[3]))
            except (TypeError, ValueError):
                continue
            if x1 > x0 and y1 > y0:
                boxes.append((x0, y0, x1, y1))
    return boxes


def _corner_points(
    count: int, x0: float, y0: float, x1: float, y1: float, offset: float
) -> list[tuple[float, float]]:
    """Deterministic mounting-hole / fiducial layout for 1..8 points."""
    corners = [
        (x0 + offset, y0 + offset),
        (x1 - offset, y0 + offset),
        (x1 - offset, y1 - offset),
        (x0 + offset, y1 - offset),
    ]
    if count == 1:
        return [((x0 + x1) / 2.0, (y0 + y1) / 2.0)]
    if count == 2:
        return [(x0 + offset, (y0 + y1) / 2.0), (x1 - offset, (y0 + y1) / 2.0)]
    if count <= 4:
        return corners[:count]
    edges = [
        ((x0 + x1) / 2.0, y0 + offset),
        (x1 - offset, (y0 + y1) / 2.0),
        ((x0 + x1) / 2.0, y1 - offset),
        (x0 + offset, (y0 + y1) / 2.0),
    ]
    return (corners + edges)[:count]


def _free_point(
    cx: float,
    cy: float,
    radius: float,
    frame: tuple[float, float, float, float],
    obstacles: Sequence[tuple[float, float, float, float]],
    clearance: float,
) -> tuple[float, float] | None:
    """Nearest collision-free point to ``(cx, cy)`` inside ``frame``.

    Mechanical features are not near the components that must avoid them; a
    24 mm corner neighbourhood is too small once a connector occupies the
    corner, so search the whole usable outline on a 0.5 mm lattice and take the
    closest legal point.  This is O(board area) once per hole/fiducial, which is
    negligible next to routing.
    """
    x0, y0, x1, y1 = frame
    lo_x = x0 + clearance + radius
    hi_x = x1 - clearance - radius
    lo_y = y0 + clearance + radius
    hi_y = y1 - clearance - radius
    if hi_x < lo_x or hi_y < lo_y:
        return None
    candidates: list[tuple[float, float, float]] = []
    y = lo_y
    while y <= hi_y + 1e-9:
        x = lo_x
        while x <= hi_x + 1e-9:
            candidates.append((round((x - cx) ** 2 + (y - cy) ** 2, 6), x, y))
            x += 0.5
        y += 0.5
    candidates.sort()
    for _dist, px, py in candidates:
        blocked = False
        for bx0, by0, bx1, by1 in obstacles:
            if (
                px + radius > bx0
                and px - radius < bx1
                and py + radius > by0
                and py - radius < by1
            ):
                blocked = True
                break
        if not blocked:
            return (px, py)
    return None


__all__ = [
    "PlacementItem",
    "board_outline",
    "fiducials",
    "legalize",
    "mounting_holes",
]
