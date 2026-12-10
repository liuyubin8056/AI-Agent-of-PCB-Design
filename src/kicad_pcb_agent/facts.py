"""Single source of truth for PCB facts.

Everything the rule engine needs to know about a board is derived here, once:
pads, components, symbol pins, the design-pin -> physical-pad mapping, copper
geometry and footprint keepouts.  Rules consume these facts and never re-parse
the board or guess how a symbol pin name maps to a footprint pad number.

The parser lives in :mod:`kicad_pcb_agent.pcb_audit`; it is imported lazily so that
``pcb_audit`` can depend on ``rules`` (which depend on this module) without a
circular import.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

_PLAIN = str.maketrans("", "")


def _plain_pin_name(name: str) -> str:
    """Normalise KiCad overline spelling (``~{SD}`` -> ``SD``)."""
    text = str(name or "").strip()
    if text.startswith("~{") and text.endswith("}"):
        text = text[2:-1]
    return text.lstrip("~").strip().upper()


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


@dataclass(frozen=True)
class PinFact:
    """One pin as drawn on the schematic symbol."""

    ref: str
    name: str
    number: str
    etype: str = ""
    unit: int = 1

    @property
    def key(self) -> str:
        return f"{self.ref}:{self.number}"


@dataclass(frozen=True)
class PadFact:
    """One physical footprint pad."""

    ref: str
    number: str
    x: float
    y: float
    w: float
    h: float
    shape: str = ""
    kind: str = "smd"
    net: str = ""
    layers: tuple[str, ...] = ()
    angle: float = 0.0
    drill: float | None = None

    @classmethod
    def from_pad(cls, pad: Any) -> "PadFact":
        return cls(
            ref=str(getattr(pad, "ref", "") or ""),
            number=str(getattr(pad, "number", "") or "").strip(),
            x=float(getattr(pad, "x", 0.0) or 0.0),
            y=float(getattr(pad, "y", 0.0) or 0.0),
            w=float(getattr(pad, "w", 0.0) or 0.0),
            h=float(getattr(pad, "h", 0.0) or 0.0),
            shape=str(getattr(pad, "shape", "") or ""),
            kind=str(getattr(pad, "kind", "") or ""),
            net=str(getattr(pad, "net", "") or ""),
            layers=tuple(getattr(pad, "layers", ()) or ()),
            angle=float(getattr(pad, "angle", 0.0) or 0.0),
            drill=getattr(pad, "drill", None),
        )

    @property
    def label(self) -> str:
        return f"{self.ref}:{self.number}" if self.ref else f"pad:{self.number}"

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        return self.x - self.w / 2, self.y - self.h / 2, self.x + self.w / 2, self.y + self.h / 2

    @property
    def area_mm2(self) -> float:
        return max(0.0, self.w) * max(0.0, self.h)

    @property
    def numbered(self) -> bool:
        return bool(self.number)

    @property
    def mechanical(self) -> bool:
        """Unnumbered pads and NPTH holes carry no electrical function."""
        return not self.number or self.kind == "np_thru_hole"


@dataclass(frozen=True)
class KeepoutFact:
    """A footprint keepout area (antenna clearance, shield can, ...)."""

    ref: str
    layers: tuple[str, ...]
    polygon: tuple[tuple[float, float], ...]
    no_tracks: bool = True
    no_vias: bool = True
    no_pads: bool = False
    no_zones: bool = True
    no_footprints: bool = False

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        xs = [p[0] for p in self.polygon]
        ys = [p[1] for p in self.polygon]
        return min(xs), min(ys), max(xs), max(ys)


@dataclass
class ComponentFact:
    ref: str
    footprint: str
    value: str
    x: float
    y: float
    rot: float
    pads: tuple[PadFact, ...] = ()
    pins: tuple[PinFact, ...] = ()
    courtyard_bbox: tuple[float, float, float, float] | None = None

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        if self.courtyard_bbox:
            return self.courtyard_bbox
        if self.pads:
            boxes = [p.bbox for p in self.pads]
            return (
                min(b[0] for b in boxes),
                min(b[1] for b in boxes),
                max(b[2] for b in boxes),
                max(b[3] for b in boxes),
            )
        return self.x, self.y, self.x, self.y

    @property
    def numbered_pads(self) -> tuple[PadFact, ...]:
        return tuple(p for p in self.pads if p.numbered)

    @property
    def pin_numbers(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(p.number for p in self.pins if p.number))


@dataclass
class Facts:
    """Immutable-by-convention snapshot of one board + its design."""

    design: Any
    board: Any
    components: dict[str, ComponentFact] = field(default_factory=dict)
    pad_map: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    missing_pin_numbers: dict[str, tuple[str, ...]] = field(default_factory=dict)
    orphan_pad_numbers: dict[str, tuple[str, ...]] = field(default_factory=dict)
    duplicate_pad_numbers: dict[str, dict[str, int]] = field(default_factory=dict)
    keepouts: tuple[KeepoutFact, ...] = ()
    net_pads: dict[str, tuple[PadFact, ...]] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

    # ---------------------------------------------------------------- geometry
    @property
    def pads(self) -> tuple[PadFact, ...]:
        return tuple(p for c in self.components.values() for p in c.pads)

    @property
    def segments(self) -> tuple[Any, ...]:
        return tuple(getattr(self.board, "segments", ()) or ())

    @property
    def vias(self) -> tuple[Any, ...]:
        return tuple(getattr(self.board, "vias", ()) or ())

    @property
    def board_box(self) -> tuple[float, float, float, float]:
        b = self.board
        return float(b.x0), float(b.y0), float(b.x1), float(b.y1)

    @property
    def board_width(self) -> float:
        return float(getattr(self.board, "width", 0.0) or 0.0)

    @property
    def board_height(self) -> float:
        return float(getattr(self.board, "height", 0.0) or 0.0)

    @property
    def board_area_mm2(self) -> float:
        return self.board_width * self.board_height

    @property
    def nets(self) -> tuple[str, ...]:
        return tuple(self.net_pads)

    def pad_numbers(self, ref: str) -> set[str]:
        return {p.number for p in self.components.get(ref, ComponentFact(ref, "", "", 0, 0, 0)).pads if p.number}

    def pads_of(self, ref: str, number: str) -> tuple[PadFact, ...]:
        comp = self.components.get(ref)
        if comp is None:
            return ()
        return tuple(p for p in comp.pads if p.number == number)

    def pad_at(self, ref: str, number: str) -> PadFact | None:
        matches = self.pads_of(ref, number)
        return matches[0] if matches else None

    def pin_name(self, ref: str, number: str) -> str:
        comp = self.components.get(ref)
        if comp is None:
            return ""
        for pin in comp.pins:
            if pin.number == number:
                return pin.name
        return ""

    def net_of(self, ref: str, number: str) -> str:
        pad = self.pad_at(ref, number)
        return pad.net if pad else ""


def _symbol_pins(design: Any, libs: Any) -> dict[str, tuple[PinFact, ...]]:
    """Resolve every design component's symbol pins (name + number)."""
    out: dict[str, tuple[PinFact, ...]] = {}
    seen: set[str] = set()
    for comp in _get(_get(design, "ir", design), "components", ()) or ():
        ref = str(_get(comp, "ref", "") or "")
        if not ref or ref in seen:
            continue
        seen.add(ref)
        lib_id = str(_get(comp, "lib_id", "") or "")
        unit = int(_get(comp, "unit", 1) or 1)
        pins: list[PinFact] = []
        if libs is not None and lib_id:
            try:
                info = libs.resolve(lib_id)
                for pin in info.pins_of(unit):
                    pins.append(
                        PinFact(
                            ref=ref,
                            name=str(getattr(pin, "name", "") or ""),
                            number=str(getattr(pin, "number", "") or ""),
                            etype=str(getattr(pin, "etype", "") or ""),
                            unit=unit,
                        )
                    )
            except Exception:
                pins = []
        out[ref] = tuple(pins)
    return out


