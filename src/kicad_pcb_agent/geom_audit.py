"""Deterministic geometry audit for an emitted KiCad schematic.

The LLM visual reviewer is good at judging taste, but it used to be the only
thing standing between a broken drawing (parts outside the frame, text on top
of text, stacked net labels) and the user.  This module measures those things
directly from the generated file, so a serious layout defect becomes a hard
error instead of a "warning" nobody acts on.

Every check is expressed as ``Diagnostic`` objects with codes in the ``G1xx``
range, so they can be translated and surfaced in the UI like any other issue.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import sexpr
from .kicadlib import SymbolLibrary
from .layout import PAPER_SIZES, pin_abs
from .schema import IR
from .validate import Diagnostic

#: KiCad keeps the drawing inside the border; leave a little slack for text.
PAGE_MARGIN = 8.0
#: The title block sits in the lower right corner of a landscape sheet.
TITLE_BLOCK = (110.0, 55.0)


@dataclass
class SymbolBox:
    ref: str
    lib_id: str
    x: float
    y: float
    angle: float
    unit: int
    x1: float
    y1: float
    x2: float
    y2: float
    pins: tuple[tuple[float, float], ...] = ()


@dataclass
class LabelBox:
    name: str
    x: float
    y: float


def _symbols(root: list, libs: SymbolLibrary) -> list[SymbolBox]:
    boxes: list[SymbolBox] = []
    for node in root:
        if not (isinstance(node, list) and node and node[0] == "symbol"):
            continue
        lib_id = ""
        unit = 1
        ref = "?"
        for item in node:
            if isinstance(item, list) and item:
                if item[0] == "lib_id":
                    lib_id = str(item[1])
                elif item[0] == "unit":
                    unit = int(str(item[1]))
                elif item[0] == "property" and str(item[1]) == "Reference":
                    ref = str(item[2])
        at = sexpr.find(node, "at")
        if at is None:
            continue
        x, y = float(str(at[1])), float(str(at[2]))
        angle = float(str(at[3])) if len(at) > 3 else 0.0
        try:
            info = libs.resolve(lib_id)
        except Exception:
            continue
        pts = [pin_abs(x, y, angle, p) for p in info.pins_of(unit)]
        if pts:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            x1, x2 = min(xs), max(xs)
            y1, y2 = min(ys), max(ys)
        else:
            x1 = x2 = x
            y1 = y2 = y
        pad = 3.81
        boxes.append(
            SymbolBox(
                ref=ref,
                lib_id=lib_id,
                x=x,
                y=y,
                angle=angle,
                unit=unit,
                x1=min(x1, x - pad),
                y1=min(y1, y - pad),
                x2=max(x2, x + pad),
                y2=max(y2, y + pad),
                pins=tuple(pts),
            )
        )
    return boxes


def _labels(root: list) -> list[LabelBox]:
    out: list[LabelBox] = []
    for node in root:
        if not (isinstance(node, list) and node and node[0] in ("label", "global_label")):
            continue
        at = sexpr.find(node, "at")
        if at is None:
            continue
        out.append(LabelBox(str(node[1]), float(str(at[1])), float(str(at[2]))))
    return out


def _wires(root: list) -> list[tuple[float, float, float, float]]:
    out: list[tuple[float, float, float, float]] = []
    for node in root:
        if not (isinstance(node, list) and node and node[0] == "wire"):
            continue
        pts = sexpr.find(node, "pts")
        if pts is None:
            continue
        xy = sexpr.find_all(pts, "xy")
        if len(xy) < 2:
            continue
        out.append(
            (
                float(str(xy[0][1])),
                float(str(xy[0][2])),
                float(str(xy[1][1])),
                float(str(xy[1][2])),
            )
        )
    return out


def _seg_hits_rect(
    x1: float, y1: float, x2: float, y2: float, box: SymbolBox
) -> bool:
    if abs(y1 - y2) < 1e-6:
        return (
            box.y1 < y1 < box.y2
            and max(box.x1, min(x1, x2)) < min(box.x2, max(x1, x2))
        )
    if abs(x1 - x2) < 1e-6:
        return (
            box.x1 < x1 < box.x2
            and max(box.y1, min(y1, y2)) < min(box.y2, max(y1, y2))
        )
    return False


def audit_schematic(
    path: Path, design: IR, libs: SymbolLibrary
) -> list[Diagnostic]:
    """Return G1xx diagnostics for an emitted schematic file."""
    text = Path(path).read_text(encoding="utf-8")
    root = sexpr.parse(text)
    paper_name = "A4"
    paper_node = sexpr.find(root, "paper")
    if paper_node is not None and len(paper_node) > 1:
        paper_name = str(paper_node[1])
    page_w, page_h = PAPER_SIZES.get(paper_name, PAPER_SIZES["A4"])
    out: list[Diagnostic] = []

    boxes = _symbols(root, libs)
    labels = _labels(root)
    wires = _wires(root)
    nets = {net.name for net in design.nets}

    for box in boxes:
        if box.ref.startswith("#"):
            continue
        if (
            box.x1 < PAGE_MARGIN
            or box.y1 < PAGE_MARGIN
            or box.x2 > page_w - PAGE_MARGIN
            or box.y2 > page_h - PAGE_MARGIN
        ):
            out.append(
                Diagnostic(
                    "G101",
                    "error",
                    box.ref,
                    f"{box.ref} 超出页面边框（{box.x1:.1f},{box.y1:.1f})-({box.x2:.1f},{box.y2:.1f})，"
                    f"图纸 {page_w:.0f}×{page_h:.0f}mm",
                    "扩大纸张或重新压缩布局，把元件放回边框内",
                    source="geom",
                )
            )
        tw, th = TITLE_BLOCK
        if box.x2 > page_w - tw and box.y2 > page_h - th:
            out.append(
                Diagnostic(
                    "G101",
                    "error",
                    box.ref,
                    f"{box.ref} 压住标题栏区域",
                    "把该元件移出右下角标题栏",
                    source="geom",
                )
            )

    for i, a in enumerate(boxes):
        if a.ref.startswith("#"):
            continue
        for b in boxes[i + 1 :]:
            if b.ref.startswith("#") or a.ref == b.ref:
                continue
            if a.x1 < b.x2 and b.x1 < a.x2 and a.y1 < b.y2 and b.y1 < a.y2:
                out.append(
                    Diagnostic(
                        "G102",
                        "error",
                        f"{a.ref}/{b.ref}",
                        f"{a.ref} 与 {b.ref} 的符号重叠",
                        "重新排列，保证元件之间至少留一个引线间距",
                        source="geom",
                    )
                )

    seen: dict[str, list[LabelBox]] = {}
    for label in labels:
        seen.setdefault(label.name, []).append(label)
    for name, group in seen.items():
        stacked = False
        for i, a in enumerate(group):
            for b in group[i + 1 :]:
                if abs(a.x - b.x) < 2.5 and abs(a.y - b.y) < 2.5:
                    out.append(
                        Diagnostic(
                            "G104",
                            "error",
                            f"label:{name}",
                            f"同名网络标签 {name} 堆叠在 ({a.x:.1f},{a.y:.1f})",
                            "拉开标签位置，或改用导线连接",
                            source="geom",
                        )
                    )
                    stacked = True
                    break
            if stacked:
                break

    def _on_pin(box: SymbolBox, x: float, y: float) -> bool:
        return any(abs(x - px) < 0.01 and abs(y - py) < 0.01 for px, py in box.pins)

    for x1, y1, x2, y2 in wires:
        for box in boxes:
            if box.ref.startswith("#"):
                continue
            if _on_pin(box, x1, y1) or _on_pin(box, x2, y2):
                continue
            if _seg_hits_rect(x1, y1, x2, y2, box):
                out.append(
                    Diagnostic(
                        "G105",
                        "error",
                        box.ref,
                        f"导线 ({x1:.1f},{y1:.1f})-({x2:.1f},{y2:.1f}) 穿过 {box.ref} 的符号体",
                        "重新布线，从元件体外侧绕行",
                        source="geom",
                    )
                )
                break

    power_nets = {n.name for n in design.nets if n.cls == "power"}
    signal_labels = [lb for lb in labels if lb.name not in power_nets]
    if nets:
        ratio = len(signal_labels) / max(1, len(nets))
        if ratio > 0.3:
            out.append(
                Diagnostic(
                    "G106",
                    "warning",
                    f"{len(signal_labels)} labels",
                    f"网络标签占网络数 {ratio:.0%}（{len(signal_labels)}/{len(nets)}），大量网络没有画成导线",
                    "优化布局给布线留出通道，减少标签回退",
                    source="geom",
                )
            )

    deduped: dict[tuple[str, str], Diagnostic] = {}
    for item in out:
        deduped.setdefault((item.code, item.target), item)
    return sorted(
        deduped.values(), key=lambda d: (d.severity != "error", d.code, d.target)
    )
