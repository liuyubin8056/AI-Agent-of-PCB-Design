"""Footprint selection for the PCB stage.

The IR only names *what* a part is (a KiCad ``lib_id``); the board needs a real
``Library.pretty`` footprint.  KiCad symbols already carry the answer in their
``fp_filters`` field (e.g. ``VQFN*1EP*3x3mm*P0.5mm*`` for the BQ24075RGT), so
that is the primary source.  A small override table covers parts where the
electrical symbol is package-agnostic or where the connector gender matters
(USB-C receptacles, pin sockets).

Everything here is offline: it only reads the installed KiCad footprint tree.
"""

from __future__ import annotations

import re
from pathlib import Path

from .config import find_kicad_footprints
from .kicadlib import SymbolLibrary

FOOTPRINT_DIR = find_kicad_footprints() or (
    Path.home() / ".local" / "share" / "kicad" / "footprints"
)

#: Explicit symbol -> footprint choices, checked before the filter search.
OVERRIDES: tuple[tuple[str, str, str], ...] = (
    ("Device:CP", "Capacitor_SMD", "CP_Elec_6.3x5.4"),
    ("Device:Crystal", "Crystal", "Crystal_HC49-4H_Vertical"),
    ("Device:C", "Capacitor_SMD", "C_0805_2012Metric"),
    ("Device:R", "Resistor_SMD", "R_0805_2012Metric"),
    ("Device:LED", "LED_SMD", "LED_0805_2012Metric"),
    ("Device:D", "Diode_SMD", "D_SOD-123"),
    ("Device:Q_NPN", "Package_TO_SOT_SMD", "SOT-23"),
    ("Device:Q_PNP", "Package_TO_SOT_SMD", "SOT-23"),
    # The generic symbol is the full-featured 24-pin part (A1..B12); the common
    # HRO 31-M-12 is a 16-pin USB2.0-only receptacle and would leave 12 pins
    # without pads.  Keep symbol and footprint feature sets equal.
    ("Connector:USB_C_Receptacle", "Connector_USB", "USB_C_Receptacle_Amphenol_12401548E4-2A"),
    ("Battery_Management:BQ24", "Package_DFN_QFN", "QFN-16-1EP_3x3mm_P0.5mm_EP1.45x1.45mm"),
    ("Battery_Management:BQ25", "Package_DFN_QFN", "QFN-16-1EP_3x3mm_P0.5mm_EP1.45x1.45mm"),
    ("Regulator_Linear:AP21", "Package_TO_SOT_SMD", "SOT-23-5"),
)

_INDEX: dict[str, list[str]] | None = None


def _index() -> dict[str, list[str]]:
    """``Library.pretty`` -> list of footprint names (cached, read-only)."""
    global _INDEX
    if _INDEX is not None:
        return _INDEX
    index: dict[str, list[str]] = {}
    try:
        for directory in sorted(FOOTPRINT_DIR.glob("*.pretty")):
            names = sorted(f.stem for f in directory.glob("*.kicad_mod"))
            if names:
                index[directory.stem] = names
    except OSError:
        index = {}
    _INDEX = index
    return index


def _regex(pattern: str) -> re.Pattern[str]:
    """KiCad filter glob (``*``/``?``) -> compiled regex."""
    out = []
    for char in pattern:
        if char == "*":
            out.append(".*")
        elif char == "?":
            out.append(".")
        else:
            out.append(re.escape(char))
    return re.compile("".join(out) + r"\Z", re.IGNORECASE)


def _library_hint(pattern: str) -> str | None:
    """Best guess at the library that holds a bare footprint pattern."""
    name = pattern.lower()
    if "usb" in name:
        return "Connector_USB"
    if "pinheader" in name:
        return "Connector_PinHeader_2.54mm"
    if "pinsocket" in name:
        return "Connector_PinSocket_2.54mm"
    if "sot-23" in name or "sot?23" in name:
        return "Package_TO_SOT_SMD"
    if "qfn" in name:
        return "Package_DFN_QFN"
    if "dip" in name:
        return "Package_DIP"
    if "sod-123" in name or "sod?123" in name:
        return "Diode_SMD"
    if name.startswith("r_") and "0805" in name:
        return "Resistor_SMD"
    if name.startswith("c_") and "0805" in name:
        return "Capacitor_SMD"
    return None


_PAD_RE = re.compile(r'\(pad\s+"([^"]*)"')