def _parse_keepouts(text: str, libs: Any = None) -> tuple[KeepoutFact, ...]:
    if not text.strip():
        return ()
    try:
        from .pcb_audit import _child, _children, _floats, _rotate, find_all, parse
    except Exception:  # pragma: no cover - defensive
        return ()

    try:
        root = parse(text)
    except Exception:
        return ()

    keepouts: list[KeepoutFact] = []
    for fp in find_all(root, "footprint"):
        name = str(fp[1]) if len(fp) > 1 and not isinstance(fp[1], list) else ""
        at = _child(fp, "at")
        vals = _floats(at) if at is not None else []
        fx = vals[0] if vals else 0.0
        fy = vals[1] if len(vals) > 1 else 0.0
        frot = vals[2] if len(vals) > 2 else 0.0
        props = {}
        for prop in _children(fp, "property"):
            if len(prop) > 2:
                props[str(prop[1])] = str(prop[2])
        ref = props.get("Reference", "") or name
        for zone in find_all(fp, "zone"):
            keep = _child(zone, "keepout")
            if keep is None:
                continue
            flags = {str(node[0]): str(node[1]) for node in keep[1:] if isinstance(node, list) and len(node) > 1}
            layers_node = _child(zone, "layers") or _child(zone, "layer")
            layers = tuple(
                str(v) for v in (layers_node[1:] if layers_node is not None else ()) if not isinstance(v, list)
            )
            points: list[tuple[float, float]] = []
            for poly in _children(zone, "polygon"):
                for pts in _children(poly, "pts"):
                    for xy in _children(pts, "xy"):
                        values = _floats(xy)
                        if len(values) >= 2:
                            # KiCad stores footprint zones in board coordinates (already
                            # placed/rotated); applying the footprint transform again
                            # would move the antenna keepout off the board.
                            points.append((values[0], values[1]))
            if len(points) < 3:
                continue
            keepouts.append(
                KeepoutFact(
                    ref=ref,
                    layers=layers,
                    polygon=tuple(points),
                    no_tracks=flags.get("tracks", "") == "not_allowed",
                    no_vias=flags.get("vias", "") == "not_allowed",
                    no_pads=flags.get("pads", "") == "not_allowed",
                    no_zones=flags.get("copperpour", "") == "not_allowed",
                    no_footprints=flags.get("footprints", "") == "not_allowed",
                )
            )
    return tuple(keepouts)


