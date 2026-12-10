"""Static HTML preview and run index.

No web server is required: the pages are self-contained files that open with a
double click.  The schematic itself is inlined as SVG so it survives copying
the folder around.
"""

from __future__ import annotations

import html

from .diagnostics_i18n import describe as describe_problem
from .diagnostics_i18n import summarize as summarize_problems
import json
from pathlib import Path

CSS = """
/* ======================================================================
   KiCad-PCB-Agent · 运行报告（离线单文件，样式全部内联）
   正文 15px / 1.6，中文优先字体栈，间距 4/8px，深色但非纯黑
   ====================================================================== */
:root {
  --bg: #0c1117;
  --bg-deep: #090d12;
  --card: #121a23;
  --card-2: #0f161d;
  --card-3: #17222f;
  --line: #22303e;
  --line-strong: #32475c;
  --text: #e7eef7;
  --text-2: #b8c9da;
  --muted: #93a8bd;
  --accent: #45e0a1;
  --accent-2: #5cb6ff;
  --warn: #f5b45c;
  --fail: #ff7d7d;
  --info: #8fb3d9;
  --ok-soft: rgba(69, 224, 161, 0.12);
  --warn-soft: rgba(245, 180, 92, 0.13);
  --fail-soft: rgba(255, 125, 125, 0.12);
  --focus: #79d5ff;
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0;
  background:
    radial-gradient(900px 520px at 78% -12%, rgba(92, 182, 255, 0.10), transparent 62%),
    radial-gradient(700px 460px at 0% 0%, rgba(69, 224, 161, 0.07), transparent 58%),
    var(--bg);
  color: var(--text);
  font: 15px/1.6 "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Noto Sans SC",
        system-ui, -apple-system, "Segoe UI", sans-serif;
  font-feature-settings: "tnum" 1, "palt" 1;
  -webkit-font-smoothing: antialiased;
  text-rendering: optimizeLegibility;
}
.wrap { max-width: 1060px; margin: 0 auto; padding: 40px 24px 72px; }
h1, h2, h3 { line-height: 1.3; margin: 0; }
h1 { font-size: 28px; font-weight: 700; letter-spacing: 0.01em; }
h2 { font-size: 19px; font-weight: 650; margin: 40px 0 12px; color: var(--text); }
h3 { font-size: 15.5px; font-weight: 650; }
p { margin: 8px 0; }
a { color: var(--accent-2); text-decoration: none; }
a:hover { text-decoration: underline; }
a:focus-visible, summary:focus-visible, button:focus-visible {
  outline: 2px solid var(--focus); outline-offset: 2px; border-radius: 4px;
}
.sub, .muted { color: var(--muted); }
.sub { font-size: 13px; line-height: 1.5; }
.eyebrow {
  font-size: 13px; letter-spacing: 0.14em; text-transform: uppercase;
  color: var(--accent); margin-bottom: 8px;
}
.page-head { display: flex; gap: 24px; align-items: flex-start; justify-content: space-between; flex-wrap: wrap; }
.page-head .meta { margin-top: 8px; font-size: 13px; color: var(--muted); }
.page-head .meta code { color: var(--text-2); }
.prompt {
  background: var(--card); border: 1px solid var(--line); border-left: 3px solid var(--accent);
  border-radius: 8px; padding: 14px 18px; margin: 20px 0 24px;
  font-size: 15px; color: var(--text-2);
}
.row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.chip {
  display: inline-flex; align-items: center; gap: 6px;
  font-size: 13px; line-height: 1; padding: 6px 10px;
  border: 1px solid var(--line-strong); border-radius: 999px;
  background: var(--card-2); color: var(--text-2); white-space: nowrap;
}
.chip.ok { border-color: rgba(69, 224, 161, 0.45); background: var(--ok-soft); color: var(--accent); }
.chip.warn { border-color: rgba(245, 180, 92, 0.45); background: var(--warn-soft); color: var(--warn); }
.chip.err, .chip.bad { border-color: rgba(255, 125, 125, 0.45); background: var(--fail-soft); color: var(--fail); }
.chip.info { border-color: rgba(143, 179, 217, 0.4); color: var(--info); }
.badge { font-size: 13px; padding: 2px 8px; border-radius: 999px; border: 1px solid var(--line); color: var(--muted); }

/* 状态英雄区 */
.hero {
  border: 1px solid var(--line); border-radius: 16px; padding: 22px 24px;
  background: linear-gradient(180deg, var(--card-3), var(--card));
  display: flex; gap: 18px; align-items: flex-start; margin: 8px 0 20px;
}
.hero.ok { border-color: rgba(69, 224, 161, 0.32); background: linear-gradient(180deg, rgba(69, 224, 161, 0.10), var(--card)); }
.hero.warn { border-color: rgba(245, 180, 92, 0.30); background: linear-gradient(180deg, rgba(245, 180, 92, 0.09), var(--card)); }
.hero.bad { border-color: rgba(255, 125, 125, 0.32); background: linear-gradient(180deg, rgba(255, 125, 125, 0.09), var(--card)); }
.hero-icon {
  flex: none; width: 42px; height: 42px; border-radius: 12px;
  display: grid; place-items: center; font-size: 22px; font-weight: 700;
  background: var(--card-3); color: var(--text); border: 1px solid var(--line-strong);
}
.hero.ok .hero-icon { color: var(--accent); border-color: rgba(69, 224, 161, 0.35); }
.hero.warn .hero-icon { color: var(--warn); border-color: rgba(245, 180, 92, 0.35); }
.hero.bad .hero-icon { color: var(--fail); border-color: rgba(255, 125, 125, 0.35); }
.hero-title { font-size: 23px; font-weight: 700; letter-spacing: 0.01em; }
.hero-sub { color: var(--text-2); font-size: 14px; margin-top: 4px; }
.hero-chips { margin-top: 12px; }

/* 本次要点 */
.keypoints { list-style: none; margin: 0; padding: 0; display: grid; gap: 8px; }
.keypoints li {
  position: relative; padding: 10px 14px 10px 32px; border-radius: 8px;
  background: var(--card-2); border: 1px solid var(--line); color: var(--text-2); font-size: 14.5px;
}
.keypoints li::before {
  content: "•"; position: absolute; left: 14px; top: 8px; color: var(--accent); font-size: 16px;
}

/* 返工与校验历程 */
.timeline { list-style: none; margin: 0; padding: 0 0 0 6px; }
.tl-item { position: relative; padding: 0 0 22px 26px; }
.tl-item::before {
  content: ""; position: absolute; left: 0; top: 6px; width: 9px; height: 9px;
  border-radius: 50%; background: var(--accent-2); box-shadow: 0 0 0 3px rgba(92, 182, 255, 0.16);
}
.tl-item:not(:last-child)::after {
  content: ""; position: absolute; left: 4px; top: 18px; bottom: 0; width: 1px; background: var(--line);
}
.tl-item.ok::before { background: var(--accent); box-shadow: 0 0 0 3px rgba(69, 224, 161, 0.16); }
.tl-item.warn::before { background: var(--warn); box-shadow: 0 0 0 3px rgba(245, 180, 92, 0.16); }
.tl-item.bad::before { background: var(--fail); box-shadow: 0 0 0 3px rgba(255, 125, 125, 0.16); }
.tl-head { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.tl-round { font-weight: 650; font-size: 15px; }
.tl-stage { font-size: 13px; color: var(--text-2); }
.tl-delta { font-family: ui-monospace, Consolas, "Cascadia Mono", monospace; font-size: 13px; color: var(--muted); }
.tl-delta b { color: var(--text); font-weight: 600; }
.tl-reason { margin-top: 2px; color: var(--text-2); font-size: 14px; }
.tl-reason ul { margin: 4px 0 0; padding-left: 18px; font-size: 13px; color: var(--muted); }

/* 问题列表：主视图最多 5 条，其余进 details */
.pissue {
  display: grid; grid-template-columns: auto 1fr; gap: 4px 12px;
  padding: 12px 14px; border: 1px solid var(--line); border-left: 3px solid var(--fail);
  border-radius: 8px; background: var(--card-2); margin: 8px 0;
}
.pissue.warn { border-left-color: var(--warn); }
.pissue.info { border-left-color: var(--info); }
.pissue-title { font-weight: 600; font-size: 14.5px; }
.pissue-target { color: var(--text-2); font-size: 13px; word-break: break-word; }
.pissue-detail { grid-column: 1 / -1; color: var(--text-2); font-size: 14px; }
.pissue .sevtxt { font-size: 13px; color: var(--muted); align-self: center; white-space: nowrap; }
.issue { padding: 10px 12px; border-left: 3px solid var(--fail); background: var(--card-2); border-radius: 6px; margin: 6px 0; }
.issue.warn { border-left-color: var(--warn); }
.issue.info { border-left-color: var(--info); }
.issue .meta { color: var(--muted); font-size: 13px; }

details.panel { margin: 12px 0; border: 1px solid var(--line); border-radius: 10px; background: var(--card-2); }
details.panel > summary {
  cursor: pointer; padding: 12px 16px; font-size: 14px; color: var(--text-2);
  list-style: none; display: flex; align-items: center; gap: 8px; min-height: 44px;
}
details.panel > summary::-webkit-details-marker { display: none; }
details.panel > summary::before { content: "▸"; color: var(--muted); transition: transform 0.15s ease; }
details.panel[open] > summary::before { transform: rotate(90deg); }
details.panel > summary:hover { color: var(--text); }
details.panel .panel-body { padding: 4px 16px 16px; border-top: 1px solid var(--line); }

/* 卡片与表格 */
.card {
  background: var(--card); border: 1px solid var(--line); border-radius: 12px;
  padding: 18px 20px;
}
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 14px; }
.table-wrap { overflow-x: auto; border: 1px solid var(--line); border-radius: 10px; }
table { width: 100%; border-collapse: collapse; font-size: 14px; }
th, td { text-align: left; padding: 9px 12px; border-bottom: 1px solid var(--line); vertical-align: top; }
th { color: var(--muted); font-weight: 600; font-size: 13px; position: sticky; top: 0; background: var(--card-3); }
tr:last-child td, tr:last-child th { border-bottom: none; }
td.num, .num { font-family: ui-monospace, Consolas, "Cascadia Mono", monospace; font-variant-numeric: tabular-nums; }
code, .mono { font-family: ui-monospace, Consolas, "Cascadia Mono", monospace; font-size: 13px; }
.path, .wire-target { word-break: break-all; }

/* PCB 深度审查 */
.review-head { display: flex; gap: 24px; align-items: flex-start; flex-wrap: wrap; justify-content: space-between; }
.score { display: flex; align-items: baseline; gap: 6px; }
.score-value { font-size: 44px; font-weight: 700; line-height: 1; letter-spacing: -0.02em; font-variant-numeric: tabular-nums; }
.score.ok .score-value { color: var(--accent); }
.score.warn .score-value { color: var(--warn); }
.score.bad .score-value { color: var(--fail); }
.score-unit { color: var(--muted); font-size: 15px; }
.score-caption { color: var(--muted); font-size: 13px; }
.metric-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 8px; margin-top: 16px; }
.metric { background: var(--card-2); border: 1px solid var(--line); border-radius: 8px; padding: 10px 12px; }
.metric-k { font-size: 13px; color: var(--muted); }
.metric-v { font-size: 16px; font-weight: 600; margin-top: 2px; font-variant-numeric: tabular-nums; word-break: break-word; }
.metric small { color: var(--muted); font-weight: 400; font-size: 13px; }
.findings { display: grid; gap: 16px; }
.finding-group { display: grid; gap: 8px; }
.finding {
  border: 1px solid var(--line); border-left: 3px solid var(--fail); border-radius: 8px;
  background: var(--card); padding: 12px 14px; display: grid; gap: 4px;
}
.finding.warn { border-left-color: var(--warn); }
.finding.info { border-left-color: var(--info); }
.finding-head { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.finding-head strong { font-size: 14.5px; }
.finding-target { color: var(--text-2); font-size: 13px; word-break: break-word; }
.finding-meta { color: var(--muted); font-size: 13px; }
.evidence { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 2px; }
.evidence span { font-size: 13px; padding: 3px 8px; border-radius: 6px; background: var(--card-3); color: var(--text-2); font-family: ui-monospace, Consolas, monospace; }
.fix-line { color: var(--text-2); font-size: 13.5px; }
.fix-line b { color: var(--accent); font-weight: 600; }
.strengths { list-style: none; margin: 0; padding: 0; display: grid; gap: 6px; }
.strengths li { padding: 8px 12px 8px 30px; position: relative; background: var(--card-2); border-radius: 8px; color: var(--text-2); font-size: 14px; }
.strengths li::before { content: "✓"; position: absolute; left: 11px; color: var(--accent); font-weight: 700; }

/* 原理图与图片 */
.sch { background: #fdfcf8; border: 1px solid var(--line); border-radius: 12px; padding: 8px; overflow: auto; }
.sch svg { width: 100%; height: auto; display: block; }
figure { margin: 0; }
figure img { width: 100%; display: block; border-radius: 10px; border: 1px solid var(--line); background: #fff; }
figcaption { margin-top: 8px; color: var(--muted); font-size: 13px; text-align: center; }

pre, .runlog, .logbox pre {
  font-family: ui-monospace, Consolas, "Cascadia Mono", monospace; font-size: 13px;
  background: var(--bg-deep); border: 1px solid var(--line); border-radius: 8px;
  padding: 12px 14px; overflow: auto; max-height: 420px; white-space: pre-wrap;
  word-break: break-word; color: var(--text-2);
}
ul.files { list-style: none; padding: 0; margin: 6px 0; display: grid; gap: 4px; }
ul.files li { padding: 4px 0; border-bottom: 1px dashed var(--line); font-size: 14px; }
ul.files li:last-child { border-bottom: none; }
ul.files a { word-break: break-all; }
.ok-note { color: var(--accent); }
.pin {
  display: inline-block; background: var(--card-3); border: 1px solid var(--line);
  border-radius: 4px; padding: 1px 6px; margin: 1px 3px 1px 0;
  font-family: ui-monospace, Consolas, monospace; font-size: 13px;
}
footer { margin-top: 48px; color: var(--muted); font-size: 13px; border-top: 1px solid var(--line); padding-top: 16px; }
@media (max-width: 720px) {
  .wrap { padding: 24px 16px 48px; }
  h1 { font-size: 24px; }
  .hero { flex-direction: column; }
}
"""


