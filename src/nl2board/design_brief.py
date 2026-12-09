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

    def to_dict(self) -> dict:
        return {
            "rails": self.rails,
            "buses": self.buses,
            "support": self.support,
            "layers": self.layers,
            "constraints": self.constraints,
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
    return DesignBrief(rails, buses, support, layers, constraints)