def _build_component(comp: Any, pins: tuple[PinFact, ...], board_comp: Any) -> ComponentFact:
    pads: list[PadFact] = []
    if board_comp is not None:
        pads = [PadFact.from_pad(p) for p in getattr(board_comp, "pads", ()) or ()]
        courtyard = getattr(board_comp, "courtyard", None)
        bbox = getattr(board_comp, "bbox", None)
    else:
        bbox = None
    return ComponentFact(
        ref=str(_get(comp, "ref", "") or ""),
        footprint=str(getattr(board_comp, "footprint", "") or _get(comp, "footprint", "") or ""),
        value=str(_get(comp, "value", "") or ""),
        x=float(getattr(board_comp, "x", 0.0) or 0.0),
        y=float(getattr(board_comp, "y", 0.0) or 0.0),
        rot=float(getattr(board_comp, "rot", 0.0) or 0.0),
        pads=tuple(pads),
        pins=pins,
        courtyard_bbox=tuple(bbox) if bbox else None,
    )


def build_facts(
    design: Any,
    board: Any,
    libs: Any = None,
    board_text: str = "",
) -> Facts:
    """Assemble :class:`Facts` from an already parsed board."""
    ir = _get(design, "ir", design)
    comps = list(_get(ir, "components", ()) or ())
    symbols = _symbol_pins(design, libs)
    board_comps = {str(getattr(c, "ref", "") or ""): c for c in (getattr(board, "comps", ()) or ())}

    out: dict[str, ComponentFact] = {}
    pad_map: dict[str, dict[str, tuple[str, ...]]] = {}
    missing: dict[str, tuple[str, ...]] = {}
    orphan: dict[str, tuple[str, ...]] = {}
    duplicates: dict[str, dict[str, int]] = {}
    seen: set[str] = set()
    warnings: list[str] = []

    for comp in comps:
        ref = str(_get(comp, "ref", "") or "")
        if not ref or ref in seen:
            continue
        seen.add(ref)
        pins = symbols.get(ref, ())
        cf = _build_component(comp, pins, board_comps.get(ref))
        out[ref] = cf
        pad_numbers = {p.number for p in cf.pads if p.number}
        pin_numbers = {p.number for p in pins if p.number}

        # A symbol pin name shared by stacked pins -> every one of those pads.
        by_name: dict[str, list[str]] = {}
        for pin in pins:
            if not pin.number:
                continue
            key = _plain_pin_name(pin.name) if pin.name and pin.name not in ("~",) else pin.number
            by_name.setdefault(key, []).append(pin.number)
        pad_map[ref] = {name: tuple(dict.fromkeys(numbers)) for name, numbers in by_name.items()}

        gap = [n for n in sorted(pin_numbers - pad_numbers, key=_natural_key)]
        if gap:
            missing[ref] = tuple(gap)
        extra = [n for n in sorted(pad_numbers - pin_numbers, key=_natural_key)]
        if extra:
            # Numbered shield/mechanical pads are common; only flag pads that
            # actually carry copper *and* look like a wrong footprint.
            orphan[ref] = tuple(extra)

        counts: dict[str, int] = {}
        for pad in cf.pads:
            if pad.number:
                counts[pad.number] = counts.get(pad.number, 0) + 1
        dup = {number: count for number, count in counts.items() if count > 1}
        if dup:
            duplicates[ref] = dup
        if not pins and cf.pads:
            warnings.append(f"{ref}: 无符号引脚信息，跳过 pin→pad 映射")

    keepouts = _parse_keepouts(board_text, libs)
    net_pads: dict[str, list[PadFact]] = {}
    for comp in out.values():
        for pad in comp.pads:
            if pad.net:
                net_pads.setdefault(pad.net, []).append(pad)

    return Facts(
        design=design,
        board=board,
        components=out,
        pad_map=pad_map,
        missing_pin_numbers=missing,
        orphan_pad_numbers=orphan,
        duplicate_pad_numbers=duplicates,
        keepouts=keepouts,
        net_pads={name: tuple(pads) for name, pads in net_pads.items()},
        warnings=tuple(warnings),
    )


