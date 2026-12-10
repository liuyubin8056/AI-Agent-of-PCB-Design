"""Review-feedback policy: make hard blocking evidence-based.

A stricter reviewer must not turn into a reviewer that blocks on prose.  A P0
is only accepted when it names a stable rule/code *and* carries evidence that
can be re-checked against the design, DRC or simulation artifacts.  Everything
else is downgraded to P1 with an explicit note, so the repair loop still sees
it without hiding the board.
"""

from __future__ import annotations

from typing import Any, Iterable

DESIGN_FAILURE_MODES = frozenset(
    {"missing_block", "wrong_part", "wrong_value", "wrong_topology"}
)
GEOMETRY_FAILURE_MODES = frozenset({"unrouted", "dfm", "unmet_constraint"})


def apply_evidence_policy(issues: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Downgrade unsupported P0 claims; keep every issue for the repair loop."""
    out: list[dict[str, Any]] = []
    for issue in issues:
        item = dict(issue)
        priority = str(item.get("priority") or "P1").upper()
        evidence = str(item.get("evidence") or "").strip()
        code = str(item.get("code") or "").strip()
        if priority == "P0" and (not evidence or not code):
            item["priority"] = "P1"
            item["severity"] = "warning"
            item["policy_note"] = (
                "P0 requires a stable code and re-checkable evidence; "
                "downgraded to P1 for repair feedback"
            )
        out.append(item)
    return out


def design_repair_issues(issues: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return issues that a schematic/design edit could actually fix."""
    return [
        issue
        for issue in issues
        if str(issue.get("failure_mode") or "") in DESIGN_FAILURE_MODES
    ]