def _e(value) -> str:
    return html.escape(str(value if value is not None else ""))


STAGE_LABELS = {
    "design": "设计",
    "netlist": "网表",
    "erc": "ERC",
    "geom": "几何",
    "verify": "复核",
    "pcb": "PCB",
    "visual_repair": "视觉返工",
    "visual": "视觉审查",
}
CATEGORY_LABELS = {
    "connectivity": "连接性",
    "drc": "DRC",
    "power": "电源完整性",
    "manufacturing": "可制造性",
    "placement": "布局",
    "signal-integrity": "信号完整性",
    "thermal": "散热",
    "emc": "EMC",
    "documentation": "文档与丝印",
}
CATEGORY_ORDER = [
    "connectivity", "drc", "power", "manufacturing", "placement",
    "signal-integrity", "thermal", "emc", "documentation",
]
SEVERITY_LABELS = {"error": "错误", "warning": "警告", "info": "提示"}
PIPELINE_LABELS = {
    "passed": "通过", "repaired": "已修复", "failed": "未通过",
    "skipped": "跳过", "running": "进行中",
}
VERDICT_LABELS = {
    "ok": "通过", "warn": "偏紧", "fail": "不足",
    "pass": "通过", "warning": "有建议", "needs_work": "待整改",
}


def _arr(value):
    return value if isinstance(value, list) else []


def _num(value, unit: str = "", digits: int = 1) -> str:
    if value is None or isinstance(value, bool):
        return "—"
    if isinstance(value, (int, float)):
        if float(value).is_integer() and digits <= 0:
            return f"{int(value)}{unit}"
        return f"{value:.{digits}f}{unit}"
    return str(value)


def _sev_chip(severity) -> str:
    sev = str(severity or "info").lower()
    cls = {"error": "bad", "warning": "warn"}.get(sev, "info")
    label = SEVERITY_LABELS.get(sev, "提示")
    return '<span class="chip ' + cls + '">' + _e(label) + "</span>"


