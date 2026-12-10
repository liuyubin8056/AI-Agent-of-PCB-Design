"""Emit findings from the functional contract."""

from __future__ import annotations

from typing import Iterable

from ..failure_modes import repair_instruction
from .base import Finding, Rule, RuleContext, register


class FunctionalContractRule(Rule):
    id = "FUNC-001"
    category = "function"
    severity = "error"
    description = "Required peripheral/loop checks derived from the design intent"

    def evaluate(self, ctx: RuleContext) -> Iterable[Finding]:
        contract = (ctx.params or {}).get("contract")
        if contract is None:
            return []
        for check in getattr(contract, "checks", []):
            if check.status not in ("fail", "warning"):
                continue
            yield Finding(
                id=check.id,
                severity=check.severity,
                category=_category(check.id),
                title=check.message,
                detail=f"状态={check.status}；目标={check.target}",
                refs=tuple(str(check.target).split(" / ")),
                evidence=(check.evidence,) if check.evidence else (),
                measurements={
                    "measured": check.measured,
                    "limit": check.limit,
                    "status": check.status,
                },
                fix=repair_instruction(check.failure_mode),
                kind="rule",
                confidence="high" if check.status == "fail" else "medium",
                failure_mode=check.failure_mode,
            )


def _category(check_id: str) -> str:
    if check_id.startswith("PWR"):
        return "power"
    if check_id.startswith("BUS"):
        return "connectivity"
    if check_id.startswith("USB"):
        return "connectivity"
    if check_id.startswith("IO"):
        return "connectivity"
    return "function"


register(FunctionalContractRule())
