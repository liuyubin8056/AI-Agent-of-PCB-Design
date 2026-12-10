"""Chinese wording for diagnostics shown in the web UI.

Reviewer and checker messages are produced in English (they are also written to
JSON for tooling), but the person looking at the page should not have to read
codes like ``V041`` or ``G105``.  This module maps the codes we emit to a short
Chinese title, a one-line explanation and a suggested fix.

Unknown codes are grouped under "其他问题" so nothing disappears silently.
"""

from __future__ import annotations

from .validate import Diagnostic

# code -> (中文标题, 说明, 建议)
MESSAGES: dict[str, tuple[str, str, str]] = {
    # structural / schema
    "V001": ("网表结构错误", "网络引用了不存在的元件或引脚。", "让模型重新生成该网络。"),
    "V010": ("网络只有一个引脚", "单引脚网络在 KiCad 里会悬空。", "补全连接或标记为不连接。"),
    "V011": ("位号重复", "同一个位号被多个元件使用。", "重新编号。"),
    "V012": ("网络引用不存在", "网络里的位号不在元件表中。", "修正位号拼写。"),
    "V013": ("引脚重复连接", "同一引脚出现在多个网络里。", "只保留一个网络。"),
    "V014": ("空网络", "网络没有任何引脚。", "删除或补全。"),
    "V017": ("缺少电源或地", "设计里没有电源/地网络。", "补充电源轨。"),
    "V018": ("设计为空", "模型没有返回任何元件。", "重新生成设计。"),
    "V019": ("输入没有驱动", "信号网络只连到输入引脚，没有驱动源。", "增加连接器或驱动器件。"),
    "V023": ("LED 缺少限流电阻", "LED 直接接在电源上会烧毁。", "串联限流电阻。"),
    "V030": ("引脚名不存在", "IR 引用了符号上不存在的引脚名。", "改用符号库里的真实引脚名。"),
    "V031": ("符号库中不存在该符号", "lib_id 拼写错误或库未安装。", "改用目录里的 lib_id。"),
    "V032": ("封装焊盘数不匹配", "封装引脚数与符号不一致。", "换用匹配的封装。"),
    "V040": ("网表缺少连接", "回读网表发现应有的连接缺失。", "检查布线是否断开。"),
    "V041": ("网表出现多余连接", "回读网表发现多余的连接（可能短路）。", "检查导线是否与其它网络相交。"),
    # geometry audit
    "G101": ("元件超出边框", "元件或文字画到了图纸边框之外/标题栏上。", "压缩布局或升级纸张。"),
    "G102": ("元件重叠", "两个元件的符号区域相交。", "重新排布，留出间距。"),
    "G103": ("文字重叠", "位号/参数文字互相覆盖。", "调整文字位置或间距。"),
    "G104": ("网络标签堆叠", "同名标签叠在同一位置，无法辨认。", "拉开标签或改用导线。"),
    "G105": ("导线穿过元件", "导线穿过了符号本体，看起来像连到了器件内部。", "重新布线绕开元件。"),
    "G106": ("网络标签过多", "大量网络没有画成导线，只能靠标签连接。", "给布线留出通道，减少标签回退。"),
    # analyzer
    "GEO-001": ("几何连通性问题", "独立分析发现未连接或单引脚网络。", "补齐连接。"),
    "SP-001": ("单引脚网络", "存在只有一个引脚的网络。", "补齐连接或删除网络。"),
    "NT-001": ("网络表问题", "网络表结构异常。", "检查网表。"),
    "RS-001": ("电源轨问题", "电源轨没有正确驱动。", "补充电源符号或连接器。"),
    "DS-001": ("器件数据手册覆盖不足", "部分器件没有数据手册或参数记录。", "补充数据手册或标注为通用件。"),
    "SS-001": ("电源符号检查", "独立分析对电源符号/电源引脚的一致性检查。", "确认电源脚都接在同一电源轨。"),
    "LC-007": ("器件生命周期未知", "器件的生命周期状态缺失。", "核对是否仍在产，或在备注中说明。"),
    "LA-AUD": ("未使用引脚审计", "存在未连接或未使用的引脚。", "未用引脚加 no_connect 或明确用途。"),
    # reviewer (visual) issue codes
    "V101": ("导线绕行/连接不直观", "较长或绕行的导线让连接关系不易一眼看清。", "把相连元件靠近，减少跨区绕线。"),
    "V102": ("文字与导线拥挤", "位号/参数文字贴着导线或相邻文字，难以辨认。", "移动文字或加大间距。"),
    "V103": ("元件摆放过密", "相邻元件或引脚名挤在一起。", "拉开间距或分区摆放。"),
}