def _verdict_chip(verdict) -> str:
    value = str(verdict or "").lower()
    cls = {
        "ok": "ok", "pass": "ok", "warn": "warn", "warning": "warn",
        "needs_work": "warn", "fail": "bad", "skipped": "",
    }.get(value, "info")
    label = VERDICT_LABELS.get(value, "未评估")
    return '<span class="chip ' + cls + '">' + _e(label) + "</span>"


def _audit_of(report: dict) -> dict:
    """New runs carry report.pcb_audit; older ones nested the audit under pcb."""
    direct = report.get("pcb_audit")
    if isinstance(direct, dict) and direct:
        return direct
    nested = (report.get("pcb") or {}).get("audit")
    return nested if isinstance(nested, dict) else {}


def _issue_pool(report: dict) -> list[dict]:
    items = report.get("problem_summary")
    if not items:
        pool = (
            list(report.get("diagnostics") or [])
            + list(report.get("erc") or [])
            + list(report.get("geom") or [])
            + list(report.get("verify") or [])
        )
        items = summarize_problems(pool, limit=200)
    return [item for item in _arr(items) if isinstance(item, dict)]


def _issue_counts(report: dict) -> tuple[int, int]:
    items = _issue_pool(report)
    errors = sum(1 for item in items if item.get("severity") == "error")
    return len(items), errors


def _pipeline_row(pipeline) -> str:
    """Accepts either the new dict-of-stages pipeline or a legacy list."""
    chips: list[str] = []
    if isinstance(pipeline, dict) and pipeline:
        def _tone(ok):
            return "ok" if ok else "warn"
        gate = pipeline.get("schematic_gate") or {}
        if gate:
            clean = gate.get("clean")
            rounds = gate.get("rounds") or 0
            errors = gate.get("errors")
            tail = f"返工 {rounds} 轮" if rounds else "一次通过"
            if errors is not None:
                tail += f" · 错误 {errors}"
            chips.append('<span class="chip ' + _tone(bool(clean)) + '">原理图门禁 · '
                         + _e(tail) + "</span>")
        generation = pipeline.get("generation") or {}
        if generation.get("attempts") is not None:
            chips.append('<span class="chip">生成 · 尝试 ' + _e(generation.get("attempts")) + " 次</span>")
        netlist = pipeline.get("review_netlist") or {}
        if netlist:
            chips.append('<span class="chip">网表审查 · ' + _e(VERDICT_LABELS.get(
                str(netlist.get("verdict") or "").lower(), "未运行")) + "</span>")
        pcb = pipeline.get("pcb") or {}
        if pcb:
            if not pcb.get("drawn"):
                chips.append('<span class="chip bad">PCB · 未开始</span>')
            else:
                text = "PCB · 已生成"
                if pcb.get("drc_errors") is not None:
                    text += f" · DRC {pcb.get('drc_errors')}"
                chips.append('<span class="chip ' + _tone(not pcb.get("blocked")) + '">'
                             + _e(text) + "</span>")
        visual = pipeline.get("review_visual") or {}
        if visual:
            chips.append('<span class="chip">视觉审查 · ' + _e(VERDICT_LABELS.get(
                str(visual.get("verdict") or "").lower(), "未运行")) + "</span>")
    else:
        steps = [step for step in _arr(pipeline) if isinstance(step, dict)]
        for step in steps[:12]:
            status = str(step.get("status") or "").lower()
            cls = {"passed": "ok", "repaired": "ok", "failed": "bad", "running": "info"}.get(status, "")
            label = PIPELINE_LABELS.get(status, status or "待定")
            chips.append(
                '<span class="chip ' + cls + '">' + _e(step.get("name") or "阶段")
                + " · " + _e(label) + "</span>"
            )
    if not chips:
        return ""
    return '<div class="row" style="margin:2px 0 8px">' + "".join(chips) + "</div>"


def _gate_hero(report: dict) -> str:
    gate = report.get("gate") or {}
    status = str(report.get("status") or "").lower()
    schematic_clean = gate.get("schematic_clean")
    pcb_clean = gate.get("pcb_clean")
    if pcb_clean is None and gate.get("pcb_drawn") is not None:
        pcb_clean = not bool(gate.get("pcb_dirty")) if gate.get("pcb_drawn") else None
    blocked = bool(gate.get("pcb_blocked"))
    rounds = gate.get("repair_rounds")
    if rounds is None:
        rounds = gate.get("rounds")
    schematic_errors = gate.get("schematic_errors")
    reason = gate.get("reason") or ""
    blocked_reason = gate.get("pcb_blocked_reason") or ""
    visual_blockers = [str(item) for item in _arr(gate.get("visual_blockers")) if item]

    receipts = [r for r in _arr(report.get("repairs")) if isinstance(r, dict)]
    if rounds is None and receipts:
        rounds = len(receipts)
    total, errors = _issue_counts(report)

    if blocked or schematic_clean is False:
        tone, symbol = "bad", "×"
        title = "原理图未通过，已停止 PCB" if blocked else "原理图未通过全部校验"
        sub = blocked_reason or reason or "自动返工后仍有未处理的校验错误。"
    elif schematic_clean is True:
        if pcb_clean is False:
            tone, symbol = "warn", "!"
            title = "原理图已通过，PCB 还有待完善项"
            sub = reason or "原理图零错误；PCB 审核仍存在需要关注的警告。"
        else:
            tone, symbol = "ok", "✓"
            title = "原理图已通过全部校验"
            sub = (
                f"自动返工 {rounds} 轮后达到零错误，PCB 已进入审查。" if rounds
                else "一次通过，无需返工。"
            )
    elif status == "pass" and not errors:
        tone, symbol = "ok", "✓"
        title = "原理图已通过全部校验"
        sub = "本次没有遗留错误。"
    elif status in {"fail", "needs_work"}:
        tone, symbol = "bad", "×"
        title = "原理图未通过全部校验"
        sub = f"仍有 {errors} 个错误待处理。" if errors else "存在未解决的问题。"
    else:
        tone, symbol = "warn", "!"
        title = "校验结果需要人工确认"
        sub = f"仍有 {total} 个问题待关注。" if total else "报告缺少门禁信息。"

    chips = []
    if schematic_clean is not None:
        chips.append('<span class="chip ' + ("ok" if schematic_clean else "bad") + '">原理图 '
                     + ("零错误" if schematic_clean else "有错误") + "</span>")
    elif schematic_errors is not None:
        chips.append('<span class="chip ' + ("ok" if schematic_errors == 0 else "bad") + '">原理图错误 '
                     + _e(schematic_errors) + " 条</span>")
    if pcb_clean is not None:
        chips.append('<span class="chip ' + ("ok" if pcb_clean else "warn") + '">PCB '
                     + ("已通过" if pcb_clean else "有警告") + "</span>")
    elif gate.get("pcb_drawn") is not None and not gate.get("pcb_drawn"):
        chips.append('<span class="chip warn">PCB 未开始</span>')
    if rounds:
        chips.append('<span class="chip">自动返工 ' + _e(rounds) + " 轮</span>")
    if blocked:
        chips.append('<span class="chip bad">PCB 未开始（等待原理图零错误）</span>')
    if visual_blockers:
        chips.append('<span class="chip warn">视觉审查 ' + _e(len(visual_blockers)) + " 项待处理</span>")
        if not blocked:
            sub = (sub + " 视觉审查有 " + str(len(visual_blockers)) + " 项提示，详见校验明细。").strip()

    return (
        '<section class="hero ' + tone + '">'
        '<div class="hero-icon" aria-hidden="true">' + symbol + "</div>"
        '<div><div class="hero-title">' + _e(title) + "</div>"
        '<div class="hero-sub">' + _e(sub) + "</div>"
        + ('<div class="row hero-chips">' + "".join(chips) + "</div>" if chips else "")
        + "</div></section>"
    )


