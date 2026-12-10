"""Requirement clarification before a design job starts.

The web UI is a conversation, not a one-shot form.  A request is first turned
into a compact, editable *brief*: what we understood, which parts/interfaces we
expect, which PCB rules apply, and what is still ambiguous.  Only after the user
confirms that brief does the expensive schematic/PCB pipeline run.

The LLM path is best-effort.  A deterministic fallback keeps the conversation
usable when the model is unavailable (offline demo, rate limit, bad JSON).
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from .design_brief import build_brief

MAX_HISTORY = 8


@dataclass
class Brief:
    summary: str
    requirements: list[str] = field(default_factory=list)
    components: list[dict] = field(default_factory=list)
    interfaces: list[str] = field(default_factory=list)
    pcb: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    prompt: str = ""
    mode: str = "generate"
    instruction: str = ""
    source: str = "fallback"

    def to_dict(self) -> dict:
        return asdict(self)


_OPTION_LABELS = [
    ("confirm", "确认并开始生成", "按这份理解生成原理图并继续 PCB"),
    ("schematic", "只生成原理图", "先不跑 PCB，后续再决定布局"),
    ("discuss", "继续讨论", "在输入框补充或修改需求，再确认"),
]

_SYSTEM = """你是 KiCad-PCB-Agent 的需求澄清助手。你的任务不是设计电路，而是把用户的话整理成一份可确认的需求简报。
只输出一个 JSON 对象，不要 markdown，不要解释。字段：
- summary: 一句话复述目标（中文）
- requirements: 字符串数组，逐条列出功能/性能/接口/机械要求；只能来自用户原话或明确推论
- components: 对象数组，每项 {role, part, reason}；part 可以写“待选型”，不要编造型号；用户点名了型号就必须保留
- interfaces: 接口/总线数组（如 USB-C、I2C、排针）
- pcb: PCB/工艺要求数组（层数、板框、连接器位置、安装孔、阻抗等）；没提到就写默认假设，并标“假设”
- assumptions: 字符串数组，列出你补的默认值
- questions: 字符串数组，只列真正会改变设计的问题；最多 4 条；没有就给空数组
- mode: "generate" 或 "modify"
- instruction: 若 mode=modify，给出一句最小修改指令；否则空字符串

