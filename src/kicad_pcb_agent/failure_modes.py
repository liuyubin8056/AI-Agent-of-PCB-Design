"""Failure-mode vocabulary shared by audit, review and repair.

The point is to stop treating every finding as the same kind of "error": a
missing block, a wrong component value and a misunderstood topology need
different repair prompts.  The vocabulary is deliberately small and generic.
"""

from __future__ import annotations

from enum import Enum
from typing import Any


class FailureMode(str, Enum):
    MISSING_BLOCK = "missing_block"
    WRONG_PART = "wrong_part"
    WRONG_VALUE = "wrong_value"
    WRONG_TOPOLOGY = "wrong_topology"
    UNMET_CONSTRAINT = "unmet_constraint"
    UNROUTED = "unrouted"
    DFM = "dfm"
    SIMULATION = "simulation"
    UNKNOWN = "unknown"


_TEXT = {
    FailureMode.MISSING_BLOCK: "缺件/缺外围回路",
    FailureMode.WRONG_PART: "选错器件/封装",
    FailureMode.WRONG_VALUE: "选错参数值",
    FailureMode.WRONG_TOPOLOGY: "拓扑/极性理解错误",
    FailureMode.UNMET_CONSTRAINT: "显式约束未满足",
    FailureMode.UNROUTED: "布线未完成",
    FailureMode.DFM: "可制造性/DFM",
    FailureMode.SIMULATION: "电气行为不成立",
    FailureMode.UNKNOWN: "未分类",
}


def label(mode: str | FailureMode | None) -> str:
    try:
        return _TEXT[FailureMode(str(mode or "unknown"))]
    except Exception:
        return _TEXT[FailureMode.UNKNOWN]


def normalise(mode: Any) -> str:
    try:
        return FailureMode(str(mode or "unknown")).value
    except Exception:
        return FailureMode.UNKNOWN.value


def from_code(code: str, category: str = "", message: str = "") -> str:
    """Best-effort mapping for legacy A1xx findings and review issues."""

    code = str(code or "").upper()
    category = str(category or "").lower()
    text = str(message or "")

    if code.startswith("PWR-FB") or "分压" in text or "feedback" in text.lower():
        return FailureMode.WRONG_VALUE.value
    if code.startswith("PWR-EN") or "使能" in text or "关断" in text:
        return FailureMode.WRONG_TOPOLOGY.value
    if code.startswith(("BUS-PU", "USB-CC", "PWR-DEC", "IO-PATH")):
        return FailureMode.MISSING_BLOCK.value
    if code.startswith("CONSTRAINT") or category == "constraint":
        return FailureMode.UNMET_CONSTRAINT.value
    if code.startswith(("CONN-001", "CONN-003", "A110")):
        return FailureMode.UNROUTED.value
    if code.startswith(("KEEP-", "A111", "A134", "A135", "A136", "A120", "A122", "A123")):
        return FailureMode.DFM.value
    if code.startswith("SIM-"):
        return FailureMode.SIMULATION.value
    if code in {"A101"}:
        return FailureMode.MISSING_BLOCK.value
    if code in {"A105", "A106"}:
        return FailureMode.WRONG_PART.value
    if code.startswith(("A140", "A142", "A150", "A151", "A152")):
        return FailureMode.UNMET_CONSTRAINT.value
    if category in {"power", "connectivity"}:
        return FailureMode.WRONG_TOPOLOGY.value
    return FailureMode.UNKNOWN.value


def repair_instruction(mode: str | FailureMode) -> str:
    """A short, mode-specific instruction appended to the repair prompt."""

    mode = FailureMode(normalise(mode))
    return {
        FailureMode.MISSING_BLOCK: "补齐缺失的器件或外围回路；先确认该功能需要哪些器件，再接线。",
        FailureMode.WRONG_PART: "换成与需求/封装/极性匹配的器件；说明替换理由，不要只改注释。",
        FailureMode.WRONG_VALUE: "按目标电压/电流/时间常数重算参数值，并核对分压/上拉/限流公式。",
        FailureMode.WRONG_TOPOLOGY: "重画连接关系：检查使能极性、电源流向、参考地、输入输出方向。",
        FailureMode.UNMET_CONSTRAINT: "按约束的目标值重新布局/改参数；不能满足时明确写出原因。",
        FailureMode.UNROUTED: "补齐未布通网络；若几何上不可达，换层/加 via/调整布局，不要假装已连。",
        FailureMode.DFM: "按板厂规则修正间距/线宽/孔径/阻焊/丝印；优先改几何，不要改网表。",
        FailureMode.SIMULATION: "按仿真结果修正电压/电流/工作点；先看节点电压，再改器件值或拓扑。",
        FailureMode.UNKNOWN: "定位根因后再改；不要用删除网络/器件的方式让错误消失。",
    }[mode]