def _key_points(report: dict) -> str:
    points: list[str] = []
    gate = report.get("gate") or {}
    audit = _audit_of(report)
    summary = audit.get("summary") or {}
    blocked = bool(gate.get("pcb_blocked"))
    total, errors = _issue_counts(report)

    if blocked:
        points.append("原理图仍有未解决的校验错误，PCB 阶段没有启动。")
    elif total == 0:
        points.append("本次没有遗留校验错误，原理图与网表一致。")
    elif errors:
        points.append(f"仍有 {total} 个问题待关注，其中错误 {errors} 个。")
    else:
        points.append(f"仍有 {total} 个提示级问题，未发现错误。")

    repairs = [r for r in _arr(report.get("repairs")) if isinstance(r, dict)]
    if repairs:
        last = repairs[-1]
        stage = STAGE_LABELS.get(str(last.get("stage") or ""), str(last.get("stage") or "校验"))
        before = last.get("before")
        after = last.get("after")
        points.append(f"自动返工 {len(repairs)} 轮，最近一轮在{stage}阶段把问题从 "
                      f"{_num(before, '', 0)} 条变为 {_num(after, '', 0)} 条。")
    else:
        points.append("本次没有触发自动返工。")

    if audit:
        score = summary.get("score")
        verdict = str(summary.get("verdict") or "").lower()
        headline = summary.get("headline") or VERDICT_LABELS.get(verdict) or "见下方明细"
        points.append(f"PCB 审计评分 {_num(score, '', 0)}/100，{headline}。")
        pcb_review = report.get("pcb_review") or {}
        if pcb_review.get("score") is not None:
            points.append(f"PCB 专家评审评分 {_num(pcb_review.get('score'), '', 0)}/100，"
                          f"结论 {pcb_review.get('verdict') or '未判定'}。")
        strengths = _arr(audit.get("strengths"))
        if strengths:
            points.append(f"设计优点：{strengths[0]}。")
    else:
        pcb = report.get("pcb") or {}
        if pcb.get("built"):
            drc = pcb.get("drc") or {}
            hidden = bool((report.get("gate") or {}).get("pcb_hidden"))
            points.append(
                ("PCB 已生成但未通过审查，板图已隐藏：" if hidden else "PCB 已生成 ")
                + f"{pcb.get('footprints', 0)} 个封装、{pcb.get('nets', 0)} 个网络，"
                + f"DRC 违规 {drc.get('violations', 0)} 条。"
            )

    ir = report.get("ir") or {}
    spec = report.get("spec") or {}
    comps = len(_arr(ir.get("components")))
    nets = len(_arr(ir.get("nets")))
    if comps or nets:
        points.append(f"共 {comps} 个元件、{nets} 个网络。")
    elif spec.get("title"):
        points.append(f"设计目标：{spec.get('title')}。")

    stats = report.get("stats") or {}
    if stats.get("elapsed_s") is not None:
        points.append(f"整体耗时 {_num(stats.get('elapsed_s'), ' 秒', 0)}。")

    points = points[:5]
    return '<ul class="keypoints">' + "".join("<li>" + _e(point) + "</li>" for point in points) + "</ul>"


def _repair_timeline(repairs) -> str:
    items = [item for item in _arr(repairs) if isinstance(item, dict)]
    if not items:
        return '<p class="muted">本次运行没有触发自动返工，一次通过。</p>'
    rows = []
    for repair in items[:20]:
        before = repair.get("before")
        after = repair.get("after")
        stage = STAGE_LABELS.get(str(repair.get("stage") or ""), str(repair.get("stage") or "校验"))
        if after == 0:
            tone = "ok"
        elif before is not None and after is not None and after > before:
            tone = "bad"
        else:
            tone = "warn"
        notes = [str(note) for note in _arr(repair.get("issues"))][:5]
        notes_html = (
            "<ul>" + "".join("<li>" + _e(note) + "</li>" for note in notes) + "</ul>"
            if notes else ""
        )
        rows.append(
            '<li class="tl-item ' + tone + '">'
            '<div class="tl-head"><span class="tl-round">第 ' + _e(repair.get("round", "?"))
            + ' 轮</span><span class="tl-stage">' + _e(stage)
            + '</span><span class="tl-delta">' + _num(before, "", 0)
            + " → <b>" + _num(after, "", 0) + "</b> 条</span></div>"
            '<div class="tl-reason">' + _e(repair.get("summary") or "未提供说明")
            + notes_html + "</div></li>"
        )
    return '<ol class="timeline">' + "".join(rows) + "</ol>"


def _problem_line(item: dict) -> str:
    sev = str(item.get("severity") or "info").lower()
    cls = {"error": "bad", "warning": "warn"}.get(sev, "info")
    title = item.get("title") or item.get("message") or item.get("code") or "问题"
    target = item.get("target") or ""
    detail = item.get("detail") or item.get("raw") or ""
    fix = item.get("fix") or ""
    return (
        '<div class="pissue ' + cls + '">'
        '<span class="sevtxt">' + _e(SEVERITY_LABELS.get(sev, "提示")) + "</span>"
        '<div><div class="pissue-title">' + _e(title) + "</div>"
        + ('<div class="pissue-target">' + _e(target) + "</div>" if target else "")
        + "</div>"
        + ('<div class="pissue-detail">' + _e(detail) + "</div>" if detail else "")
        + ('<div class="pissue-detail">建议：' + _e(fix) + "</div>" if fix else "")
        + "</div>"
    )


def _status_chip(label: str, ok: bool | None, *, ok_text="通过", bad_text="未通过") -> str:
    cls = "ok" if ok else ("err" if ok is False else "")
    text = ok_text if ok else (bad_text if ok is False else "跳过")
    return f'<span class="chip {cls}">{_e(label)}: {_e(text)}</span>'


def _issues(items: list[dict], *, source: str) -> str:
    if not items:
        return '<p class="muted">无。</p>'
    parts = []
    for item in items:
        severity = item.get("severity", "warning")
        cls = "issue" if severity == "error" else "issue warn"
        descs = summarize_problems([item], limit=1)
        desc = descs[0] if descs else describe_problem(item)
        raw = desc["raw"] or item.get("message") or ""
        target = desc["target"] or ""
        parts.append(
            f'<div class="{cls}"><span class="mono">{_e(desc["code"])}</span> '
            f'<strong>{_e(desc["title"])}</strong>'
            + (f' <span class="muted">{_e(target)}</span>' if target else "")
            + f'<div>{_e(desc["detail"])}</div>'
            + (f'<div class="meta">建议: {_e(desc["fix"])}</div>')
            + (f'<div class="meta">原文: {_e(raw)}</div>' if raw and raw != desc["detail"] else "")
            + "</div>"
        )
    return "".join(parts)


def _net_table(nets: list[dict]) -> str:
    rows = []
    for net in nets:
        if not isinstance(net, dict):
            continue
        pins = "".join('<span class="pin">' + _e(pin) + "</span>" for pin in net.get("pins", []))
        net_class = net.get("class", "signal")
        cls_chip = ('<span class="badge">电源</span>' if net_class == "power"
                    else '<span class="badge">信号</span>')
        rows.append(
            "<tr><td><strong>" + _e(net.get("name")) + "</strong><br>" + cls_chip
            + "</td><td>" + pins + "</td></tr>"
        )
    if not rows:
        return '<p class="muted">无网络。</p>'
    return (
        '<div class="table-wrap"><table><thead><tr><th>网络</th><th>引脚</th></tr></thead><tbody>'
        + "".join(rows) + "</tbody></table></div>"
    )


def _component_table(components: list[dict]) -> str:
    rows = []
    for comp in components:
        if not isinstance(comp, dict):
            continue
        rows.append(
            "<tr>"
            "<td class='mono'>" + _e(comp.get("ref")) + "</td>"
            "<td class='mono'>" + _e(comp.get("lib_id")) + "</td>"
            "<td>" + _e(comp.get("value")) + "</td>"
            "<td class='muted'>" + _e(comp.get("block") or "") + "</td>"
            "</tr>"
        )
    if not rows:
        return '<p class="muted">无元件。</p>'
    return (
        '<div class="table-wrap"><table><thead><tr><th>位号</th><th>库符号</th><th>参数</th><th>功能块</th></tr></thead><tbody>'
        + "".join(rows) + "</tbody></table></div>"
    )


