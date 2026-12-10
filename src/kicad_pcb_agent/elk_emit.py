"""Experimental emitter that takes ELK's placement + orthogonal routes.

Reuses the KiCad syntax helpers from :class:`SchematicEmitter` but replaces the
greedy placer with per-block ELK layouts.  Nets that stay inside a block are
routed by ELK; nets that cross blocks are routed by the deterministic channel
router, so both backends cooperate instead of competing.
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

from . import sexpr
from .config import find_kicad_libs  # noqa: E402
from .elk import GRID, layout_design  # noqa: E402
from .emitter import (  # noqa: E402
    GROUND_LIB,
    PWR_FLAG,
    EmitResult,
    EmittedPin,
    Loc,
    SchematicEmitter,
)
from .kicadlib import SymbolLibrary  # noqa: E402
from .layout import is_power_net, pin_abs, pin_outward  # noqa: E402
from .router import Rect, Router  # noqa: E402
from .schema import Design  # noqa: E402

def _default_elk_dir() -> Path:
    env = os.environ.get("KICAD_PCB_AGENT_ELK_DIR")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2] / "tools" / "elk"


SERVER = _default_elk_dir()
GRID_MM = GRID


def _snap(value: float) -> float:
    return round(round(value / GRID_MM) * GRID_MM, 2)


def _anchor(points, start, end):
    """Re-anchor an ELK route to exact pin coordinates (grid snapped)."""
    out = [start]
    for p in list(points)[1:-1]:
        out.append((_snap(p[0]), _snap(p[1])))
    out.append(end)
    fixed = [out[0]]
    for nx, ny in out[1:]:
        px, py = fixed[-1]
        if abs(px - nx) > 1e-6 and abs(py - ny) > 1e-6:
            fixed.append((nx, py))
        fixed.append((nx, ny))
    clean: list[tuple[float, float]] = []
    for p in fixed:
        if not clean or abs(clean[-1][0] - p[0]) > 1e-6 or abs(clean[-1][1] - p[1]) > 1e-6:
            clean.append(p)
    return clean


def _seg_hits(a, b, rects) -> bool:
    (x1, y1), (x2, y2) = a, b
    for r in rects:
        rx1, ry1, rx2, ry2 = r.x1 - 1.27, r.y1 - 1.27, r.x2 + 1.27, r.y2 + 1.27
        if x1 == x2:
            if rx1 <= x1 <= rx2 and max(ry1, min(y1, y2)) <= min(ry2, max(y1, y2)):
                return True
        else:
            if ry1 <= y1 <= ry2 and max(rx1, min(x1, x2)) <= min(rx2, max(x1, x2)):
                return True
    return False


def _dogleg(a, b, rects):
    """A 3-segment Manhattan path through a free corridor, or None."""
    xs = {a[0], b[0]}
    ys = {a[1], b[1]}
    for r in rects:
        xs.update((r.x1 - 5.08, r.x2 + 5.08))
        ys.update((r.y1 - 5.08, r.y2 + 5.08))
    for x in sorted(xs):
        path = [a, (x, a[1]), (x, b[1]), b]
        if all(not _seg_hits(p, q, rects) for p, q in zip(path, path[1:])):
            return path
    for y in sorted(ys):
        path = [a, (a[0], y), (b[0], y), b]
        if all(not _seg_hits(p, q, rects) for p, q in zip(path, path[1:])):
            return path
    # Four-segment detour: leave along x, travel along y, come back along x.
    for x in sorted(xs):
        for y in sorted(ys):
            path = [a, (x, a[1]), (x, y), (b[0], y), b]
            if all(not _seg_hits(p, q, rects) for p, q in zip(path, path[1:])):
                return path
    for y in sorted(ys):
        for x in sorted(xs):
            path = [a, (a[0], y), (x, y), (x, b[1]), b]
            if all(not _seg_hits(p, q, rects) for p, q in zip(path, path[1:])):
                return path
    return None


def _try_route(router, a, b, emitter):
    """Route one segment with the same fallbacks the production emitter uses."""
    path = router.route(a, b)
    if path:
        return path
    path = emitter._detour_path(a, b)
    if path:
        return path
    # The endpoints sit on their own symbol's bounding box; keeping that box
    # would reject every candidate segment, so drop boxes that contain them.
    rects = [
        r
        for r in emitter._obstacles
        if not (r.x1 - 1.27 <= a[0] <= r.x2 + 1.27 and r.y1 - 1.27 <= a[1] <= r.y2 + 1.27)
        and not (r.x1 - 1.27 <= b[0] <= r.x2 + 1.27 and r.y1 - 1.27 <= b[1] <= r.y2 + 1.27)
    ]
    path = emitter._l_path(a, b, rects)
    if path:
        return path
    return _dogleg(a, b, rects)




def _dock_connectors(design: Design, layout) -> None:
    """Put interface connectors on the left edge of their block.

    Every connector's signal partners sit to its left after ELK layering, so
    leaving them wherever ELK dropped them produced wires that ran the width of
    the sheet.  Dock them at the block's left margin and let the A* router draw
    the short hops.
    """
    by_key = {c.key: c for c in design.ir.components}
    partners: dict[str, list[tuple[float, float]]] = {}
    for net in design.ir.nets:
        keys = []
        for token in net.pins:
            ref = token.split(":", 1)[0]
            for key, comp in by_key.items():
                if comp.ref == ref:
                    keys.append(key)
        for key in keys:
            if not by_key[key].ref.upper().startswith("J"):
                continue
            partners.setdefault(key, [])
            partners[key].extend(
                layout.placements[k] for k in keys if k != key and k in layout.placements
            )
    for key, others in partners.items():
        if not others or key not in layout.placements:
            continue
        comp = by_key[key]
        block = comp.block or "main"
        band = next((b for b in layout.blocks if b[0] == block), None)
        if band is None:
            continue
        ys = sorted(y for _, y in others)
        target = ys[len(ys) // 2]
        x = band[1] + 10.16
        occupied = [
            pos for k, pos in layout.placements.items() if k != key
        ]
        best_y, best_cost = target, None
        y = band[2] + 20.32
        while y <= band[4] - 20.32:
            collisions = sum(
                1 for ox, oy in occupied if abs(ox - x) < 34.0 and abs(oy - y) < 30.0
            )
            cost = (collisions, abs(y - target))
            if best_cost is None or cost < best_cost:
                best_y, best_cost = y, cost
            if collisions == 0:
                break
            y += 5.08
        layout.placements[key] = (_snap(x), _snap(best_y))




def _lane_paths(anchor, targets, lane_x, bodies) -> list[list[tuple[float, float]]] | None:
    """Route connector fans through one vertical bus lane.

    A connector's pins all leave on the same side, so a shared vertical lane
    plus one horizontal run per target is what a human draws; A* instead finds
    long wandering paths around other symbols.
    """
    ax, ay = anchor
    paths = []
    for tx, ty in targets:
        if abs(ay - ty) < 1e-6:
            continue
        segs = [
            ((ax, ay), (lane_x, ay)),
            ((lane_x, ay), (lane_x, ty)),
            ((lane_x, ty), (tx, ty)),
        ]
        if any(_seg_hits(a, b, bodies) for a, b in segs):
            return None
        paths.extend(segs)
    return paths


def emit_elk(
    design: Design,
    libs: SymbolLibrary,
    out_path: Path,
    layout=None,
    elk_options: dict | None = None,
    dock_connectors: bool = False,
) -> EmitResult:
    spec, ir = design.spec, design.ir
    emitter = SchematicEmitter(libs)
    out_path = Path(out_path)
    emitter.project = out_path.stem
    root_uuid = str(uuid.uuid4())
    used: dict = {}
    body: list[list] = []
    emitted: list[EmittedPin] = []
    counter = {"#PWR": 0, "#FLG": 0}
    stats = {"wires": 0, "junctions": 0, "labels": 0}

    if layout is None:
        layout = layout_design(ir, libs, SERVER, elk_options)
        if dock_connectors:
            _dock_connectors(design, layout)

    # Centre the whole drawing before emitting anything, so instances, wires and
    # block frames stay aligned (this was the cause of the 230mm offset).
    bands = list(layout.blocks)
    paper = "A4"
    if bands:
        max_y = max(b[4] for b in bands)
        paper = "A3" if max_y > 190.0 else "A4"
        paper_w = 420.0 if paper == "A3" else 297.0
        min_x = min(b[1] for b in bands)
        max_x = max(b[3] for b in bands)
        shift = _snap((paper_w - (max_x - min_x)) / 2.0 - min_x)
        if abs(shift) > 1e-6:
            bands = [(n, x1 + shift, y1, x2 + shift, y2) for n, x1, y1, x2, y2 in bands]
            layout.placements = {
                k: (_snap(x + shift), y) for k, (x, y) in layout.placements.items()
            }
            layout.wires = {
                net: [
                    (src, dst, [(_snap(px + shift), py) for px, py in pts])
                    for src, dst, pts in routes
                ]
                for net, routes in layout.wires.items()
            }

    placements = layout.placements
    rotations = layout.rotations

    locations: dict[str, Loc] = {}
    obstacles: list[Rect] = []
    for comp in ir.components:
        info = emitter._symbol(used, comp.lib_id)
        rot = rotations.get(comp.key, 0)
        cx, cy = placements[comp.key]
        body.append(
            emitter._instance(info, comp.ref, comp.value, cx, cy, rot, root_uuid, unit=comp.unit)
        )
        xs, ys = [cx], [cy]
        for pin in info.pins_of(comp.unit):
            if pin.hidden:
                continue
            ax, ay = pin_abs(cx, cy, rot, pin)
            ox, oy = pin_outward(rot, pin)
            ex, ey = ax + ox * 5.08, ay + oy * 5.08
            loc = Loc(comp.ref, info, pin, ax, ay, ex, ey, ox, oy, comp.unit)
            locations[f"{comp.ref}:{pin.number}"] = loc
            if pin.name and pin.name not in ("", "~"):
                locations[f"{comp.ref}:{pin.name}"] = loc
            xs.append(ax)
            ys.append(ay)
        obstacles.append(Rect(min(xs), min(ys), max(xs), max(ys)))

    stubbed: set[tuple[str, str]] = set()
    body_paths: list[list] = []

    def ensure_stub(loc: Loc) -> None:
        key = (loc.ref, loc.pin.number)
        if key in stubbed:
            return
        stubbed.add(key)
        body.append(emitter._wire(loc.ax, loc.ay, loc.ex, loc.ey))
        stats["wires"] += 1
        router.mark(loc.ax, loc.ay, loc.ex, loc.ey)

    emitter._obstacles = list(obstacles)
    emitter._bodies = list(obstacles)
    router = Router(obstacles)
    taken: list[tuple[float, float]] = []
    flagged: set[str] = set()

    block_of = {comp.key: (comp.block or "main") for comp in ir.components}
    ref_block = {comp.ref: block_of[comp.key] for comp in ir.components}

    def _is_cross(net) -> bool:
        blocks = {ref_block.get(tok.split(":")[0], "main") for tok in net.pins}
        return len(blocks) > 1

    def _has_connector(net) -> bool:
        return any(tok.split(":")[0].upper().startswith("J") for tok in net.pins)

    # Rails first, then interface nets (they fan out from one connector and are
    # the least flexible), then nets that cross blocks, then local wiring.
    ordered = sorted(
        ir.nets,
        key=lambda n: (
            0
            if is_power_net(n.name, n.cls)
            else (1 if _has_connector(n) else (2 if _is_cross(n) else 3)),
            n.name,
        ),
    )

    for net in ordered:
        resolved = [locations[t] for t in net.pins if t in locations]
        if not resolved:
            continue
        for loc in resolved:
            emitted.append(EmittedPin(loc.ref, loc.pin, net.name, loc.ax, loc.ay, loc.ex, loc.ey))

        if is_power_net(net.name, net.cls):
            lib_id = emitter._power_lib(net.name)
            if not lib_id:
                continue
            ground = lib_id.split(":")[-1] in GROUND_LIB
            rail = emitter._symbol(used, lib_id)
            anchor = None
            for loc in resolved:
                # A horizontal power pin gets a short lead first, so the symbol
                # can still stand upright instead of lying on its side.
                if abs(loc.ox) > 0.5:
                    lead = 5.08 * (1 if loc.ox > 0 else -1)
                    px = loc.ax + lead
                    body.append(emitter._wire(loc.ax, loc.ay, px, loc.ay))
                    stats["wires"] += 1
                else:
                    px = loc.ax
                sy = loc.ay + (7.62 if ground else -7.62)
                if abs(loc.ox) > 0.5:
                    body.append(emitter._wire(px, loc.ay, px, sy))
                    stats["wires"] += 1
                else:
                    body.append(emitter._wire(loc.ax, loc.ay, loc.ax, sy))
                    stats["wires"] += 1
                body.append(
                    emitter._instance(
                        rail,
                        "#PWR%02d" % (counter["#PWR"] + 1),
                        net.name,
                        px,
                        sy,
                        0,
                        root_uuid,
                        hide_reference=True,
                    )
                )
                counter["#PWR"] += 1
                taken.append((px, sy))
                # Keep later signal wires off the rail stub and the symbol: a
                # wire that clips a power pin reads as a short in review.
                router.mark(loc.ax, loc.ay, px, sy)
                obstacles.append(Rect(px - 4.45, sy - 4.45, px + 4.45, sy + 4.45))
                anchor = (px, sy, ground)
            if net.name not in flagged and anchor is not None:
                flagged.add(net.name)
                ax, sy, ground = anchor
                flag = emitter._symbol(used, PWR_FLAG)
                fx, fy = ax + (-2.54 if ground else 2.54), sy
                body.append(emitter._wire(ax, sy, fx, fy))
                stats["wires"] += 1
                body.append(
                    emitter._instance(
                        flag,
                        "#FLG%02d" % (counter["#FLG"] + 1),
                        "PWR_FLAG",
                        fx,
                        fy,
                        0,
                        root_uuid,
                        hide_reference=True,
                        hide_value=True,
                    )
                )
                counter["#FLG"] += 1
            continue

        # ELK gives the placement; every wire is drawn by the body-aware A*.
        # Committed copper is *not* blocked: crossing a wire is legal in KiCad
        # (a crossing without a junction is not a connection), while a body is
        # hard-blocked.  Blocking copper only makes later nets fail and fall
        # back to labels.
        paths: list[list[tuple[float, float]]] = []
        anchors = [(loc.ex, loc.ey) for loc in resolved]
        for loc in resolved:
            ensure_stub(loc)
        if dock_connectors and len(anchors) == 2 and any(
            loc.ref.upper().startswith("J") for loc in resolved
        ):
            jloc = next(loc for loc in resolved if loc.ref.upper().startswith("J"))
            other = next(loc for loc in resolved if loc is not jloc)
            lane_x = _snap(jloc.ex + 7.62 + 5.08 * len(body_paths))
            segs = _lane_paths((jloc.ex, jloc.ey), [(other.ex, other.ey)], lane_x, emitter._bodies)
            if segs:
                body_paths.append(segs)
                for a, b in segs:
                    stats["wires"] += 1
                    body.append(emitter._wire(a[0], a[1], b[0], b[1]))
                    router.mark(a[0], a[1], b[0], b[1])
                continue

        if len(anchors) == 2:
            path = _try_route(router, anchors[0], anchors[1], emitter)
            if path:
                paths.append(path)
        elif len(anchors) > 2:
            cx = sum(p[0] for p in anchors) / len(anchors)
            cy = sum(p[1] for p in anchors) / len(anchors)
            hub = min(anchors, key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2)
            for point in anchors:
                if point == hub:
                    continue
                path = _try_route(router, hub, point, emitter)
                if path:
                    paths.append(path)
        if not paths:
            for loc in resolved:
                body.append(emitter._label(net.name, loc.ex, loc.ey, loc.ox, loc.oy))
                stats["labels"] += 1
            continue
        for path in paths:
            for (x1, y1), (x2, y2) in zip(path, path[1:]):
                body.append(emitter._wire(x1, y1, x2, y2))
                stats["wires"] += 1
        for x, y in emitter._junctions(paths):
            body.append(emitter._junction(x, y))
            stats["junctions"] += 1

    connected: set[str] = set()
    for net in ir.nets:
        connected.update(net.pins)
    unconnected: list[str] = []
    for token, loc in locations.items():
        if token != f"{loc.ref}:{loc.pin.number}":
            continue
        if token in connected or f"{loc.ref}:{loc.pin.name}" in connected:
            continue
        body.append(emitter._no_connect(loc.ax, loc.ay))
        unconnected.append(token)

    doc = [
        sexpr.Sym("kicad_sch"),
        [sexpr.Sym("version"), sexpr.Sym("20231120")],
        [sexpr.Sym("generator"), sexpr.Str("eeschema")],
        [sexpr.Sym("generator_version"), sexpr.Str("8.0")],
        [sexpr.Sym("uuid"), sexpr.Str(root_uuid)],
        [sexpr.Sym("paper"), sexpr.Str(paper)],
        emitter._title_block(spec),
        [sexpr.Sym("lib_symbols")] + [libs.embed(lib_id) for lib_id in used],
        *emitter._frames(bands),
        *body,
        [
            sexpr.Sym("sheet_instances"),
            [sexpr.Sym("path"), sexpr.Str("/"), [sexpr.Sym("page"), sexpr.Str("1")]],
        ],
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(sexpr.dumps(doc, pretty=True) + "\n", encoding="utf-8")
    return EmitResult(
        path=out_path,
        pins=emitted,
        symbols=sorted(used),
        unconnected=unconnected,
        wires=stats["wires"],
        junctions=stats["junctions"],
        labels=stats["labels"],
    )


if __name__ == "__main__":
    import json

    src = Path(sys.argv[1])
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else src.with_name("elk_schematic.kicad_sch")
    design = Design.from_dict(json.loads(src.read_text(encoding="utf-8")))
    libs = SymbolLibrary(find_kicad_libs())
    result = emit_elk(design, libs, out)
    print(
        f"wrote {result.path} wires={result.wires} junctions={result.junctions} "
        f"labels={result.labels} unconnected={len(result.unconnected)}"
    )
