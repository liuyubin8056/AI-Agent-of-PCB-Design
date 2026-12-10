"""ELK (KIELER) based schematic placement and orthogonal routing.

Reuse-first backend: instead of a greedy placer + hand written A* we translate
the netlist into ELK layered graphs (Sugiyama) with fixed-side ports and let
``elkjs`` compute positions *and* orthogonal edge routes.

Strategy: one ELK layout per functional block (so blocks never interleave),
then the blocks are stacked vertically on the sheet.  Nets that stay inside a
block are routed by ELK; nets that cross blocks are routed afterwards by the
deterministic channel router in the emitter.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .kicadlib import SymbolInfo, SymbolLibrary
from .layout import is_power_net, pin_abs, pin_outward
from .schema import IR

GRID = 1.27
NODE_PAD = 7.62
MIN_HALF = 7.62

import os

_SPACING = os.environ.get("KICAD_PCB_AGENT_ELK_SPACING")
if _SPACING:
    _NODE_SP, _LAYER_SP = _SPACING.split(",")

BLOCK_OPTIONS = {
    "elk.algorithm": "layered",
    "elk.direction": "RIGHT",
    "elk.edgeRouting": "ORTHOGONAL",
    "elk.spacing.nodeNode": _SPACING.split(",")[0] if _SPACING else "10",
    "elk.layered.spacing.nodeNodeBetweenLayers": _SPACING.split(",")[1] if _SPACING else "14",
    "elk.spacing.edgeNode": "14",
    "elk.spacing.edgeEdge": "9",
    "elk.layered.nodePlacement.strategy": "BRANDES_KOEPF",
    "elk.layered.crossingMinimization.strategy": "LAYER_SWEEP",
    "elk.layered.considerModelOrder.strategy": "PREFER_EDGES",
    "elk.portConstraints": "FIXED_SIDE",
}

#: Extra ELK options for experiments, e.g.
#: ``KICAD_PCB_AGENT_ELK_OPTS='{"elk.direction": "DOWN"}'``.
_EXTRA = os.environ.get("KICAD_PCB_AGENT_ELK_OPTS", "").strip()
if _EXTRA:
    try:
        BLOCK_OPTIONS.update(json.loads(_EXTRA))
    except ValueError:
        pass


@dataclass
class ElkLayout:
    placements: dict[str, tuple[float, float]] = field(default_factory=dict)
    rotations: dict[str, int] = field(default_factory=dict)
    wires: dict[str, list[tuple[str, str, list[tuple[float, float]]]]] = field(default_factory=dict)
    blocks: list[tuple[str, float, float, float, float]] = field(default_factory=list)


def _side_rot(pin, rotation: int) -> str:
    ox, oy = pin_outward(rotation, pin)
    if abs(ox) >= abs(oy):
        return "EAST" if ox > 0 else "WEST"
    return "SOUTH" if oy > 0 else "NORTH"


ROTATION = {"R": 90, "C": 90, "L": 90, "FB": 90}


def _rotation_for(comp) -> int:
    prefix = "".join(ch for ch in comp.ref if ch.isalpha())
    return ROTATION.get(prefix, 0)


def _half_sizes(info: SymbolInfo, unit: int, rotation: int = 0) -> tuple[float, float]:
    xs, ys = [], []
    for pin in info.pins_of(unit):
        if pin.hidden:
            continue
        dx, dy = pin_abs(0.0, 0.0, rotation, pin)
        xs.append(dx)
        ys.append(dy)
    hw = max([MIN_HALF] + [abs(x) + NODE_PAD for x in xs])
    hh = max([MIN_HALF] + [abs(y) + NODE_PAD for y in ys])
    return round(hw, 2), round(hh, 2)


def _build_block_graph(ir: IR, libs: SymbolLibrary, comps, options: dict | None = None) -> tuple[dict, dict]:
    children = []
    halves: dict[str, tuple[float, float]] = {}
    token_to_port: dict[str, str] = {}
    port_token: dict[str, str] = {}
    rotations: dict[str, int] = {}
    for comp in comps:
        info = libs.resolve(comp.lib_id)
        rot = _rotation_for(comp)
        rotations[comp.key] = rot
        hw, hh = _half_sizes(info, comp.unit, rot)
        halves[comp.key] = (hw, hh)
        node_ports = []
        for i, pin in enumerate(p for p in info.pins_of(comp.unit) if not p.hidden):
            pid = f"{comp.key}/p{i}"
            dx, dy = pin_abs(0.0, 0.0, rot, pin)
            token_to_port[f"{comp.ref}:{pin.number}"] = pid
            port_token[pid] = f"{comp.ref}:{pin.number}"
            if pin.name and pin.name not in ("", "~"):
                token_to_port[f"{comp.ref}:{pin.name}"] = pid
            node_ports.append(
                {
                    "id": pid,
                    "x": round(hw + dx, 2),
                    "y": round(hh + dy, 2),
                    "width": 0,
                    "height": 0,
                    "layoutOptions": {"elk.port.side": _side_rot(pin, rot)},
                }
            )
        children.append(
            {
                "id": comp.key,
                "width": round(2 * hw, 2),
                "height": round(2 * hh, 2),
                "ports": node_ports,
            }
        )

    edges = []
    for net in ir.nets:
        if is_power_net(net.name, net.cls):
            continue
        members: list[str] = []
        broken = False
        for token in net.pins:
            pid = token_to_port.get(token)
            if pid is None:
                broken = True
                break
            if pid not in members:
                members.append(pid)
        if broken or len(members) < 2:
            continue
        for prev, other in zip(members, members[1:]):
            edges.append(
                {"id": f"{net.name}::{prev}::{other}", "sources": [prev], "targets": [other]}
            )
    graph = {
        "id": "block",
        "layoutOptions": dict(BLOCK_OPTIONS, **(options or {})),
        "children": children,
        "edges": edges,
    }
    return graph, {"halves": halves, "port_token": port_token, "rotations": rotations}




def _port_positions(result: dict) -> dict[str, tuple[float, float]]:
    """Absolute (x, y) of every port in an ELK result."""
    pos: dict[str, tuple[float, float]] = {}
    for node in result.get("children", []):
        nx, ny = node.get("x", 0.0), node.get("y", 0.0)
        for port in node.get("ports", []) or []:
            pos[port["id"]] = (nx + port.get("x", 0.0), ny + port.get("y", 0.0))
    return pos


def _apply_port_indices(graph: dict, result: dict) -> None:
    """Order each node's ports along its side by where their nets go.

    ELK lays nodes out by layers; without ``elk.port.index`` the ports keep the
    order the symbol declares, so two nets entering the same side cross each
    other even when the targets are already in the right vertical order.  A
    barycenter pass over the first layout tells us that order.
    """
    pos = _port_positions(result)
    neighbours: dict[str, list[tuple[str, float]]] = {}
    for edge in result.get("edges", []):
        srcs = edge.get("sources") or []
        tgts = edge.get("targets") or []
        if len(srcs) != 1 or len(tgts) != 1:
            continue
        a, b = srcs[0], tgts[0]
        pa, pb = pos.get(a), pos.get(b)
        if pa is None or pb is None:
            continue
        neighbours.setdefault(a, []).append((b, pb[1]))
        neighbours.setdefault(b, []).append((a, pa[1]))

    for node in graph.get("children", []):
        ports = node.get("ports", []) or []
        per_side: dict[str, list[tuple[float, int, dict]]] = {}
        for i, port in enumerate(ports):
            side = (port.get("layoutOptions") or {}).get("elk.port.side", "EAST")
            linked = neighbours.get(port["id"], [])
            key = sum(y for _, y in linked) / len(linked) if linked else float(i)
            per_side.setdefault(side, []).append((key, i, port))
        reverse = os.environ.get("KICAD_PCB_AGENT_ELK_PORTS", "1") == "rev"
        for side, entries in per_side.items():
            entries.sort(key=lambda e: (e[0], e[1]), reverse=reverse)
            for index, (_, _, port) in enumerate(entries):
                port.setdefault("layoutOptions", {})["elk.port.index"] = str(index)


def _run_elk(graph: dict, server_dir: Path) -> dict:
    node = server_dir / "layout.js"
    # The OS temp dir is writable in the app process; using cwd broke inside
    # sandboxed agents (WinError 5 while cleaning the temp tree).
    tmp_path = Path.cwd()
    token = uuid.uuid4().hex[:8]
    try:
        gin = tmp_path / f".elk-graph-{token}.json"
        gout = tmp_path / f".elk-layout-{token}.json"
        gin.write_text(json.dumps(graph), encoding="utf-8")
        proc = subprocess.run(
            ["node", str(node), str(gin), str(gout)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"elk failed: {proc.stderr.strip()[:800]}")
        return json.loads(gout.read_text(encoding="utf-8"))
    finally:
        for leftover in (gin, gout):
            try:
                leftover.unlink()
            except OSError:
                pass


def _orthogonalize(points, start, end):
    pts = [start] + list(points[1:-1]) + [end]
    out = [pts[0]]
    for nxt in pts[1:]:
        px, py = out[-1]
        nx, ny = nxt
        if abs(px - nx) > 1e-6 and abs(py - ny) > 1e-6:
            out.append((nx, py))
        out.append((nx, ny))
    clean = []
    for p in out:
        if not clean or (abs(clean[-1][0] - p[0]) > 1e-6 or abs(clean[-1][1] - p[1]) > 1e-6):
            clean.append(p)
    return clean


def _layout_block(ir: IR, libs: SymbolLibrary, comps, server_dir: Path, options: dict | None = None):
    graph, meta = _build_block_graph(ir, libs, comps, options)
    if not graph.get("edges"):
        # A block whose parts share no signal net (power entry, decoupling,
        # connectors) has nothing for ELK to layer; pack it in one row instead
        # of letting it collapse into a tall column.
        centres: dict[str, tuple[float, float]] = {}
        cursor = 0.0
        for node in graph["children"]:
            hw, hh = meta["halves"][node["id"]]
            centres[node["id"]] = (cursor + hw, 0.0)
            cursor += 2 * hw + 12.7
        return centres, meta, {}
    result = _run_elk(graph, server_dir)
    if (
        graph.get("edges")
        and (options or {}).get("elk.portConstraints") == "FIXED_ORDER"
        and os.environ.get("KICAD_PCB_AGENT_ELK_PORTS", "1") != "0"
    ):
        # Second pass with barycenter port order: same nodes, cleaner crossings.
        _apply_port_indices(graph, result)
        try:
            refined = _run_elk(graph, server_dir)
            if refined.get("children"):
                result = refined
        except RuntimeError:
            pass
    centres = {}
    for node in result.get("children", []):
        hw, hh = meta["halves"][node["id"]]
        centres[node["id"]] = (node["x"] + hw, node["y"] + hh)
    wires: dict[str, list[tuple[str, str, list[tuple[float, float]]]]] = {}
    port_token = meta["port_token"]
    for edge in result.get("edges", []):
        net = edge["id"].split("::")[0]
        src_tok = port_token.get(edge["sources"][0])
        dst_tok = port_token.get(edge["targets"][0])
        if src_tok is None or dst_tok is None:
            continue
        for section in edge.get("sections", []) or []:
            pts = [(section["startPoint"]["x"], section["startPoint"]["y"])]
            for bend in section.get("bendPoints", []) or []:
                pts.append((bend["x"], bend["y"]))
            pts.append((section["endPoint"]["x"], section["endPoint"]["y"]))
            wires.setdefault(net, []).append((src_tok, dst_tok, pts))
    return centres, meta, wires


def layout_design(
    ir: IR, libs: SymbolLibrary, server_dir: Path, options: dict | None = None
) -> ElkLayout:
    """Lay the design out block by block.

    ``options`` overrides :data:`BLOCK_OPTIONS` for this run, which lets the
    caller try a couple of ELK strategies and keep the best drawing.
    """
    # Power-only units (the VCC/GND half of a logic package) and decoupling caps
    # belong with the rails, not in the middle of the signal flow.
    power_nets = set()
    for net in ir.nets:
        if is_power_net(net.name, net.cls):
            power_nets.update(net.pins)
    groups: dict[str, list] = {}
    for comp in ir.components:
        info = libs.resolve(comp.lib_id)
        pins = [
            f"{comp.ref}:{p.number}"
            for p in info.pins_of(comp.unit)
            if not p.hidden
        ]
        power_only = bool(pins) and all(t in power_nets for t in pins)
        block = comp.block or "main"
        if power_only and not any(k in block for k in ("power", "decoup", "supply")):
            block = "power_input_decoupling"
        groups.setdefault(block, []).append(comp)
    order = sorted(groups, key=lambda name: (name not in ("power", "supply"), name))

    placements: dict[str, tuple[float, float]] = {}
    wires: dict[str, list[tuple[str, str, list[tuple[float, float]]]]] = {}
    blocks: list[tuple[str, float, float, float, float]] = []
    rotations: dict[str, int] = {}
    cursor_y = 40.64
    for name in order:
        comps = groups[name]
        centres, meta, block_wires = _layout_block(ir, libs, comps, server_dir, options)
        halves = meta["halves"]
        rotations.update(meta["rotations"])
        if not centres:
            continue
        min_x = min(cx - halves[k][0] for k, (cx, cy) in centres.items())
        min_y = min(cy - halves[k][1] for k, (cx, cy) in centres.items())
        max_x = max(cx + halves[k][0] for k, (cx, cy) in centres.items())
        max_y = max(cy + halves[k][1] for k, (cx, cy) in centres.items())
        shift_x = 38.1 - min_x
        shift_y = cursor_y - min_y
        for key, (cx, cy) in centres.items():
            placements[key] = (
                round((cx + shift_x) / GRID) * GRID,
                round((cy + shift_y) / GRID) * GRID,
            )
        for net, paths in block_wires.items():
            converted = []
            for src, dst, path in paths:
                converted.append(
                    (
                        src,
                        dst,
                        [
                            (round((x + shift_x) / GRID) * GRID, round((y + shift_y) / GRID) * GRID)
                            for x, y in path
                        ],
                    )
                )
            wires.setdefault(net, []).extend(converted)
        blocks.append(
            (
                name,
                max(25.4, min_x + shift_x - 5.08),
                cursor_y - 16.51,
                max_x + shift_x + 10.16,
                max_y + shift_y + 10.16,
            )
        )
        cursor_y = max_y + shift_y + 10.16 + 20.32

    return ElkLayout(placements=placements, rotations=rotations, wires=wires, blocks=blocks)