def _problem_card(report: dict) -> str:
    """Primary view: at most five issues; everything else stays collapsed."""
    items = _issue_pool(report)
    if not items:
        return '<div class="card"><p class="ok-note">未发现需要处理的问题。</p></div>'
    primary = "".join(_problem_line(item) for item in items[:5])
    hidden = items[5:]
    out = '<div class="card">' + primary
    if hidden:
        out += (
            '<p class="sub" style="margin-top:12px">其余 ' + str(len(hidden))
            + " 条问题不在此处展开，可在下方明细中查看。</p>"
        )
    out += "</div>"
    every = "".join(_problem_line(item) for item in items)
    out += (
        '<details class="panel"><summary>查看全部校验明细（问题摘要 '
        + str(len(items)) + ' 条）</summary><div class="panel-body">'
        + every + "</div></details>"
    )
    return out


def _review_card(review: dict | None, title: str) -> str:
    if not review:
        return f'<div class="card"><h3>{_e(title)}</h3><p class="muted">未运行。</p></div>'
    ok = review.get("passed")
    chip = (
        '<span class="chip warn">视觉意见: 仅供参考</span>'
        if review.get("advisory")
        else _status_chip("verdict", ok)
    )
    return (
        f'<div class="card"><h3>{_e(title)} {chip}</h3>'
        f'<p class="muted">{_e(review.get("summary"))}</p>'
        f'{_issues(review.get("issues", []), source="review")}'
        "</div>"
    )


def _layout_note(layout: dict) -> str:
    if not layout:
        return ""
    scores = layout.get("scores") or {}
    detail = " / ".join(f"{k}={v}" for k, v in scores.items())
    return f" · 布局引擎 {_e(layout.get('engine'))}" + (f"（{_e(detail)}）" if detail else "")


def _drc_line(item) -> str:
    """KiCad DRC items can be nested; flatten them into readable lines."""
    if not isinstance(item, dict):
        return _e(item) if item not in (None, "") else ""
    severity = str(item.get("severity") or "warning").lower()
    label = SEVERITY_LABELS.get(severity, "警告")
    head = label + " · " + str(item.get("type") or item.get("code") or "DRC")
    if item.get("description"):
        head += "：" + str(item.get("description"))
    children = []
    for child in _arr(item.get("items")):
        if isinstance(child, dict) and child.get("description"):
            children.append("· " + str(child.get("description")))
    if children:
        head += "\n" + "\n".join(children[:5])
    return _e(head)


def _audit_metric_rows(audit: dict, pcb: dict) -> list[tuple[str, str]]:
    board = audit.get("board") or {}
    metrics = audit.get("metrics") or {}
    drc = pcb.get("drc") or {}
    stats = pcb.get("stats") or {}

    width = board.get("width_mm", metrics.get("board_width_mm"))
    height = board.get("height_mm", metrics.get("board_height_mm"))
    size = "—"
    if width is not None and height is not None:
        size = _num(width, "", 1) + " × " + _num(height, " mm", 1)

    layers = board.get("layer_count", board.get("copper_layers", metrics.get("layers")))
    footprints = metrics.get("footprints", pcb.get("footprints"))
    tracks = metrics.get("tracks", stats.get("tracks"))
    nets = metrics.get("nets", pcb.get("nets"))
    drc_errors = metrics.get("drc_errors", drc.get("errors"))
    drc_warnings = metrics.get("drc_warnings")
    unconnected = metrics.get("unconnected", drc.get("unconnected"))

    rows: list[tuple[str, str]] = [
        ("板尺寸", size),
        ("层数", _num(layers, " 层", 0) if layers is not None else "—"),
        ("封装", _num(footprints, "", 0)),
        ("网络", _num(nets, "", 0)),
        ("走线", _num(tracks, "", 0)),
        ("过孔", _num(metrics.get("vias"), "", 0)),
        ("最小线宽", _num(metrics.get("min_track_width_mm"), " mm", 2)),
        ("最小间距", _num(metrics.get("min_clearance_mm"), " mm", 2)),
        ("最小钻孔", _num(metrics.get("min_drill_mm"), " mm", 2)),
        ("DRC 错误", _num(drc_errors, " 条", 0)),
        ("未连通", _num(unconnected, " 处", 0)),
    ]
    optional = [
        ("焊盘", _num(metrics.get("pads"), "", 0), metrics.get("pads")),
        ("走线总长", _num(metrics.get("track_length_mm"), " mm", 1), metrics.get("track_length_mm")),
        ("覆铜面积", _num(metrics.get("copper_area_mm2"), " mm²", 0), metrics.get("copper_area_mm2")),
        ("覆铜区", _num(metrics.get("zones"), " 块", 0), metrics.get("zones")),
        ("边缘间距", _num(board.get("edge_clearance_min_mm"), " mm", 2),
         board.get("edge_clearance_min_mm")),
        ("最小环宽", _num(metrics.get("min_annular_mm"), " mm", 2), metrics.get("min_annular_mm")),
        ("电源线宽下限", _num(metrics.get("power_track_min_width_mm"), " mm", 2),
         metrics.get("power_track_min_width_mm")),
        ("信号线宽下限", _num(metrics.get("signal_track_min_width_mm"), " mm", 2),
         metrics.get("signal_track_min_width_mm")),
        ("最长网络", _num(metrics.get("longest_net_mm"), " mm", 1), metrics.get("longest_net_mm")),
        ("DRC 警告", _num(drc_warnings, " 条", 0), drc_warnings),
    ]
    for label, text, raw in optional:
        if raw is not None:
            rows.append((label, text))
    return rows


def _audit_nets_table(nets) -> str:
    rows = []
    for net in _arr(nets):
        if not isinstance(net, dict):
            continue
        name = net.get("name") or net.get("net") or "—"
        budget = net.get("current_budget_a", net.get("current_estimate_a"))
        budget_text = "—" if budget is None else _num(budget, " A", 2)
        extras = []
        for label, value in (
            ("焊盘", net.get("pads")),
            ("走线", net.get("tracks")),
            ("长度", net.get("length_mm")),
        ):
            if value is not None:
                extras.append(label + " " + _num(value, "" if label != "长度" else " mm", 0 if label != "长度" else 1))
        unconnected = _arr(net.get("unconnected_pads"))
        if unconnected:
            extras.append("未连通 " + str(len(unconnected)))
        sub = " · ".join(extras)
        rows.append(
            "<tr><td><strong>" + _e(name) + "</strong>"
            + ('<div class="muted">' + _e(sub) + "</div>" if sub else "")
            + '</td><td class="num">' + _e(budget_text)
            + '</td><td class="num">' + _e(_num(net.get("min_width_mm"), " mm", 2))
            + '</td><td class="num">' + _e(_num(net.get("recommended_width_mm"), " mm", 2))
            + "</td><td>" + _verdict_chip(net.get("verdict")) + "</td></tr>"
        )
    if not rows:
        return ""
    return (
        "<h3 style=\"margin:20px 0 10px\">电源与关键网络线宽</h3>"
        '<div class="table-wrap"><table><thead><tr>'
        "<th>网络</th><th>电流预算</th><th>最小线宽</th><th>建议线宽</th><th>判定</th>"
        "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
    )


def _evidence_html(evidence) -> str:
    if not evidence:
        return ""
    if isinstance(evidence, dict):
        pairs = list(evidence.items())
    elif isinstance(evidence, list):
        pairs = [("证据", ", ".join(str(v) for v in evidence))]
    else:
        pairs = [("证据", str(evidence))]
    chips = []
    for key, value in pairs[:8]:
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False)
        chips.append("<span>" + _e(str(key)) + " = " + _e(str(value)) + "</span>")
    return '<div class="evidence">' + "".join(chips) + "</div>"