def load_facts(design: Any, pcb_path: str | Path, libs: Any = None) -> Facts:
    """Parse a ``.kicad_pcb`` file and build facts for *design*."""
    from .pcb_audit import _parse_board

    path = Path(pcb_path)
    text = path.read_text(encoding="utf-8", errors="replace")
    return build_facts(design, _parse_board(text), libs=libs, board_text=text)


# --------------------------------------------------------------------------- #
# geometry helpers (kept dependency-free)
# --------------------------------------------------------------------------- #
def point_in_polygon(point: tuple[float, float], polygon: Iterable[tuple[float, float]]) -> bool:
    x, y = point
    inside = False
    pts = list(polygon)
    j = len(pts) - 1
    for i, (xi, yi) in enumerate(pts):
        xj, yj = pts[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def _segments_cross(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float], d: tuple[float, float]) -> bool:
    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    def on_segment(p, q, r):
        return (
            min(p[0], r[0]) - 1e-9 <= q[0] <= max(p[0], r[0]) + 1e-9
            and min(p[1], r[1]) - 1e-9 <= q[1] <= max(p[1], r[1]) + 1e-9
        )

    o1, o2, o3, o4 = orient(a, b, c), orient(a, b, d), orient(c, d, a), orient(c, d, b)
    if (o1 > 0) != (o2 > 0) and (o3 > 0) != (o4 > 0):
        return True
    if abs(o1) < 1e-9 and on_segment(a, c, b):
        return True
    if abs(o2) < 1e-9 and on_segment(a, d, b):
        return True
    if abs(o3) < 1e-9 and on_segment(c, a, d):
        return True
    if abs(o4) < 1e-9 and on_segment(c, b, d):
        return True
    return False


def segment_intersects_polygon(
    start: tuple[float, float], end: tuple[float, float], polygon: Iterable[tuple[float, float]]
) -> bool:
    pts = list(polygon)
    if point_in_polygon(start, pts) or point_in_polygon(end, pts):
        return True
    for i in range(len(pts)):
        if _segments_cross(start, end, pts[i], pts[(i + 1) % len(pts)]):
            return True
    return False


def bbox_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def _natural_key(value: str) -> tuple:
    text = str(value)
    return (0, int(text)) if text.isdigit() else (1, text)
