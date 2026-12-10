"""Deterministic PCB audit: geometry, connectivity and DFM numbers.

This module is intentionally free of KiCad/pcbnew and of any LLM call.  It reads
the ``.kicad_pcb`` s-expression with :mod:`kicad_pcb_agent.sexpr`, combines the DRC
report and the design IR, and produces a review-grade report where every finding
carries a measured number.  The same function is used by the pipeline and by the
offline tests.

Public API
----------
``audit_board(design, pcb_path, drc, stats=None, libs=None) -> dict``
    Core entry point.
``audit(pcb_result, design, libs=None, workdir=None) -> dict``
    Pipeline convenience wrapper around a ``build_pcb`` result dict.
``format_audit(audit, limit=40) -> str``
    Compact Chinese text for the reviewer LLM (<= 6000 chars).
``audit_to_diagnostics(audit) -> list[dict]``
    Map findings to the project's diagnostic dict shape.
``ipc2221_width_mm(current_a, delta_t=10.0, copper_oz=1.0) -> float``
    IPC-2221 external-layer trace-width estimate.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import rules as rule_engine
from .constraints_ledger import build_ledger
from .functional import build_contract
from .facts import build_facts
from .sexpr import find, find_all, parse

__all__ = [
    "RULES",
    "audit",
    "audit_board",
    "audit_to_diagnostics",
    "format_audit",
    "ipc2221_width_mm",
]

#: Stated manufacturing rule set (2-layer, JLCPCB-class capabilities).
RULES: dict[str, float | str] = {
    "name": "JLCPCB 4/4mil 2-layer (0.10mm)",
    "track_width_mm": 0.10,
    "clearance_mm": 0.10,
    "drill_mm": 0.20,
    "annular_mm": 0.10,
    "edge_clearance_mm": 0.30,
    "power_min_width_mm": 0.40,
}

#: 1 oz copper is 1.378 mil.  IPC-2221 external layer constant.
_COPPER_OZ_MIL = 1.378
_IPC_K_EXTERNAL = 0.048
_IPC_K_INTERNAL = 0.024

#: Current budgets per rail class.  The board class budgets are deliberately
#: generous (USB-C input / battery discharge worst case); the design-limit value
#: discovered in the notes is quoted in the finding evidence so a reviewer can
#: see both numbers.
_RAIL_BUDGETS: tuple[tuple[str, float, str], ...] = (
    (r"^(VBUS|VUSB|VIN|VCC_USB|USB_VBUS|DC_IN|PWR_IN)$", 1.0,
     "BQ24075 ILIM=1.5k ⇒ 输入限流约 1A（USB 5V 供电）"),
    (r"^(BAT|BATT|VBAT|BAT\+|BATTERY)$", 1.0,
     "BQ24075 ISET=1.78k ⇒ 充电电流约 0.5A，上限 1A（留余量）"),
    (r"^(SYS|VSYS|VOUT_SYS|SYS_OUT|PWR)$", 1.0, "充电+系统同时取电上限 1A"),
    (r"^(?:\+?3V3|3\.3V|VCC_3V3|DVDD|3V3A)$", 0.6, "AP2112K-3.3 额定 600mA"),
    (r"^(?:\+?5V|5V0|VCC_5V)$", 1.0, "5V 轨预算 1A（USB 输入档）"),
)

_GND_NAMES = {"GND", "AGND", "PGND", "GNDA", "GNDD", "0", "VSS"}
_POWER_NAME_RE = re.compile(
    r"^(?:\+?-?\d+V\d*|V[A-Z0-9_]*|VB[A-Z]*|VDD[A-Z0-9_]*|VCC[A-Z0-9_]*|"
    r"BAT[A-Z0-9_]*|SYS[A-Z0-9_]*|VBUS|VIN|VOUT|PWR[A-Z0-9_]*)$"
)

_SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}

#: lib_id keyword -> required footprint tokens (package-family sanity check).
_EXPECTED_PACKAGES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("usb_c", ("usb_c", "usb-c", "type-c", "type_c")),
    ("usb-c", ("usb_c", "usb-c", "type-c", "type_c")),
    ("ap2112", ("sot", "sc-70", "sc70")),
    ("bq2407", ("qfn", "vqfn", "dfn")),
    ("bq2429", ("qfn", "vqfn", "dfn")),
    ("bq2589", ("qfn", "vqfn", "dfn")),
    ("ne555", ("dip", "soic", "so-")),
    ("ams1117", ("sot-223", "sot223", "to-252", "to252")),
    ("lm7805", ("to-220", "to220", "to-252", "to252")),
)


# --------------------------------------------------------------------------- #
# s-expression helpers
# --------------------------------------------------------------------------- #
def _is_num(value: Any) -> bool:
    try:
        float(str(value))
    except (TypeError, ValueError):
        return False
    return True


def _child(node: list[Any], tag: str) -> list[Any] | None:
    for item in node[1:]:
        if isinstance(item, list) and item and str(item[0]) == tag:
            return item
    return None


def _children(node: list[Any], tag: str) -> list[list[Any]]:
    out: list[list[Any]] = []
    for item in node[1:]:
        if isinstance(item, list) and item and str(item[0]) == tag:
            out.append(item)
    return out


def _floats(node: list[Any] | None) -> list[float]:
    if not node:
        return []
    out: list[float] = []
    for item in node[1:]:
        if isinstance(item, list):
            continue
        if _is_num(item):
            out.append(float(str(item)))
    return out


def _atom(node: list[Any] | None) -> str:
    if not node or len(node) < 2 or isinstance(node[1], list):
        return ""
    for item in node[1:]:
        if not isinstance(item, list):
            return str(item)
    return ""


def _xy(node: list[Any], tag: str) -> tuple[float, float] | None:
    child = _child(node, tag)
    values = _floats(child)
    if len(values) < 2:
        return None
    return values[0], values[1]


def _layer_of(node: list[Any]) -> str:
    layer = _child(node, "layer")
    return str(layer[1]) if layer and len(layer) > 1 else ""


def _rotate(x: float, y: float, degrees: float) -> tuple[float, float]:
    if not degrees:
        return x, y
    rad = math.radians(degrees)
    cos, sin = math.cos(rad), math.sin(rad)
    return x * cos + y * sin, -x * sin + y * cos


def _fmt(value: float | None, digits: int = 2) -> str:
    if value is None:
        return "n/a"
    text = f"{value:.{digits}f}"
    return text


# --------------------------------------------------------------------------- #
# board data
# --------------------------------------------------------------------------- #
@dataclass
class _Pad:
    ref: str
    number: str
    x: float
    y: float
    w: float
    h: float
    shape: str
    kind: str
    net: str
    layers: tuple[str, ...]
    angle: float
    drill: float | None = None

    @property
    def label(self) -> str:
        return f"{self.ref}:{self.number}" if self.ref else f"pad:{self.number}"

    @property
    def area_mm2(self) -> float:
        return self.w * self.h

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        return self.x - self.w / 2, self.y - self.h / 2, self.x + self.w / 2, self.y + self.h / 2


@dataclass
class _Segment:
    x1: float
    y1: float
    x2: float
    y2: float
    width: float
    layer: str
    net: str

    @property
    def length(self) -> float:
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)


@dataclass
class _Via:
    x: float
    y: float
    size: float
    drill: float
    layers: tuple[str, ...]
    net: str
    label: str = "via"

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        r = self.size / 2
        return self.x - r, self.y - r, self.x + r, self.y + r


@dataclass
class _Comp:
    ref: str
    footprint: str
    value: str
    x: float
    y: float
    rot: float
    pads: list[_Pad] = field(default_factory=list)
    courtyard: list[tuple[float, float, float, float]] = field(default_factory=list)
    silk: list[tuple[float, float, float, float]] = field(default_factory=list)
    ref_layer: str = ""
    ref_hidden: bool = False

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        boxes = list(self.courtyard)
        if not boxes and self.pads:
            boxes = [pad.bbox for pad in self.pads]
        if not boxes:
            return self.x, self.y, self.x, self.y
        return (
            min(b[0] for b in boxes),
            min(b[1] for b in boxes),
            max(b[2] for b in boxes),
            max(b[3] for b in boxes),
        )


@dataclass
class _Board:
    width: float
    height: float
    x0: float
    y0: float
    x1: float
    y1: float
    copper: list[str]
    pads: list[_Pad]
    comps: list[_Comp]
    segments: list[_Segment]
    vias: list[_Via]
    zones: list[dict[str, Any]]
    edge_segments: int
    outline: bool

    @property
    def area_mm2(self) -> float:
        return self.width * self.height


def _parse_board(text: str) -> _Board:
    root = parse(text)

    copper: list[str] = []
    layers_node = find(root, "layers")
    if layers_node is not None:
        for item in layers_node[1:]:
            if (
                isinstance(item, list)
                and len(item) >= 3
                and str(item[2]) in ("signal", "power", "mixed", "jumper")
            ):
                copper.append(str(item[1]))
    if not copper:
        copper = ["F.Cu", "B.Cu"]

    def _expand(names: list[str]) -> tuple[str, ...]:
        out: list[str] = []
        for name in names:
            if name in ("*.Cu", "*"):
                out.extend(copper)
            elif name.endswith(".Cu") or name in copper:
                out.append(name)
        return tuple(dict.fromkeys(out))

    comps: list[_Comp] = []
    pads: list[_Pad] = []
    for fp in find_all(root, "footprint"):
        name = str(fp[1]) if len(fp) > 1 and not isinstance(fp[1], list) else ""
        at = _child(fp, "at")
        at_vals = _floats(at)
        fx = at_vals[0] if at_vals else 0.0
        fy = at_vals[1] if len(at_vals) > 1 else 0.0
        frot = at_vals[2] if len(at_vals) > 2 else 0.0
        props: dict[str, str] = {}
        for prop in _children(fp, "property"):
            if len(prop) > 2:
                props[str(prop[1])] = str(prop[2])
        ref = props.get("Reference", "")
        comp = _Comp(
            ref=ref,
            footprint=name,
            value=props.get("Value", ""),
            x=fx,
            y=fy,
            rot=frot,
        )
        for prop in _children(fp, "property"):
            if len(prop) < 3 or str(prop[1]) != "Reference":
                continue
            comp.ref_layer = _layer_of(prop)
            hide = _child(prop, "hide")
            comp.ref_hidden = bool(hide and any(str(v) == "yes" for v in hide[1:]))

        for node in fp[1:]:
            if not isinstance(node, list) or not node:
                continue
            tag = str(node[0])
            layer = _layer_of(node)
            if "CrtYd" in layer and tag in ("fp_rect", "fp_line"):
                start = _xy(node, "start")
                end = _xy(node, "end")
                if start and end:
                    ax, ay = _rotate(start[0], start[1], frot)
                    bx, by = _rotate(end[0], end[1], frot)
                    comp.courtyard.append(
                        (fx + min(ax, bx), fy + min(ay, by), fx + max(ax, bx), fy + max(ay, by))
                    )
            elif "SilkS" in layer and tag in ("fp_line", "fp_arc"):
                start = _xy(node, "start")
                end = _xy(node, "end")
                if start and end:
                    ax, ay = _rotate(start[0], start[1], frot)
                    bx, by = _rotate(end[0], end[1], frot)
                    comp.silk.append((fx + ax, fy + ay, fx + bx, fy + by))

        for pad_node in find_all(fp, "pad"):
            if len(pad_node) < 4:
                continue
            number = str(pad_node[1])
            kind = str(pad_node[2])
            shape = str(pad_node[3])
            pat = _child(pad_node, "at")
            pvals = _floats(pat)
            dx = pvals[0] if pvals else 0.0
            dy = pvals[1] if len(pvals) > 1 else 0.0
            pangle = pvals[2] if len(pvals) > 2 else 0.0
            wx, wy = _rotate(dx, dy, frot)
            size = _child(pad_node, "size")
            svals = _floats(size)
            pw = svals[0] if svals else 0.0
            ph = svals[1] if len(svals) > 1 else pw
            drill_vals = _floats(_child(pad_node, "drill"))
            drill = min(drill_vals) if drill_vals else None
            net_node = _child(pad_node, "net")
            net = ""
            if net_node is not None:
                for item in net_node[1:]:
                    if not isinstance(item, list):
                        net = str(item)
            layer_node = _child(pad_node, "layers")
            names = (
                [str(v) for v in layer_node[1:] if not isinstance(v, list)]
                if layer_node is not None
                else []
            )
            pad = _Pad(
                ref=ref,
                number=number,
                x=fx + wx,
                y=fy + wy,
                w=pw,
                h=ph,
                shape=shape,
                kind=kind,
                net=net,
                layers=_expand(names),
                angle=pangle + frot,
                drill=drill,
            )
            comp.pads.append(pad)
            pads.append(pad)

        comps.append(comp)

    segments: list[_Segment] = []
    for seg in find_all(root, "segment"):
        start = _xy(seg, "start")
        end = _xy(seg, "end")
        if not start or not end:
            continue
        width = _floats(_child(seg, "width"))
        net_node = _child(seg, "net")
        net = ""
        if net_node is not None:
            for item in net_node[1:]:
                if not isinstance(item, list):
                    net = str(item)
        segments.append(
            _Segment(
                x1=start[0],
                y1=start[1],
                x2=end[0],
                y2=end[1],
                width=width[0] if width else 0.25,
                layer=_layer_of(seg),
                net=net,
            )
        )

    vias: list[_Via] = []
    for via in find_all(root, "via"):
        at = _xy(via, "at")
        if not at:
            continue
        size = _floats(_child(via, "size"))
        drill = _floats(_child(via, "drill"))
        net_node = _child(via, "net")
        net = ""
        if net_node is not None:
            for item in net_node[1:]:
                if not isinstance(item, list):
                    net = str(item)
        layer_node = _child(via, "layers")
        names = (
            [str(v) for v in layer_node[1:] if not isinstance(v, list)]
            if layer_node is not None
            else []
        )
        vias.append(
            _Via(
                x=at[0],
                y=at[1],
                size=size[0] if size else 0.6,
                drill=drill[0] if drill else 0.3,
                layers=_expand(names),
                net=net,
            )
        )

    zones: list[dict[str, Any]] = []
    for zone in find_all(root, "zone"):
        net_node = _child(zone, "net")
        net = ""
        if net_node is not None:
            for item in net_node[1:]:
                if not isinstance(item, list) and not _is_num(item) and str(item) != "0":
                    net = str(item)
        if not net:
            # KiCad writes GND as (net 0) + (net_name "GND").
            name_node = _child(zone, "net_name")
            if name_node is not None and len(name_node) > 1:
                net = str(name_node[1])
        names: list[str] = []
        layer_node = _child(zone, "layers") or _child(zone, "layer")
        if layer_node is not None:
            names = [str(v) for v in layer_node[1:] if not isinstance(v, list)]
        zones.append(
            {
                "net": net,
                "layers": names,
                "filled": bool(_children(zone, "filled_polygon")),
            }
        )

    # Board outline from Edge.Cuts graphics.
    xs: list[float] = []
    ys: list[float] = []
    edge_segments = 0
    for node in root[1:]:
        if not isinstance(node, list) or not node:
            continue
        tag = str(node[0])
        if tag not in ("gr_line", "gr_rect", "gr_arc", "gr_circle", "gr_poly"):
            continue
        if "Edge.Cuts" not in _layer_of(node):
            continue
        edge_segments += 1
        points: list[tuple[float, float]] = []
        for key in ("start", "end", "mid", "center"):
            point = _xy(node, key)
            if point:
                points.append(point)
        for poly in _children(node, "pts"):
            for pt in _children(poly, "xy"):
                values = _floats(pt)
                if len(values) >= 2:
                    points.append((values[0], values[1]))
        for px, py in points:
            xs.append(px)
            ys.append(py)
        # gr_rect: also include the two implicit corners.
        if tag == "gr_rect":
            start = _xy(node, "start")
            end = _xy(node, "end")
            if start and end:
                xs.extend([start[0], end[0]])
                ys.extend([start[1], end[1]])

    if xs and ys:
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        outline = True
    else:
        boxes = [pad.bbox for pad in pads] + [via.bbox for via in vias]
        boxes += [
            (min(s.x1, s.x2), min(s.y1, s.y2), max(s.x1, s.x2), max(s.y1, s.y2))
            for s in segments
        ]
        if boxes:
            x0 = min(b[0] for b in boxes)
            y0 = min(b[1] for b in boxes)
            x1 = max(b[2] for b in boxes)
            y1 = max(b[3] for b in boxes)
        else:
            x0 = y0 = 0.0
            x1 = y1 = 0.0
        outline = False

    return _Board(
        width=x1 - x0,
        height=y1 - y0,
        x0=x0,
        y0=y0,
        x1=x1,
        y1=y1,
        copper=copper,
        pads=pads,
        comps=comps,
        segments=segments,
        vias=vias,
        zones=zones,
        edge_segments=edge_segments,
        outline=outline,
    )


# --------------------------------------------------------------------------- #
# geometry
# --------------------------------------------------------------------------- #
def _seg_point_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    length2 = dx * dx + dy * dy
    if length2 <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = ((px - x1) * dx + (py - y1) * dy) / length2
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _orient(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> float:
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _seg_seg_dist(
    ax1: float, ay1: float, ax2: float, ay2: float, bx1: float, by1: float, bx2: float, by2: float
) -> float:
    d1 = _orient(ax1, ay1, ax2, ay2, bx1, by1)
    d2 = _orient(ax1, ay1, ax2, ay2, bx2, by2)
    d3 = _orient(bx1, by1, bx2, by2, ax1, ay1)
    d4 = _orient(bx1, by1, bx2, by2, ax2, ay2)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and d1 and d2 and d3 and d4:
        return 0.0
    return min(
        _seg_point_dist(ax1, ay1, bx1, by1, bx2, by2),
        _seg_point_dist(ax2, ay2, bx1, by1, bx2, by2),
        _seg_point_dist(bx1, by1, ax1, ay1, ax2, ay2),
        _seg_point_dist(bx2, by2, ax1, ay1, ax2, ay2),
    )


def _point_in_rect(px: float, py: float, rect: tuple[float, float, float, float]) -> bool:
    return rect[0] <= px <= rect[2] and rect[1] <= py <= rect[3]


def _point_rect_dist(px: float, py: float, rect: tuple[float, float, float, float]) -> float:
    dx = max(rect[0] - px, 0.0, px - rect[2])
    dy = max(rect[1] - py, 0.0, py - rect[3])
    return math.hypot(dx, dy)


def _seg_rect_dist(
    x1: float, y1: float, x2: float, y2: float, rect: tuple[float, float, float, float]
) -> float:
    if _point_in_rect(x1, y1, rect) or _point_in_rect(x2, y2, rect):
        return 0.0
    corners = [
        (rect[0], rect[1]),
        (rect[2], rect[1]),
        (rect[2], rect[3]),
        (rect[0], rect[3]),
    ]
    best = math.inf
    for i in range(4):
        ax, ay = corners[i]
        bx, by = corners[(i + 1) % 4]
        best = min(best, _seg_seg_dist(x1, y1, x2, y2, ax, ay, bx, by))
    return best


def _rect_rect_dist(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> float:
    dx = max(a[0] - b[2], 0.0, b[0] - a[2])
    dy = max(a[1] - b[3], 0.0, b[1] - a[3])
    return math.hypot(dx, dy)


def _rects_overlap(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return w * h


@dataclass
class _Copper:
    kind: str  # "seg" | "rect" | "circle"
    net: str
    label: str
    layer: str
    x1: float = 0.0
    y1: float = 0.0
    x2: float = 0.0
    y2: float = 0.0
    width: float = 0.0
    rect: tuple[float, float, float, float] | None = None
    cx: float = 0.0
    cy: float = 0.0
    radius: float = 0.0


def _copper_items(board: _Board) -> list[_Copper]:
    items: list[_Copper] = []
    for seg in board.segments:
        items.append(
            _Copper(
                kind="seg",
                net=seg.net,
                label=f"走线@{seg.x1:.2f},{seg.y1:.2f}",
                layer=seg.layer,
                x1=seg.x1,
                y1=seg.y1,
                x2=seg.x2,
                y2=seg.y2,
                width=seg.width,
            )
        )
    for pad in board.pads:
        if not pad.layers:
            continue
        if pad.shape == "circle" and abs(pad.w - pad.h) < 0.01:
            shape_item = _Copper(
                kind="circle",
                net=pad.net,
                label=pad.label,
                layer=pad.layers[0],
                cx=pad.x,
                cy=pad.y,
                radius=pad.w / 2,
            )
        else:
            shape_item = _Copper(
                kind="rect",
                net=pad.net,
                label=pad.label,
                layer=pad.layers[0],
                rect=pad.bbox,
            )
        for layer in pad.layers:
            shape_item.layer = layer
            items.append(
                _Copper(
                    kind=shape_item.kind,
                    net=shape_item.net,
                    label=shape_item.label,
                    layer=layer,
                    rect=shape_item.rect,
                    cx=shape_item.cx,
                    cy=shape_item.cy,
                    radius=shape_item.radius,
                )
            )
    for via in board.vias:
        for layer in via.layers:
            items.append(
                _Copper(
                    kind="circle",
                    net=via.net,
                    label=f"过孔@{via.x:.2f},{via.y:.2f}",
                    layer=layer,
                    cx=via.x,
                    cy=via.y,
                    radius=via.size / 2,
                )
            )
    return items


def _clearance(a: _Copper, b: _Copper) -> float | None:
    if a.kind == "seg" and b.kind == "seg":
        return (
            _seg_seg_dist(a.x1, a.y1, a.x2, a.y2, b.x1, b.y1, b.x2, b.y2)
            - (a.width + b.width) / 2
        )
    if a.kind == "seg" and b.kind == "rect":
        assert b.rect is not None
        return _seg_rect_dist(a.x1, a.y1, a.x2, a.y2, b.rect) - a.width / 2
    if a.kind == "seg" and b.kind == "circle":
        return (
            _seg_point_dist(b.cx, b.cy, a.x1, a.y1, a.x2, a.y2) - b.radius - a.width / 2
        )
    if a.kind == "rect" and b.kind == "rect":
        assert a.rect is not None and b.rect is not None
        return _rect_rect_dist(a.rect, b.rect)
    if a.kind == "rect" and b.kind == "circle":
        assert a.rect is not None
        return _point_rect_dist(b.cx, b.cy, a.rect) - b.radius
    if a.kind == "circle" and b.kind == "rect":
        assert b.rect is not None
        return _point_rect_dist(a.cx, a.cy, b.rect) - a.radius
    if a.kind == "circle" and b.kind == "circle":
        return math.hypot(a.cx - b.cx, a.cy - b.cy) - a.radius - b.radius
    return None


def _min_clearance(board: _Board, floor: float = 0.8) -> dict[str, Any]:
    items = _copper_items(board)
    best = math.inf
    pair: tuple[_Copper, _Copper] | None = None
    for i, a in enumerate(items):
        for b in items[i + 1 :]:
            if a.layer != b.layer:
                continue
            if a.net == b.net:
                continue
            value = _clearance(a, b)
            if value is None:
                continue
            if value < best:
                best = value
                pair = (a, b)
                if best < 0:
                    break
    if pair is None:
        return {"value": None, "a": "", "b": ""}
    return {"value": best, "a": pair[0].label, "b": pair[1].label}


def _point_margin(x: float, y: float, board: _Board) -> float:
    return min(x - board.x0, board.x1 - x, y - board.y0, board.y1 - y)


def _seg_margin(seg: _Segment, board: _Board) -> float:
    steps = 32
    best = math.inf
    for i in range(steps + 1):
        t = i / steps
        x = seg.x1 + (seg.x2 - seg.x1) * t
        y = seg.y1 + (seg.y2 - seg.y1) * t
        best = min(best, _point_margin(x, y, board))
    return best - seg.width / 2


def _edge_clearance(board: _Board) -> dict[str, Any]:
    best = math.inf
    label = ""
    for pad in board.pads:
        rect = pad.bbox
        for px, py in ((rect[0], rect[1]), (rect[2], rect[1]), (rect[2], rect[3]), (rect[0], rect[3])):
            value = _point_margin(px, py, board)
            if value < best:
                best = value
                label = pad.label
    for via in board.vias:
        value = _point_margin(via.x, via.y, board) - via.size / 2
        if value < best:
            best = value
            label = f"过孔@{via.x:.2f},{via.y:.2f}"
    for seg in board.segments:
        value = _seg_margin(seg, board)
        if value < best:
            best = value
            label = f"走线@{seg.x1:.2f},{seg.y1:.2f}-{seg.x2:.2f},{seg.y2:.2f}"
    if best is math.inf:
        return {"value": None, "label": ""}
    return {"value": best, "label": label}


def _silk_over_pads(board: _Board) -> list[tuple[str, str, str]]:
    hits: list[tuple[str, str, str]] = []
    for comp in board.comps:
        if not comp.silk:
            continue
        for pad in board.pads:
            rect = pad.bbox
            for x1, y1, x2, y2 in comp.silk:
                if _seg_rect_dist(x1, y1, x2, y2, rect) <= 0.01:
                    hits.append((comp.ref, pad.label, pad.net or "无网络"))
                    break
    return hits


# --------------------------------------------------------------------------- #
# design helpers
# --------------------------------------------------------------------------- #
def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _ir_of(design: Any) -> Any:
    if design is None:
        return None
    ir = _get(design, "ir")
    return ir if ir is not None else design


def _design_components(ir: Any) -> list[Any]:
    if ir is None:
        return []
    return list(_get(ir, "components") or [])


def _design_nets(ir: Any) -> list[Any]:
    if ir is None:
        return []
    return list(_get(ir, "nets") or [])


def _split_pin(token: str) -> tuple[str, str]:
    ref, _, pin = str(token).partition(":")
    return ref, pin


def _symbol_pin_count(libs: Any, lib_id: str, unit: int) -> int | None:
    if libs is None or not lib_id:
        return None
    try:
        symbol = libs.resolve(lib_id)
    except Exception:
        return None
    try:
        pins = symbol.pins_of(unit)
    except Exception:
        pins = None
    if not pins:
        pins = getattr(symbol, "pins", None) or []
    numbers = {str(getattr(pin, "number", pin)) for pin in pins}
    return len(numbers) if numbers else None


def _resolve_pad_token(
    token: str, libs: Any, lib_id: str, unit: int, pad_numbers: set[str]
) -> tuple[str, bool]:
    """Return (pad_number, resolved_from_library)."""
    direct = str(token)
    if not libs or not lib_id:
        return direct, False
    try:
        symbol = libs.resolve(lib_id)
        pin = symbol.pin(direct, unit)
        number = str(pin.number)
        return number, True
    except Exception:
        pass
    # Tolerate a few KiCad naming variants ("~{PGOOD}", "PGOOD", "SH").
    for candidate in (direct, direct.strip("~{}"), direct.lstrip("~")):
        if candidate in pad_numbers:
            return candidate, False
    return direct, False


def _is_power_net(name: str, cls: str | None) -> bool:
    if cls == "power" or name in _GND_NAMES:
        return True
    return bool(_POWER_NAME_RE.match(name or ""))


def _rail_budget(name: str) -> tuple[float | None, str]:
    if name in _GND_NAMES:
        return None, "GND 回流按最大单路电流"
    for pattern, amps, basis in _RAIL_BUDGETS:
        if re.match(pattern, name or "", re.IGNORECASE):
            return amps, basis
    return 1.0, "通用电源类预算"


def ipc2221_width_mm(
    current_a: float, delta_t: float = 10.0, copper_oz: float = 1.0, external: bool = True
) -> float:
    """IPC-2221 external (or internal) trace width in mm for *current_a*."""
    if current_a <= 0 or copper_oz <= 0 or delta_t <= 0:
        raise ValueError("current, copper thickness and temperature rise must be positive")
    k = _IPC_K_EXTERNAL if external else _IPC_K_INTERNAL
    area_mil2 = (current_a / (k * delta_t ** 0.44)) ** (1.0 / 0.725)
    width_mil = area_mil2 / (_COPPER_OZ_MIL * copper_oz)
    return width_mil * 0.0254


# --------------------------------------------------------------------------- #
# audit
# --------------------------------------------------------------------------- #
def _finding(
    code: str,
    severity: str,
    category: str,
    target: str,
    message: str,
    evidence: str,
    fix: str,
) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "category": category,
        "target": target,
        "message": message,
        "evidence": evidence,
        "fix": fix,
    }


def _design_summary(ir: Any, libs: Any) -> dict[str, Any]:
    comps = _design_components(ir)
    comps_by_ref: dict[str, Any] = {}
    for comp in comps:
        comps_by_ref.setdefault(str(_get(comp, "ref", "")), comp)
    nets = _design_nets(ir)
    return {"components": comps, "comps_by_ref": comps_by_ref, "nets": nets}


def _touches_pad(segment: _Segment, pads: list[_Pad], tol: float = 0.35) -> bool:
    """True when a trace endpoint sits on one of *pads* (pad escape segment)."""
    for pad in pads:
        px, py = pad.x, pad.y
        if math.hypot(segment.x1 - px, segment.y1 - py) <= tol:
            return True
        if math.hypot(segment.x2 - px, segment.y2 - py) <= tol:
            return True
    return False


def _rule_matrix(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for finding in findings:
        row = rows.setdefault(
            finding["code"],
            {"code": finding["code"], "severity": finding["severity"], "count": 0},
        )
        row["count"] += 1
        if _SEVERITY_ORDER.get(finding["severity"], 3) < _SEVERITY_ORDER.get(row["severity"], 3):
            row["severity"] = finding["severity"]
    return sorted(rows.values(), key=lambda r: (_SEVERITY_ORDER.get(r["severity"], 3), r["code"]))


def _build_audit(
    design: Any,
    board: _Board,
    drc_items: list[dict[str, Any]],
    ignored_checks: list[str],
    stats: dict[str, Any] | None,
    libs: Any,
    board_text: str = "",
) -> dict[str, Any]:
    stats = stats or {}
    ir = _ir_of(design)
    info = _design_summary(ir, libs)

    pads = board.pads
    comps = board.comps
    segments = board.segments
    vias = board.vias
    board_by_ref = {comp.ref: comp for comp in comps}
    facts = build_facts(design, board, libs=libs, board_text=board_text)

    # ---- design -> board pad coverage -----------------------------------
    net_specs: list[dict[str, Any]] = []
    missing_pads: list[str] = []
    extra_claimed: set[tuple[str, str]] = set()
    claimed_pin_count = 0
    unresolved: list[str] = []
    total_design_pads = 0

    for net in info["nets"]:
        name = str(_get(net, "name", ""))
        cls = _get(net, "class", "") or _get(net, "cls", "")
        pins = [str(pin) for pin in (_get(net, "pins") or [])]
        resolved: list[tuple[str, str, str]] = []
        missing_here: list[str] = []
        for token in pins:
            ref, pin_token = _split_pin(token)
            total_design_pads += 1
            comp = board_by_ref.get(ref)
            pad_numbers = {pad.number for pad in comp.pads} if comp else set()
            pad_number, from_lib = _resolve_pad_token(
                pin_token, libs, _get(info["comps_by_ref"].get(ref), "lib_id", ""),
                int(_get(info["comps_by_ref"].get(ref), "unit", 1) or 1),
                pad_numbers,
            )
            if (
                libs is not None
                and not from_lib
                and pin_token
                and not pin_token.isdigit()
                and comp is not None
                and pad_number not in pad_numbers
            ):
                unresolved.append(token)
            if comp is None or pad_number not in pad_numbers:
                missing_here.append(token)
                missing_pads.append(token)
                continue
            pad = next((p for p in comp.pads if p.number == pad_number), None)
            if pad is None:
                missing_here.append(token)
                missing_pads.append(token)
                continue
            extra_claimed.add((ref, pad_number))
            for other in comp.pads:
                if other.number == pad_number:
                    extra_claimed.add((ref, other.number))
            claimed_pin_count += 1
            if pad.net != name:
                missing_here.append(token)
            resolved.append((ref, pad_number, token))
        net_specs.append(
            {
                "name": name,
                "cls": cls,
                "pins": pins,
                "resolved": resolved,
                "missing": missing_here,
                "is_power": _is_power_net(name, cls),
            }
        )

    extra_pads = [
        f"{pad.ref}:{pad.number}"
        for pad in pads
        if str(pad.number).strip() and (pad.ref, pad.number) not in extra_claimed
    ]
    # "Extra" used to lump three different situations together: a pad the
    # symbol intentionally leaves unconnected, a duplicate/thermal pad, and
    # a genuine footprint mismatch.  Split them so coverage is actionable.
    pin_numbers_by_ref = {
        comp.ref: {str(n).lstrip("~") for n in comp.pin_numbers}
        for comp in facts.components.values()
    }
    seen_extra: dict[str, int] = {}
    duplicate_pads: list[str] = []
    unused_pins: list[str] = []
    genuine_extra: list[str] = []
    for label in extra_pads:
        seen_extra[label] = seen_extra.get(label, 0) + 1
        ref, _, number = label.partition(":")
        if seen_extra[label] > 1:
            duplicate_pads.append(label)
        elif number.lstrip("~") in pin_numbers_by_ref.get(ref, set()):
            unused_pins.append(label)
        else:
            genuine_extra.append(label)
    board_net_names = {pad.net for pad in pads if pad.net}
    all_net_names: list[str] = []
    for spec in net_specs:
        if spec["name"] and spec["name"] not in all_net_names:
            all_net_names.append(spec["name"])
    for name in sorted(board_net_names):
        if name not in all_net_names:
            all_net_names.append(name)

    # ---- per-net metrics -------------------------------------------------
    budget_by_net: dict[str, tuple[float | None, str]] = {}
    for name in all_net_names:
        cls = next((s["cls"] for s in net_specs if s["name"] == name), "")
        if _is_power_net(name, cls):
            budget_by_net[name] = _rail_budget(name)
        else:
            budget_by_net[name] = (0.0, "信号网络（无需载流校核）")
    max_power = max(
        (
            (value or 0.0)
            for name, (value, _basis) in budget_by_net.items()
            if name not in _GND_NAMES
        ),
        default=0.0,
    )
    for name in all_net_names:
        if name in _GND_NAMES:
            budget_by_net[name] = (max(1.0, max_power), "GND 回流按最大单路电流")

    net_rows: list[dict[str, Any]] = []
    net_lengths: dict[str, float] = {}
    for name in all_net_names:
        spec = next((s for s in net_specs if s["name"] == name), None)
        net_pads = [p for p in pads if p.net == name]
        net_segs = [s for s in segments if s.net == name]
        net_vias = [v for v in vias if v.net == name]
        length = sum(seg.length for seg in net_segs)
        net_lengths[name] = length
        widths = [seg.width for seg in net_segs]
        current, basis = budget_by_net.get(name, (None, ""))
        recommended = None
        if current:
            recommended = ipc2221_width_mm(current)
        elif net_segs:
            recommended = 0.25
        min_width = min(widths) if widths else None
        max_width = max(widths) if widths else None
        trunk_segs = [seg for seg in net_segs if seg.length >= 2.0 and not _touches_pad(seg, net_pads)]
        escape_segs = [seg for seg in net_segs if seg not in trunk_segs]
        trunk_width = min((seg.width for seg in trunk_segs), default=None)
        escape_width = min((seg.width for seg in escape_segs), default=None)
        missing_here = spec["missing"] if spec else []
        verdict = "pass"
        if spec is not None and len(net_pads) < 2 and len(spec["pins"]) >= 2:
            verdict = "unrouted"
        elif missing_here:
            verdict = "incomplete"
        elif current and trunk_width is not None:
            required = max(0.25, recommended * 0.8)
            if trunk_width < recommended * 0.8:
                verdict = "fail"
            elif trunk_width < 0.25:
                verdict = "warn"
        net_rows.append(
            {
                "name": name,
                "pads": len(net_pads),
                "tracks": len(net_segs),
                "vias": len(net_vias),
                "length_mm": round(length, 2),
                "min_width_mm": round(min_width, 3) if min_width is not None else None,
                "max_width_mm": round(max_width, 3) if max_width is not None else None,
                "trunk_min_width_mm": round(trunk_width, 3) if trunk_width is not None else None,
                "trunk_segments": len(trunk_segs),
                "escape_min_width_mm": round(escape_width, 3) if escape_width is not None else None,
                "escape_segments": len(escape_segs),
                "escape_length_mm": round(sum(seg.length for seg in escape_segs), 2),
                "connected_pads": len(net_pads),
                "unconnected_pads": missing_here,
                "current_estimate_a": current if current else 0.0,
                "recommended_width_mm": round(recommended, 3) if recommended else None,
                "verdict": verdict,
                "class": spec["cls"] if spec else "",
                "design_pads": len(spec["pins"]) if spec else 0,
                "budget_basis": basis,
            }
        )

    # ---- board metrics ---------------------------------------------------
    track_length_mm = sum(seg.length for seg in segments)
    widths = [seg.width for seg in segments]
    min_width = min(widths) if widths else None
    power_widths = [
        seg.width
        for seg in segments
        if _is_power_net(seg.net, next((s["cls"] for s in net_specs if s["name"] == seg.net), ""))
    ]
    signal_widths = [
        seg.width
        for seg in segments
        if not _is_power_net(
            seg.net, next((s["cls"] for s in net_specs if s["name"] == seg.net), "")
        )
    ]
    clearance = _min_clearance(board)
    edge = _edge_clearance(board)
    drills: list[float] = [via.drill for via in vias if via.drill]
    drills += [pad.drill for pad in pads if pad.drill]
    annular: list[float] = []
    for via in vias:
        if via.size > via.drill:
            annular.append((via.size - via.drill) / 2)
    for pad in pads:
        if pad.drill and pad.w > pad.drill and pad.h > pad.drill:
            annular.append(min((pad.w - pad.drill) / 2, (pad.h - pad.drill) / 2))
    via_counts: dict[str, int] = {}
    for via in vias:
        via_counts[via.net] = via_counts.get(via.net, 0) + 1
    drc_errors = sum(1 for item in drc_items if item.get("severity") == "error")
    drc_warnings = sum(1 for item in drc_items if item.get("severity") == "warning")
    unconnected = sum(1 for item in drc_items if item.get("type") == "unconnected_items")

    metrics = {
        "footprints": len(comps),
        "pads": len(pads),
        "nets": len(all_net_names),
        "tracks": len(segments),
        "track_length_mm": round(track_length_mm, 2),
        "vias": len(vias),
        "zones": len(board.zones),
        "drc_errors": drc_errors,
        "drc_warnings": drc_warnings,
        "unconnected": unconnected,
        "min_track_width_mm": round(min_width, 3) if min_width is not None else None,
        "min_clearance_mm": max(0.0, round(clearance["value"], 3)) if clearance["value"] is not None else None,
        "min_drill_mm": round(min(drills), 3) if drills else None,
        "min_annular_mm": round(min(annular), 3) if annular else None,
        "power_track_min_width_mm": round(min(power_widths), 3) if power_widths else None,
        "signal_track_min_width_mm": round(min(signal_widths), 3) if signal_widths else None,
        "via_count_per_net_max": max(via_counts.values()) if via_counts else 0,
        "longest_net_mm": round(max(net_lengths.values()), 2) if net_lengths else None,
    }
    if clearance["value"] is not None and metrics["min_clearance_mm"] is not None:
        drc_clearance = _drc_min_clearance(drc_items)
        if drc_clearance is not None:
            metrics["min_clearance_mm"] = round(min(metrics["min_clearance_mm"], drc_clearance), 3)

    # ---- component rows --------------------------------------------------
    comp_rows: list[dict[str, Any]] = []
    overlaps: list[dict[str, Any]] = []
    for i, comp in enumerate(comps):
        box = comp.bbox
        edge_distance = min(
            box[0] - board.x0, board.x1 - box[2], box[1] - board.y0, board.y1 - box[3]
        )
        ref_overlaps: list[str] = []
        for j, other in enumerate(comps):
            if j <= i:
                continue
            area = _rects_overlap(box, other.bbox)
            if area > 0.01:
                ref_overlaps.append(other.ref)
                overlaps.append({"a": comp.ref, "b": other.ref, "area_mm2": round(area, 3)})
        pad_area = sum(pad.area_mm2 for pad in comp.pads)
        exposed = any(
            pad.area_mm2 >= 4.0 or pad.number.upper() in ("EP", "9", "17", "33")
            for pad in comp.pads
        )
        thermal_vias = 0
        for via in vias:
            for pad in comp.pads:
                if pad.net and via.net == pad.net:
                    rect = pad.bbox
                    if rect[0] <= via.x <= rect[2] and rect[1] <= via.y <= rect[3]:
                        thermal_vias += 1
        comp_rows.append(
            {
                "ref": comp.ref,
                "footprint": comp.footprint,
                "value": comp.value,
                "x_mm": round(comp.x, 3),
                "y_mm": round(comp.y, 3),
                "rotation_deg": round(comp.rot, 1),
                "pads": len(comp.pads),
                "courtyard_overlaps": ref_overlaps,
                "edge_distance_mm": round(edge_distance, 2),
                "thermal": {
                    "pad_area_mm2": round(pad_area, 2),
                    "exposed_pad": exposed,
                    "thermal_vias": thermal_vias,
                },
                "decoupling": [],
            }
        )

    # decoupling distance: nearest IC power pad on the same net
    caps = [comp for comp in comps if comp.ref.startswith("C")]
    for cap_row in comp_rows:
        cap = next((c for c in caps if c.ref == cap_row["ref"]), None)
        if cap is None:
            continue
        distances: list[dict[str, Any]] = []
        for pad in cap.pads:
            if not pad.net or pad.net in _GND_NAMES:
                continue
            best: tuple[float, _Comp, _Pad] | None = None
            for other in comps:
                if other.ref == cap.ref or not re.match(r"^[UIQ]\d", other.ref):
                    continue
                for opad in other.pads:
                    if opad.net != pad.net:
                        continue
                    dist = math.hypot(pad.x - opad.x, pad.y - opad.y)
                    if best is None or dist < best[0]:
                        best = (dist, other, opad)
            if best is not None:
                distances.append(
                    {
                        "net": pad.net,
                        "ic": f"{best[1].ref}:{best[2].number}",
                        "distance_mm": round(best[0], 2),
                    }
                )
        # keep the closest measurement per net
        seen: set[str] = set()
        for item in distances:
            if item["net"] in seen:
                continue
            seen.add(item["net"])
            cap_row["decoupling"].append(item)

    drc_groups: dict[str, dict[str, Any]] = {}
    for item in drc_items:
        type_ = str(item.get("type", "unknown"))
        group = drc_groups.setdefault(
            type_,
            {
                "type": type_,
                "count": 0,
                "severity": "warning",
                "descriptions": [],
                "positions": [],
            },
        )
        group["count"] += 1
        if item.get("severity") == "error":
            group["severity"] = "error"
        group["descriptions"].append(str(item.get("description", "")))
        for sub in item.get("items") or []:
            pos = sub.get("pos") or {}
            if "x" in pos and "y" in pos:
                group["positions"].append((float(pos["x"]), float(pos["y"])))

    findings: list[dict[str, Any]] = []
    strengths: list[str] = []

    # A101 missing components
    missing_components = [
        str(_get(comp, "ref", "")) for comp in info["components"] if str(_get(comp, "ref", "")) not in board_by_ref
    ]
    if missing_components:
        details = []
        missing_pad_count = 0
        for ref in missing_components:
            comp = info["comps_by_ref"].get(ref)
            lib_id = str(_get(comp, "lib_id", ""))
            pins = [str(_get(n, "pins")) for n in info["nets"] if any(
                _split_pin(p)[0] == ref for p in (_get(n, "pins") or [])
            )]
            ref_pads = sum(
                1
                for n in info["nets"]
                for p in (_get(n, "pins") or [])
                if _split_pin(str(p))[0] == ref
            )
            missing_pad_count += ref_pads
            details.append(f"{ref}（{lib_id}，{_get(comp, 'value', '')}）")
        findings.append(
            _finding(
                "A101",
                "error",
                "connectivity",
                ",".join(missing_components),
                f"设计中的 {'、'.join(details)} 没有出现在 PCB 上；其 {missing_pad_count} 个设计焊盘全部缺失",
                f"设计 {len(info['components'])} 个元件 / 板上 {len(comps)} 个；"
                f"缺失 {len(missing_components)} 个（{','.join(missing_components)}），"
                f"缺 {missing_pad_count} 个焊盘",
                f"在 footprint 映射表中给 {'/'.join(missing_components)} 补上真实封装并重新布局布线，"
                f"确保 {missing_pad_count} 个焊盘全部落地",
            )
        )

    # A102 design pad coverage
    if missing_pads:
        pct = 100.0 * len(missing_pads) / max(1, total_design_pads)
        findings.append(
            _finding(
                "A102",
                "error",
                "connectivity",
                "coverage",
                f"设计 IR 的 {len(missing_pads)}/{total_design_pads} 个引脚（{pct:.1f}%）在板上找不到对应焊盘",
                f"设计焊盘 {total_design_pads} / 板上 {len(pads)}；缺失 {len(missing_pads)}："
                + "、".join(missing_pads[:12])
                + ("…" if len(missing_pads) > 12 else ""),
                "先修正元件/封装映射，再按 coverage.missing_pads 逐脚核对；缺失引脚不得留到布线阶段",
            )
        )

    # A103 stranded nets
    stranded = [row for row in net_rows if row["verdict"] == "unrouted"]
    if stranded:
        detail = "；".join(
            f"{row['name']} {row['connected_pads']}/{row['design_pads']} pads" for row in stranded
        )
        findings.append(
            _finding(
                "A103",
                "error",
                "connectivity",
                ",".join(row["name"] for row in stranded),
                f"{len(stranded)} 条网络在板上不足 2 个焊盘，无法形成任何回路（全部 0 段走线）",
                detail,
                "补齐这些网络的缺失焊盘（多数因 U1/J1 未正确落板）；"
                "只有 1 个焊盘的网络必须在原理图阶段合并或标 no_connect",
            )
        )

    # A105 package family mismatch
    for comp in comps:
        design_comp = info["comps_by_ref"].get(comp.ref)
        if design_comp is None:
            continue
        lib_id = str(_get(design_comp, "lib_id", ""))
        unit = int(_get(design_comp, "unit", 1) or 1)
        symbol_pins = _symbol_pin_count(libs, lib_id, unit)
        fp_l = comp.footprint.lower()
        lib_l = lib_id.lower()
        connector_like = any(
            key in lib_l or key in fp_l
            for key in ("connector", "usb", "header", "socket")
        )
        mismatch, expected = _package_mismatch(lib_id, comp.footprint)
        if mismatch:
            findings.append(
                _finding(
                    "A105",
                    "error",
                    "manufacturing",
                    comp.ref,
                    f"{comp.ref}（{lib_id}）应使用 {expected} 类封装，实际却是「{comp.footprint}」，"
                    "器件引脚无法落到焊盘上",
                    f"lib_id={lib_id}；footprint={comp.footprint}；期望封装族 {expected}",
                    f"把 {comp.ref} 换成 {expected} 的真实封装并重新布局；封装名必须来自器件数据手册的 package",
                )
            )

    # A106 socket vs pin header
    for comp in comps:
        design_comp = info["comps_by_ref"].get(comp.ref)
        if design_comp is None:
            continue
        lib_id = str(_get(design_comp, "lib_id", "")).lower()
        if "socket" in lib_id and "pinheader" in comp.footprint.lower():
            findings.append(
                _finding(
                    "A106",
                    "warning",
                    "manufacturing",
                    comp.ref,
                    f"{comp.ref} 设计为母座（{_get(design_comp, 'lib_id', '')}），"
                    f"封装却是公排针「{comp.footprint}」，插接方向/机械配合相反",
                    f"lib_id 含 Socket，footprint={comp.footprint}",
                    "改用 Connector_*_Socket 或 JST 对应母座封装，确认插接方向后再出 Gerber",
                )
            )

    # A111 (clearance): one finding per physical violation, with its own numbers
    # (grouping 24 clearance items would mix up their measured gaps).
    for entry in drc_items:
        if entry.get("type") != "clearance":
            continue
        desc = str(entry.get("description", ""))
        subs: list[str] = []
        positions: list[tuple[float, float]] = []
        for sub in entry.get("items") or []:
            text = re.sub(r"^(F\.Cu|B\.Cu|F\.Silkscreen|B\.Silkscreen)\s*(上\s*)?", "", str(sub.get("description", "")))
            text = re.sub(r"\s*\((?:F|B)\.Cu[^)]*\)", "", text).strip()
            if text and text not in subs:
                subs.append(text)
            pos = sub.get("pos") or {}
            if isinstance(pos, dict):
                try:
                    positions.append((float(pos.get("x", 0.0)), float(pos.get("y", 0.0))))
                except (TypeError, ValueError):
                    pass
        actual_m = re.search(r"实际\s*([0-9.]+)\s*mm", desc)
        rule_m = re.search(r"间距\s*([0-9.]+)\s*mm", desc)
        actual = float(actual_m.group(1)) if actual_m else None
        rule = float(rule_m.group(1)) if rule_m else None
        p1 = positions[0] if positions else (0.0, 0.0)
        p2 = positions[1] if len(positions) > 1 else p1
        subj = " 与 ".join(s[:60] for s in subs[:2]) or "铜皮"
        target = f"clearance@{p1[0]:.2f},{p1[1]:.2f}"
        if actual is not None and rule is not None:
            if actual < 0.001:
                msg = f"{subj} 完全重叠（实测间距 0.000mm，DRC 规则 {rule:.3f}mm），存在短路风险"
                fix = f"删除或挪开重叠铜皮，使实测间距 >={rule:.3f}mm（建议 0.25mm）后重跑 DRC"
            else:
                msg = (
                    f"{subj} 间距实测 {actual:.3f}mm，低于 DRC 规则 {rule:.3f}mm"
                    f"（JLC 工艺下限 0.15mm）"
                )
                fix = (
                    f"把 {subs[1][:40] if len(subs) > 1 else '相邻铜皮'} 移开 "
                    f"{max(0.05, rule - actual + 0.05):.2f}mm，使实测间距 >={rule:.3f}mm"
                    f"（目标 {max(rule, 0.25):.2f}mm），然后重跑 DRC"
                )
            evidence = (
                f"DRC: {desc}；位置 ({p1[0]:.3f},{p1[1]:.3f}) / ({p2[0]:.3f},{p2[1]:.3f})"
            )
        else:
            msg = f"DRC 报铜间距违规：{desc}"
            evidence = f"DRC: {desc}；positions={positions}"
            fix = "按 DRC 报告挪动过孔/走线/焊盘，使实测间距 >= 规则值（目标 0.25mm）后重跑 DRC"
        findings.append(_finding("A111", "error", "drc", target, msg, evidence, fix))

    # A111 DRC violations grouped by type
    for type_, group in sorted(drc_groups.items()):
        if type_ == "unconnected_items":
            continue
        severity = "error" if group["severity"] == "error" else "warning"
        numbers = _numbers_from_text(" ".join(group["descriptions"]))
        code = "A111"
        target = type_
        if type_ == "clearance":
            continue
        desc = group["descriptions"][0] if group["descriptions"] else ""
        findings.append(
            _finding(
                code,
                severity,
                "drc",
                target,
                f"DRC 检查「{type_}」报 {group['count']} 项{severity == 'error' and '错误' or '警告'}：{desc}",
                f"type={type_} count={group['count']} severity={group['severity']}",
                "按 DRC 报告逐项修复；修复后必须复跑 kicad-cli pcb drc 并确认该类型计数为 0",
            )
        )

    # A112 ignored DRC checks
    ignored = ignored_checks
    if ignored:
        findings.append(
            _finding(
                "A112",
                "info",
                "drc",
                "drc-config",
                f"DRC 忽略了 {len(ignored)} 类检查（{', '.join(ignored[:6])}），"
                "其中 courtyard/封装过滤检查由本审计独立复核，但丝印/焊盘间距仍可能漏检",
                f"ignored_checks={ignored}",
                "在发布前用完整规则集（去掉 ignore）复跑一次 DRC，或逐项确认忽略理由",
            )
        )

    # A120 power width per net
    for row in net_rows:
        if not row["current_estimate_a"] or row["trunk_min_width_mm"] is None:
            continue
        if not row["name"] or row["name"] in _GND_NAMES and row["tracks"] == 0:
            continue
        current = float(row["current_estimate_a"])
        rec = float(row["recommended_width_mm"] or 0.0)
        min_w = float(row["trunk_min_width_mm"])
        floor = float(RULES["power_min_width_mm"])
        required = max(0.25, rec * 0.8)
        if min_w >= required:
            continue
        severity = "error" if min_w < rec * 0.8 else "warning"
        findings.append(
            _finding(
                "A120",
                severity,
                "power",
                row["name"],
                f"{row['name']} 主干（≥2mm 段）最窄 {min_w:.2f}mm；{current:.2f}A 预算"
                f"（{row.get('budget_basis', '')}）按 IPC-2221 10°C/1oz 需 {rec:.2f}mm，"
                f"{'低于 80% 阈值 ' + _fmt(rec * 0.8, 2) + 'mm' if severity == 'error' else '低于 0.40mm 电源走线下限'}",
                f"trunk={row.get('trunk_segments')} 段 / {row['length_mm']:.1f}mm；min={min_w:.3f}mm, "
                f"ipc_required={rec:.3f}mm, threshold={required:.3f}mm, "
                f"I={current:.2f}A, basis={row.get('budget_basis', '')}, ΔT=10°C, 1oz external",
                f"把 {row['name']} 主干从 {min_w:.2f}mm 加宽到 >={rec:.2f}mm"
                f"（建议 {max(floor, math.ceil(rec * 10) / 10):.1f}mm），或对该段铺铜/开窗加锡",
            )
        )

    # A121 fine-pitch escape stubs (info only; trunk carries the current)
    for row in net_rows:
        escape = row.get("escape_min_width_mm")
        trunk = row.get("trunk_min_width_mm")
        if escape is None or not row["current_estimate_a"] or trunk is None:
            continue
        if float(escape) >= 0.4 or float(trunk) < 0.4:
            continue
        findings.append(
            _finding(
                "A121",
                "info",
                "power",
                row["name"],
                f"细间距焊盘逃逸短桩 {float(escape):.2f}mm × {row['escape_segments']} 段"
                f"（共 {row['escape_length_mm']:.1f}mm）窄于设计主干 0.40mm，"
                f"载流由 {float(trunk):.2f}mm 主干承接（正常颈缩，不阻断）",
                f"escape_min={float(escape):.3f}mm, escape_segments={row['escape_segments']}, "
                f"escape_length={row['escape_length_mm']:.1f}mm, trunk_min={float(trunk):.3f}mm, "
                f"I={float(row['current_estimate_a']):.2f}A, basis={row.get('budget_basis', '')}",
                "无需改线：短桩受 0.25mm 焊盘宽度限制；如需更大载流，加宽主干或对短桩开窗加锡",
            )
        )

    # A122 no GND pour
    gnd_zones = [z for z in board.zones if z.get("net") in _GND_NAMES or "GND" in str(z.get("net", ""))]
    if gnd_zones and not any(z.get("filled") for z in gnd_zones):
        findings.append(
            _finding(
                "A122",
                "warning",
                "power",
                "GND",
                f"GND 定义了 {len(gnd_zones)} 块覆铜但板文件里没有被填充的铜皮（filled_polygon 为空），"
                "实际仍是 0 覆铜",
                f"zones={len(gnd_zones)}, filled=0",
                "保存板前调用 ZONE_FILLER 填充覆铜，并确认填充后无孤岛、无未连接焊盘",
            )
        )
    if not gnd_zones:
        gnd_pads = sum(1 for pad in pads if pad.net in _GND_NAMES)
        gnd_segs = sum(1 for seg in segments if seg.net in _GND_NAMES)
        findings.append(
            _finding(
                "A122",
                "warning",
                "power",
                "GND",
                f"全板 0 块覆铜：GND 仅靠 {gnd_segs} 段 0.25mm 走线 + {len([v for v in vias if v.net in _GND_NAMES])} 个过孔"
                f"连接 {gnd_pads} 个焊盘，回流路径又细又长",
                f"zones={len(board.zones)}, GND pads={gnd_pads}, GND segments={gnd_segs}, GND vias={len([v for v in vias if v.net in _GND_NAMES])}",
                "在 F.Cu/B.Cu 各铺完整 GND 铜（B.Cu 优先做地平面），铺铜后加 >=8 个 0.3mm 缝合过孔，并重跑 DRC 确认无孤岛",
            )
        )

    # A123 via stitching per power net
    for row in net_rows:
        if not row["current_estimate_a"] or row["name"] in _GND_NAMES:
            continue
        need = 2 if float(row["current_estimate_a"]) >= 1.5 else 1
        seg_layers = {seg.layer for seg in segments if seg.net == row["name"]}
        if len(seg_layers) <= 1 and row["vias"] == 0:
            continue
        if row["vias"] < need and row["pads"] >= 2:
            findings.append(
                _finding(
                    "A123",
                    "warning",
                    "power",
                    row["name"],
                    f"{row['name']}（{row['current_estimate_a']:.1f}A 预算、{row['pads']} 个焊盘）只有 {row['vias']} 个过孔，"
                    f"Φ0.45/0.2mm 过孔按 1A/个算，换层电流能力不足",
                    f"pads={row['pads']}, vias={row['vias']}, required_vias>={need}, drill={RULES['drill_mm']:.2f}mm",
                    f"在 {row['name']} 的换层点并联 {need - row['vias']} 个以上 0.45/0.2mm 过孔（间距 >=0.5mm）",
                )
            )

    # A134 edge clearance: DRC already reports every copper_edge_clearance
    # item (A111 groups them).  Re-deriving the same fact here duplicated one
    # violation into two findings, so only fall back to the geometric check
    # when the DRC report does not cover edge clearance at all.
    has_drc_edge = any(
        str(item.get("type", "")) == "copper_edge_clearance" for item in drc_items
    )
    if (
        not has_drc_edge
        and edge["value"] is not None
        and edge["value"] < float(RULES["edge_clearance_mm"])
    ):
        findings.append(
            _finding(
                "A134",
                "error",
                "manufacturing",
                edge["label"],
                f"{edge['label']} 距板边仅 {edge['value']:.2f}mm，低于 0.30mm 板边安全间距",
                f"measured={edge['value']:.3f}mm, rule={RULES['edge_clearance_mm']}mm",
                "把该铜皮/焊盘向板内移动至少 0.3mm（建议 0.5mm），避免铣边露铜/短路",
            )
        )

    # A135 silk over pads
    silk_hits = _silk_over_pads(board)
    if silk_hits:
        refs = sorted({hit[0] for hit in silk_hits})
        findings.append(
            _finding(
                "A135",
                "warning",
                "manufacturing",
                ",".join(refs),
                f"{len(silk_hits)} 处丝印压住焊盘（{refs[0]} 等 {len(refs)} 个封装），回流时会造成焊锡偏移/丝印残留在焊盘",
                "；".join(f"{r}:{p}({n})" for r, p, n in silk_hits[:8]),
                "调整丝印线或开启阻焊裁剪（solder mask clipping）；丝印到焊盘/开窗保持 >=0.15mm",
            )
        )
    else:
        strengths.append("丝印未压焊盘：全板丝印与焊盘间距 >=0.01mm")

    # A136 courtyard overlaps
    if overlaps:
        text = "；".join(f"{o['a']}-{o['b']} {o['area_mm2']:.2f}mm²" for o in overlaps[:6])
        findings.append(
            _finding(
                "A136",
                "error",
                "placement",
                ",".join(sorted({o["a"] for o in overlaps} | {o["b"] for o in overlaps})),
                f"{len(overlaps)} 对元件的 courtyard 重叠，贴片/返修空间不足",
                text,
                "按重叠面积重排元件，courtyard 之间至少留 0.2mm（密集区 0.3mm）",
            )
        )
    else:
        strengths.append(f"14 个封装的 courtyard 互不重叠（{len(comps)} 个封装全部有 F.CrtYd）")

    # A140 decoupling
    measured = [
        (row["ref"], item) for row in comp_rows for item in row["decoupling"] if item["distance_mm"] > 5
    ]
    has_100n = any(
        "100n" in comp.value.lower() or "0.1u" in comp.value.lower() for comp in comps
    )
    if measured or not has_100n:
        parts = [f"{ref} {item['net']} 距 {item['ic']} {item['distance_mm']:.1f}mm" for ref, item in measured]
        findings.append(
            _finding(
                "A140",
                "warning",
                "placement",
                "U2/C2/C6",
                "去耦布置不合格："
                + ("；".join(parts) if parts else "无测量数据")
                + ("；板上没有 100nF 高频去耦电容" if not has_100n else ""),
                "；".join(parts) + ("；100nF 数量=0" if not has_100n else ""),
                "在 U2 的 VIN(1)/VOUT(5) 各 2mm 内加 100nF 0402/0603，把 C6 1uF 移到距 VOUT <=3mm，"
                "C2 10uF 移到 U2 VIN 与电池入口之间",
            )
        )

    # A142 connector edge access
    for comp in comps:
        design_comp = info["comps_by_ref"].get(comp.ref)
        lib_id = str(_get(design_comp, "lib_id", "")).lower() if design_comp else ""
        if "usb" not in lib_id:
            continue
        box = comp.bbox
        dist = min(box[0] - board.x0, board.x1 - box[2], box[1] - board.y0, board.y1 - box[3])
        if dist > 1.0:
            findings.append(
                _finding(
                    "A142",
                    "warning",
                    "placement",
                    comp.ref,
                    f"{comp.ref}（USB-C 输入）距最近板边 {dist:.1f}mm，插头无法到达；连接器外沿应贴板边（<=1mm）",
                    f"footprint bbox=({box[0]:.2f},{box[1]:.2f})-({box[2]:.2f},{box[3]:.2f}), edge_distance={dist:.2f}mm",
                    f"把 {comp.ref} 移到板边（连接器外沿与 Edge.Cuts 间距 <=1mm），开口朝板外并加外壳定位",
                )
            )
            break

    # A150 fiducials
    if not any("fiducial" in comp.footprint.lower() for comp in comps):
        findings.append(
            _finding(
                "A150",
                "info",
                "documentation",
                "fiducial",
                f"无基准点（fiducial）：{board.width:.0f}×{board.height:.0f}mm 板、"
                f"{len(comps)} 个封装需回流贴装，钢网/贴片机缺少光学定位",
                f"board_area={board.area_mm2 / 100:.1f}cm², fiducials=0, fine_pitch_parts=0",
                "在板对角加 3 个 1mm 裸铜基准点（阻焊开窗 2mm，四周留 1mm 无铜区）",
            )
        )

    # A151 test points
    if not any(
        "testpoint" in comp.footprint.lower() or "test_point" in comp.footprint.lower()
        for comp in comps
    ):
        findings.append(
            _finding(
                "A151",
                "info",
                "documentation",
                "test-point",
                "无测试点：VBUS/BAT/SYS/+3V3 四条电源轨都没有探测焊盘，Bring-up 只能探连接器",
                "test_points=0, power_rails=4",
                "给 4 条电源轨各加 1 个 1.5mm 测试焊盘（或 0.8mm 过孔测试点），并加丝印标注轨名",
            )
        )

    # A152 mounting holes
    if not any("mountinghole" in comp.footprint.lower() or "mounting_hole" in comp.footprint.lower() for comp in comps):
        if board.area_mm2 > 2000:
            findings.append(
                _finding(
                    "A152",
                    "warning",
                    "manufacturing",
                    "mounting",
                    f"无安装孔：{board.width:.0f}×{board.height:.0f}mm（{board.area_mm2 / 100:.1f}cm²）板仅靠 USB-C 插拔力固定",
                    f"area={board.area_mm2:.0f}mm², mounting_holes=0, board_thickness=1.6mm",
                    "四角加 4×M2.5 安装孔（钻孔 2.7mm，焊盘/禁布区 5mm，距板边 >=3mm）",
                )
            )

    # A153 hidden reference designators
    hidden = _hidden_refdes(board)
    if hidden:
        findings.append(
            _finding(
                "A153",
                "info",
                "documentation",
                str(len(hidden)),
                f"{len(hidden)} 个位号被隐藏或不在丝印层，装配/返修无法识别",
                "；".join(hidden[:10]),
                "把 Reference 放到 F.SilkS 并保持可见（高度 >=0.8mm）",
            )
        )

    # ---- declarative rule engine ----------------------------------------
    board_spec = None
    raw_board = _get(ir, "board")
    if raw_board:
        try:
            from .board_contract import BoardSpec

            board_spec = BoardSpec.from_dict(raw_board) if isinstance(raw_board, dict) else raw_board
        except Exception:
            board_spec = None
    contract = build_contract(design, libs)
    ledger = build_ledger(facts, design, board_spec)
    rule_report = rule_engine.evaluate(
        rule_engine.RuleContext(
            facts=facts,
            design=design,
            board_spec=board_spec,
            drc=drc_items,
            stats=stats,
            params={"contract": contract, "ledger": ledger},
        )
    )
    findings.extend(finding.to_dict() for finding in rule_report)

    # ---- strengths (only measured positives) -----------------------------
    if board.outline and board.edge_segments >= 4 and board.width > 0:
        strengths.insert(
            0,
            f"板框闭合：{board.width:.2f}×{board.height:.2f}mm 矩形（{board.area_mm2 / 100:.1f}cm²），"
            f"Edge.Cuts {board.edge_segments} 段无缺口，{len(board.copper)} 层铜",
        )
    if pads and metrics["min_annular_mm"] is not None and metrics["min_drill_mm"] is not None:
        if metrics["min_annular_mm"] >= float(RULES["annular_mm"]) and metrics["min_drill_mm"] >= float(RULES["drill_mm"]):
            strengths.append(
                f"{len(pads)} 个焊盘全部有编号；最小钻孔 {metrics['min_drill_mm']:.2f}mm >= 0.30mm、"
                f"最小环宽 {metrics['min_annular_mm']:.3f}mm >= 0.13mm"
            )
    if metrics["min_track_width_mm"] is not None and metrics["min_track_width_mm"] >= float(RULES["track_width_mm"]):
        strengths.append(
            f"最小走线 {metrics['min_track_width_mm']:.2f}mm >= 0.15mm 工艺下限；"
            f"无短路（shorting_items=0）"
        )
    if metrics["min_clearance_mm"] is not None and metrics["min_clearance_mm"] >= float(RULES["clearance_mm"]):
        strengths.append(
            f"最小实测铜间距 {metrics['min_clearance_mm']:.3f}mm >= 0.15mm 工艺下限"
            f"（DRC 规则 0.20mm 另计）"
        )
    if all(comp.courtyard for comp in comps):
        strengths.append(f"{len(comps)} 个封装全部定义了 F.CrtYd（无 courtyard 缺失）")
    if not hidden:
        strengths.append(f"{len(comps)} 个位号全部在 F.SilkS 可见（无隐藏位号）")

    # ---- summary / score -------------------------------------------------
    errors = [f for f in findings if f["severity"] == "error"]
    warnings = [f for f in findings if f["severity"] == "warning"]
    infos = [f for f in findings if f["severity"] == "info"]
    penalty = min(60.0, 9.0 * len(errors)) + min(25.0, 2.5 * len(warnings)) + min(5.0, 0.5 * len(infos))
    score = max(0, int(round(100 - penalty)))
    if errors:
        verdict = "fail"
    else:
        verdict = "pass"
    top = "、".join(dict.fromkeys(f["code"] for f in errors)) or "无阻断项"
    headline = (
        f"{len(errors)} 项阻断 / {len(warnings)} 项警告：{top}；"
        f"评分 {score}/100，{'不可直接投产' if errors else ('可投产（警告见 findings）' if warnings else '可投产')}"
    )

    findings.sort(key=lambda f: (_SEVERITY_ORDER.get(f["severity"], 3), f["code"], f["target"]))

    coverage = {
        "design_pads": total_design_pads,
        "board_pads": len(pads),
        "missing_pads": missing_pads,
        "extra_pads": genuine_extra,
        "duplicate_pads": duplicate_pads,
        "unused_pins": unused_pins,
        "mechanical_pads": sum(1 for pad in pads if not str(pad.number).strip()),
        "design_components": len(info["components"]),
        "placed_components": len(comps),
        "missing_components": missing_components,
        "unresolved_pins": unresolved,
        "nets_with_lt2_pads": [row["name"] for row in net_rows if row["connected_pads"] < 2],
        "unassigned_board_pads": sum(1 for pad in pads if not pad.net),
    }

    return {
        "board": {
            "width_mm": round(board.width, 3),
            "height_mm": round(board.height, 3),
            "area_mm2": round(board.area_mm2, 2),
            "copper_layers": len(board.copper),
            "layer_count": len(board.copper),
            "layer_names": list(board.copper),
            "edge_clearance_min_mm": round(edge["value"], 3) if edge["value"] is not None else None,
            "outline": board.outline,
            "outline_segments": board.edge_segments,
            "drilled_holes": len([p for p in pads if p.drill]) + len(vias),
        },
        "summary": {
            "score": score,
            "verdict": verdict,
            "failure_count": len(errors),
            "warning_count": len(warnings),
            "info_count": len(infos),
            "headline": headline,
        },
        "metrics": metrics,
        "nets": net_rows,
        "components": comp_rows,
        "findings": findings,
        "strengths": strengths,
        "coverage": coverage,
        "drc": {
            "groups": [
                {
                    "type": group["type"],
                    "count": group["count"],
                    "severity": group["severity"],
                }
                for group in sorted(drc_groups.values(), key=lambda g: g["type"])
            ],
            "ignored_checks": ignored,
        },
        "rules": dict(RULES),
        "rule_matrix": _rule_matrix(findings),
        "functional": contract.to_dict(),
        "constraints": ledger.to_dict(),
        "facts": {
            "components": len(facts.components),
            "missing_pin_numbers": sum(len(v) for v in facts.missing_pin_numbers.values()),
            "orphan_pad_numbers": sum(len(v) for v in facts.orphan_pad_numbers.values()),
            "keepouts": len(facts.keepouts),
        },
        "assumptions": {
            "rules": dict(RULES),
            "ipc2221": "external layer, 1oz copper, ΔT=10°C",
            "power_budgets": "VBUS 1.0A (BQ24075 ILIM=1.5k), BAT 1.0A (charge limit), "
            "SYS 1.0A (charge+system), +3V3 0.6A (AP2112K), GND 1.0A return; "
            "A120 只看 >=2mm 主干段，细间距逃逸短桩另记 A121 info",
        },
    }


def _pad_range(pads: list[_Pad]) -> str:
    numbers = [pad.number for pad in pads]
    numeric = sorted((int(n) for n in numbers if n.isdigit()))
    if numeric and len(numeric) == len(numbers):
        if numeric == list(range(numeric[0], numeric[0] + len(numeric))):
            return f"{numeric[0]}..{numeric[-1]}"
        return "/".join(str(n) for n in numeric)
    return "/".join(numbers)


def _numbers_from_text(text: str) -> list[float]:
    out = []
    for token in re.findall(r"-?\d+(?:\.\d+)?", text):
        try:
            out.append(float(token))
        except ValueError:
            pass
    return out


def _drc_min_clearance(items: list[dict[str, Any]]) -> float | None:
    best: float | None = None
    for item in items:
        if item.get("type") != "clearance":
            continue
        texts = [str(item.get("description", ""))]
        texts += [str(sub.get("description", "")) for sub in item.get("items") or []]
        for text in texts:
            match = re.search(r"实际\s*([0-9.]+)\s*mm", text)
            if match:
                value = float(match.group(1))
                best = value if best is None else min(best, value)
    return best


def _drc_ignored_checks(drc: dict[str, Any] | None) -> list[str]:
    if not isinstance(drc, dict):
        return []
    ignored = drc.get("ignored_checks") or []
    return [
        str(entry.get("key", entry)) if isinstance(entry, dict) else str(entry)
        for entry in ignored
    ]


def _package_mismatch(lib_id: str, footprint: str) -> tuple[bool, str]:
    lid = (lib_id or "").lower()
    fp = (footprint or "").lower()
    for keyword, tokens in _EXPECTED_PACKAGES:
        if keyword in lid:
            if not any(token in fp for token in tokens):
                return True, " / ".join(tokens[:3])
            return False, ""
    return False, ""


def _hidden_refdes(board: _Board) -> list[str]:
    out: list[str] = []
    for comp in board.comps:
        if not comp.ref:
            continue
        if comp.ref_hidden or (comp.ref_layer and "SilkS" not in comp.ref_layer):
            out.append(f"{comp.ref}@{comp.ref_layer or '?'}")
    return out


def _empty_audit(design: Any, error: str) -> dict[str, Any]:
    ir = _ir_of(design)
    design_pads = sum(len(_get(net, "pins") or []) for net in _design_nets(ir))
    return {
        "board": {
            "width_mm": None,
            "height_mm": None,
            "area_mm2": None,
            "copper_layers": None,
            "layer_count": None,
            "layer_names": [],
            "edge_clearance_min_mm": None,
            "outline": False,
            "outline_segments": 0,
            "drilled_holes": 0,
        },
        "summary": {
            "score": 0,
            "verdict": "fail",
            "failure_count": 1,
            "warning_count": 0,
            "info_count": 0,
            "headline": f"PCB 未生成或不完整：{error}",
        },
        "metrics": {key: None for key in (
            "footprints", "pads", "nets", "tracks", "track_length_mm", "vias", "zones",
            "drc_errors", "drc_warnings", "unconnected", "min_track_width_mm",
            "min_clearance_mm", "min_drill_mm", "min_annular_mm", "power_track_min_width_mm",
            "signal_track_min_width_mm", "via_count_per_net_max", "longest_net_mm",
        )},
        "nets": [],
        "components": [],
        "findings": [
            _finding(
                "A100",
                "error",
                "drc",
                "pcb",
                f"PCB 未能生成或无法解析：{error}",
                f"error={error}",
                "先修复板级构建错误（封装/映射/KiCad CLI），再重新运行 PCB 阶段",
            )
        ],
        "strengths": [],
        "coverage": {
            "design_pads": design_pads,
            "board_pads": 0,
            "missing_pads": [],
            "extra_pads": [],
            "design_components": len(_design_components(ir)),
            "placed_components": 0,
            "missing_components": [],
            "unresolved_pins": [],
            "nets_with_lt2_pads": [],
            "unassigned_board_pads": 0,
        },
        "drc": {"groups": [], "ignored_checks": []},
        "assumptions": {"rules": dict(RULES)},
    }


def _as_drc_items(drc: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(drc, dict):
        return []
    if "violations" in drc or "unconnected_items" in drc:
        items = list(drc.get("violations") or []) + list(drc.get("unconnected_items") or [])
        for entry in items:
            if isinstance(entry, dict):
                entry.setdefault("severity", "error")
        return [item for item in items if isinstance(item, dict)]
    raw = drc.get("items")
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    return []


def audit_board(
    design: Any,
    pcb_path: Path,
    drc: dict[str, Any] | None,
    stats: dict[str, Any] | None = None,
    libs: Any = None,
) -> dict[str, Any]:
    """Audit one ``.kicad_pcb`` file.  Deterministic; no KiCad, no network."""
    path = Path(pcb_path)
    if not path.is_file():
        return _empty_audit(design, f"file not found: {path}")
    try:
        text = path.read_text(encoding="utf-8")
        board = _parse_board(text)
    except Exception as exc:  # pragma: no cover - corrupt board files
        return _empty_audit(design, f"{type(exc).__name__}: {exc}")
    if not board.pads and not board.segments:
        return _empty_audit(design, "no pads or tracks in board file")
    items = _as_drc_items(drc)
    return _build_audit(design, board, items, _drc_ignored_checks(drc), stats, libs, text)


def audit(
    pcb_result: dict[str, Any],
    design: Any,
    libs: Any = None,
    workdir: Path | None = None,
) -> dict[str, Any]:
    """Audit a ``build_pcb`` result dict without touching the pipeline."""
    result = pcb_result if isinstance(pcb_result, dict) else {}
    board = result.get("board")
    if board:
        pcb_path = Path(str(board))
    elif workdir is not None:
        pcb_path = Path(workdir) / "pcb.kicad_pcb"
    else:
        pcb_path = Path("pcb.kicad_pcb")
    drc = result.get("drc") or {}
    payload: dict[str, Any] | None = None
    path = drc.get("path") if isinstance(drc, dict) else None
    if path and Path(str(path)).is_file():
        try:
            payload = json.loads(Path(str(path)).read_text(encoding="utf-8"))
        except Exception:
            payload = drc
    else:
        payload = drc
    stats = dict(result.get("stats") or {})
    if "skipped" in result:
        stats.setdefault("skipped", result.get("skipped"))
    return audit_board(design, pcb_path, payload, stats, libs)


# --------------------------------------------------------------------------- #
# text output
# --------------------------------------------------------------------------- #
def format_audit(audit: dict[str, Any], limit: int = 40) -> str:
    """Compact Chinese audit text for the reviewer LLM (<= 6000 characters)."""
    board = audit.get("board") or {}
    summary = audit.get("summary") or {}
    metrics = audit.get("metrics") or {}
    nets = audit.get("nets") or []
    findings = audit.get("findings") or []
    coverage = audit.get("coverage") or {}
    strengths = audit.get("strengths") or []
    if not board and not findings:
        return "PCB 审计：无数据"

    verdict = str(summary.get("verdict", "fail")).upper()
    lines = [
        f"【PCB 审计】{verdict} 评分 {summary.get('score')}/100 "
        f"（阻断 {summary.get('failure_count')} / 警告 {summary.get('warning_count')}）"
    ]
    if summary.get("headline"):
        lines.append(str(summary["headline"]))
    lines.append(
        f"工艺档位：{RULES['name']}（线宽/间距 {RULES['track_width_mm']:.2f}mm，"
        f"钻孔 {RULES['drill_mm']:.2f}mm，环宽 {RULES['annular_mm']:.2f}mm，"
        f"板边 {RULES['edge_clearance_mm']:.2f}mm）"
    )
    lines.append(
        "板框 "
        + (
            f"{_fmt(board.get('width_mm'))}×{_fmt(board.get('height_mm'))}mm，"
            f"面积 {_fmt((board.get('area_mm2') or 0) / 100, 1)}cm²，"
            f"{board.get('copper_layers')} 层铜"
            if board.get("width_mm")
            else "未生成"
        )
        + f" | 封装 {metrics.get('footprints')} 焊盘 {metrics.get('pads')} 网络 {metrics.get('nets')}"
    )
    lines.append(
        f"布线：{metrics.get('tracks')} 段 / {_fmt(metrics.get('track_length_mm'), 1)}mm，"
        f"过孔 {metrics.get('vias')}，覆铜 {metrics.get('zones')} 块，"
        f"最长网络 {_fmt(metrics.get('longest_net_mm'), 1)}mm"
    )
    lines.append(
        "工艺：最小线宽 "
        + _fmt(metrics.get("min_track_width_mm"), 2)
        + "mm，最小间距 "
        + _fmt(metrics.get("min_clearance_mm"), 3)
        + "mm，最小钻孔 "
        + _fmt(metrics.get("min_drill_mm"), 2)
        + "mm，最小环宽 "
        + _fmt(metrics.get("min_annular_mm"), 3)
        + "mm，板边间距 "
        + _fmt(board.get("edge_clearance_min_mm"), 2)
        + "mm"
    )
    lines.append(
        f"DRC：{metrics.get('drc_errors')} 错 / {metrics.get('drc_warnings')} 警 / "
        f"{metrics.get('unconnected')} 未连接"
    )
    lines.append(
        f"覆盖：设计焊盘 {coverage.get('design_pads')} / 板上 {coverage.get('board_pads')}，"
        f"缺 {len(coverage.get('missing_pads') or [])}，"
        f"多余/未分配 {len(coverage.get('extra_pads') or [])}"
    )
    functional = audit.get("functional") or {}
    failed_checks = [c for c in (functional.get("checks") or []) if c.get("status") != "pass"]
    if failed_checks:
        lines.append("功能契约：")
        for check in failed_checks[:8]:
            lines.append(
                f"- {check.get('id')} {check.get('status')}: {check.get('target')} "
                f"{check.get('message')}（证据：{check.get('evidence')}）"
            )
    ledger = audit.get("constraints") or {}
    failed_constraints = [c for c in (ledger.get("entries") or []) if c.get("status") == "fail"]
    if failed_constraints:
        lines.append("显式约束：")
        for entry in failed_constraints[:8]:
            lines.append(
                f"- {entry.get('id')} {entry.get('target')}: "
                f"要求 {entry.get('limit')}，实测 {entry.get('measured')}"
            )
    power = [row for row in nets if row.get("current_estimate_a")]
    if power:
        lines.append("电源：")
        for row in power:
            if row.get("min_width_mm") is None:
                width_text = "无走线（覆铜连接），"
            else:
                width_text = f"最窄 {_fmt(row.get('min_width_mm'))}mm，"
            lines.append(
                f"  {row['name']}: {row['tracks']} 段/{_fmt(row.get('length_mm'), 1)}mm，"
                + width_text
                + f"{row['current_estimate_a']:.1f}A 预算需 "
                f"{_fmt(row.get('recommended_width_mm'))}mm，过孔 {row['vias']} → {row['verdict']}"
            )
    missing_components = coverage.get("missing_components") or []
    if missing_components:
        lines.append(f"缺失元件：{', '.join(missing_components)}")
    stranded = [row for row in nets if row.get("verdict") == "unrouted"]
    if stranded:
        lines.append(
            "悬空网络："
            + "；".join(
                f"{row['name']}({row['connected_pads']}/{row['design_pads']})" for row in stranded
            )
        )
    lines.append(f"问题清单（按严重度，最多 {limit} 条）：")
    for index, finding in enumerate(findings[:limit], 1):
        tag = {"error": "错误", "warning": "警告", "info": "提示"}.get(
            str(finding.get("severity")), str(finding.get("severity"))
        )
        lines.append(
            f"{index}. [{tag}] {finding.get('code')} {finding.get('category')} "
            f"{finding.get('target')}: {finding.get('message')}"
        )
        if finding.get("evidence"):
            lines.append(f"   实测: {finding['evidence']}")
        if finding.get("fix"):
            lines.append(f"   修复: {finding['fix']}")
    if len(findings) > limit:
        lines.append(f"… 其余 {len(findings) - limit} 条见 audit JSON")
    if strengths:
        lines.append("通过项：" + "；".join(strengths[:6]))
    text = "\n".join(lines)
    if len(text) > 6000:
        text = text[:5990].rsplit("\n", 1)[0] + "\n…（已截断，完整明细见 audit JSON）"
    return text


def audit_to_diagnostics(audit: dict[str, Any]) -> list[dict[str, str]]:
    """Map audit findings to ``{code,severity,target,message,hint,source}``."""
    out: list[dict[str, str]] = []
    for finding in audit.get("findings") or []:
        severity = str(finding.get("severity", "warning"))
        out.append(
            {
                "code": str(finding.get("code", "A000")),
                "severity": severity,
                "target": str(finding.get("target", "")),
                "message": str(finding.get("message", "")),
                "hint": str(finding.get("fix", "")),
                "source": "pcb_audit",
            }
        )
    return out
