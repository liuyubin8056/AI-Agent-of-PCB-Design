"""Post-route clearance repair for the generated ``.kicad_pcb``.

The grid router places a via whenever a net changes layer and does not know how
close other copper already is, so a via can land on top of an unrelated track.
This helper is run with KiCad's own Python (it needs ``pcbnew``).  It walks the
vias of a routed board, measures their clearance to foreign copper and slides
the offending via (plus the track ends attached to it) to the nearest legal
spot.  It never creates or deletes a connection.

Usage::

    python via_repair.py board.kicad_pcb [--target 0.22] [--passes 3]

It prints one JSON object on stdout::

    {"moved_vias": 1, "unrepaired_clearance": 0, "violations_before": 1,
     "violations_after": 0}

``pcb.build_pcb`` calls it in a bounded loop together with ``kicad-cli pcb drc``
until the board has no clearance errors or the loop budget is exhausted.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

NM_PER_MM = 1_000_000.0


def _pcbnew_enum(name: str, default: int) -> int:
    try:
        import pcbnew
    except ImportError:
        return default
    return int(getattr(pcbnew, name, default))


# KICAD_T values moved between KiCad releases; resolve them by name at import.
_VIA_T = _pcbnew_enum("PCB_VIA_T", 14)
_TRACK_TYPES = tuple(
    _pcbnew_enum(name, default)
    for name, default in (
        ("PCB_TRACE_T", 13), ("PCB_ARC_T", 15), ("PCB_SEGMENT_T", 16),
    )
)


def _mm(nm: float) -> float:
    return float(nm) / NM_PER_MM


def _nm(mm: float) -> int:
    return int(round(float(mm) * NM_PER_MM))


def _point_segment(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    length2 = dx * dx + dy * dy
    if length2 <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / length2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _orient(ax, ay, bx, by, cx, cy) -> float:
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _segments_cross(ax, ay, bx, by, cx, cy, dx, dy) -> bool:
    o1 = _orient(ax, ay, bx, by, cx, cy)
    o2 = _orient(ax, ay, bx, by, dx, dy)
    o3 = _orient(cx, cy, dx, dy, ax, ay)
    o4 = _orient(cx, cy, dx, dy, bx, by)
    return (o1 > 0) != (o2 > 0) and (o3 > 0) != (o4 > 0)


def _segment_segment(ax, ay, bx, by, cx, cy, dx, dy) -> float:
    if _segments_cross(ax, ay, bx, by, cx, cy, dx, dy):
        return 0.0
    return min(
        _point_segment(ax, ay, cx, cy, dx, dy),
        _point_segment(bx, by, cx, cy, dx, dy),
        _point_segment(cx, cy, ax, ay, bx, by),
        _point_segment(dx, dy, ax, ay, bx, by),
    )


def _segment_rect(
    x1: float, y1: float, x2: float, y2: float,
    left: float, top: float, right: float, bottom: float,
) -> float:
    if left <= x1 <= right and top <= y1 <= bottom:
        return 0.0
    if left <= x2 <= right and top <= y2 <= bottom:
        return 0.0
    best = 1e9
    for ax, ay, bx, by in (
        (left, top, right, top),
        (right, top, right, bottom),
        (right, bottom, left, bottom),
        (left, bottom, left, top),
    ):
        best = min(best, _point_segment(x1, y1, ax, ay, bx, by))
        best = min(best, _point_segment(x2, y2, ax, ay, bx, by))
    return best


def _via_width(via) -> float:
    """Via diameter in mm (KiCad 10 needs a layer argument)."""
    try:
        import pcbnew

        return _mm(via.GetWidth(pcbnew.F_Cu))
    except Exception:
        return _mm(via.GetWidth())


def _net_name(item) -> str:
    try:
        net = item.GetNet()
        return str(net.GetNetname()) if net else ""
    except Exception:
        return ""


def _layer_name(board, layer: int) -> str:
    try:
        return board.GetLayerName(layer)
    except Exception:
        return str(layer)


def _copper(board) -> tuple[list, list, list]:
    """(tracks, vias, pads) with millimetre geometry."""
    tracks, vias, pads = [], [], []
    for item in board.GetTracks():
        try:
            kind = item.Type()
        except Exception:
            continue
        if kind == _VIA_T:
            pos = item.GetPosition()
            vias.append(item)
            continue
        if kind not in _TRACK_TYPES:
            continue
        start, end = item.GetStart(), item.GetEnd()
        tracks.append(
            (
                item,
                _net_name(item),
                _mm(start.x), _mm(start.y),
                _mm(end.x), _mm(end.y),
                _mm(item.GetWidth()),
                _layer_name(board, item.GetLayer()),
            )
        )
    for footprint in board.GetFootprints():
        for pad in footprint.Pads():
            box = pad.GetBoundingBox()
            layers = []
            for flag, name in ((1, "F.Cu"), (2, "B.Cu")):
                try:
                    if pad.IsOnLayer(flag):
                        layers.append(name)
                except Exception:
                    layers.append(name)
            pads.append(
                (
                    pad,
                    _net_name(pad),
                    _mm(box.GetLeft()), _mm(box.GetTop()),
                    _mm(box.GetRight()), _mm(box.GetBottom()),
                    tuple(layers),
                )
            )
    return tracks, vias, pads


def _violations(board, target: float) -> list[dict]:
    """Vias closer than *target* mm to foreign copper (tracks/vias/pads)."""
    tracks, vias, pads = _copper(board)
    bad = []
    for via in vias:
        pos = via.GetPosition()
        x, y = _mm(pos.x), _mm(pos.y)
        radius = _via_width(via) / 2
        net = _net_name(via)
        worst = None
        for _item, tnet, x1, y1, x2, y2, width, _layer in tracks:
            if tnet == net:
                continue
            clearance = _point_segment(x, y, x1, y1, x2, y2) - radius - width / 2
            if clearance < target and (worst is None or clearance < worst["clearance"]):
                worst = {"clearance": clearance, "against": "track", "net": tnet}
        for other in vias:
            if other is via or _net_name(other) == net:
                continue
            pos2 = other.GetPosition()
            clearance = math.hypot(x - _mm(pos2.x), y - _mm(pos2.y)) - radius - _via_width(other) / 2
            if clearance < target and (worst is None or clearance < worst["clearance"]):
                worst = {"clearance": clearance, "against": "via", "net": _net_name(other)}
        for _pad, pnet, left, top, right, bottom, layers in pads:
            if pnet == net:
                continue
            clearance = _segment_rect(x, y, x, y, left, top, right, bottom) - radius
            if clearance < target and (worst is None or clearance < worst["clearance"]):
                worst = {"clearance": clearance, "against": "pad", "net": pnet}
        if worst is not None:
            bad.append({"via": via, "x": x, "y": y, "net": net, **worst})
    return bad


def _candidate_legal(board, via, x: float, y: float, target: float) -> bool:
    """Is a via at (x, y) at least *target* mm from all foreign copper?"""
    tracks, vias, pads = _copper(board)
    radius = _via_width(via) / 2
    net = _net_name(via)
    for _item, tnet, x1, y1, x2, y2, width, _layer in tracks:
        if tnet == net:
            continue
        if _point_segment(x, y, x1, y1, x2, y2) - radius - width / 2 < target:
            return False
    for other in vias:
        if other is via or _net_name(other) == net:
            continue
        pos = other.GetPosition()
        if math.hypot(x - _mm(pos.x), y - _mm(pos.y)) - radius - _via_width(other) / 2 < target:
            return False
    for _pad, pnet, left, top, right, bottom, _layers in pads:
        if pnet == net:
            continue
        if _segment_rect(x, y, x, y, left, top, right, bottom) - radius < target:
            return False
    return True


def _attached_tracks(board, via, x: float, y: float) -> list[tuple[object, str]]:
    """Track ends sitting on the via, as (track, "start"|"end")."""
    net = _net_name(via)
    ends = []
    for item in board.GetTracks():
        try:
            if item.Type() == _VIA_T:
                continue
        except Exception:
            continue
        if _net_name(item) != net:
            continue
        for getter, label in (("GetStart", "start"), ("GetEnd", "end")):
            point = getattr(item, getter)()
            if abs(_mm(point.x) - x) <= 0.02 and abs(_mm(point.y) - y) <= 0.02:
                ends.append((item, label))
    return ends


def _move(board, via, old: tuple[float, float], new: tuple[float, float]) -> int:
    via.SetPosition(_nm_vec(new))
    moved = 0
    for track, label in _attached_tracks(board, via, old[0], old[1]):
        setter = track.SetStart if label == "start" else track.SetEnd
        setter(_nm_vec(new))
        moved += 1
    return moved


def _nm_vec(point: tuple[float, float]):
    import pcbnew

    return pcbnew.VECTOR2I(_nm(point[0]), _nm(point[1]))


def repair(path: Path, target: float = 0.22, passes: int = 3) -> dict:
    import pcbnew

    board = pcbnew.LoadBoard(str(path))
    before = len(_violations(board, target))
    moved = 0
    stuck = 0
    for _pass in range(max(1, passes)):
        bad = _violations(board, target)
        if not bad:
            break
        changed = 0
        for entry in bad:
            via = entry["via"]
            if not _candidate_legal(board, via, entry["x"], entry["y"], target):
                pass
            old = (entry["x"], entry["y"])
            attached = _attached_tracks(board, via, old[0], old[1])
            chosen = None
            for step in (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.75, 0.9, 1.1, 1.3):
                for dx, dy in ((step, 0), (-step, 0), (0, step), (0, -step),
                               (step, step), (-step, step), (step, -step), (-step, -step)):
                    cand = (round(old[0] + dx, 3), round(old[1] + dy, 3))
                    if not _candidate_legal(board, via, cand[0], cand[1], target):
                        continue
                    # The diagonal stub must not create a new violation either.
                    legal = True
                    for track, label in attached:
                        other = track.GetEnd() if label == "start" else track.GetStart()
                        if not _candidate_legal(board, via, cand[0], cand[1], target):
                            legal = False
                            break
                        width = _mm(track.GetWidth())
                        for _i, tnet, x1, y1, x2, y2, tw, _l in _copper(board)[0]:
                            if tnet == _net_name(via):
                                continue
                            if _segment_segment(cand[0], cand[1], _mm(other.x), _mm(other.y), x1, y1, x2, y2) < 0.125 + tw / 2 + 0.05:
                                legal = False
                                break
                        if not legal:
                            break
                    if legal:
                        chosen = cand
                        break
                if chosen:
                    break
            if chosen is None:
                stuck += 1
                continue
            if _move(board, via, old, chosen) == 0 and attached == []:
                # A stitching via with no track: moving alone is fine.
                pass
            if not _candidate_legal(board, via, chosen[0], chosen[1], target):
                via.SetPosition(_nm_vec(old))
                stuck += 1
                continue
            moved += 1
            changed += 1
        if not changed:
            break
    tmp = path.with_name(path.name + ".repaired")
    if not pcbnew.SaveBoard(str(tmp), board):
        raise RuntimeError(f"could not save repaired board to {tmp}")
    import os

    os.replace(tmp, path)
    after = len(_violations(board, target))
    return {
        "moved_vias": moved,
        "unrepaired_clearance": after,
        "violations_before": before,
        "violations_after": after,
        "target_mm": target,
        "stuck": stuck,
    }


def main(argv: list[str]) -> int:
    positional: list[str] = []
    target = 0.22
    passes = 3
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--target" and i + 1 < len(argv):
            target = float(argv[i + 1])
            i += 2
            continue
        if arg == "--passes" and i + 1 < len(argv):
            passes = int(argv[i + 1])
            i += 2
            continue
        positional.append(arg)
        i += 1
    if len(positional) != 1:
        print("usage: via_repair.py board.kicad_pcb [--target 0.22] [--passes 3]")
        return 2
    try:
        result = repair(Path(positional[0]), target=target, passes=passes)
    except Exception as exc:  # pragma: no cover - needs KiCad
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
