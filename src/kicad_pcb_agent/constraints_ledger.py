"""Turn layout constraints into an auditable ledger.

Previously a constraint failure existed only as a free-text string in
``intent_failures``.  This module records, for every explicit constraint, the
source, target, measured value and pass/fail state.  Audit can then say *which*
constraint was not met instead of leaving the reviewer to guess.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .facts import Facts


@dataclass
class ConstraintEntry:
    id: str
    source: str
    kind: str
    target: str
    limit: Any
    measured: Any
    status: str  # pass | fail | unverified
    evidence: str = ""
    failure_mode: str = "unmet_constraint"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source": self.source,
            "kind": self.kind,
            "target": self.target,
            "limit": self.limit,
            "measured": self.measured,
            "status": self.status,
            "evidence": self.evidence,
            "failure_mode": self.failure_mode,
        }


@dataclass
class ConstraintLedger:
    entries: list[ConstraintEntry] = field(default_factory=list)

    @property
    def failed(self) -> list[ConstraintEntry]:
        return [e for e in self.entries if e.status == "fail"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "entries": [e.to_dict() for e in self.entries],
            "summary": {
                "total": len(self.entries),
                "pass": sum(1 for e in self.entries if e.status == "pass"),
                "fail": len(self.failed),
                "unverified": sum(1 for e in self.entries if e.status == "unverified"),
            },
        }


def _dist_to_edge(bbox: tuple[float, float, float, float], side: str, board: Any) -> float:
    x0, y0, x1, y1 = bbox
    return {
        "left": x0 - board.x0,
        "right": board.x1 - x1,
        "top": y0 - board.y0,
        "bottom": board.y1 - y1,
    }.get(side, 0.0)


def _overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    dx = min(a[2], b[2]) - max(a[0], b[0])
    dy = min(a[3], b[3]) - max(a[1], b[1])
    return max(0.0, dx) * max(0.0, dy)


def build_ledger(facts: Facts, design: Any, board_spec: Any = None) -> ConstraintLedger:
    ledger = ConstraintLedger()
    board = facts.board
    layout = getattr(getattr(design, "ir", None), "layout", None)
    constraints = list(getattr(layout, "constraints", []) or [])

    if board_spec is not None and getattr(board_spec, "max_area_mm2", 0):
        limit = float(board_spec.max_area_mm2)
        ledger.entries.append(
            ConstraintEntry(
                "AREA-BUDGET",
                "board_spec",
                "area",
                "board",
                limit,
                round(facts.board_area_mm2, 1),
                "pass" if facts.board_area_mm2 <= limit * 1.02 else "fail",
                f"{facts.board_width:.2f}x{facts.board_height:.2f}mm = {facts.board_area_mm2:.0f}mm²",
            )
        )
    if board_spec is not None and getattr(board_spec, "layers", 0):
        copper = len(getattr(board, "copper", []) or [])
        ledger.entries.append(
            ConstraintEntry(
                "LAYER-COUNT",
                "board_spec",
                "layers",
                "board",
                int(board_spec.layers),
                copper,
                "pass" if copper == int(board_spec.layers) else "fail",
                f"copper layers={copper}",
            )
        )

    for index, hint in enumerate(constraints):
        kind = type(hint).__name__.lower()
        if kind.startswith("near"):
            a = getattr(hint, "a", "")
            b = getattr(hint, "b", "")
            limit = float(getattr(hint, "max_mm", 0) or 0)
            ca = facts.components.get(a)
            cb = facts.components.get(b)
            if ca is None or cb is None:
                ledger.entries.append(
                    ConstraintEntry(
                        f"NEAR-{index}", "layout", "near", f"{a}~{b}", limit, None,
                        "fail", f"unknown component(s): {a}, {b}",
                    )
                )
                continue
            measured = ((ca.x - cb.x) ** 2 + (ca.y - cb.y) ** 2) ** 0.5
            ledger.entries.append(
                ConstraintEntry(
                    f"NEAR-{index}", "layout", "near", f"{a}~{b}", limit,
                    round(measured, 2),
                    "pass" if measured <= limit + 0.01 else "fail",
                    f"centers {measured:.2f}mm",
                )
            )
        elif kind.startswith("edge"):
            ref = getattr(hint, "ref", "")
            side = str(getattr(hint, "side", "")).lower()
            comp = facts.components.get(ref)
            if comp is None:
                ledger.entries.append(
                    ConstraintEntry(
                        f"EDGE-{index}", "layout", "edge", ref, "connector_edge", None,
                        "fail", "unknown component",
                    )
                )
                continue
            limit = float(getattr(board_spec, "connector_edge_mm", 1.0) or 1.0)
            measured = _dist_to_edge(comp.bbox, side, board)
            ledger.entries.append(
                ConstraintEntry(
                    f"EDGE-{index}", "layout", "edge", f"{ref}:{side}", limit,
                    round(measured, 2),
                    "pass" if measured <= limit else "fail",
                    f"courtyard edge distance {measured:.2f}mm",
                )
            )
        elif kind.startswith("keepout"):
            hint_box = (
                float(getattr(hint, "x", 0)),
                float(getattr(hint, "y", 0)),
                float(getattr(hint, "x", 0)) + float(getattr(hint, "w", 0)),
                float(getattr(hint, "y", 0)) + float(getattr(hint, "h", 0)),
            )
            hits = [
                ref
                for ref, comp in facts.components.items()
                if _overlap(comp.bbox, hint_box) > 0.0
            ]
            ledger.entries.append(
                ConstraintEntry(
                    f"KEEP-{index}", "layout", "keepout", f"box@{hint_box[:2]}", 0.0,
                    round(sum(_overlap(facts.components[r].bbox, hint_box) for r in hits), 2),
                    "pass" if not hits else "fail",
                    f"components intersecting: {hits}" if hits else "clear",
                )
            )
        elif kind.startswith("fixed"):
            ref = getattr(hint, "ref", "")
            comp = facts.components.get(ref)
            if comp is None:
                continue
            limit = 1.0
            measured = ((comp.x - float(hint.x)) ** 2 + (comp.y - float(hint.y)) ** 2) ** 0.5
            ledger.entries.append(
                ConstraintEntry(
                    f"FIXED-{index}", "layout", "fixed", ref, limit, round(measured, 2),
                    "pass" if measured <= limit else "fail",
                    f"expected ({hint.x},{hint.y}), actual ({comp.x:.2f},{comp.y:.2f})",
                )
            )

    # Net width hints are part of the same contract: a route that ignores a
    # requested power width is not "compliant" merely because DRC passes.
    net_hints = getattr(layout, "nets", {}) or {}
    for name, hint in net_hints.items():
        want = float(getattr(hint, "width_mm", 0) or 0)
        if want <= 0:
            continue
        widths = [s.width for s in facts.segments if s.net == name]
        have = min(widths) if widths else 0.0
        ledger.entries.append(
            ConstraintEntry(
                f"WIDTH-{name}", "layout", "track_width", name, want, round(have, 3),
                "pass" if widths and have + 1e-6 >= want else "fail",
                f"segments={len(widths)}, min_width={have:.3f}mm",
            )
        )

    # Free-text requirements cannot be proven by geometry; record them instead
    # of silently calling them "met".
    for index, text in enumerate(getattr(design.spec, "constraints", []) or []):
        ledger.entries.append(
            ConstraintEntry(
                f"TEXT-{index}", "spec", "text", str(text)[:80], None, None,
                "unverified", "free-text requirement; needs human/reviewer confirmation",
            )
        )

    return ledger