def _findings_html(findings) -> str:
    groups: dict[str, list[dict]] = {}
    for finding in _arr(findings):
        if not isinstance(finding, dict):
            continue
        group = str(finding.get("category") or "other")
        groups.setdefault(group, []).append(finding)
    if not groups:
        return ""
    order = CATEGORY_ORDER + sorted(key for key in groups if key not in CATEGORY_ORDER)
    blocks = []
    for category in order:
        items = groups.get(category) or []
        if not items:
            continue
        label = CATEGORY_LABELS.get(category, category)
        cards = []
        for finding in items:
            sev = str(finding.get("severity") or "info").lower()
            tone = "bad" if sev == "error" else ("warn" if sev == "warning" else "info")
            title = finding.get("title") or finding.get("message") or "审查发现"
            detail = finding.get("detail") or ""
            meta = finding.get("id") or finding.get("code") or ""
            location = finding.get("location") or finding.get("target") or ""
            meta_bits = [bit for bit in (meta, location) if bit]
            cards.append(
                '<div class="finding ' + tone + '">'
                '<div class="finding-head">' + _sev_chip(sev)
                + "<strong>" + _e(title) + "</strong></div>"
                + ('<div class="finding-meta">' + _e(" · ".join(str(bit) for bit in meta_bits)) + "</div>"
                   if meta_bits else "")
                + ('<div class="pissue-detail">' + _e(detail) + "</div>" if detail else "")
                + _evidence_html(finding.get("evidence"))
                + ('<div class="fix-line"><b>处理建议：</b>' + _e(finding.get("fix")) + "</div>"
                   if finding.get("fix") else "")
                + "</div>"
            )
        blocks.append(
            '<div class="finding-group"><h3 style="margin:18px 0 8px">' + _e(label)
            + " · " + str(len(items)) + "</h3>" + "".join(cards) + "</div>"
        )
    return "<h3 style=\"margin:22px 0 4px\">问题与建议</h3>" + "".join(blocks)


def _priority_chip(issue: dict) -> str:
    priority = str(issue.get("priority") or "").upper()
    if priority not in ("P0", "P1", "P2"):
        severity = str(issue.get("severity") or "info").lower()
        priority = "P0" if severity == "error" else ("P1" if severity == "warning" else "P2")
    tone = "bad" if priority == "P0" else ("warn" if priority == "P1" else "info")
    return '<span class="chip ' + tone + '">' + priority + "</span>"


def _checklist_html(review: dict) -> str:
    rows = []
    for item in _arr(review.get("checklist")):
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "na").lower()
        tone = "ok" if status == "pass" else ("bad" if status == "fail" else "info")
        rows.append(
            "<tr><td><strong>" + _e(item.get("name") or "") + "</strong></td>"
            + '<td><span class="chip ' + tone + '">' + _e(status) + "</span></td>"
            + "<td>" + _e(item.get("evidence") or "") + "</td></tr>"
        )
    if not rows:
        return ""
    return (
        '<h4 style="margin:16px 0 6px">审查清单</h4>'
        '<div class="table-wrap"><table><thead><tr>'
        "<th>检查项</th><th>结果</th><th>证据</th></tr></thead><tbody>"
        + "".join(rows) + "</tbody></table></div>"
    )


def _review_block(review: dict) -> str:
    if not isinstance(review, dict):
        return ""
    issues = [item for item in _arr(review.get("issues")) if isinstance(item, dict)]
    if not issues and not review.get("summary"):
        return ""
    order = {"P0": 0, "P1": 1, "P2": 2}
    issues.sort(key=lambda i: order.get(str(i.get("priority") or "").upper(), 3))
    cards = []
    for issue in issues:
        sev = str(issue.get("severity") or "info").lower()
        cards.append(
            '<div class="pissue ' + ("bad" if sev == "error" else ("warn" if sev == "warning" else "info")) + '">'
            '<span class="sevtxt">' + _priority_chip(issue) + _e(SEVERITY_LABELS.get(sev, "提示")) + "</span>"
            '<div><div class="pissue-title">' + _e(issue.get("message") or issue.get("code") or "评审发现")
            + "</div>"
            + ('<div class="pissue-target">' + _e(issue.get("target") or "") + "</div>"
               if issue.get("target") else "")
            + "</div>"
            + _evidence_html(issue.get("evidence"))
            + ('<div class="pissue-detail">影响：' + _e(issue.get("impact")) + "</div>"
               if issue.get("impact") else "")
            + ('<div class="pissue-detail">建议：' + _e(issue.get("fix")) + "</div>"
               if issue.get("fix") else "")
            + "</div>"
        )
    summary = review.get("summary") or "PCB 评审已完成。"
    score = review.get("score")
    score_text = "" if score is None else " · 评分 " + _e(score)
    blocking = '<span class="chip bad">阻断发布</span>' if review.get("blocking") else ""
    return (
        '<details class="panel" open><summary>PCB 独立评审 '
        + _e(review.get("verdict") or "review") + score_text
        + " · " + str(len(issues)) + " 条发现 " + blocking
        + '</summary><div class="panel-body">'
        '<p class="sub">' + _e(summary) + "</p>"
        + _checklist_html(review)
        + ('<h4 style="margin:16px 0 6px">问题与修复建议</h4>' if cards else "")
        + "".join(cards) + "</div></details>"
    )

def _pcb_section(report: dict) -> str:
    pcb = report.get("pcb") or {}
    audit = _audit_of(report)
    review = report.get("pcb_review") or {}
    gate = report.get("gate") or {}

    if gate.get("pcb_blocked") and gate.get("schematic_clean") is False:
        blocked_reason = gate.get("pcb_blocked_reason") or gate.get("reason") or ""
        return (
            "<h2>PCB 阶段</h2>"
            '<div class="card"><p class="ok-note">PCB 未开始（等待原理图零错误）。</p>'
            + ('<p class="sub">' + _e(blocked_reason) + "</p>" if blocked_reason else "")
            + "</div>"
        )

    if not audit:
        return _pcb_legacy(report)

    board = audit.get("board") or {}
    summary = audit.get("summary") or {}
    verdict = str(summary.get("verdict") or "").lower()
    tone = {"pass": "ok", "needs_work": "warn", "fail": "bad"}.get(verdict, "warn")
    score = summary.get("score")
    failure = summary.get("failure_count")
    warning = summary.get("warning_count")
    findings_total = summary.get("finding_count")

    chips = []
    width = board.get("width_mm")
    height = board.get("height_mm")
    if width is not None and height is not None:
        chips.append('<span class="chip">板 ' + _e(_num(width, "", 1)) + " × "
                     + _e(_num(height, " mm", 1)) + "</span>")
    layers = board.get("layer_count") or board.get("copper_layers")
    if layers:
        chips.append('<span class="chip">' + _e(_num(layers, " 层", 0)) + "</span>")
    if failure is not None:
        chips.append('<span class="chip bad">错误 ' + _e(failure) + "</span>")
    if warning:
        chips.append('<span class="chip warn">警告 ' + _e(warning) + "</span>")
    if not failure and not warning and findings_total is not None:
        chips.append('<span class="chip ok">' + _e(findings_total) + " 条审查结论</span>")

    counts = []
    if failure is not None:
        counts.append("错误 " + str(failure))
    if warning is not None:
        counts.append("警告 " + str(warning))
    if findings_total is not None:
        counts.append("结论 " + str(findings_total))

    metric_cells = []
    for label, value in _audit_metric_rows(audit, pcb):
        metric_cells.append(
            '<div class="metric"><div class="metric-k">' + _e(label)
            + '</div><div class="metric-v">' + _e(value) + "</div></div>"
        )

    strengths = [str(item) for item in _arr(audit.get("strengths")) if item]
    strengths_html = ""
    if strengths:
        strengths_html = (
            '<h3 style="margin:22px 0 8px">设计优点</h3>'
            '<ul class="strengths">' + "".join("<li>" + _e(item) + "</li>" for item in strengths)
            + "</ul>"
        )

    coverage = audit.get("coverage")
    coverage_html = ""
    if isinstance(coverage, dict) and coverage:
        chips = "".join(
            '<span class="chip">' + _e(str(key)) + "：" + _e(str(value)) + "</span>"
            for key, value in list(coverage.items())[:12]
        )
        coverage_html = '<div class="row" style="margin-top:12px">' + chips + "</div>"

    intent_failures = [str(item) for item in _arr(gate.get("intent_failures")) if item]
    intent_html = ""
    if intent_failures:
        intent_html = (
            '<div class="card" style="margin-top:14px">'
            '<h3 style="margin:0 0 8px">布局/布线意图未满足</h3>'
            '<p class="sub">模型给出的约束无法在保持 DRC 合法的前提下全部满足；'
            '下面这些条目已回退到代码默认布局，不影响其余结果。</p>'
            '<ul class="strengths">'
            + "".join("<li>" + _e(item) + "</li>" for item in intent_failures)
            + "</ul></div>"
        )

    score_text = "—" if score is None else _e(_num(score, "", 0))
    return (
        "<h2>PCB 深度审查</h2>"
        '<div class="card">'
        '<div class="review-head"><div>'
        '<div class="row">' + _verdict_chip(verdict) + "".join(chips) + "</div>"
        '<h3 style="margin:12px 0 4px">' + _e(summary.get("headline") or "PCB 审查结果") + "</h3>"
        '<p class="sub">' + _e(" · ".join(counts) or "审查已完成") + "</p>"
        "</div>"
        '<div style="text-align:right"><div class="score ' + tone + '">'
        '<span class="score-value">' + score_text + '</span><span class="score-unit">/ 100</span>'
        '</div><div class="score-caption">设计评分</div></div>'
        "</div>"
        '<div class="metric-grid">' + "".join(metric_cells) + "</div>"
        + coverage_html
        + intent_html
        + _audit_nets_table(audit.get("nets"))
        + _findings_html(audit.get("findings"))
        + strengths_html
        + _review_block(review)
        + "</div>"
    )


