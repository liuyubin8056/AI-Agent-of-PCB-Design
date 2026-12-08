"""Read the installed KiCad symbol libraries and convert symbols to the
KiCad 8 (``20231120``) dialect that our schematic emitter writes.

The installed libraries are KiCad 10 files.  KiCad 8 readers reject a few
newer tokens, so symbols are normalised on the way out: newer-only blocks are
dropped and renamed flags (``pin_numbers (hide yes)`` -> ``pin_numbers hide``)
are folded back to their v8 spelling.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import sexpr
from .sexpr import Str, Sym


class LibraryError(LookupError):
    """Raised when a lib_id cannot be resolved."""


def _plain_pin_name(name: str) -> str:
    """Strip KiCad's overline markup: ``~{PGOOD}`` -> ``PGOOD``."""
    return name.replace("~{", "").replace("}", "").strip()


@dataclass(frozen=True)
class Pin:
    number: str
    name: str
    etype: str
    x: float
    y: float
    angle: int
    length: float
    unit: int
    hidden: bool = False

    @property
    def outward(self) -> tuple[float, float]:
        """Unit vector pointing away from the symbol body (sheet space, y down)."""
        sx, sy = _dir((self.angle + 180) % 360)
        return sx, -sy


def _dir(angle: int) -> tuple[float, float]:
    return {
        0: (1.0, 0.0),
        90: (0.0, 1.0),
        180: (-1.0, 0.0),
        270: (0.0, -1.0),
    }[angle % 360]


@dataclass
class SymbolInfo:
    lib_id: str
    name: str
    node: list
    pins: list[Pin] = field(default_factory=list)
    ref_prefix: str = "U"
    description: str = ""
    keywords: str = ""
    fp_filters: str = ""

    def pins_of(self, unit: int = 1) -> list[Pin]:
        """Pins drawn on one unit (shared unit-0 pins are included)."""
        return [p for p in self.pins if p.unit in (0, unit)]

    def units(self) -> list[int]:
        return sorted({p.unit for p in self.pins if p.unit > 0})

    def pin(self, token: str, unit: int | None = None) -> Pin:
        """Resolve ``A``/``K``/``1`` style pin references (optionally per unit).

        KiCad spells an overline pin as ``~{NAME}`` (PGOOD is saved as
        ``~{PGOOD}``).  Models and older designs write the plain name, so both
        spellings resolve to the same pin instead of silently reading as
        "unknown pin" and leaving the pad unconnected.
        """
        norm = _plain_pin_name(token.strip())
        pins = self.pins_of(unit) if unit else self.pins
        for p in pins:
            if (
                p.name
                and p.name not in ("~",)
                and _plain_pin_name(p.name).upper() == norm.upper()
            ):
                return p
        for p in pins:
            if p.number.upper() == norm.upper():
                return p
        raise LibraryError(
            f"{self.lib_id} has no pin {token!r} on unit {unit or 1}; valid pins: "
            + ", ".join(f"{p.number}/{p.name or '~'}" for p in pins)
        )