规则：
1. 用户没有说过的电源电压、负载电流、板框尺寸，不要假装确定；写进 questions。
2. 不要为了显得完整而堆器件；只有用户要求的功能才列。
3. 修改请求（把 R1 改成 1k、USB 改到左边）必须保留原有设计，只描述增量。
4. 输出必须是合法 JSON，字符串内不要换行。"""


def _history_text(history: list[dict[str, Any]] | None) -> str:
    rows: list[str] = []
    for item in (history or [])[-MAX_HISTORY:]:
        role = str(item.get("role") or "user")
        content = str(item.get("content") or "").strip()
        if content:
            rows.append(f"{role}: {content[:1200]}")
    return "\n".join(rows)


def _fallback(message: str, *, run_id: str | None, original: str = "") -> Brief:
    text = (message or "").strip()
    brief = build_brief(text)
    requirements = [
        sentence.strip(" 。.;；")
        for sentence in re.split(r"[。；;\n]", text)
        if sentence.strip()
    ][:8]
    pcb: list[str] = []
    if brief.layers:
        pcb.append(("4 层" if "4" in brief.layers else "2 层") + "板（用户要求）")
    if brief.board_width_mm and brief.board_height_mm:
        pcb.append(f"板框 {brief.board_width_mm:g}×{brief.board_height_mm:g}mm（用户要求）")
    if brief.constraints:
        pcb.extend(brief.constraints)
    if not pcb:
        pcb.append("双层板、默认工艺（未指定，按假设）")
    components: list[dict] = []
    known = [
        ("LED", "LED", "用户要求指示灯"),
        ("NE555", "NE555", "用户指定定时器"),
        ("ESP32", "ESP32 系列", "用户指定主控"),
        ("STM32", "STM32 系列", "用户指定主控"),
        ("USB-C", "USB-C 连接器", "用户指定供电/数据接口"),
        ("LDO", "线性稳压器", "用户指定稳压"),
        ("I2C", "I2C 器件", "用户指定总线"),
    ]
    low = text.lower()
    for key, part, reason in known:
        if key.lower() in low:
            components.append({"role": part, "part": part, "reason": reason})
    questions = []
    if not re.search(r"\d+(?:\.\d+)?\s*V", text, re.I):
        questions.append("供电电压是多少？")
    if not re.search(r"\d+\s*(?:mA|A)\b", text, re.I):
        questions.append("负载电流/输出能力要求是多少？")
    if not re.search(r"\d+\s*(?:mm)?\s*[×xX*]\s*\d+\s*mm", text):
        questions.append("板框尺寸或安装空间有要求吗？")
    prompt = text
    if brief.text():
        prompt = text + "\n\n" + brief.text()
    return Brief(
        summary=text[:160] or "未填写需求",
        requirements=requirements,
        components=components,
        interfaces=brief.buses,
        pcb=pcb[:8],
        assumptions=["未指定的电气参数按设计阶段默认值处理，并在审查中标注"],
        questions=questions[:4],
        prompt=prompt,
        mode="modify" if run_id else "generate",
        instruction=text if run_id else "",
    )


def _coerce(raw: Any, message: str, *, run_id: str | None) -> Brief:
    if not isinstance(raw, dict):
        raise ValueError("clarification is not an object")

    def strings(key: str, limit: int = 12) -> list[str]:
        value = raw.get(key)
        if not isinstance(value, list):
            return []
        return [str(item).strip() for item in value if str(item).strip()][:limit]

    components: list[dict] = []
    value = raw.get("components")
    if isinstance(value, list):
        for item in value[:16]:
            if isinstance(item, dict):
                components.append(
                    {
                        "role": str(item.get("role") or "").strip(),
                        "part": str(item.get("part") or "待选型").strip(),
                        "reason": str(item.get("reason") or "").strip(),
                    }
                )
            elif str(item).strip():
                components.append({"role": "", "part": str(item).strip(), "reason": ""})

    summary = str(raw.get("summary") or message).strip()[:240]
    mode = "modify" if str(raw.get("mode") or "").lower() == "modify" or run_id else "generate"
    return Brief(
        summary=summary,
        requirements=strings("requirements"),
        components=components,
        interfaces=strings("interfaces", 8),
        pcb=strings("pcb", 10),
        assumptions=strings("assumptions", 8),
        questions=strings("questions", 4),
        prompt=message,
        mode=mode,
        instruction=str(raw.get("instruction") or message).strip() if mode == "modify" else "",
        source="llm",
    )


def _options(brief: Brief) -> list[dict]:
    out = []
    for option_id, label, description in _OPTION_LABELS:
        if brief.mode == "modify" and option_id == "schematic":
            label = "只应用原理图修改"
            description = "先改原理图，不重建 PCB"
        out.append({"id": option_id, "label": label, "description": description})
    return out


def build_clarification(
    message: str,
    *,
    session_context: str = "",
    history: list[dict[str, Any]] | None = None,
    run_id: str | None = None,
    model: str | None = None,
) -> dict:
    """Return a UI-ready brief.  Never raises for LLM failures."""
    message = str(message or "").strip()
    if not message:
        raise ValueError("message is empty")

    fallback = _fallback(message, run_id=run_id)
    prompt = _SYSTEM
    context = (session_context or "").strip()
    if context:
        prompt += "\n\n会话长期上下文：\n" + context[:6000]
    hist = _history_text(history)
    if hist:
        prompt += "\n\n最近的对话：\n" + hist
    if run_id:
        prompt += f"\n\n当前已有一次设计运行（run_id={run_id}）。这次是修改请求，只描述增量。"
    prompt += "\n\n用户最新输入：\n" + message

    try:
        from .llm import LLMClient

        raw = LLMClient().chat_json(
            [{"role": "user", "content": prompt}],
            temperature=0.1,
            max_tokens=1800,
            stage="clarify",
        )
        brief = _coerce(raw, message, run_id=run_id)
    except Exception:
        brief = fallback

    # Preserve the user's exact words for the downstream generator/repair prompt.
    if brief.mode == "modify":
        brief.prompt = message
    else:
        source = run_id or ""
        brief.prompt = message + ("\n\n" + build_brief(message).text() if build_brief(message).text() else "")
        if source:
            brief.prompt += f"\n\n（会话运行：{source}）"

    payload = brief.to_dict()
    payload["options"] = _options(brief)
    payload["ready"] = True
    payload["raw"] = message
    return payload


def format_brief(brief: dict) -> str:
    """Plain-text fallback used by tests and non-web clients."""
    lines = [str(brief.get("summary") or "")]
    for key, title in (
        ("requirements", "要求"),
        ("components", "元件"),
        ("interfaces", "接口"),
        ("pcb", "PCB"),
        ("questions", "待确认"),
    ):
        value = brief.get(key) or []
        if not value:
            continue
        lines.append(title + "：")
        if key == "components":
            lines.extend(
                f"- {item.get('role') or '-'}：{item.get('part') or '-'}"
                for item in value
                if isinstance(item, dict)
            )
        else:
            lines.extend(f"- {item}" for item in value)
    return "\n".join(lines)


def confirmed_prompt(brief: dict) -> str:
    """Prompt sent to the pipeline after the user confirms the brief.

    The raw user text stays first; the confirmed list is appended so details
    the clarifier inferred (board outline, layers, explicit constraints) are
    not lost when the design stage re-parses the prompt.
    """
    base = str(brief.get("prompt") or brief.get("raw") or "").strip()
    lines: list[str] = []
    if brief.get("summary"):
        lines.append(f"- 摘要：{brief['summary']}")
    for item in brief.get("requirements") or []:
        lines.append(f"- 功能/指标：{item}")
    for item in brief.get("pcb") or []:
        lines.append(f"- PCB 约束：{item}")
    for item in brief.get("assumptions") or []:
        lines.append(f"- 已确认假设：{item}")
    for item in brief.get("questions") or []:
        lines.append(f"- 仍需注意：{item}")
    if not lines:
        return base
    return base + "\n\n已与用户确认的需求：\n" + "\n".join(lines)


__all__ = ["Brief", "build_clarification", "confirmed_prompt", "format_brief"]
