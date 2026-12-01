"""Experimental emitter that takes ELK's placement + orthogonal routes.

Reuses the KiCad syntax helpers from :class:`SchematicEmitter` but replaces the
greedy placer with per-block ELK layouts.  Nets that stay inside a block are
routed by ELK; nets that cross blocks are routed by the deterministic channel
router, so both backends cooperate instead of competing.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nl2board import sexpr  # noqa: E402
from nl2board.config import find_kicad_libs  # noqa: E402
from nl2board.elk import GRID, layout_design  # noqa: E402
from nl2board.emitter import (  # noqa: E402
    GROUND_LIB,
    PWR_FLAG,
    EmitResult,
    EmittedPin,
    Loc,
    SchematicEmitter,
)
from nl2board.kicadlib import SymbolLibrary  # noqa: E402
from nl2board.layout import is_power_net, pin_abs, pin_outward  # noqa: E402
from nl2board.router import Rect, Router  # noqa: E402
from nl2board.schema import Design  # noqa: E402

SERVER = ROOT.parent / "tools" / "elk"
GRID_MM = GRID


def _snap(value: float) -> float:
    return round(value / GRID_MM) * GRID_MM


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


def emit_elk(design: Design, libs: SymbolLibrary, out_path: Path) -> EmitResult:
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

    layout = layout_design(ir, libs, SERVER)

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

    ordered = sorted(
        ir.nets,
        key=lambda n: (
            0
            if is_power_net(n.name, n.cls)
            else (1 if _is_cross(n) else 2),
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
                sy = loc.ay + (7.62 if ground else -7.62)
                body.append(emitter._wire(loc.ax, loc.ay, loc.ax, sy))
                stats["wires"] += 1
                body.append(
                    emitter._instance(
                        rail,
                        "#PWR%02d" % (counter["#PWR"] + 1),
                        net.name,
                        loc.ax,
                        sy,
                        0,
                        root_uuid,
                        hide_reference=True,
                    )
                )
                counter["#PWR"] += 1
                taken.append((loc.ax, sy))
                anchor = (loc.ax, sy, ground)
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

        paths: list[list[tuple[float, float]]] = []
        for src, dst, pts in layout.wires.get(net.name, []):
            a = locations.get(src)
            b = locations.get(dst)
            if a is None or b is None:
                continue
            paths.append(_anchor(pts, (a.ax, a.ay), (b.ax, b.ay)))
        if not paths:
            for loc in resolved:
                ensure_stub(loc)
            paths = emitter._route_net(router, resolved) or []
        if not paths:
            for loc in resolved:
                dx, dy = emitter._label_offset(loc)
                lx, ly = loc.ex + dx, loc.ey + dy
                body.append(emitter._wire(loc.ex, loc.ey, lx, ly))
                body.append(emitter._label(net.name, lx, ly, dx, 0.0))
                stats["labels"] += 1
            continue
        for path in paths:
            for (x1, y1), (x2, y2) in zip(path, path[1:]):
                body.append(emitter._wire(x1, y1, x2, y2))
                stats["wires"] += 1
                router.mark(x1, y1, x2, y2)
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