class SymbolLibrary:
    """Index of every top-level symbol in the installed ``.kicad_sym`` files."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        if not self.directory.is_dir():
            raise FileNotFoundError(f"symbol directory not found: {directory}")
        self._index: dict[str, Path] = {}
        self._file_cache: dict[Path, dict[str, list]] = {}
        self._info_cache: dict[str, SymbolInfo] = {}
        self._scan()

    # ---------------------------------------------------------------- indexing
    def _scan(self) -> None:
        for path in sorted(self.directory.glob("*.kicad_sym")):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for match in re.finditer(r'^\t\(symbol "([^"]+)"', text, re.M):
                name = match.group(1)
                self._index.setdefault(f"{path.stem}:{name}", path)

    @property
    def count(self) -> int:
        return len(self._index)

    def resolve(self, lib_id: str) -> SymbolInfo:
        if lib_id in self._info_cache:
            return self._info_cache[lib_id]
        path = self._index.get(lib_id)
        if path is None:
            raise LibraryError(
                f"unknown lib_id {lib_id!r}; closest matches: "
                + ", ".join(self.suggest(lib_id.split(":")[-1], limit=6))
            )
        node = self._file(path).get(lib_id.split(":", 1)[1])
        if node is None:
            raise LibraryError(f"symbol {lib_id!r} missing from {path.name}")
        extends = sexpr.find(node, "extends")
        if extends:
            node = self._expand_extends(node, lib_id, str(extends[1]))
        info = self._make_info(lib_id, node)
        self._info_cache[lib_id] = info
        return info

    def _file(self, path: Path) -> dict[str, list]:
        if path not in self._file_cache:
            root = sexpr.parse(path.read_text(encoding="utf-8", errors="replace"))
            symbols: dict[str, list] = {}
            for child in root[1:]:
                if isinstance(child, list) and child and child[0] == "symbol":
                    symbols[str(child[1])] = child
            self._file_cache[path] = symbols
        return self._file_cache[path]

    def _expand_extends(self, node: list, lib_id: str, parent_ref: str) -> list:
        parent_id = parent_ref if ":" in parent_ref else f"{lib_id.split(':', 1)[0]}:{parent_ref}"
        if parent_id not in self._index:
            # Parents can live in another library; search for a unique match.
            matches = [k for k in self._index if k.endswith(":" + parent_ref)]
            if len(matches) != 1:
                raise LibraryError(f"cannot resolve parent symbol {parent_ref!r} of {lib_id}")
            parent_id = matches[0]
        parent = self.resolve(parent_id)
        merged = list(parent.node)
        # The merged definition must be renamed to the child symbol: KiCad derives
        # the unit/sub-symbol names from the parent name and refuses to load a
        # symbol whose children are still called "74LS86_1_1".
        child_name = str(node[1])
        parent_name = str(parent.node[1])
        merged[1] = sexpr.Str(child_name)
        for sub in sexpr.find_all(merged, "symbol"):
            name = str(sub[1])
            # Inner units are named "<base>_<unit>_<style>"; the base may come from
            # the parent (or the grandparent) of an extends chain, so rebuild the
            # name from its tail instead of string-replacing one known prefix.
            tail = name.rsplit("_", 2)
            if len(tail) == 3 and tail[1].isdigit() and tail[2].isdigit():
                sub[1] = sexpr.Str(f"{child_name}_{tail[1]}_{tail[2]}")
            elif name.startswith(parent_name + "_"):
                sub[1] = sexpr.Str(child_name + name[len(parent_name):])
        # Child properties override the parent's.
        merged[1:] = [c for c in merged[1:] if not _is(c, "property")]
        merged.extend(c for c in node[1:] if _is(c, "property"))
        return merged

    def _make_info(self, lib_id: str, node: list) -> SymbolInfo:
        pins: list[Pin] = []
        for sub in sexpr.find_all(node, "symbol"):
            unit = _unit_of(str(sub[1]))
            for child in sub[1:]:
                if _is(child, "pin"):
                    pins.append(_parse_pin(child, unit))
        for child in node[1:]:
            if _is(child, "pin"):
                pins.append(_parse_pin(child, 0))
        # Multi-unit libraries often repeat a pin in several graphic sub-symbols;
        # keep one entry per (unit, number).
        unique: list[Pin] = []
        seen: set[tuple[int, str]] = set()
        for pin in pins:
            key = (pin.unit, pin.number)
            if key in seen:
                continue
            seen.add(key)
            unique.append(pin)
        pins = unique
        props = {str(p[1]): str(p[2]) for p in sexpr.find_all(node, "property") if len(p) > 2}
        return SymbolInfo(
            lib_id=lib_id,
            name=lib_id.split(":", 1)[1],
            node=node,
            pins=pins,
            ref_prefix=props.get("Reference", "U"),
            description=props.get("Description", ""),
            keywords=props.get("ki_keywords", ""),
            fp_filters=props.get("ki_fp_filters", ""),
        )

    def suggest(self, needle: str, limit: int = 10) -> list[str]:
        needle = needle.lower().replace("_", "").replace("-", "")
        scored: list[tuple[int, str]] = []
        for lib_id in self._index:
            name = lib_id.split(":", 1)[1].lower().replace("_", "").replace("-", "")
            if needle and (needle in name or name in needle):
                scored.append((abs(len(name) - len(needle)), lib_id))
        scored.sort()
        return [lib_id for _, lib_id in scored[:limit]]

    def search(self, keywords: list[str], limit: int = 40) -> list[str]:
        """Cheap name-only search.  Good enough for candidate suggestions."""
        words = [w.lower() for w in keywords if w.strip()]
        if not words:
            return []
        scored: list[tuple[int, str]] = []
        for lib_id in self._index:
            hay = lib_id.lower()
            score = sum(3 for w in words if w in hay)
            if score:
                scored.append((-score, lib_id))
        scored.sort()
        return [lib_id for _, lib_id in scored[:limit]]

    # ------------------------------------------------------------- v8 emission
    def embed(self, lib_id: str) -> list:
        """Return the symbol definition rewritten in KiCad 8 dialect."""
        return _to_v8(self.resolve(lib_id).node, lib_id)


def _is(node, tag: str) -> bool:
    return isinstance(node, list) and bool(node) and node[0] == tag


def _unit_of(name: str) -> int:
    match = re.search(r"_(\d+)_\d+$", name)
    return int(match.group(1)) if match else 0


def _parse_pin(node: list, unit: int) -> Pin:
    etype = str(node[1])
    hidden = any(_is(c, "hide") for c in node[1:])
    at = sexpr.find(node, "at")
    length = sexpr.find(node, "length")
    name = sexpr.find(node, "name")
    number = sexpr.find(node, "number")
    return Pin(
        number=str(number[1]) if number else "",
        name=str(name[1]) if name else "",
        etype=etype,
        x=float(at[1]) if at else 0.0,
        y=float(at[2]) if at else 0.0,
        angle=int(float(at[3])) if at and len(at) > 3 else 0,
        length=float(length[1]) if length else 0.0,
        unit=unit,
        hidden=hidden,
    )


# --------------------------------------------------------------------- v8 rewrite

_DROP_TOP = {
    "in_pos_files",
    "duplicate_pin_numbers_are_jumpers",
    "embedded_fonts",
}
_DROP_PROPERTY_CHILD = {"show_name", "do_not_autoplace", "hide"}


def _to_v8(node: list, lib_id: str) -> list:
    out: list = [Sym("symbol"), Str(lib_id)]
    for child in node[2:]:
        if not isinstance(child, list) or not child:
            continue
        tag = str(child[0])
        if tag in _DROP_TOP:
            continue
        if tag == "pin_numbers":
            out.append([Sym("pin_numbers"), Sym("hide")] if _has_hide(child) else [Sym("pin_numbers")])
        elif tag == "pin_names":
            new: list = [Sym("pin_names")]
            new.extend(c for c in child[1:] if not (_is(c, "hide")))
            if _has_hide(child):
                new.append(Sym("hide"))
            out.append(new)
        elif tag in ("exclude_from_sim", "in_bom", "on_board"):
            out.append(child)
        elif tag == "power":
            # v8 has no global/local power distinction.
            out.append([Sym("power")])
        elif tag == "property":
            out.append(_property_v8(child))
        elif tag == "symbol":
            out.append(_subunit_v8(child, lib_id))
        elif tag == "pin":
            out.append(_pin_v8(child))
        elif tag in ("extends",):
            continue
        else:
            out.append(child)
    return out


def _has_hide(node: list) -> bool:
    for child in node[1:]:
        if _is(child, "hide"):
            if len(child) == 1:
                return True
            return str(child[1]) in ("yes", "true")
    return False


def _property_v8(node: list) -> list:
    hide = False
    rest: list = []
    for child in node[1:]:
        if _is(child, "hide"):
            hide = True
            continue
        if isinstance(child, list) and child and str(child[0]) in _DROP_PROPERTY_CHILD:
            continue
        rest.append(child)
    new: list = [Sym("property")] + rest
    if hide:
        effects = None
        for i, child in enumerate(new[1:], start=1):
            if _is(child, "effects"):
                effects = i
                break
        if effects is None:
            new.append([Sym("effects"), [Sym("hide"), Sym("yes")]])
        elif not _has_hide(new[effects]):
            new[effects] = list(new[effects]) + [[Sym("hide"), Sym("yes")]]
    return new


def _subunit_v8(node: list, lib_id: str | None = None) -> list:
    name = node[1]
    if lib_id:
        # KiCad rejects a symbol whose children are still named after an
        # ``extends`` parent (e.g. AMS1117-5.0_0_1 inside AMS1117-3.3), so the
        # child name is rebuilt from the unit/style tail and the current symbol.
        base = lib_id.split(":", 1)[-1]
        tail = str(name).rsplit("_", 2)
        if len(tail) == 3 and tail[1].isdigit() and tail[2].isdigit():
            name = sexpr.Str(f"{base}_{tail[1]}_{tail[2]}")
    out: list = [Sym("symbol"), name]
    for child in node[2:]:
        if _is(child, "pin"):
            out.append(_pin_v8(child))
        elif isinstance(child, list):
            out.append(child)
    return out


def _pin_v8(node: list) -> list:
    out: list = [Sym("pin")]
    hidden = False
    for child in node[1:]:
        if _is(child, "hide"):
            hidden = True
            continue
        if _is(child, "alternate"):
            continue
        if _is(child, "name"):
            value = str(child[1])
            if value == "":
                value = "~"
            out.append([Sym("name"), Str(value)] + list(child[2:]))
        elif isinstance(child, list):
            out.append(child)
        else:
            out.append(child)
    if hidden:
        pos = next(
            (i for i, c in enumerate(out) if isinstance(c, list) and c and str(c[0]) in ("name", "number")),
            len(out),
        )
        out.insert(pos, Sym("hide"))
    return out
