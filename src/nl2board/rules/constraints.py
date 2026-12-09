"""Emit findings for unmet explicit constraints."""

from __future__ import annotations

from typing import Iterable

from ..failure_modes import repair_instruction
from .base import Finding, Rule, RuleContext, register


class ConstraintLedgerRule(Rule):
    id = "CONSTRAINT-001"
    category = "constraint"
    severity = "error"
    description = "Every layout/spec constraint must have a measured status"

    def evaluate(self, ctx: RuleContext) -> Iterable[Finding]:
        ledger = (ctx.params or {}).get("ledger")
        if ledger is None:
            return []
        for entry in getattr(ledger, "failed", []):
            yield Finding(
                id="CONSTRAINT-001",
                severity="error",
                category="constraint",
                title=f"约束未满足：{entry.kind} {entry.target}",
                detail=(
                    f"来源={entry.source}；目标={entry.limit}；实测={entry.measured}；"
                    f"{entry.evidence}"
                ),
                refs=(entry.target,),
                evidence=(entry.evidence,) if entry.evidence else (),
                measurements={
                    "constraint": entry.id,
                    "kind": entry.kind,
                    "limit": entry.limit,
                    "measured": entry.measured,
                },
                fix=repair_instruction(entry.failure_mode),
                kind="rule",
                confidence="high",
                failure_mode=entry.failure_mode,
            )


register(ConstraintLedgerRule())
