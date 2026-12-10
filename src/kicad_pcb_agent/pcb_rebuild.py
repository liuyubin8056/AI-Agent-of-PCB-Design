"""Decide what to do after a PCB review, without silently editing the schematic.

A PCB review can surface two very different classes of problem:

* layout / routing / DFM issues — the schematic is still correct, so rebuilding
  the board (different net order, repair pass) is safe;
* missing blocks, wrong parts, wrong values or wrong topology — the schematic
  itself is wrong.  Editing it after the board was drawn would leave the two
  artifacts inconsistent, so the run must stop and tell the user instead of
  quietly rewriting the design.

The pre-PCB gate in :func:`pre_pcb_gate` is the other half of the same policy:
catch functional errors *before* any copper exists.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .design_brief import build_brief  # re-exported for callers of the gate
from .footprints import validate_footprint
from .names import check_names

__all__ = [
    "PrePcbGate",
    "RebuildDecision",
    "pre_pcb_gate",
    "decide_rebuild",
    "build_brief",
]

_DESIGN_MODES = {"missing_block", "wrong_part", "wrong_value", "wrong_topology"}
_LAYOUT_MODES = {"unrouted", "dfm", "unmet_constraint", "unknown"}
_SEVERITY_RANK = {"error": 0, "warning": 1, "info": 2}


@dataclass
class PrePcbGate:
    errors: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "errors": self.errors, "warnings": self.warnings}


@dataclass
class RebuildDecision:
    action: str  # none | relayout | schematic_change
    message: str = ""
    design_issues: list[dict[str, Any]] = field(default_factory=list)
    layout_issues: list[dict[str, Any]] = field(default_factory=list)
    retry_order: str = "span"

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "message": self.message,
            "design_issues": self.design_issues,
            "layout_issues": self.layout_issues,
            "retry_order": self.retry_order,
        }


def _check_dict(check: Any) -> dict[str, Any]:
    row = check if isinstance(check, dict) else check.to_dict()
    if "code" not in row:
        row["code"] = row.get("id") or row.get("check_id") or ""
    return row


def pre_pcb_gate(design: Any, libs: Any = None) -> PrePcbGate:
    """Run functional, behavioural and naming checks before PCB construction."""
    from .behavior import simulate
    from .functional import build_contract

    gate = PrePcbGate()
    try:
        contract = build_contract(design, libs)
        for check in contract.checks:
            row = _check_dict(check)
            if str(row.get("status")) == "fail" and str(row.get("severity")) == "error":
                gate.errors.append({**row, "source": "functional"})
            elif str(row.get("status")) in {"fail", "warn"}:
                gate.warnings.append({**row, "source": "functional"})
    except Exception as exc:  # a broken library must not crash the gate
        gate.warnings.append({"source": "functional", "message": str(exc)})

    try:
        report = simulate(design, libs)
        for check in report.checks:
            row = _check_dict(check)
            if str(row.get("status")) == "fail" and str(row.get("severity")) == "error":
                gate.errors.append({**row, "source": "behavior"})
            elif str(row.get("status")) in {"fail", "warn", "warning"}:
                gate.warnings.append({**row, "source": "behavior"})
    except Exception as exc:
        gate.warnings.append({"source": "behavior", "message": str(exc)})

    try:
        for issue in check_names(design, libs):
            row = issue.to_dict()
            if issue.severity == "error":
                gate.errors.append({**row, "source": "names"})
            else:
                gate.warnings.append({**row, "source": "names"})
    except Exception as exc:
        gate.warnings.append({"source": "names", "message": str(exc)})

    # A package that lacks a pad for a symbol pin cannot be caught by DRC: the
    # pin simply never becomes copper.  Catch it while the schematic is still
    # cheap to change (the NE555D -> DIP-4 class of failure).
    try:
        if libs is not None:
            seen: set[str] = set()
            for comp in getattr(design.ir, "components", []):
                ref = str(getattr(comp, "ref", ""))
                lib = str(getattr(comp, "lib_id", ""))
                if not ref or ref in seen or lib.startswith("power:"):
                    continue
                seen.add(ref)
                try:
                    info = libs.resolve(lib)
                    pins = info.pins_of(getattr(comp, "unit", 1))
                except Exception:
                    continue
                result = validate_footprint(comp, pins, libs)
                if result.get("ok"):
                    continue
                missing = result.get("missing") or []
                gate.errors.append(
                    {
                        "code": "FOOTPRINT-001",
                        "severity": "error",
                        "failure_mode": "wrong_part",
                        "source": "footprint",
                        "target": f"{ref}:{result.get('name')}",
                        "message": (
                            f"{ref} ({lib}) 选中的封装 "
                            f"{result.get('library')}:{result.get('name')} 缺少符号引脚焊盘"
                            + (f"：{', '.join(missing)}" if missing else "")
                        ),
                        "evidence": str(result),
                    }
                )
    except Exception as exc:
        gate.warnings.append({"source": "footprint", "message": str(exc)})

    gate.errors.sort(key=lambda r: (str(r.get("code") or ""), str(r.get("target") or "")))
    return gate


def decide_rebuild(
    review: dict[str, Any] | None,
    audit: dict[str, Any] | None = None,
    drc: dict[str, Any] | None = None,
) -> RebuildDecision:
    """Classify review findings into a safe rebuild action."""
    review = review or {}
    issues = [i for i in (review.get("issues") or []) if isinstance(i, dict)]
    findings = [
        f for f in ((audit or {}).get("findings") or []) if isinstance(f, dict)
    ]
    design: list[dict[str, Any]] = []
    layout: list[dict[str, Any]] = []
    for item in issues + findings:
        if str(item.get("severity") or "").lower() in {"info", "warning"}:
            continue
        mode = str(item.get("failure_mode") or "unknown")
        row = {
            "code": item.get("code") or item.get("id") or "",
            "failure_mode": mode,
            "message": item.get("message") or item.get("detail") or "",
            "target": item.get("target") or item.get("refs") or "",
        }
        if mode in _DESIGN_MODES:
            design.append(row)
        elif mode in _LAYOUT_MODES:
            layout.append(row)
    drc = drc or {}
    if int(drc.get("unconnected") or 0) > 0:
        layout.append(
            {
                "code": "CONN-001",
                "failure_mode": "unrouted",
                "message": f"{drc.get('unconnected')} unconnected item(s)",
                "target": "",
            }
        )
    if design:
        return RebuildDecision(
            action="schematic_change",
            message=(
                "PCB 审查发现原理图级问题（缺块/选错器件/参数错误/拓扑错误）。"
                "为保证原理图与 PCB 一致，不自动改写原理图；请确认后重跑设计。"
            ),
            design_issues=design,
            layout_issues=layout,
        )
    if layout:
        return RebuildDecision(
            action="relayout",
            message="原理图功能正确，问题在布局/布线/DFM；将用不同网序自动重建一次。",
            layout_issues=layout,
        )
    return RebuildDecision(action="none")


def prioritise(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Stable order: severity, then failure mode, then code."""
    return sorted(
        issues,
        key=lambda i: (
            _SEVERITY_RANK.get(str(i.get("severity") or ""), 3),
            str(i.get("failure_mode") or ""),
            str(i.get("code") or ""),
        ),
    )