def _pcb_legacy(report: dict) -> str:
    pcb = report.get("pcb") or {}
    if not pcb or not pcb.get("built"):
        return ""
    stats = pcb.get("stats") or {}
    drc = pcb.get("drc") or {}
    bad = (drc.get("errors") or 0) > 0
    items = [item for item in _arr(drc.get("items"))[:40]]
    rows = "".join(
        '<div class="issue ' + ("bad" if str(item.get("severity")) == "error" else "warn") + '">'
        '<span class="mono">' + _e(str(item.get("severity") or "warning")) + "</span> "
        "<strong>" + _e(str(item.get("type") or "DRC")) + "</strong> "
        + _e(str(item.get("description") or "")) + "</div>"
        for item in items if isinstance(item, dict)
    )
    drc_details = ""
    if items:
        drc_details = (
            '<details class="panel"><summary>DRC 明细（' + str(len(items))
            + ' 条）</summary><div class="panel-body"><pre class="logbox">'
            + _e("\n".join(_drc_line(item) for item in items))
            + "</pre></div></details>"
        )
    return (
        "<h2>PCB 阶段</h2>"
        '<div class="card">'
        '<div class="row">'
        '<span class="chip">封装 ' + _e(pcb.get("footprints", 0)) + "</span>"
        '<span class="chip">网络 ' + _e(pcb.get("nets", 0)) + "</span>"
        '<span class="chip">走线 ' + _e(stats.get("tracks", 0)) + "</span>"
        '<span class="chip ' + ("bad" if bad else "ok") + '">DRC 违规 ' + _e(drc.get("violations", 0)) + "</span>"
        '<span class="chip ' + ("bad" if bad else "ok") + '">未连通 ' + _e(drc.get("unconnected", 0)) + "</span>"
        '<a href="pcb.kicad_pcb">下载 .kicad_pcb</a>'
        "</div>"
        '<div class="grid" style="margin-top:16px">'
        + ("" if gate.get("pcb_hidden") else '<figure><img src="pcb/pcb3d.png" alt="PCB 3D 预览"><figcaption>PCB 三维预览</figcaption></figure>')
        + ("" if gate.get("pcb_hidden") else '<figure><img src="pcb/pcb.png" alt="PCB 布线预览"><figcaption>PCB 布线俯视</figcaption></figure>')
        + "</div>"
        + drc_details
        + _review_block(report.get("pcb_review") or {})
        + "</div>"
    )


def render_preview(report: dict, svg_text: str = "") -> str:
    spec = report.get("spec") or {}
    plan = report.get("plan") or {}
    plan_review = report.get("plan_review") or {}
    analysis = report.get("analysis") or {}
    ir = report.get("ir") or {}
    components = ir.get("components") or []
    nets = ir.get("nets") or []
    diagnostics = report.get("diagnostics") or []
    erc = report.get("erc") or {}
    erc_results = erc.get("results") if isinstance(erc, dict) else None
    llm_calls = report.get("llm_calls")
    if isinstance(llm_calls, list):
        llm_calls = len(llm_calls)
    elapsed = report.get("seconds")
    files = report.get("files") or {}
    gate = report.get("gate") or {}
    status = str(report.get("status") or "").lower()
    status_label = {
        "pass": "通过", "warning": "有待关注", "fail": "未通过",
        "needs_work": "待完善", "incomplete": "未完成",
    }.get(status, status or "已完成")
    status_tone = {"pass": "ok", "warning": "warn", "fail": "bad",
                   "needs_work": "warn", "incomplete": "info"}.get(status, "info")

    header_meta = " · ".join(
        part for part in (
            report.get("run_id"),
            report.get("mode") if report.get("mode") else None,
            report.get("model") if report.get("model") else None,
        ) if part
    )

    chip_bits = []
    if components:
        chip_bits.append('<span class="chip">元件 ' + _e(len(components)) + "</span>")
    if nets:
        chip_bits.append('<span class="chip">网络 ' + _e(len(nets)) + "</span>")
    if llm_calls:
        chip_bits.append('<span class="chip">LLM 调用 ' + _e(llm_calls) + "</span>")
    if elapsed:
        chip_bits.append('<span class="chip">耗时 ' + _e(_num(elapsed, " s", 1)) + "</span>")
    if report.get("strict"):
        chip_bits.append('<span class="chip info">严格模式</span>')

    spec_rows = []
    spec_labels = [
        ("title", "主题"), ("summary", "概述"), ("purpose", "用途"),
        ("power", "供电"), ("interfaces", "接口"), ("size", "尺寸"),
        ("notes", "备注"),
    ]
    for key, label in spec_labels:
        value = spec.get(key)
        if value:
            spec_rows.append("<tr><th>" + label + "</th><td>" + _e(value) + "</td></tr>")
    constraints = spec.get("constraints") or report.get("constraints") or []
    if constraints:
        spec_rows.append(
            "<tr><th>约束</th><td>" + "".join("<div>· " + _e(item) + "</div>" for item in constraints[:12])
            + "</td></tr>"
        )
    spec_html = (
        '<div class="table-wrap"><table><tbody>' + "".join(spec_rows) + "</tbody></table></div>"
        if spec_rows else '<p class="muted">本报告未记录设计规格。</p>'
    )

    ir_json = json.dumps(ir, ensure_ascii=False, indent=2) if ir else ""
    ir_block = (
        '<details class="panel"><summary>查看设计中间表示（IR JSON）</summary>'
        '<div class="panel-body"><pre class="logbox">' + _e(ir_json) + "</pre></div></details>"
        if ir_json else ""
    )

    files_rows = []
    for name, entry in (files.items() if isinstance(files, dict) else []):
        href = entry.get("href") if isinstance(entry, dict) else str(entry)
        note = entry.get("description") if isinstance(entry, dict) else ""
        files_rows.append("<li><a href='" + _e(href) + "'>" + _e(name) + "</a>"
                          + (' <span class="muted">' + _e(note) + "</span>" if note else "")
                          + "</li>")
    files_html = ("<ul class='files'>" + "".join(files_rows) + "</ul>"
                  if files_rows else '<p class="muted">未记录产物文件。</p>')

    pcb_html = _pcb_section(report)

    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>neoboard 运行报告 · " + _e(report.get("run_id") or "") + "</title>"
        "<style>" + CSS + "</style></head><body><div class='wrap'>"
        "<header>"
        "<div><h1>" + _e(spec.get("title") or "KiCad-PCB-Agent 运行报告") + "</h1>"
        + ('<p class="meta">' + _e(header_meta) + "</p>" if header_meta else "")
        + '<p class="meta">' + _layout_note(report.get("layout") or {}) + "</p>"
        + '</div><div class="status">'
        '<span class="chip ' + status_tone + '">' + _e(status_label) + "</span>"
        + ('<span class="chip ' + (
            "bad" if gate.get("pcb_hidden") else ("warn" if gate.get("pcb_blocked") else "ok")
        ) + '">' + (
            "PCB 未通过（板图已隐藏）" if gate.get("pcb_hidden")
            else ("PCB 已阻断" if gate.get("pcb_blocked") else "PCB 已生成")
        ) + "</span>"
           if gate else "")
        + "</div></header>"
        + _gate_hero(report)
        + _pipeline_row(report.get("pipeline"))
        + ('<div class="row" style="margin:8px 0 0">' + "".join(chip_bits) + "</div>"
           if chip_bits else "")
        + ("<blockquote class='prompt'>" + _e(report.get("prompt") or "") + "</blockquote>"
           if report.get("prompt") else "")
        + "<h2>本次要点</h2>"
        + _key_points(report)
        + "<h2>返工与校验历程</h2>"
        + _repair_timeline(report.get("repairs"))
        + "<h2>问题摘要</h2>" + _problem_card(report)
        + "<h2>原理图</h2>"
        + ('<div class="sch">' + svg_text + "</div>" if svg_text else
           '<p class="muted">本次运行未生成原理图预览。</p>')
        + pcb_html
        + "<h2>设计规格</h2><div class='card'>" + spec_html + "</div>"
        + _plan_section(plan, plan_review)
        + _analysis_section(analysis, diagnostics)
        + "<h2>元件与网络</h2>"
        + "<div class='grid'>"
        + "<div class='card'><h3 style='margin-top:0'>元件 " + _e(len(components)) + "</h3>"
        + _component_table(components) + "</div>"
        + "<div class='card'><h3 style='margin-top:0'>网络 " + _e(len(nets)) + "</h3>"
        + _net_table(nets) + "</div></div>"
        + "<h2>确定性校验与 ERC</h2>"
        + '<div class="card">' + _issues(diagnostics[:5], source="diagnostics")
        + ('<p class="muted">其余 ' + _e(len(diagnostics) - 5) + ' 条确定性校验问题见下方明细。</p>'
           if len(diagnostics) > 5 else "") + "</div>"
        + ('<details class="panel"><summary>其余确定性校验明细（' + _e(len(diagnostics) - 5) + ' 条）</summary><div class="panel-body">'
           + _issues(diagnostics[5:], source="diagnostics") + "</div></details>"
           if len(diagnostics) > 5 else "")
        + ('<details class="panel"><summary>ERC 明细（' + _e(len(erc_results or []))
           + ' 条）</summary><div class="panel-body">'
           + _issues(erc_results or [], source="erc") + "</div></details>"
           if erc_results else '<div class="card"><p class="ok-note">ERC 未记录问题。</p></div>')
        + "<h2>两轮独立审查</h2><div class='grid'>"
        + _review_card(report.get("analysis_review"), "独立分析")
        + _review_card(report.get("schematic_review"), "原理图审查")
        + "</div>"
        + "<h2>产物</h2><div class='card'>" + files_html + ir_block + "</div>"
        + "<footer>由 neoboard 生成 · 离线可读单文件报告</footer>"
        + "</div></body></html>"
    )


