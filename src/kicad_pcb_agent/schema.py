"""Data contracts between the LLM and the deterministic KiCad emitter.

The LLM is only ever allowed to produce these structures.  Everything that
touches file syntax, coordinates or UUIDs is done by plain Python.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class SchemaError(ValueError):
    """Raised when a JSON payload does not match the contract."""


def _str(data: dict, key: str, *, required: bool = True, default: str = "") -> str:
    value = data.get(key, default)
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise SchemaError(f"field {key!r} must be a string, got {type(value).__name__}")
    if required and not value.strip():
        raise SchemaError(f"field {key!r} is required and must not be empty")
    return value.strip()


def _list(data: dict, key: str) -> list:
    value = data.get(key, [])
    if value is None:
        return []
    if not isinstance(value, list):
        raise SchemaError(f"field {key!r} must be a list")
    return value


@dataclass
class Spec:
    title: str
    board_type: str = ""
    supply: str = ""
    functions: list[str] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Any) -> "Spec":
        if not isinstance(data, dict):
            raise SchemaError("spec must be an object")
        return cls(
            title=_str(data, "title"),
            board_type=_str(data, "board_type", required=False),
            supply=_str(data, "supply", required=False),
            functions=[str(x) for x in _list(data, "functions")],
            constraints=[str(x) for x in _list(data, "constraints")],
        )

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "board_type": self.board_type,
            "supply": self.supply,
            "functions": self.functions,
            "constraints": self.constraints,
        }


def _int(data: dict, key: str, default: int = 1) -> int:
    value = data.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise SchemaError(f"field {key!r} must be an integer")
    if value < 1:
        raise SchemaError(f"field {key!r} must be >= 1")
    return value


@dataclass
class Component:
    ref: str
    lib_id: str
    value: str
    footprint: str = ""
    block: str = ""
    notes: str = ""
    unit: int = 1

    @property
    def key(self) -> str:
        """Unique placement key: one entry per gate/unit of a package."""
        return f"{self.ref}@{self.unit}"

    @classmethod
    def from_dict(cls, data: Any, index: int) -> "Component":
        if not isinstance(data, dict):
            raise SchemaError(f"components[{index}] must be an object")
        return cls(
            ref=_str(data, "ref"),
            lib_id=_str(data, "lib_id"),
            value=_str(data, "value", required=False),
            footprint=_str(data, "footprint", required=False),
            block=_str(data, "block", required=False),
            notes=_str(data, "notes", required=False),
            unit=_int(data, "unit"),
        )

    def to_dict(self) -> dict:
        return {
            "ref": self.ref,
            "lib_id": self.lib_id,
            "value": self.value,
            "footprint": self.footprint,
            "block": self.block,
            "notes": self.notes,
            "unit": self.unit,
        }


@dataclass
class Net:
    name: str
    pins: list[str] = field(default_factory=list)
    cls: str = "signal"

    @classmethod
    def from_dict(cls, data: Any, index: int) -> "Net":
        if not isinstance(data, dict):
            raise SchemaError(f"nets[{index}] must be an object")
        pins = _list(data, "pins")
        if not all(isinstance(p, str) for p in pins):
            raise SchemaError(f"nets[{index}].pins must be strings like 'R1:1'")
        return cls(
            name=_str(data, "name"),
            pins=[p.strip() for p in pins],
            cls=_str(data, "class", required=False) or "signal",
        )

    def to_dict(self) -> dict:
        return {"name": self.name, "pins": self.pins, "class": self.cls}


def _num(data: dict, key: str, default: float = 0.0) -> float:
    value = data.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SchemaError(f"field {key!r} must be a number")
    return float(value)


@dataclass
class BlockHint:
    """Coarse layout intent for one functional block."""

    name: str
    order: int = 0
    side: str = ""

    def to_dict(self) -> dict:
        out = {"name": self.name}
        if self.order:
            out["order"] = self.order
        if self.side:
            out["side"] = self.side
        return out


@dataclass
class NearHint:
    a: str
    b: str
    max_mm: float

    def to_dict(self) -> dict:
        return {"type": "near", "a": self.a, "b": self.b, "max_mm": self.max_mm}


@dataclass
class EdgeHint:
    ref: str
    side: str

    def to_dict(self) -> dict:
        return {"type": "edge", "ref": self.ref, "side": self.side}


@dataclass
class KeepoutHint:
    x: float
    y: float
    w: float
    h: float

    def to_dict(self) -> dict:
        return {"type": "keepout", "x": self.x, "y": self.y, "w": self.w, "h": self.h}


@dataclass
class FixedHint:
    ref: str
    x: float
    y: float
    rot: int = 0

    def to_dict(self) -> dict:
        return {"type": "fixed", "ref": self.ref, "x": self.x, "y": self.y, "rot": self.rot}


@dataclass
class NetHint:
    """Routing intent.  It biases the deterministic router; it never writes
    coordinates, so clearance and connectivity remain guaranteed by code."""

    name: str
    route_first: bool = False
    layer: str = ""
    width_mm: float = 0.0

    def to_dict(self) -> dict:
        out = {"name": self.name}
        if self.route_first:
            out["route_first"] = True
        if self.layer:
            out["layer"] = self.layer
        if self.width_mm:
            out["width_mm"] = self.width_mm
        return out


@dataclass
class LayoutIntent:
    """Model-authored layout/routing intent (route B).

    Unknown or malformed entries are dropped into ``warnings`` instead of
    failing the whole design: a bad hint must never break a valid netlist.
    """

    flow: str = "left-to-right"
    blocks: list[BlockHint] = field(default_factory=list)
    constraints: list = field(default_factory=list)
    nets: dict[str, NetHint] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    SIDES = {"left", "right", "center", "top", "bottom"}
    LAYERS = {"F.Cu", "B.Cu"}

    @classmethod
    def from_dict(cls, data: Any, comps: set[str] | None = None,
                  nets: set[str] | None = None) -> "LayoutIntent":
        out = cls()
        if data is None:
            return out
        if not isinstance(data, dict):
            out.warnings.append("layout must be an object; ignored")
            return out
        flow = data.get("flow")
        if isinstance(flow, str) and flow in {"left-to-right", "top-to-bottom"}:
            out.flow = flow
        for i, raw in enumerate(_list(data, "blocks")[:24]):
            try:
                if not isinstance(raw, dict):
                    raise SchemaError("block must be an object")
                name = _str(raw, "name")
                side = _str(raw, "side", required=False)
                if side and side not in cls.SIDES:
                    raise SchemaError(f"unknown side {side!r}")
                order = _int(raw, "order", default=0) if raw.get("order") is not None else 0
                out.blocks.append(BlockHint(name=name, order=order, side=side))
            except SchemaError as exc:
                out.warnings.append(f"blocks[{i}] ignored: {exc}")
        for i, raw in enumerate(_list(data, "constraints")[:24]):
            try:
                if not isinstance(raw, dict):
                    raise SchemaError("constraint must be an object")
                kind = _str(raw, "type").lower()
                if kind == "near":
                    c = NearHint(_str(raw, "a"), _str(raw, "b"), _num(raw, "max_mm"))
                    if not (1.0 <= c.max_mm <= 200.0):
                        raise SchemaError("max_mm out of range 1..200")
                elif kind == "edge":
                    side = _str(raw, "side").lower()
                    if side not in cls.SIDES:
                        raise SchemaError(f"unknown side {side!r}")
                    c = EdgeHint(_str(raw, "ref"), side)
                elif kind == "keepout":
                    c = KeepoutHint(_num(raw, "x"), _num(raw, "y"),
                                    _num(raw, "w"), _num(raw, "h"))
                    if c.w <= 0 or c.h <= 0:
                        raise SchemaError("keepout w/h must be positive")
                elif kind == "fixed":
                    rot_raw = raw.get("rot", 0)
                    try:
                        rot = 0 if rot_raw is None else int(rot_raw)
                    except (TypeError, ValueError):
                        raise SchemaError("rot must be an integer")
                    if rot < 0 or rot > 359:
                        raise SchemaError("rot out of range 0..359")
                    c = FixedHint(_str(raw, "ref"), _num(raw, "x"), _num(raw, "y"), rot)
                else:
                    raise SchemaError(f"unknown type {kind!r}")
                out.constraints.append(c)
            except SchemaError as exc:
                out.warnings.append(f"constraints[{i}] ignored: {exc}")
        raw_nets = data.get("nets")
        if isinstance(raw_nets, dict):
            for name, raw in list(raw_nets.items())[:64]:
                try:
                    if not isinstance(raw, dict):
                        raise SchemaError("net hint must be an object")
                    layer = _str(raw, "layer", required=False)
                    if layer and layer not in cls.LAYERS:
                        raise SchemaError(f"unknown layer {layer!r}")
                    width = raw.get("width_mm", 0.0)
                    width = float(width) if width is not None else 0.0
                    if width < 0 or width > 4.0:
                        raise SchemaError("width_mm out of range 0..4")
                    out.nets[str(name)] = NetHint(
                        name=str(name),
                        route_first=bool(raw.get("route_first", False)),
                        layer=layer,
                        width_mm=width,
                    )
                except (SchemaError, TypeError, ValueError) as exc:
                    out.warnings.append(f"nets[{name!r}] ignored: {exc}")
        # Unknown refs/names are only warnings: the design may legitimately
        # contain a subset after a repair round.
        if comps is not None:
            for c in out.constraints:
                refs = [getattr(c, "ref", None), getattr(c, "a", None),
                        getattr(c, "b", None)]
                for ref in refs:
                    if ref and ref not in comps:
                        out.warnings.append(
                            f"constraint references unknown component {ref!r}")
        if nets is not None:
            for name in out.nets:
                if name not in nets:
                    out.warnings.append(f"net hint references unknown net {name!r}")
        return out

    def to_dict(self) -> dict:
        out: dict = {}
        if self.flow != "left-to-right":
            out["flow"] = self.flow
        if self.blocks:
            out["blocks"] = [b.to_dict() for b in self.blocks]
        if self.constraints:
            out["constraints"] = [c.to_dict() for c in self.constraints]
        if self.nets:
            out["nets"] = {k: v.to_dict() for k, v in self.nets.items()}
        return out

    def block(self, name: str) -> BlockHint | None:
        for b in self.blocks:
            if b.name == name:
                return b
        return None


@dataclass
class IR:
    components: list[Component] = field(default_factory=list)
    nets: list[Net] = field(default_factory=list)
    no_connect: list[str] = field(default_factory=list)
    layout: LayoutIntent = field(default_factory=LayoutIntent)
    #: 板级契约（尺寸/工艺/安装孔/keepout），由 BoardSpec 解释；空表示用默认值。
    board: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Any) -> "IR":
        if not isinstance(data, dict):
            raise SchemaError("ir must be an object")
        components = [
            Component.from_dict(c, i) for i, c in enumerate(_list(data, "components"))
        ]
        nets = [Net.from_dict(n, i) for i, n in enumerate(_list(data, "nets"))]
        layout = LayoutIntent.from_dict(
            data.get("layout"),
            comps={c.ref for c in components},
            nets={n.name for n in nets},
        )
        board = data.get("board")
        return cls(
            components=components,
            nets=nets,
            no_connect=[str(p).strip() for p in _list(data, "no_connect")],
            layout=layout,
            board=dict(board) if isinstance(board, dict) else {},
        )

    def to_dict(self) -> dict:
        out = {
            "components": [c.to_dict() for c in self.components],
            "nets": [n.to_dict() for n in self.nets],
            "no_connect": self.no_connect,
        }
        if self.layout.to_dict():
            out["layout"] = self.layout.to_dict()
        if self.board:
            out["board"] = dict(self.board)
        return out

    # ------------------------------------------------------------------ helpers
    def component(self, ref: str, unit: int | None = None) -> Component | None:
        if unit is not None:
            for comp in self.components:
                if comp.ref == ref and comp.unit == unit:
                    return comp
            return None
        for comp in self.components:
            if comp.ref == ref:
                return comp
        return None

    def refs(self) -> set[str]:
        return {c.ref for c in self.components}

    def net_of_pin(self, token: str) -> Net | None:
        for net in self.nets:
            if token in net.pins:
                return net
        return None

    def pins_of(self, ref: str) -> list[str]:
        out: list[str] = []
        for net in self.nets:
            out.extend(p for p in net.pins if p.split(":", 1)[0] == ref)
        out.extend(p for p in self.no_connect if p.split(":", 1)[0] == ref)
        return out

    def check_references(self) -> list[str]:
        """Return structural problems that do not need the symbol library."""
        problems: list[str] = []
        seen: set[str] = set()
        seen_units: set[tuple[str, int]] = set()
        for comp in self.components:
            if (comp.ref, comp.unit) in seen_units:
                problems.append(f"duplicate refdes {comp.ref} unit {comp.unit}")
            seen_units.add((comp.ref, comp.unit))
            seen.add(comp.ref)
        for net in self.nets:
            if len(net.pins) < 1:
                problems.append(f"net {net.name!r} has no pins")
            for pin in net.pins:
                if ":" not in pin:
                    problems.append(f"net {net.name!r}: malformed pin {pin!r} (want 'REF:PIN')")
                    continue
                ref = pin.split(":", 1)[0]
                if ref not in seen:
                    problems.append(f"net {net.name!r} references unknown component {ref!r}")
        return problems


@dataclass
class Design:
    """Spec + IR as produced by one generation attempt."""

    spec: Spec
    ir: IR

    @classmethod
    def from_dict(cls, data: Any) -> "Design":
        if not isinstance(data, dict):
            raise SchemaError("design must be an object")
        return cls(spec=Spec.from_dict(data.get("spec")), ir=IR.from_dict(data.get("ir")))

    def to_dict(self) -> dict:
        return {"spec": self.spec.to_dict(), "ir": self.ir.to_dict()}