#: Analyzer findings that are known to be noise for this generator.
NOISE_CODES = {"DS-001", "SS-001", "LC-007"}

ERC_TITLES = {
    "pin_not_connected": "引脚未连接",
    "label_dangling": "标签悬空",
    "pin_to_pin": "引脚冲突",
    "power_pin_not_driven": "电源引脚没有驱动",
    "missing_power_pin": "缺少电源引脚",
    "lib_symbol_mismatch": "符号与库不一致",
    "endpoint_off_grid": "端点不在栅格上",
    "label_multiple_wires": "标签连接了多根导线",
    "isolated_pin_label": "孤立引脚标签",
    "missing_unit": "缺少多单元符号的其它单元",
    "missing_input_pin": "缺少输入引脚",
    "hole_to_hole": "过孔间距过近",
}

SEVERITY_ZH = {"error": "错误", "warning": "提醒"}


def describe(diag: Diagnostic | dict) -> dict:
    """Return a UI-friendly Chinese description for one diagnostic."""
    if isinstance(diag, Diagnostic):
        code, severity = diag.code, diag.severity
        target, message, hint = diag.target, diag.message, diag.hint
    else:
        code = str(diag.get("code", "R000"))
        severity = str(diag.get("severity", "warning"))
        target = str(diag.get("target", ""))
        message = str(diag.get("message", ""))
        hint = str(diag.get("hint", ""))
    lookup = code[3:] if code.startswith("AN:") else code
    title, detail, fix = MESSAGES.get(lookup, (None, None, None))
    if title is None and code.startswith("ERC:"):
        erc_type = code.split(":", 1)[1]
        title = ERC_TITLES.get(erc_type, "ERC 检查问题")
        detail = message or f"KiCad ERC 报告了 {erc_type}。"
        fix = hint or "按 ERC 提示修正连接。"
    elif title is None and code.startswith("AN:"):
        title = "独立分析问题"
        detail = message
        fix = hint or "按分析器建议检查。"
    elif title is None:
        title = "其他问题"
        detail = message
        fix = hint or "查看原始信息。"
    return {
        "code": code,
        "severity": severity,
        "severity_zh": SEVERITY_ZH.get(severity, severity),
        "title": title,
        "detail": detail,
        "fix": fix,
        "target": target,
        "raw": message,
    }


def summarize(items, limit: int = 8) -> list[dict]:
    """Chinese problem summary, errors first, de-duplicated by (code, target)."""
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    for item in items:
        if isinstance(item, dict) and "code" not in item:
            continue
        desc = describe(item)
        if desc["code"].split(":", 1)[-1] in NOISE_CODES:
            continue
        key = (desc["code"], desc["target"])
        if key in seen:
            continue
        seen.add(key)
        out.append(desc)
    out.sort(key=lambda d: (d["severity"] != "error", d["code"]))
    return out[:limit]


def localize_review(review: dict | None) -> dict | None:
    """Attach Chinese title/detail/fix to each reviewer issue (keeps raw text)."""
    if not review:
        return review
    issues = []
    for item in review.get("issues") or []:
        desc = describe(item)
        issues.append(
            {
                **item,
                "title_zh": desc["title"],
                "detail_zh": desc["detail"],
                "fix_zh": desc["fix"],
            }
        )
    return {**review, "issues": issues}