def render_index(root: Path) -> Path:
    manifests = []
    for path in sorted(Path(root).glob("*/manifest.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        data["_dir"] = path.parent.name
        manifests.append(data)
    manifests.sort(key=lambda m: m.get("created", ""), reverse=True)

    rows = []
    for m in manifests:
        status = m.get("status", "")
        cls = "ok" if status == "pass" else "err"
        rows.append(
            f"<tr><td><a href='{_e(m['_dir'])}/preview.html'>{_e(m.get('spec', {}).get('title') or m['_dir'])}</a>"
            f"<div class='muted mono' style='font-size:11px'>{_e(m['_dir'])}</div></td>"
            f"<td>{_e(m.get('prompt', ''))[:90]}</td>"
            f"<td><span class='chip {cls}'>{_e(status)}</span></td>"
            f"<td class='muted'>{_e(m.get('created', ''))}</td></tr>"
        )
    body = "".join(rows) or "<tr><td colspan=4 class='muted'>还没有运行记录</td></tr>"
    page = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>KiCad-PCB-Agent · 运行记录</title><style>{CSS}</style></head><body><div class="wrap">
<h1>neoboard 运行记录</h1>
<div class="sub">自然语言 → 电路 IR → KiCad 原理图 · 双轮独立审查</div>
<div class="card" style="margin-top:18px"><table>
<tr><th>设计</th><th>自然语言输入</th><th>状态</th><th>时间</th></tr>{body}
</table></div></div></body></html>"""
    path = Path(root) / "index.html"
    path.write_text(page, encoding="utf-8")
    return path



def _analysis_section(analysis: dict | None, diagnostics: list[dict]) -> str:
    if not analysis:
        return ""
    rails = today = ""
    rails = "".join(
        f"<li>{_e(str(r.get('net', r))) if isinstance(r, dict) else _e(str(r))}</li>"
        for r in (analysis.get("power_rails") or [])
    ) or '<li class="muted">无</li>'
    sev = analysis.get("by_severity") or {}
    bom = analysis.get("bom_lock") or {}
    rows = [
        ("findings", analysis.get("total_findings")),
        ("severity", sev),
        ("trust", analysis.get("trust_level")),
        ("provenance", f"{analysis.get('provenance_pct')}%"),
        ("components / nets / wires", f"{analysis.get('components')} / {analysis.get('nets')} / {analysis.get('wires')}"),
        ("BOM lock", f"{bom.get('locked_pct', bom.get('mpn_pct', '?'))}%"),
        ("几何连通问题", analysis.get("connectivity_issues")),
    ]
    table = "".join(
        f"<tr><th>{_e(str(k))}</th><td>{_e(str(v))}</td></tr>" for k, v in rows
    )
    return f"""<h2>独立分析（kicad-happy）</h2>
<div class="grid">
  <div class="card"><table>{table}</table></div>
  <div class="card"><h3 style="margin-top:0">电源轨</h3><ul>{rails}</ul>
  <p class="muted">这些 finding 默认只做报告，不参与判定；加 --strict-analyzer 才会把短路/单脚网/无源驱动升级为 error。</p></div>
</div>
<div class="card"><details><summary>分析器 finding ({len(diagnostics)})</summary>{_issues(diagnostics, source='analyzer')}</details></div>
"""


def _plan_section(plan: dict | None, plan_review: dict | None) -> str:
    if not plan:
        return ""
    blocks = "".join(
        "<tr><th>{}</th><td>{}<div class='muted'>{}</div></td></tr>".format(
            _e(block.get("name", "")),
            _e(block.get("purpose", "")),
            _e("、".join(block.get("refs", []) or [])),
        )
        for block in plan.get("blocks", [])
    )
    parts = "".join(
        f"<li><b>{_e(part.get('ref', ''))}</b> = {_e(part.get('lib_id', ''))} "
        f"<span class='muted'>{_e(part.get('value', ''))} {_e(part.get('role', ''))}</span></li>"
        for part in plan.get("parts", [])
    )
    lists = []
    for key, title in (
        ("assumptions", "假设"),
        ("risks", "风险"),
        ("acceptance", "验收检查"),
        ("interfaces", "对外接口"),
        ("rails", "电源轨"),
    ):
        values = plan.get(key) or []
        if values:
            items = "".join(f"<li>{_e(v)}</li>" for v in values)
            lists.append(f"<div class='card'><h3 style='margin-top:0'>{title}</h3><ul>{items}</ul></div>")
    verdict = ""
    if plan_review:
        ok = plan_review.get("passed")
        verdict = (
            f"<p>计划评审：<b>{'通过' if ok else '有意见'}</b> · "
            f"{_e(plan_review.get('summary', ''))}</p>"
        )
        issues = plan_review.get("issues") or []
        if issues:
            verdict += "<ul>" + "".join(
                f"<li>[{_e(i.get('severity', ''))}] {_e(i.get('message', ''))}</li>"
                for i in issues
                if isinstance(i, dict)
            ) + "</ul>"
    return f"""
<h2>构建计划（plan mode）</h2>
<div class='card'>{verdict}
<details open><summary>{_e(plan.get('summary', ''))}</summary>
<table>{blocks}</table>
<h3>计划元件</h3><ul>{parts}</ul>
</details></div>
<div class='grid'>{''.join(lists)}</div>
"""

