"""Declarative PCB rule layer.

A rule receives one :class:`RuleContext` (facts + contract + DRC) and returns
findings.  Rules must be stated in terms of *properties* — pin numbers, pad
geometry, keepout polygons, net classes — never in terms of a particular
reference designator or board.  That keeps the catalog valid for every design
instead of accumulating one-off patches for the last failing board.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from ..facts import Facts

SEVERITIES = ("info", "warning", "error", "blocking")


@dataclass
class Finding:
    """One rule result, in the shape consumed by the audit/report layer."""

    id: str
    severity: str
    category: str
    title: str
    detail: str = ""
    refs: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    measurements: dict[str, Any] = field(default_factory=dict)
    fix: str = ""
    kind: str = "rule"
    confidence: str = "high"
    failure_mode: str = "unknown"

    def to_dict(self) -> dict[str, Any]:
        target = (
            ", ".join(self.refs[:6])
            or self.measurements.get("target")
            or self.category
        )
        return {
            "code": self.id,
            "severity": self.severity,
            "category": self.category,
            "target": str(target),
            "message": self.title,
            "detail": self.detail,
            "evidence": "；".join(self.evidence),
            "fix": self.fix,
            "kind": self.kind,
            "confidence": self.confidence,
            "failure_mode": self.failure_mode,
            "measurements": dict(self.measurements),
            "refs": list(self.refs),
        }


@dataclass
class RuleContext:
    facts: Facts
    design: Any = None
    board_spec: Any = None
    drc: tuple[dict[str, Any], ...] = ()
    stats: dict[str, Any] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)


class Rule:
    """Base class: override *id* / *category* / *severity* and ``evaluate``."""

    id: str = ""
    category: str = "general"
    severity: str = "warning"
    description: str = ""

    def evaluate(self, ctx: RuleContext) -> Iterable[Finding]:  # pragma: no cover - interface
        raise NotImplementedError


RULES: list[Rule] = []


def register(rule: Rule) -> Rule:
    if not rule.id:
        raise ValueError("rule id must not be empty")
    if any(existing.id == rule.id for existing in RULES):
        raise ValueError(f"duplicate rule id {rule.id!r}")
    RULES.append(rule)
    return rule


def evaluate(ctx: RuleContext) -> list[Finding]:
    """Run every registered rule and return findings in a stable order."""
    findings: list[Finding] = []
    for rule in RULES:
        try:
            produced = list(rule.evaluate(ctx))
        except Exception as exc:  # a broken rule must not hide the rest
            findings.append(
                Finding(
                    id=f"{rule.id}-ERROR",
                    severity="warning",
                    category="audit",
                    title=f"规则 {rule.id} 执行失败：{type(exc).__name__}: {exc}",
                    kind="judgment",
                    confidence="low",
                    failure_mode="unknown",
                )
            )
            continue
        for finding in produced:
            if finding.severity not in SEVERITIES:
                finding.severity = rule.severity
            findings.append(finding)
    findings.sort(key=lambda f: (SEVERITIES.index(f.severity), f.id, f.refs))
    return findings


__all__ = ["Finding", "Rule", "RuleContext", "RULES", "evaluate", "register"]
