"""Deterministic design checks.

Everything here is plain Python over the IR plus the KiCad symbol library.  The
LLM never gets to declare its own output valid: these diagnostics are the
ground truth that both the repair loop and the independent reviewer consume.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .kicadlib import LibraryError, SymbolLibrary
from .pinmap import expand
from .schema import Design, IR, Net

POWER_NAMES = {
    "GND",
    "AGND",
    "DGND",
    "VSS",
    "VCC",
    "VDD",
    "VBUS",
    "VIN",
    "+5V",
    "+3V3",
    "+3.3V",
    "+12V",
    "+9V",
    "+1V8",
    "-5V",
    "-12V",
}
RESISTOR_LIBS = {
    "Device:R",
    "Device:R_Small",
    "Device:R_US",
    "Device:R_Potentiometer",
    "Device:R_Pack02",
}
LED_LIBS = {"Device:LED", "Device:LED_Small", "Device:LED_RGB"}


@dataclass
class Diagnostic:
    code: str
    severity: str  # "error" | "warning"
    target: str
    message: str
    hint: str = ""
    source: str = "validate"

    @property
    def is_error(self) -> bool:
        return self.severity == "error"

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "target": self.target,
            "message": self.message,
            "hint": self.hint,
            "source": self.source,
        }

    def __str__(self) -> str:
        head = f"[{self.severity.upper()}] {self.code} {self.target}: {self.message}"
        return head + (f" (hint: {self.hint})" if self.hint else "")


def _split_pin(token: str) -> tuple[str, str]:
    ref, _, pin = token.partition(":")
    return ref, pin


def _component_for_pin(ir, libs: SymbolLibrary, ref: str, pin: str):
    """Pick the unit of a multi-unit package that actually owns ``pin``."""
    candidates = [c for c in ir.components if c.ref == ref]
    if len(candidates) <= 1:
        return candidates[0] if candidates else None
    for comp in candidates:
        try:
            info = libs.resolve(comp.lib_id)
        except LibraryError:
            continue
        try:
            info.pin(pin, comp.unit)
            return comp
        except LibraryError:
            continue
    return candidates[0]


def _is_power(name: str, cls: str) -> bool:
    return cls == "power" or name.strip().upper() in POWER_NAMES


def validate(design: Design, libs: SymbolLibrary) -> list[Diagnostic]:
    ir = design.ir
    out: list[Diagnostic] = []

    # ---- structural -------------------------------------------------------
    refs = [c.ref for c in ir.components]
    seen: set[tuple[str, int]] = set()
    for comp in ir.components:
        if (comp.ref, comp.unit) in seen:
            out.append(
                Diagnostic(
                    "V011",
                    "error",
                    f"{comp.ref}@{comp.unit}",
                    "duplicate reference designator/unit",
                )
            )
        seen.add((comp.ref, comp.unit))

    net_names = [n.name for n in ir.nets]
    if len(set(net_names)) != len(net_names):
        for name in sorted({n for n in net_names if net_names.count(n) > 1}):
            out.append(Diagnostic("V001", "error", name, "duplicate net name"))

    if not ir.components:
        out.append(
            Diagnostic(
                "V018",
                "error",
                "design",
                "design contains no components",
                "the catalog may lack the parts you need; pick lib_ids from the catalog",
            )
        )

    if ir.components and not ir.nets:
        out.append(
            Diagnostic(
                "V019",
                "error",
                "design",
                "design contains no nets",
                "connect every pin: name the net for its pins, e.g. "
                '{"name": "LED_A", "pins": ["R1:2", "D1:A"]}',
            )
        )

    known_refs = set(refs)
    for comp in ir.components:
        if not comp.lib_id:
            out.append(Diagnostic("V031", "error", comp.ref, "component has no lib_id"))
            continue
        try:
            libs.resolve(comp.lib_id)
        except LibraryError as exc:
            hint = ""
            suggestions = libs.suggest(comp.lib_id.split(":")[-1])
            if suggestions:
                hint = "candidates: " + ", ".join(suggestions[:5])
            out.append(Diagnostic("V031", "error", comp.ref, str(exc), hint))
        if not comp.value.strip():
            out.append(Diagnostic("V010", "warning", comp.ref, "empty value"))
        if comp.footprint and comp.footprint not in ("", "~"):
            pass  # footprint validation arrives with the PCB stage

    # ---- pin level --------------------------------------------------------
    pin_nets: dict[str, list[str]] = {}
    for net in ir.nets:
        for token in net.pins:
            ref, pin = _split_pin(token)
            if ref not in known_refs:
                out.append(
                    Diagnostic("V012", "error", token, f"net '{net.name}' references unknown component")
                )
                continue
            comp = _component_for_pin(ir, libs, ref, pin)
            if comp is None:
                continue
            try:
                info = libs.resolve(comp.lib_id)
            except LibraryError:
                continue
            try:
                match = info.pin(pin, comp.unit)
            except LibraryError as exc:
                names = [p.name for p in info.pins_of(comp.unit) if p.name not in ("", "~")]
                hint = f"valid pins: {', '.join(dict.fromkeys(names))[:160]}" if names else ""
                out.append(Diagnostic("V030", "error", token, str(exc), hint))
                continue
            pin_nets.setdefault(f"{ref}:{match.number}", []).append(net.name)
            # A no-connect pin can never be part of a net: KiCad drops it from
            # the netlist.  ``pinmap.expand`` already removes it, so this is a
            # warning that documents the deterministic repair.
            if getattr(match, "etype", "") == "no_connect":
                out.append(
                    Diagnostic(
                        "V034",
                        "warning",
                        f"{ref}:{match.number}",
                        f"pin {match.name} is a no-connect pin; removed from net '{net.name}'",
                        f"{ref}:{match.number} was moved to no_connect automatically",
                    )
                )

    for token, nets in sorted(pin_nets.items()):
        if len(set(nets)) > 1:
            out.append(
                Diagnostic(
                    "V013",
                    "error",
                    token,
                    "pin belongs to several nets: " + ", ".join(sorted(set(nets))),
                )
            )

    # ---- net level --------------------------------------------------------
    for net in ir.nets:
        power = _is_power(net.name, net.cls)
        if len(net.pins) == 0:
            out.append(Diagnostic("V014", "warning", net.name, "net has no pins"))
        elif len(net.pins) == 1 and not power:
            out.append(
                Diagnostic(
                    "V010",
                    "error",
                    net.name,
                    "signal net has a single pin",
                    "connect the other end or use no_connect",
                )
            )
        if power and len(net.pins) < 2:
            out.append(
                Diagnostic("V015", "warning", net.name, "power net has fewer than two pins")
            )

    # ---- every component connected ---------------------------------------
    used = {_split_pin(t)[0] for n in ir.nets for t in n.pins}
    for comp in ir.components:
        if comp.ref not in used:
            out.append(
                Diagnostic("V016", "warning", comp.ref, "component is not connected to any net")
            )

    # ---- every physical pin accounted for --------------------------------
    # Pins drawn on one coordinate are aliases of the same net, so a USB-C
    # receptacle or a charger that lists only one alias is still complete.
    # Genuinely dangling pins are errors: the repair model must wire them (or
    # mark them no_connect), because otherwise the PCB keeps floating pads.
    coverage = expand(design, libs)
    for label in coverage.visible_unconnected:
        out.append(
            Diagnostic(
                "V032",
                "error",
                label,
                "pin is neither on a net nor marked no_connect",
                "add it to the matching net (check the pin table) or list it in no_connect",
            )
        )
    for label in coverage.hidden_unconnected[:8]:
        out.append(
            Diagnostic(
                "V033",
                "warning",
                label,
                "hidden pin has no aliased connected pin",
                "connect one pin of its stack; KiCad joins the hidden aliases automatically",
            )
        )

    # ---- design intent ----------------------------------------------------
    for comp in ir.components:
        if comp.lib_id not in LED_LIBS:
            continue
        nets = [n for n in ir.nets if any(_split_pin(t)[0] == comp.ref for t in n.pins)]
        if not nets:
            continue
        has_resistor = any(
            ir.component(_split_pin(t)[0]).lib_id in RESISTOR_LIBS
            for n in nets
            for t in n.pins
            if _split_pin(t)[0] != comp.ref and ir.component(_split_pin(t)[0]) is not None
        )
        if not has_resistor:
            out.append(
                Diagnostic(
                    "V023",
                    "warning",
                    comp.ref,
                    "LED has no series resistor in its nets",
                    "add a resistor (e.g. 330R at 5V) to limit current",
                )
            )

    if not any(_is_power(n.name, n.cls) for n in ir.nets):
        out.append(Diagnostic("V017", "warning", "design", "no power/ground net declared"))

    order = {"error": 0, "warning": 1}
    out.sort(key=lambda d: (order.get(d.severity, 2), d.code, d.target))
    return out


def errors_of(diagnostics: Iterable[Diagnostic]) -> list[Diagnostic]:
    return [d for d in diagnostics if d.is_error]


def format_diagnostics(diagnostics: Iterable[Diagnostic]) -> str:
    return "\n".join(str(d) for d in diagnostics) or "(no diagnostics)"


def erc_to_diagnostics(violations: list[dict]) -> list[Diagnostic]:
    """Normalise ``kicad-cli sch erc --format json`` output."""

    out: list[Diagnostic] = []
    for item in violations:
        severity = "error" if item.get("severity") == "error" else "warning"
        targets: list[str] = []
        for entry in item.get("items", []) or []:
            if isinstance(entry, dict):
                targets.append(str(entry.get("description") or entry.get("pin") or ""))
            else:
                targets.append(str(entry))
        out.append(
            Diagnostic(
                code="ERC:" + str(item.get("type", "unknown")),
                severity=severity,
                target=",".join(t for t in targets if t),
                message=str(item.get("description", "")).strip(),
                source="erc",
            )
        )
    return out
