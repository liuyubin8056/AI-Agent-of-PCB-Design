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


@dataclass
class IR:
    components: list[Component] = field(default_factory=list)
    nets: list[Net] = field(default_factory=list)
    no_connect: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Any) -> "IR":
        if not isinstance(data, dict):
            raise SchemaError("ir must be an object")
        return cls(
            components=[
                Component.from_dict(c, i) for i, c in enumerate(_list(data, "components"))
            ],
            nets=[Net.from_dict(n, i) for i, n in enumerate(_list(data, "nets"))],
            no_connect=[str(p).strip() for p in _list(data, "no_connect")],
        )

    def to_dict(self) -> dict:
        return {
            "components": [c.to_dict() for c in self.components],
            "nets": [n.to_dict() for n in self.nets],
            "no_connect": self.no_connect,
        }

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
