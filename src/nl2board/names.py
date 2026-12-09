"""Symbol and net-name normalisation checks.

The emitter tolerates almost any string, but an inconsistent name is a design
bug: ``+3V3`` and ``3V3`` become two nets, a lower-case ``gnd`` stops being the
ground reference, and a duplicate pin number silently shorts two functions.
These checks are deliberately structural (no part numbers, no board-specific
names) so they apply to every generated design.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .schema import Design

__all__ = ["NameIssue", "canonical_net", "check_names"]

_REF = re.compile(r"^[A-Z]{1,3}[0-9]+$")
_ILLEGAL = re.compile(r"[\s/\\:;,'\"`]")
_GROUND = {"GND", "GROUND", "VSS", "0V", "AGND", "DGND", "0"}


def canonical_net(name: str) -> str:
    """Return a comparison key, not a rename: preserves the author's spelling."""
    text = (name or "").strip()
    text = re.sub(r"\s+", "", text)
    upper = text.upper()
    if upper in _GROUND:
        return "GND"
    if upper.startswith("+"):
        upper = upper[1:]
    # 3V3 / 3.3V / 3300MV -> 3V3 (only for pure numeric rails).
    match = re.fullmatch(r"([0-9]+)(?:[._]?([0-9]+))?V", upper)
    if match:
        whole, frac = match.groups()
        return f"+{whole}V{frac or ''}"
    match = re.fullmatch(r"V?([0-9]+)V([0-9]+)", upper)
    if match:
        return f"+{match.group(1)}V{match.group(2)}"
    return upper


@dataclass
class NameIssue:
    code: str
    severity: str
    target: str
    message: str
    evidence: str = ""
    failure_mode: str = "wrong_topology"

    def to_dict(self) -> dict[str, str]:
        return dict(self.__dict__)


def _net_issues(design: Design) -> list[NameIssue]:
    out: list[NameIssue] = []
    groups: dict[str, list[str]] = {}
    for net in design.ir.nets:
        raw = net.name
        if not raw.strip():
            out.append(NameIssue("NAME-001", "error", "net", "网络名为空"))
            continue
        if _ILLEGAL.search(raw):
            out.append(
                NameIssue(
                    "NAME-002",
                    "warning",
                    raw,
                    "网络名包含空白或路径分隔符，KiCad/网表工具可能截断",
                    evidence=repr(raw),
                )
            )
        groups.setdefault(canonical_net(raw), []).append(raw)
    for key, names in groups.items():
        unique = sorted(set(names))
        if len(unique) > 1:
            out.append(
                NameIssue(
                    "NAME-003",
                    "error",
                    key,
                    "同一电源/地网络存在多种写法，会被当成不同的网",
                    evidence=", ".join(unique),
                )
            )
    return out


def _ref_issues(design: Design) -> list[NameIssue]:
    out: list[NameIssue] = []
    seen: dict[str, dict[int, int]] = {}
    for comp in design.ir.components:
        if not _REF.match(comp.ref):
            out.append(
                NameIssue(
                    "NAME-004",
                    "warning",
                    comp.ref,
                    "位号不符合 <字母><数字> 形式",
                    evidence=comp.ref,
                )
            )
        seen.setdefault(comp.ref, {}).setdefault(comp.unit, 0)
        seen[comp.ref][comp.unit] += 1
    for ref, units in seen.items():
        for unit, count in units.items():
            if count > 1:
                out.append(
                    NameIssue(
                        "NAME-005",
                        "error",
                        f"{ref}@{unit}",
                        "同一器件的同一 unit 重复出现",
                        evidence=f"count={count}",
                    )
                )
    return out


def _symbol_issues(design: Design, libs: Any) -> list[NameIssue]:
    out: list[NameIssue] = []
    if libs is None:
        return out
    for comp in design.ir.components:
        try:
            info = libs.resolve(comp.lib_id)
            pins = list(info.pins_of(comp.unit))
        except Exception as exc:  # a missing library is reported elsewhere
            out.append(
                NameIssue(
                    "NAME-006",
                    "warning",
                    comp.ref,
                    f"无法读取符号 {comp.lib_id}",
                    evidence=str(exc),
                )
            )
            continue
        numbers: dict[str, str] = {}
        # Passive two-pin symbols (R/C/L) legitimately have unnamed pins in
        # KiCad.  Only flag an empty name when the symbol does name its pins.
        names = [str(pin.name or "").strip() for pin in pins]
        flag_empty = any(names) and not all(names)
        for pin, name in zip(pins, names):
            number = str(pin.number or "").strip()
            if not name and flag_empty:
                out.append(
                    NameIssue(
                        "NAME-007",
                        "error",
                        f"{comp.ref}:{number}",
                        "符号引脚名为空，网表/审查无法判断功能",
                    )
                )
            if not number:
                out.append(
                    NameIssue(
                        "NAME-008",
                        "error",
                        comp.ref,
                        "符号引脚号为空",
                        evidence=name,
                    )
                )
                continue
            if number in numbers and numbers[number] != name:
                out.append(
                    NameIssue(
                        "NAME-009",
                        "error",
                        f"{comp.ref}:{number}",
                        "同一引脚号对应两个不同引脚名，网表会短接",
                        evidence=f"{numbers[number]} vs {name}",
                    )
                )
            numbers[number] = name
    return out


def check_names(design: Design, libs: Any = None) -> list[NameIssue]:
    """Return all symbol/net-name problems, ordered by severity then code."""
    issues = _net_issues(design) + _ref_issues(design) + _symbol_issues(design, libs)
    order = {"error": 0, "warning": 1, "info": 2}
    return sorted(issues, key=lambda i: (order.get(i.severity, 3), i.code, i.target))
