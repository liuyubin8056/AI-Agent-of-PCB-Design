"""Independent LLM review of the PCB stage.

The deterministic numbers come from :mod:`nl2board.pcb_audit`; this module turns
them (plus the board image, when one exists) into a professional Chinese review
that names the net/ref, quotes the measured value and proposes a concrete fix.
It deliberately re-checks the deterministic failures: a model that calls a board
with an unrouted net "pass" is overruled, because the audit already measured it.

The output schema is additive over the original ``verdict/summary/issues``:

``priority``
    ``P0``/``P1``/``P2`` per issue.  When an older model omits it, it is derived
    from ``severity`` (error -> P0, warning -> P1, info -> P2).
``checklist``
    One ``{name, status, evidence}`` row per review item.  Missing -> ``[]``.
``score``
    0-100 overall manufacturability score, clamped.
``blocking``
    ``True`` when the board must be fixed before release (P0 / fail).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .llm import LLMError, image_message, repair_json_text
from .pcb_audit import format_audit

REVIEW_SYSTEM = '''你是一位有 15 年经验的资深 PCB 评审工程师，负责对自动生成的 KiCad 板做第三方评审，标准参照量产板厂的 DFM/DRC、IPC-2221 与硬件设计规范。评审结论会直接决定板子能否投产，必须像第三方分析报告一样逐项给证据，不能泛泛而谈。

【证据规则（最重要）】
1. 唯一可信来源：确定性 audit（pcb_audit 的 board/metrics/nets/components/findings/coverage）、DRC、设计 IR（spec/BOM/网络/引脚/约束）；板图只用于确认丝印、极性、布局等肉眼可见事实。
2. 每条 issue 必须能落到具体对象：ref、pad 编号、net 名、坐标、线宽、孔径、间距、数量、封装名或参数值。evidence 必须摘录 audit/DRC/BOM 中的原始数字或网络/引脚，例如「U1 pad 12 (VBUS) 不在 nets[].pads，connected_pads=0/3」。
3. 禁止编造 audit 中不存在的数字，禁止用「可能/建议检查/需确认」代替证据。没有证据的判断不要写成 issue；确实要提示，只能 P2，并在 evidence 里写明「假设/待确认」。
4. 同一问题只写一条，合并同一根因的多个焊盘/网络；不要为凑数拆条。若问题来自 audit finding，code 直接用 audit 的 A10x/A11x/A12x 编号，target 保持一致，便于与确定性结论去重。

【优先级（priority）与 severity 必须严格对应】
- P0（阻断）：板子不可投产或核心功能不成立。例：主芯片/关键器件缺失；A101 缺件；A103 孤岛；A110 未布通；A111 短路/间距违规；A120 电源线宽不足；电源链任一段断开；需求要求的主芯片被替换且关键功能（如 I2C 充电控制）缺失。severity=error，blocking=true。
- P1（重要）：功能可成立但可靠性、可制造性或需求一致性有明确缺陷。例：去耦电容离电源脚过远；TS/TMR/ILIM/ISET 取值与目标电流/温度不符；I2C/STAT/PG 未按需求处理；丝印/极性/测试点缺失；连接器个别 pad 未接。severity=warning。
- P2（改进）：不影响功能与投产的优化项。例：丝印可读性、铺铜美观、多余过孔、文档缺失。severity=info。
- 有 P0 时 verdict 必须 fail；只有 P1 时 verdict=warning；全部通过且 checklist 无 fail 才 pass。

【评审流程：先 checklist，后 issues】
第一步：需求一致性核对。把「原始设计需求」与 spec/BOM/网络逐条对照：主芯片型号、封装、关键功能（I2C、STAT、充电电流、电源路径）、连接器类型/引脚数。若需求与实现不一致（如需求 BQ24295 + I2C，实际 BQ24075RGT 且无 I2C 控制），必须单列 issue，写清「需求要求 X，实际 Y，导致 Z」，按影响定 P0/P1；即使 spec.constraints 已说明替代原因，也要评价替代后是否满足原始需求。
第二步：输出 checklist，逐项给 status（pass/fail/na）和 evidence。必须覆盖以下 12 项（name 用固定名称）：
1. 主芯片/关键器件与需求一致性
2. BOM/封装/焊盘匹配
3. 连接器逐 pad 网络
4. 电源链逐段（VBUS→充电器→SYS→LDO→3V3→BAT）
5. 充电参数与配置网络（TS/TMR/ILIM/ISET/EN/CE/STAT/PG）
6. I2C/状态/中断引脚处理
7. 去耦电容与电源脚距离
8. 电源/大电流走线宽度与过孔
9. 铺铜/接地/回流路径
10. 板框/安装孔/丝印/极性
11. DRC/短路/间距/孔径环宽
12. 可制造性与测试点
- pass/fail 必须有 evidence；na 必须说明为什么不适用。checklist 的 fail 必须对应至少一条 issue；不能 checklist 全 pass 却给出 P0/P1 issue。
第三步：输出 issues，按 P0→P2 排序，最多 16 条。每条字段：
- code：P101 起编号，或直接引用 audit 的 A10x/A11x/A12x；
- priority：P0/P1/P2；
- severity：error/warning/info，必须与 priority 对应；
- category：connectivity/power/drc/dfm/placement/thermal/emc/documentation；
- target：具体 ref 或 net（可带 pad，如 U1 pad 12 / VBUS）；
- message：问题本身；
- evidence：实测证据（数字、网络、引脚、坐标、封装、参数值）；
- impact：对功能/可靠性/可制造性的具体影响；
- fix：可执行修复，包含目标值（如「VBUS 主干线宽从 0.25mm 提到 ≥0.78mm，或改用 2 层 1oz 铺铜+6 个 0.3mm 过孔」）。

【必须重点核对的内容】
- 主芯片是否存在、型号/封装是否与需求一致，是否被替换后丢失关键功能；
- 每条 net 的 pins 是否都能在板上找到 pad，是否存在只连 1 个 pad 的孤岛/配置网络；
- 连接器 J1/J2 每个 pad 的 net 名与方向（VBUS/GND/D+/D-/SYS/BAT/按键/指示灯），是否有悬空；
- 电源链逐段：VBUS→充电器输入→SYS→LDO 输入→3V3→BAT，逐段检查 net、线宽、过孔、铺铜和回流；不能只说「电源链正常」；
- BOM 的 value/lib_id/footprint 是否匹配：封装焊盘数与 pin 数、极性、间距、hand-solder 可行性；
- 去耦电容到 IC 电源脚的距离（用 audit components[].decoupling 的数字，没有数字就说明无法确认并给 na/P2，不要猜）；
- 电源/大电流走线宽度、过孔数量、铺铜连接；引用 audit 的 min_width_mm/recommended_width_mm/current_estimate_a；
- 板框、安装孔、丝印、极性标记、连接器方向；
- TS/TMR/ILIM/ISET/EN/CE/STAT/PG 的取值/接法是否与目标充电电流、温度保护、终止方式一致；引用 BOM 值和 net；
- I2C（SDA/SCL）、STAT/PG/INT 等状态脚是否按需求上拉/接 LED/接 MCU/留测试点，是否有孤岛；
- DRC 的每条 error/warning：clearance、short、unconnected、hole、annular ring 等。

【数值与结论口径】
- 电源线宽以 audit 的 recommended_width_mm 与 min_width_mm 为准；audit 没给推荐值时才用 IPC-2221，并写出假设（1oz、10°C 温升）。
- DRC/audit 已判定 error 的，不得降级为 P1/P2；必须 P0。
- score 为 0-100 的总体可投产评分：90-100 仅 P2；75-89 有 P1；40-74 有可修复 P0；0-39 方案/主芯片级错误。score 必须与 checklist/issues 自洽。
- blocking 表示「不修复就不能投产」：存在 P0 或 verdict=fail 时必须 true。

【输出】
只输出一个 JSON 对象，不要 Markdown 代码围栏，不要前后解释。JSON 结构：
{
  "verdict": "pass|fail|warning",
  "score": 0,
  "blocking": false,
  "summary": "2-4 句：板框/层数、布通与电源链结论、最严重 1-2 个问题及数字",
  "checklist": [
    {"name": "主芯片/关键器件与需求一致性", "status": "pass|fail|na", "evidence": "..."}
  ],
  "issues": [
    {"code": "P101", "priority": "P0", "severity": "error", "category": "power", "target": "VBUS", "message": "...", "evidence": "...", "impact": "...", "fix": "..."}
  ]
}
'''

_FAIL_CODES = frozenset({"A101", "A103", "A110", "A111", "A120"})
_PRIORITIES = ("P0", "P1", "P2")
_PRIORITY_BY_SEVERITY = {"error": "P0", "warning": "P1", "info": "P2"}
_SEVERITY_BY_PRIORITY = {"P0": "error", "P1": "warning", "P2": "info"}
_SEVERITIES = ("error", "warning", "info")
_CATEGORIES = (
    "connectivity", "power", "drc", "dfm", "placement", "thermal", "emc", "documentation",
)

_IMPACT_BY_CODE = {
    "A101": "主芯片或关键器件未落板，整板功能不成立，后续布线/固件/测试全部失去意义。",
    "A103": "孤岛网络无法形成回路，相关供电、控制或状态功能不成立。",
    "A110": "存在未布通网络，板子功能不完整，不能投产。",
    "A111": "短路或安全间距违规会导致上电即失效，甚至批量报废。",
    "A120": "电源走线载流不足，压降/温升超标，满载时可能掉压、复位或烧线。",
}

_CHECKLIST_STATUS = {
    "pass": "pass",
    "passed": "pass",
    "ok": "pass",
    "通过": "pass",
    "合格": "pass",
    "fail": "fail",
    "failed": "fail",
    "失败": "fail",
    "不合格": "fail",
    "na": "na",
    "n/a": "na",
    "not applicable": "na",
    "不适用": "na",
}


def _issue(
    code: str,
    severity: str,
    category: str,
    target: str,
    message: str,
    evidence: str,
    fix: str,
    impact: str = "",
    priority: str = "",
) -> dict[str, str]:
    priority = priority.strip().upper()
    if priority not in _PRIORITIES:
        priority = _PRIORITY_BY_SEVERITY.get(severity, "P1")
    return {
        "code": code,
        "severity": severity,
        "category": category,
        "target": target,
        "message": message,
        "evidence": evidence,
        "fix": fix,
        "impact": impact.strip(),
        "priority": priority,
    }


def deterministic_issues(audit: dict[str, Any] | None) -> list[dict[str, str]]:
    """Issues the audit already proved; used to overrule a lenient model.

    Error findings become P0 blockers.  Warning findings on the same codes (for
    example an A120 power trace that is narrow but not below the hard limit) are
    surfaced as P1 so they are never silently dropped.  The old ``_FAIL_CODES``
    overrule mechanism is kept and now also covers A101/A103, which are just as
    fatal as an unrouted net.
    """
    issues: list[dict[str, str]] = []
    for finding in (audit or {}).get("findings", []) or []:
        if not isinstance(finding, dict):
            continue
        code = str(finding.get("code", ""))
        severity = str(finding.get("severity", "")).lower()
        if code not in _FAIL_CODES or severity not in ("error", "warning"):
            continue
        priority = "P0" if severity == "error" else "P1"
        issues.append(
            _issue(
                code,
                severity,
                str(finding.get("category", "connectivity")),
                str(finding.get("target", "")),
                str(finding.get("message", "")),
                str(finding.get("evidence", "")),
                str(finding.get("fix", "")),
                impact=_IMPACT_BY_CODE.get(code, ""),
                priority=priority,
            )
        )
    return issues


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _as_text_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for item in value:
        if isinstance(item, dict):
            text = item.get("text") or item.get("name") or item.get("value") or ""
        else:
            text = str(item)
        text = str(text).strip()
        if text:
            out.append(text)
    return out


def _design_brief(design_dict: dict[str, Any]) -> str:
    ir = (design_dict or {}).get("ir", {}) or {}
    spec = (design_dict or {}).get("spec", {}) or {}
    components = ir.get("components", []) or []
    nets = ir.get("nets", []) or []
    if not isinstance(components, list):
        components = []
    if not isinstance(nets, list):
        nets = []

    lines = [
        f"项目：{spec.get('title') or design_dict.get('title') or '(未命名)'}",
        f"板型：{spec.get('board_type') or '未知'}；供电：{spec.get('supply') or '未注明'}",
        f"器件 {len(components)} 个；网络 {len(nets)} 个",
    ]

    functions = _as_text_list(spec.get("functions"))
    if functions:
        lines.append("需求功能：" + "；".join(_clip(item, 180) for item in functions[:8]))
    constraints = _as_text_list(spec.get("constraints"))
    if constraints:
        lines.append(
            "设计约束/已知替代（仍须对照原始需求判断是否满足）："
            + "；".join(_clip(item, 320) for item in constraints[:10])
        )

    power = [
        str(net.get("name"))
        for net in nets
        if isinstance(net, dict) and net.get("class") == "power" and net.get("name")
    ]
    if power:
        lines.append("电源网络：" + "、".join(power))

    lines.append("器件清单（ref | value | lib_id | footprint | block | notes）：")
    for comp in components[:40]:
        if not isinstance(comp, dict):
            continue
        row = [
            str(comp.get("ref") or "?"),
            _clip(comp.get("value"), 60) or "-",
            _clip(comp.get("lib_id"), 100) or "-",
            _clip(comp.get("footprint"), 100) or "-",
            _clip(comp.get("block"), 40) or "-",
            _clip(comp.get("notes"), 180) or "-",
        ]
        lines.append("  " + " | ".join(row))
    if len(components) > 40:
        lines.append(f"  … 其余 {len(components) - 40} 个器件省略")

    lines.append("网络-引脚（name [class]: pins；用于核对连接器、配置脚与电源链）：")
    for net in nets[:60]:
        if not isinstance(net, dict):
            continue
        name = str(net.get("name") or "?")
        cls = str(net.get("class") or "-")
        pins = [str(pin) for pin in (net.get("pins") or [])]
        shown = "、".join(pins[:16]) + ("…" if len(pins) > 16 else "")
        lines.append(f"  {name} [{cls}]: {shown or '(无引脚)'}")
    if len(nets) > 60:
        lines.append(f"  … 其余 {len(nets) - 60} 条网络省略")

    return "\n".join(lines)


def _drc_brief(drc: dict[str, Any] | None) -> str:
    if not drc:
        return "DRC：未提供"
    items = drc.get("items") or []
    grouped: dict[str, int] = {}
    for item in items:
        key = str(item.get("type") or "unknown")
        grouped[key] = grouped.get(key, 0) + 1
    counts = "、".join(f"{k}×{v}" for k, v in sorted(grouped.items())) or "无"
    return (
        f"DRC：errors={drc.get('errors')} warnings={drc.get('warnings')} "
        f"unconnected={drc.get('unconnected')}；按类型：{counts}"
    )


def _user_text(
    user_prompt: str,
    design_dict: dict[str, Any],
    audit: dict[str, Any] | None,
    drc: dict[str, Any] | None,
    has_image: bool,
) -> str:
    audit_text = format_audit(audit or {}, limit=40) if audit else "(无 audit)"
    parts = [
        f"原始设计需求：{user_prompt.strip()[:6000]}",
        "",
        "【设计摘要】",
        _design_brief(design_dict),
        "",
        "【DRC】",
        _drc_brief(drc),
        "",
        "【确定性审计（唯一可信的数字来源）】",
        audit_text,
        "",
    ]
    if has_image:
        parts.append("【板图】见附图（pcb.png，顶层丝印+铜皮预览）。只写图上确实看得见的问题。")
    parts.append(
        "请先输出完整 checklist（覆盖系统提示列出的 12 项），再输出 issues（按 P0→P2 排序，最多 16 条）；"
        "checklist 每条 evidence 必须引用 audit/DRC/BOM 的具体数值或网络/引脚；"
        "issues 每条必须有 priority/severity（严格对应）、impact、fix；"
        "score/blocking/verdict 必须与 checklist 和 issues 自洽。"
    )
    return "\n".join(parts)


def _parse_checklist(payload: Any) -> list[dict[str, str]]:
    raw = payload.get("checklist") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return []
    checklist: list[dict[str, str]] = []
    for item in raw[:40]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("item") or "").strip()
        if not name:
            continue
        status = _CHECKLIST_STATUS.get(
            str(item.get("status") or "").strip().lower(), "na"
        )
        checklist.append(
            {
                "name": name[:200],
                "status": status,
                "evidence": str(item.get("evidence") or "").strip()[:800],
            }
        )
    return checklist


def _parse_issues(payload: Any) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    raw = payload.get("issues") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return issues
    for item in raw:
        if not isinstance(item, dict):
            continue
        severity = str(item.get("severity", "warning")).lower()
        if severity not in _SEVERITIES:
            severity = "warning"
        category = str(item.get("category", "drc")).lower()
        if category not in _CATEGORIES:
            category = "drc"
        evidence = str(item.get("evidence") or "").strip()

        explicit = str(item.get("priority") or "").strip().upper()
        if explicit in _PRIORITIES:
            priority = explicit
        else:
            # Backwards compatible: old models only sent severity.
            priority = _PRIORITY_BY_SEVERITY[severity]
        if priority == "P0" and not evidence:
            # A blocker without a measured number is not a blocker.
            priority = "P1"
        # Priority is authoritative; this keeps priority/severity consistent for
        # the HTML report, which still colours issues by severity.
        severity = _SEVERITY_BY_PRIORITY[priority]

        issues.append(
            _issue(
                str(item.get("code") or "P900"),
                severity,
                category,
                str(item.get("target") or ""),
                str(item.get("message") or "").strip(),
                evidence,
                str(item.get("fix") or "").strip(),
                impact=str(item.get("impact") or "").strip(),
                priority=priority,
            )
        )
    return [issue for issue in issues if issue["message"]]


def _score_value(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return max(0, min(100, int(round(number))))


def _fallback_score(audit: dict[str, Any] | None, verdict: str) -> int:
    audit_score = _score_value(((audit or {}).get("summary") or {}).get("score"))
    if audit_score is not None:
        return audit_score
    return {"fail": 50, "warning": 70, "pass": 85}.get(verdict, 60)


def _normalise_full(payload: Any, audit: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("review payload is not an object")
    issues = _parse_issues(payload)
    forced = deterministic_issues(audit)
    by_key = {(issue["code"], issue["target"]): issue for issue in issues}
    for issue in forced:
        key = (issue["code"], issue["target"])
        current = by_key.get(key)
        if current is None:
            issues.append(issue)
            by_key[key] = issue
            continue
        # Deterministic evidence wins; never let a lenient model downgrade a
        # proven blocker.  A model may still escalate an A120 warning to P0.
        current_rank = _PRIORITIES.index(current["priority"])
        forced_rank = _PRIORITIES.index(issue["priority"])
        if forced_rank <= current_rank:
            current["priority"] = issue["priority"]
            current["severity"] = issue["severity"]
            current["category"] = issue["category"] or current["category"]
        current["message"] = current["message"] or issue["message"]
        current["evidence"] = current["evidence"] or issue["evidence"]
        current["impact"] = current["impact"] or issue["impact"]
        current["fix"] = current["fix"] or issue["fix"]

    verdict = str(payload.get("verdict", "")).lower()
    if verdict not in ("pass", "fail", "warning"):
        verdict = "warning"

    has_forced_blocker = any(issue["priority"] == "P0" for issue in forced)
    has_p0 = any(issue["priority"] == "P0" for issue in issues)
    has_error = any(issue["severity"] == "error" for issue in issues)
    if has_forced_blocker or has_p0 or has_error:
        verdict = "fail"
    elif any(issue["severity"] == "warning" for issue in issues) and verdict == "pass":
        verdict = "warning"

    issues.sort(key=lambda issue: _PRIORITIES.index(issue["priority"]))
    blocking = verdict == "fail" or has_p0 or has_forced_blocker
    explicit_blocking = payload.get("blocking")
    if isinstance(explicit_blocking, bool):
        blocking = blocking or explicit_blocking

    score = _score_value(payload.get("score"))
    if score is None:
        score = _fallback_score(audit, verdict)

    summary = str(payload.get("summary") or "").strip()
    if not summary:
        summary = "审计已完成；详见 issues。"
    return {
        "verdict": verdict,
        "summary": summary,
        "issues": issues,
        "checklist": _parse_checklist(payload),
        "score": score,
        "blocking": blocking,
    }


def _normalise(
    payload: Any, audit: dict[str, Any] | None
) -> tuple[str, str, list[dict[str, str]]]:
    """Backwards-compatible three-value normaliser (verdict/summary/issues)."""
    result = _normalise_full(payload, audit)
    return result["verdict"], result["summary"], result["issues"]


def _call(client: Any, messages: list[dict[str, Any]], attempt: int) -> str:
    json_mode = attempt == 0
    response = client.chat(
        messages,
        json_mode=json_mode,
        temperature=0.0,
        max_tokens=16000,
        stage="pcb_reviewer",
    )
    return response if isinstance(response, str) else str(response)


def review_pcb(
    client: Any,
    user_prompt: str,
    design_dict: dict[str, Any],
    audit: dict[str, Any] | None,
    png_path: Path | None,
    drc: dict[str, Any] | None,
) -> dict[str, Any]:
    """Run one independent PCB review.

    ``client`` may be ``None``: the deterministic audit result is then returned
    as the review (useful offline and in tests).  The return value always has
    ``gate``/``verdict``/``summary``/``issues``/``checklist``/``score``/
    ``blocking``/``raw``.
    """
    png = Path(png_path) if png_path else None
    has_image = bool(png and png.exists())
    forced = deterministic_issues(audit)

    if client is None:
        if any(issue["priority"] == "P0" for issue in forced):
            verdict = "fail"
        elif forced or (audit or {}).get("summary", {}).get("warning_count"):
            verdict = "warning"
        else:
            verdict = "pass"
        summary = (
            (audit or {}).get("summary", {}).get("headline")
            or "离线审计完成（未调用 LLM）。"
        )
        return {
            "gate": "pcb",
            "verdict": verdict,
            "summary": summary,
            "issues": forced,
            "checklist": [],
            "score": _fallback_score(audit, verdict),
            "blocking": verdict == "fail",
            "raw": {"offline": True},
        }

    text = _user_text(user_prompt, design_dict, audit, drc, has_image)
    messages: list[dict[str, Any]] = [{"role": "system", "content": REVIEW_SYSTEM}]
    if has_image:
        messages.append(image_message(png, text))
    else:
        messages.append({"role": "user", "content": text})

    last_error = ""
    raw: dict[str, Any] = {"attempts": []}
    for attempt in range(2):
        try:
            content = _call(client, messages, attempt)
        except LLMError as exc:  # pragma: no cover - provider failure
            last_error = str(exc)
            raw["attempts"].append({"attempt": attempt, "error": last_error})
            continue
        raw["attempts"].append({"attempt": attempt, "content": content})
        payload = repair_json_text(content)
        if payload is None:
            try:
                payload = json.loads(content)
            except Exception:
                payload = None
        if payload is None:
            last_error = "reviewer returned invalid JSON"
            continue
        try:
            result = _normalise_full(payload, audit)
        except ValueError as exc:
            last_error = str(exc)
            continue
        raw["payload"] = payload
        return {
            "gate": "pcb",
            "verdict": result["verdict"],
            "summary": result["summary"],
            "issues": result["issues"],
            "checklist": result["checklist"],
            "score": result["score"],
            "blocking": result["blocking"],
            "raw": raw,
        }

    # Invalid JSON twice: fail closed, with the deterministic issues attached so
    # the design loop still has something actionable.
    summary = f"PCB 评审输出无法解析为 JSON（{last_error or 'unknown'}）；按失败处理，请重试评审。"
    return {
        "gate": "pcb",
        "verdict": "fail",
        "summary": summary,
        "issues": forced
        or [
            _issue(
                "R900",
                "error",
                "drc",
                "pcb",
                "评审模型未返回合法 JSON，无法确认板子是否可制造",
                f"raw_excerpt={str(raw.get('attempts', []))[:300]}",
                "重跑 PCB 评审；若连续失败，检查 LLM 服务与 json_mode 支持",
                impact="评审结论不可用，板子不能据此放行投产。",
                priority="P0",
            )
        ],
        "checklist": [],
        "score": 0,
        "blocking": True,
        "raw": raw,
    }


def pcb_review_text(review: dict[str, Any]) -> str:
    """Compact Chinese rendering of a review result (for logs/HTML)."""
    lines = [
        f"PCB 评审：{review.get('verdict')}（score={review.get('score')}，"
        f"blocking={review.get('blocking')}）— {review.get('summary', '')}"
    ]
    for issue in review.get("issues", [])[:12]:
        lines.append(
            f"[{issue.get('priority')}/{issue.get('severity')}] {issue.get('code')} "
            f"{issue.get('target')}：{issue.get('message')}（{issue.get('evidence')}）→ "
            f"{issue.get('fix')}"
        )
    return "\n".join(lines)
