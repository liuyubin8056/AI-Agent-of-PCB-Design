"""PCB 设计规则计算器与检查清单。

内容吸收自 kicad-pcb-design 技能（MIT，paulpas/agent-skill-router），
但公式与命令按 IPC-2221/IPC-2152 与 KiCad 10 实际 CLI 重新核对：

* 线宽：IPC-2221 面积式 ``A = (I / (k * dT^0.44)) ** (1 / 0.725)``，
  外部层 k=0.048、内部层 k=0.024，A 单位 mil²。
* 阻抗：Hammerstad/Jensen 微带近似与 IPC-2141 带状线近似。
* 差分：微带边沿耦合近似 ``Zdiff = 2 * Z0 * (1 - 0.48 * exp(-0.96 * s/h))``。

这些只用于设计阶段估算，最终以板厂叠层与 DRC 为准。
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

MIL_MM = 0.0254
OZ_MIL = 1.378  # 1 oz/ft^2 copper thickness in mils


@dataclass(frozen=True)
class TraceWidth:
    width_mm: float
    width_mil: float
    area_mil2: float
    copper_mil: float
    internal: bool

    def to_dict(self) -> dict:
        return asdict(self)


def trace_width(
    current_a: float,
    temp_rise_c: float = 10.0,
    copper_oz: float = 1.0,
    internal: bool = False,
) -> TraceWidth:
    """IPC-2221 current-capacity width for a given temperature rise."""
    if current_a <= 0:
        raise ValueError("current_a must be positive")
    if temp_rise_c <= 0:
        raise ValueError("temp_rise_c must be positive")
    if copper_oz <= 0:
        raise ValueError("copper_oz must be positive")

    k = 0.024 if internal else 0.048
    area_mil2 = (current_a / (k * temp_rise_c ** 0.44)) ** (1.0 / 0.725)
    copper_mil = copper_oz * OZ_MIL
    width_mil = area_mil2 / copper_mil
    return TraceWidth(
        width_mm=round(width_mil * MIL_MM, 4),
        width_mil=round(width_mil, 4),
        area_mil2=round(area_mil2, 4),
        copper_mil=round(copper_mil, 4),
        internal=internal,
    )


def effective_permittivity(width_mil: float, height_mil: float, er: float = 4.2) -> float:
    ratio = width_mil / height_mil
    return (er + 1) / 2 + (er - 1) / 2 * (1 + 12 / ratio) ** -0.5


def microstrip_impedance(
    width_mil: float,
    height_mil: float,
    er: float = 4.2,
    copper_mil: float = OZ_MIL,
) -> float:
    """Single-ended microstrip impedance (Hammerstad/Jensen approximation)."""
    if width_mil <= 0 or height_mil <= 0:
        raise ValueError("width_mil and height_mil must be positive")
    ratio = width_mil / height_mil
    ee = effective_permittivity(width_mil, height_mil, er)
    if ratio <= 1:
        z0 = 60 / math.sqrt(ee) * math.log(8 / ratio + ratio / 4)
    else:
        z0 = 120 * math.pi / (
            math.sqrt(ee) * (ratio + 1.393 + 0.667 * math.log(ratio + 1.444))
        )
    return z0


def stripline_impedance(
    width_mil: float,
    height_mil: float,
    er: float = 4.2,
    copper_mil: float = OZ_MIL,
) -> float:
    """Symmetric stripline impedance (IPC-2141 approximation)."""
    if width_mil <= 0 or height_mil <= 0:
        raise ValueError("width_mil and height_mil must be positive")
    # IPC-2141: h is the trace-to-plane spacing (half the plane-to-plane gap).
    return 60 / math.sqrt(er) * math.log(
        1.9 * (2 * height_mil + copper_mil) / (0.8 * width_mil + copper_mil)
    )


def differential_impedance(z0: float, spacing_mil: float, height_mil: float) -> float:
    """Edge-coupled microstrip differential impedance approximation."""
    if height_mil <= 0 or spacing_mil < 0:
        raise ValueError("height_mil must be positive and spacing_mil non-negative")
    return 2 * z0 * (1 - 0.48 * math.exp(-0.96 * spacing_mil / height_mil))


def width_for_impedance(
    target_ohm: float,
    height_mil: float,
    er: float = 4.2,
    trace_type: str = "microstrip",
    lo_mil: float = 3.0,
    hi_mil: float = 200.0,
    tol_ohm: float = 0.5,
) -> dict:
    """Binary-search the trace width that hits a target impedance."""
    if trace_type not in ("microstrip", "stripline"):
        raise ValueError("trace_type must be 'microstrip' or 'stripline'")
    fn = microstrip_impedance if trace_type == "microstrip" else stripline_impedance
    if not lo_mil < hi_mil:
        raise ValueError("lo_mil must be smaller than hi_mil")

    best_width, best_z = lo_mil, fn(lo_mil, height_mil, er)
    for _ in range(80):
        mid = (lo_mil + hi_mil) / 2
        z = fn(mid, height_mil, er)
        if abs(z - target_ohm) < abs(best_z - target_ohm):
            best_width, best_z = mid, z
        if abs(z - target_ohm) <= tol_ohm:
            break
        if z > target_ohm:
            lo_mil = mid
        else:
            hi_mil = mid
    return {
        "trace_type": trace_type,
        "width_mil": round(best_width, 3),
        "width_mm": round(best_width * MIL_MM, 4),
        "impedance_ohm": round(best_z, 2),
        "height_mil": height_mil,
        "er": er,
        "within_tolerance": abs(best_z - target_ohm) <= tol_ohm,
    }


def width_for_differential(
    target_ohm: float,
    height_mil: float,
    gap_mil: float,
    er: float = 4.2,
    lo_mil: float = 3.0,
    hi_mil: float = 200.0,
    tol_ohm: float = 1.0,
) -> dict:
    """Find the single-ended width whose coupled pair hits the target Zdiff."""
    if gap_mil < 0:
        raise ValueError("gap_mil must be non-negative")

    def pair_z(width: float) -> float:
        z0 = microstrip_impedance(width, height_mil, er)
        return differential_impedance(z0, gap_mil, height_mil)

    best_width, best_z = lo_mil, pair_z(lo_mil)
    for _ in range(80):
        mid = (lo_mil + hi_mil) / 2
        z = pair_z(mid)
        if abs(z - target_ohm) < abs(best_z - target_ohm):
            best_width, best_z = mid, z
        if abs(z - target_ohm) <= tol_ohm:
            break
        if z > target_ohm:
            lo_mil = mid  # wider trace -> lower impedance
        else:
            hi_mil = mid
    return {
        "target_ohm": target_ohm,
        "width_mil": round(best_width, 3),
        "width_mm": round(best_width * MIL_MM, 4),
        "gap_mil": gap_mil,
        "gap_mm": round(gap_mil * MIL_MM, 4),
        "achieved_ohm": round(best_z, 2),
        "height_mil": height_mil,
        "er": er,
        "within_tolerance": abs(best_z - target_ohm) <= tol_ohm,
    }


@dataclass(frozen=True)
class Rule:
    id: str
    area: str
    rule: str
    severity: str
    source: str

    def to_dict(self) -> dict:
        return asdict(self)


RULES: tuple[Rule, ...] = (
    Rule("PCB-001", "叠层", "布线前先定义叠层：铜厚、介质厚度、介电常数、目标阻抗", "error", "kicad-pcb-design / IPC-2221"),
    Rule("PCB-002", "去耦", "每个电源引脚配一只去耦电容，回路面积最小（尽量 ≤2mm，放宽 ≤5mm）", "warning", "kicad-pcb-design"),
    Rule("PCB-003", "地平面", "高速/混合信号下方保持完整地平面，不在地平面上开槽", "error", "kicad-pcb-design"),
    Rule("PCB-004", "差分对", "差分对等长，失配不超过对长的 5%；阻抗按叠层计算", "error", "kicad-pcb-design"),
    Rule("PCB-005", "平行总线", "SPI/I2C/GPIO 等并行总线等长到 ±0.5mm（≤50MHz）", "warning", "kicad-pcb-design"),
    Rule("PCB-006", "3W 规则", "受控阻抗线间距 ≥3 倍线宽，降低串扰", "warning", "kicad-pcb-design"),
    Rule("PCB-007", "拐角", "高速信号避免 90° 拐角，用 45° 或圆弧", "warning", "kicad-pcb-design"),
    Rule("PCB-008", "过孔", ">50MHz 信号减少过孔；必要时盲埋孔/背钻抑制短桩", "warning", "kicad-pcb-design"),
    Rule("PCB-009", "ESD", "连接器入口的 ESD/串联电阻尽量 <5mm", "warning", "kicad-pcb-design"),
    Rule("PCB-010", "DRC", "出图前 DRC 0 error；warning 需逐条确认或记录豁免", "error", "kicad-pcb-design"),
    Rule("PCB-011", "制造输出", "ODB++ 优先，或 Gerber+钻孔；出图后用 CAM 查看器复核", "error", "kicad-pcb-design"),
    Rule("PCB-012", "BOM/坐标", "BOM 与贴片坐标交叉核对，确保位号/封装/数量一致", "warning", "kicad-pcb-design"),
)


def rules_markdown() -> str:
    lines = ["| ID | 方面 | 规则 | 级别 |", "| --- | --- | --- | --- |"]
    for rule in RULES:
        lines.append(f"| {rule.id} | {rule.area} | {rule.rule} | {rule.severity} |")
    return "\n".join(lines)


def stackup_report(
    layers: int = 2,
    copper_oz: float = 1.0,
    er: float = 4.2,
    height_mil: float = 31.5,
    target_se_ohm: float = 50.0,
    target_diff_ohm: float = 100.0,
    spacing_mil: float = 6.0,
) -> dict:
    """Rough stackup + width/impedance table for the report."""
    se = width_for_impedance(target_se_ohm, height_mil, er, "microstrip")
    diff = width_for_differential(target_diff_ohm, height_mil, spacing_mil, er)
    return {
        "layers": layers,
        "copper_oz": copper_oz,
        "er": er,
        "height_mil": height_mil,
        "height_mm": round(height_mil * MIL_MM, 3),
        "single_ended": se,
        "differential": diff,
    }