def _footprint_pads(library: str, name: str) -> set[str] | None:
    """Pad numbers in an installed ``.kicad_mod``; ``None`` if unavailable."""

    path = FOOTPRINT_DIR / f"{library}.pretty" / f"{name}.kicad_mod"
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    return {
        match.group(1).strip()
        for match in _PAD_RE.finditer(text)
        if match.group(1).strip()
    }


def _from_filters(
    filters: str, symbol_numbers: set[str]
) -> tuple[str, str] | None:
    """Pick a footprint that physically covers every symbol pin.

    A filter such as ``DIP*W7.62mm*`` also matches ``DIP-4_W7.62mm``; choosing
    the shortest name used to silently put an 8-pin symbol on a 4-pad package.
    The decisive check is pad-number coverage, not name length.
    """

    index = _index()
    if not index:
        return None
    scored: list[tuple[int, int, str, str]] = []
    for raw in filters.split():
        pattern = raw.strip()
        if not pattern:
            continue
        hint = _library_hint(pattern)
        libraries = [hint] if hint and hint in index else list(index)
        matcher = _regex(pattern)
        for library in libraries:
            for name in index.get(library, []):
                if not matcher.match(name):
                    continue
                pads = _footprint_pads(library, name)
                if pads is None:
                    continue
                if symbol_numbers and (symbol_numbers - pads):
                    continue
                extra = len(pads - symbol_numbers) if symbol_numbers else len(pads)
                scored.append((extra, len(name), library, name))
    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    _, _, library, name = scored[0]
    return library, name


def _pin_count(libs: SymbolLibrary | None, lib_id: str, fallback: int) -> int:
    if libs is None:
        return max(fallback, 2)
    try:
        info = libs.resolve(lib_id)
    except Exception:
        return max(fallback, 2)
    return len({pin.number for pin in info.pins}) or max(fallback, 2)


def choose_footprint(
    comp, pins: list, libs: SymbolLibrary | None = None
) -> tuple[str, str] | None:
    """Return ``(library, footprint)`` for a component, or ``None``.

    ``None`` means "no physical package" (power symbols) or "nothing matched";
    callers fall back to their own heuristic table.
    """
    lib_id = comp.lib_id
    if lib_id.startswith("power:"):
        return None
    if lib_id.startswith("Connector") and not lib_id.startswith("Connector:USB"):
        count = _pin_count(libs, lib_id, len(pins))
        if "Socket" in lib_id:
            return "Connector_PinSocket_2.54mm", f"PinSocket_1x{count:02d}_P2.54mm_Vertical"
        return "Connector_PinHeader_2.54mm", f"PinHeader_1x{count:02d}_P2.54mm_Vertical"
    for prefix, library, name in OVERRIDES:
        if lib_id.startswith(prefix):
            return library, name
    count = _pin_count(libs, lib_id, len(pins))
    if libs is not None:
        try:
            info = libs.resolve(lib_id)
        except Exception:
            info = None
        filters = getattr(info, "fp_filters", "") if info is not None else ""
        numbers = {str(pin.number) for pin in pins} if pins else set()
        if filters:
            choice = _from_filters(filters, numbers)
            if choice is not None:
                return choice
    return None


def validate_footprint(comp, pins: list, libs: SymbolLibrary | None = None) -> dict:
    """Check that the chosen package has a pad for every symbol pin.

    This is the schematic-stage guard for the classic ``NE555D -> DIP-4``
    failure: DRC cannot see a pin that was never mapped to a pad.
    """

    choice = choose_footprint(comp, pins, libs)
    if choice is None:
        return {
            "ok": False,
            "checked": True,
            "ref": getattr(comp, "ref", ""),
            "library": "",
            "name": "",
            "missing": [],
            "error": "no footprint matches this symbol",
        }
    library, name = choice
    pads = _footprint_pads(library, name)
    numbers = {str(pin.number) for pin in pins}
    if pads is None:
        return {
            "ok": True,
            "checked": False,
            "ref": getattr(comp, "ref", ""),
            "library": library,
            "name": name,
            "missing": [],
            "error": "",
        }
    missing = sorted(numbers - pads)
    return {
        "ok": not missing,
        "checked": True,
        "ref": getattr(comp, "ref", ""),
        "library": library,
        "name": name,
        "missing": missing,
        "error": "",
    }
