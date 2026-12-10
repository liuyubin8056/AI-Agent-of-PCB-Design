"""Task-start contract extracted from the user's own prompt.

The reviewer became stricter; the cheapest way to keep the pass rate healthy is
to tell the designer *up front* which rails, buses and support parts the task
will be graded on.  This module only extracts words the user already wrote --
it never invents a component or a value.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_RAIL = re.compile(r"(?<![\w.])(\+?\d+(?:\.\d+)?\s*V|VCC|VDD|VBUS|3V3|5V0)(?![\w])", re.I)
_BUSES = {
    "I2C": ("i2c", "i²c", "sda", "scl"),
    "SPI": ("spi", "mosi", "miso", "sck"),
    "UART": ("uart", "串口", "tx", "rx"),
    "USB": ("usb", "type-c", "type c"),
    "CAN": ("can", "canfd"),
    "RS485": ("rs485", "485"),
    "Ethernet": ("以太网", "ethernet", "rj45"),
}
_SUPPORT = {
    "去耦": ("去耦", "decoupling", "旁路"),
    "上拉": ("上拉", "pull-up", "pullup"),
    "ESD": ("esd", "静电"),
    "保护": ("保护", "protection", "保险丝", "tvs"),
    "指示灯": ("led", "指示灯", "状态灯"),
    "复位": ("复位", "reset", "boot"),
}


@dataclass
class DesignBrief:
    rails: list[str] = field(default_factory=list)
    buses: list[str] = field(default_factory=list)
    support: list[str] = field(default_factory=list)
    layers: str = ""
    constraints: list[str] = field(default_factory=list)
    board_width_mm: float = 0.0
    board_height_mm: float = 0.0

    def to_dict(self) -> dict:
        return {
            "rails": self.rails,
            "buses": self.buses,
            "support": self.support,
            "layers": self.layers,
            "constraints": self.constraints,
            "board_width_mm": self.board_width_mm,
            "board_height_mm": self.board_height_mm,
        }

    def text(self) -> str:
        if not any((self.rails, self.buses, self.support, self.layers, self.constraints)):
            return ""
        lines = ["## Task-start acceptance brief (extracted from the user prompt)"]
        if self.rails:
            lines.append("- Required rails: " + ", ".join(self.rails))
        if self.buses:
            lines.append("- Required buses/interfaces: " + ", ".join(self.buses))
        if self.support:
            lines.append("- Required support functions: " + ", ".join(self.support))
        if self.layers:
            lines.append("- Stackup/mechanical: " + self.layers)
        if self.board_width_mm and self.board_height_mm:
            lines.append(
                "- Board outline: "
                f"{self.board_width_mm:g} x {self.board_height_mm:g} mm (user-specified)"
            )
        if self.constraints:
            lines.append("- Explicit constraints: " + "; ".join(self.constraints))
        lines.append(
            "- Every rail must have a source, decoupling and a defined load; "
            "every bus needs pull-ups/termination where its standard requires them."
        )
        return "\n".join(lines)


def build_brief(prompt: str) -> DesignBrief:
    text = prompt or ""
    rails = sorted({m.group(1).replace(" ", "").upper() for m in _RAIL.finditer(text)})
    low = text.lower()
    buses = [name for name, keys in _BUSES.items() if any(k in low for k in keys)]
    support = [name for name, keys in _SUPPORT.items() if any(k in low for k in keys)]
    layers = ""
    if re.search(r"(双层|2\s*层|two[- ]layer)", low):
        layers = "2-layer"
    elif re.search(r"(四层|4\s*层|four[- ]layer)", low):
        layers = "4-layer"
    constraints = [
        sentence.strip(" 。.;；")
        for sentence in re.split(r"[。；;\n]", text)
        if re.search(r"(必须|需要|包含|支持|不得|预留|要求|至少|最多|板框|尺寸)", sentence)
    ][:8]
    width, height = _board_size(low)
    return DesignBrief(
        rails, buses, support, layers, constraints, board_width_mm=width, board_height_mm=height
    )


def _board_size(text: str) -> tuple[float, float]:
    """Extract an explicit rectangle/circle outline from the prompt.

    Only 8 mm and above are accepted so a 2.54 mm pin header or 0.5 mm pitch
    is never mistaken for a board.  A circle becomes a square bounding box;
    the PCB legalizer only needs a deterministic envelope.
    """
    match = re.search(
        r"(\d+(?:\.\d+)?)\s*(?:mm)?\s*[×xX*]\s*(\d+(?:\.\d+)?)\s*(?:mm)?", text
    )
    if match:
        width, height = float(match.group(1)), float(match.group(2))
        if 8.0 <= width <= 1000.0 and 8.0 <= height <= 1000.0:
            return width, height
    circle = re.search(r"(?:直径|圆形|半径)\s*(\d+(?:\.\d+)?)\s*(?:mm)?", text)
    if circle:
        value = float(circle.group(1))
        if 8.0 <= value <= 1000.0:
            return value, value
    return 0.0, 0.0


def apply_brief_to_design(design, brief: DesignBrief) -> list[str]:
    """Make confirmed mechanical requirements part of the design IR.

    The design agent may omit ``ir.board`` even when the user gave a size or
    layer count.  Filling only missing fields keeps explicit model decisions
    intact while guaranteeing that a confirmed requirement reaches BoardSpec
    and the PCB legalizer.  Returns human-readable notes for the run log.
    """
    notes: list[str] = []
    board = dict(getattr(design.ir, "board", {}) or {})
    if brief.board_width_mm and brief.board_height_mm:
        if not board.get("width_mm"):
            board["width_mm"] = brief.board_width_mm
        if not board.get("height_mm"):
            board["height_mm"] = brief.board_height_mm
        notes.append(
            f"board {brief.board_width_mm:g}x{brief.board_height_mm:g} mm from user brief"
        )
    if brief.layers:
        layers = 4 if "4" in brief.layers else 2
        if not board.get("layers"):
            board["layers"] = layers
            notes.append(f"{layers}-layer stackup from user brief")
    if board:
        design.ir.board = board
    # Keep free-form user constraints in the design spec so they survive into
    # review/audit instead of existing only in the prompt text.
    existing = list(getattr(design.spec, "constraints", []) or [])
    for item in brief.constraints:
        text = str(item).strip()
        if text and text not in existing:
            existing.append(text)
            notes.append(f"constraint recorded: {text}")
    if existing != getattr(design.spec, "constraints", None):
        design.spec.constraints = existing
    return notes
