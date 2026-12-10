"""Generate the KiCad custom-rule file that accompanies a routed board.

KiCad's board setup only stores one global ``copper_edge_clearance``.  Edge
connectors (USB-C, JST, castellated modules) legitimately place their pads
closer to the outline than a track may run, so a single global value either
rejects every edge connector or lets tracks run off the board.  A
``.kicad_dru`` rule expresses the distinction declaratively:

    (rule "Allow edge connector pads"
        (condition "A.Type == 'pad'")
        (constraint edge_clearance (min 0mm)))

This is deliberately pad-only: tracks and vias keep the board-level clearance.
The rule is not tied to a refdes, footprint or product, so it applies to any
board with an edge connector.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

RULE_NAME = "Allow edge connector pads"
_FOOTER = "  )\n"


def dru_text(spec: Any = None) -> str:
    """Return the ``.kicad_dru`` body for *spec* (or a default board)."""
    allowed = True if spec is None else bool(getattr(spec, "edge_pads_allowed", True))
    if not allowed:
        return '(version 1)\n'
    return (
        "(version 1)\n"
        f'(rule "{RULE_NAME}"\n'
        '  (condition "A.Type == \'pad\' || B.Type == \'pad\'")\n'
        "  (constraint edge_clearance (min 0mm))\n"
        + _FOOTER
    )


def dru_path(board_path: str | Path) -> Path:
    """Return the sibling ``.kicad_dru`` path for a ``.kicad_pcb`` file."""
    board = Path(board_path)
    return board.with_suffix(".kicad_dru")


def write_dru(board_path: str | Path, spec: Any = None) -> Path:
    """Write (or remove) the custom-rule file next to *board_path*.

    Returns the rule path.  When pads are not allowed at the edge the stale
    file is removed so an earlier run cannot silently keep the exemption.
    """
    path = dru_path(board_path)
    text = dru_text(spec)
    if text.strip() == "(version 1)":
        if path.exists():
            path.unlink()
        return path
    path.write_text(text, encoding="utf-8")
    return path
