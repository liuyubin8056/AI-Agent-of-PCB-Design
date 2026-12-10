"""Deterministic geometry metrics for generated schematics.

The visual reviewer is a language model, so its verdicts drift between runs.
These metrics are deterministic: they turn "looks messy" into numbers we can
regress against while iterating on layout/routing.

Usage::

    PYTHONPATH=src python experiments/metrics.py <schematic.kicad_sch> [design.json]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from kicad_pcb_agent import sexpr  # noqa: E402


def _wires(root):
    out = []
    for node in root:
        if isinstance(node, list) and node and node[0] == "wire":
            pts_node = sexpr.find(node, "pts")
            pts = sexpr.find_all(pts_node, "xy") if pts_node else sexpr.find_all(node, "xy")
            xy = [(round(float(p[1]), 2), round(float(p[2]), 2)) for p in pts]
            if len(xy) >= 2:
                out.append((xy[0], xy[1]))
    return out


def _rects(root):
    out = []
    for node in root:
        if isinstance(node, list) and node and node[0] == "rectangle":
            start = sexpr.find(node, "start")
            end = sexpr.find(node, "end")
            if start and end:
                out.append(
                    (
                        min(float(start[1]), float(end[1])),
                        min(float(start[2]), float(end[2])),
                        max(float(start[1]), float(end[1])),
                        max(float(start[2]), float(end[2])),
                    )
                )
    return out


def _labels(root) -> int:
    return sum(1 for n in root if isinstance(n, list) and n and n[0] == "label")


def _junctions(root) -> int:
    return sum(1 for n in root if isinstance(n, list) and n and n[0] == "junction")


def _bends(segments) -> int:
    """Count corners where two wires meet and turn.

    Emitted wires are two-point segments, so a corner shows up as an endpoint
    shared by exactly two perpendicular segments.  T junctions (3+ wires) and
    straight pass-throughs are not bends.
    """
    ends: dict[tuple[float, float], list[tuple[int, int]]] = {}
    for a, b in segments:
        direction = (int(a[0] != b[0]), int(a[1] != b[1]))
        ends.setdefault(a, []).append(direction)
        ends.setdefault(b, []).append(direction)
    bends = 0
    for dirs in ends.values():
        if len(dirs) != 2:
            continue
        (dx1, dy1), (dx2, dy2) = dirs
        if dy1 == 0 and dx2 == 0:  # horizontal meets vertical
            bends += 1
        elif dx1 == 0 and dy2 == 0:
            bends += 1
    return bends


def _crossings(segments) -> int:
    def inter(a, b, c, d):
        (x1, y1), (x2, y2) = a, b
        (x3, y3), (x4, y4) = c, d
        if x1 == x2 and y3 == y4:
            lo, hi = sorted((x3, x4))
            if lo <= x1 <= hi and y1 != y3 and min(y1, y2) <= y3 <= max(y1, y2):
                return (x1, y3)
        if y1 == y2 and x3 == x4:
            lo, hi = sorted((y3, y4))
            if lo <= y1 <= hi and x1 != x3 and min(x1, x2) <= x3 <= max(x1, x2):
                return (x3, y1)
        return None

    count = 0
    for i in range(len(segments)):
        for j in range(i + 1, len(segments)):
            point = inter(segments[i][0], segments[i][1], segments[j][0], segments[j][1])
            if point is None:
                continue
            # A crossing where an endpoint lands on the other wire is a T
            # connection, not a visual crossing.
            if point in segments[i] or point in segments[j]:
                continue
            count += 1
    return count


def _inside_rects(segments, rects) -> int:
    """Segments whose midpoint falls inside a symbol body frame."""

    def mid(a, b):
        return ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)

    hits = 0
    for a, b in segments:
        mx, my = mid(a, b)
        for x1, y1, x2, y2 in rects:
            if x1 < mx < x2 and y1 < my < y2:
                hits += 1
                break
    return hits


def metrics(path: Path, design: Path | None = None) -> dict:
    root = sexpr.parse(path.read_text(encoding="utf-8"))
    polylines = _wires(root)
    segments = [(a, b) for points in polylines for a, b in zip(points, points[1:])]
    total_len = sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in segments)
    bends, crossings = _bends(segments), _crossings(segments)

    # Bends are counted per polyline inside the emitter; here we approximate by
    # counting distinct wire endpoints that are not pins/junctions.
    ends: dict[tuple[float, float], int] = {}
    for a, b in segments:
        for p in (a, b):
            ends[p] = ends.get(p, 0) + 1
    dangling = 0
    for point, count_ in ends.items():
        if count_ > 1:
            continue
        for a, b in segments:
            if point in (a, b):
                continue
            if (a[0] == b[0] == point[0] and min(a[1], b[1]) < point[1] < max(a[1], b[1])) or (
                a[1] == b[1] == point[1] and min(a[0], b[0]) < point[0] < max(a[0], b[0])
            ):
                break
        else:
            dangling += 1

    result = {
        "wires": len(segments),
        "wire_mm": round(total_len, 1),
        "bends": bends,
        "crossings": crossings,
        "labels": _labels(root),
        "junctions": _junctions(root),
        "dangling_ends": dangling,
        "frames": len(_rects(root)),
    }
    if design is not None:
        d = json.loads(design.read_text(encoding="utf-8"))
        result["components"] = len(d["ir"]["components"])
        expected = len(d["ir"]["nets"])
        result["nets_expected"] = expected
        result["labels_ratio"] = round(result["labels"] / max(1, expected), 3)
        result["net_count"] = expected
    return result


def score(m: dict) -> float:
    """Lower is better; weights follow the survey in docs/布局布线调研.md."""
    # Crossing weight is deliberately high: a reader follows a wire with their
    # eyes, and a crossing costs far more than 6mm of extra length.
    return round(
        m["bends"]
        + m["wire_mm"] / 1.27
        + 15 * m["crossings"]
        + 40 * m.get("net_count", 0) * m.get("labels_ratio", 0),
        1,
    )


if __name__ == "__main__":
    sch = Path(sys.argv[1])
    design = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    m = metrics(sch, design)
    m["score"] = score(m)
    print(json.dumps(m, ensure_ascii=False, indent=2))


def series_alignment(schematic: Path, design, libs) -> tuple[int, int]:
    """How many two-pin nets read as one straight run.

    A series chain (rail -> resistor -> LED -> ground) is the clearest drawing
    there is, yet total wire length barely notices when the same net is routed
    as a detour.  Counting "both pins share x or y" makes straightness visible
    to the score.
    """
    from .layout import pin_abs

    root = sexpr.parse(Path(schematic).read_text(encoding="utf-8"))
    placed: dict[str, tuple] = {}
    for node in root:
        if not (isinstance(node, list) and node and node[0] == "symbol"):
            continue
        lib = sexpr.find(node, "lib_id")
        at = sexpr.find(node, "at")
        unit = sexpr.find(node, "unit")
        if not (lib and at):
            continue
        ref = ""
        for prop in node:
            if isinstance(prop, list) and prop and prop[0] == "property" and str(prop[1]) == "Reference":
                ref = str(prop[2])
        if not ref or ref.startswith("#"):
            continue
        placed.setdefault(
            ref,
            (str(lib[1]), float(at[1]), float(at[2]), int(float(at[3])) if len(at) > 3 else 0,
             int(unit[1]) if unit else 1),
        )

    aligned = total = 0
    for net in design.ir.nets:
        if len(net.pins) != 2:
            continue
        points = []
        for token in net.pins:
            ref, _, name = token.partition(":")
            entry = placed.get(ref)
            if entry is None:
                points = []
                break
            lib_id, x, y, rot, unit = entry
            info = libs.resolve(lib_id)
            if info is None:
                points = []
                break
            try:
                pin = info.pin(name, unit)
            except Exception:
                points = []
                break
            points.append(pin_abs(x, y, rot, pin))
        if len(points) != 2:
            continue
        total += 1
        (x1, y1), (x2, y2) = points
        if abs(x1 - x2) < 0.02 or abs(y1 - y2) < 0.02:
            aligned += 1
    return aligned, total
