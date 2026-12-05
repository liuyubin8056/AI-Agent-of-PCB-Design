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
:root { --bg:#0f1115; --card:#171a21; --line:#272b35; --text:#e6e8ee;
        --dim:#9aa2b1; --ok:#3fb950; --warn:#d29922; --err:#f85149; --accent:#58a6ff; }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--text);
       font:14px/1.55 "Segoe UI","Microsoft YaHei",system-ui,sans-serif; }
.wrap { max-width:1180px; margin:0 auto; padding:28px 22px 60px; }
h1 { font-size:21px; margin:0 0 6px; }
h2 { font-size:15px; margin:26px 0 10px; color:var(--dim);
     text-transform:uppercase; letter-spacing:.08em; }
.sub { color:var(--dim); font-size:13px; }
.prompt { background:var(--card); border:1px solid var(--line); border-left:3px solid var(--accent);
          padding:12px 16px; border-radius:6px; margin:16px 0 22px; font-size:15px; }
.row { display:flex; gap:12px; flex-wrap:wrap; }
.chip { display:inline-flex; align-items:center; gap:6px; padding:4px 10px;
        border:1px solid var(--line); border-radius:999px; font-size:12px; background:var(--card); }
.chip.ok { border-color:#1f6f36; color:var(--ok); }
.chip.err { border-color:#7d2b2b; color:var(--err); }
.chip.warn { border-color:#7a5b17; color:var(--warn); }
.card { background:var(--card); border:1px solid var(--line); border-radius:8px; padding:16px 18px; }
.grid { display:grid; grid-template-columns:1fr 1fr; gap:14px; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th,td { text-align:left; padding:6px 8px; border-bottom:1px solid var(--line); vertical-align:top; }
th { color:var(--dim); font-weight:600; }
code, .mono { font-family:ui-monospace,Consolas,"Cascadia Mono",monospace; font-size:12.5px; }
.pin { display:inline-block; background:#20242e; border:1px solid #2d3340; border-radius:4px;
       padding:1px 6px; margin:1px 3px 1px 0; font-family:ui-monospace,Consolas,monospace; font-size:12px; }
.issue { padding:8px 12px; border-left:3px solid var(--err); background:#1d1417; border-radius:4px; margin:6px 0; }
.issue.warn { border-left-color:var(--warn); background:#1e1a12; }
.issue .meta { color:var(--dim); font-size:12px; }
.sch { background:#fdfcf8; border:1px solid var(--line); border-radius:8px; padding:6px; overflow:auto; }
.sch svg { width:100%; height:auto; display:block; }
a { color:var(--accent); }
.muted { color:var(--dim); }
details { margin-top:10px; }
summary { cursor:pointer; color:var(--dim); }
pre { background:#0b0d11; border:1px solid var(--line); border-radius:6px; padding:12px;
      overflow:auto; max-height:420px; }
ul.files { list-style:none; padding:0; margin:6px 0; }
ul.files li { padding:3px 0; }
.badge { font-size:11px; padding:2px 8px; border-radius:999px; border:1px solid var(--line); }
"""


def _e(value) -> str:
    return html.escape(str(value if value is not None else ""))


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
        pins = "".join(f'<span class="pin">{_e(p)}</span>' for p in net.get("pins", []))
        cls = net.get("class", "signal")
        cls_chip = '<span class="badge">power</span>' if cls == "power" else '<span class="badge">signal</span>'
        rows.append(
            f"<tr><td><strong>{_e(net.get('name'))}</strong><br>{cls_chip}</td><td>{pins}</td></tr>"
        )
    return "<table><tr><th>网络</th><th>引脚</th></tr>" + "".join(rows) + "</table>"


def _component_table(components: list[dict]) -> str:
    rows = []
    for comp in components:
        rows.append(
            "<tr>"
            f"<td class='mono'>{_e(comp.get('ref'))}</td>"
            f"<td class='mono'>{_e(comp.get('lib_id'))}</td>"
            f"<td>{_e(comp.get('value'))}</td>"
            f"<td class='muted'>{_e(comp.get('block') or '')}</td>"
            "</tr>"
        )
    return (
        "<table><tr><th>Ref</th><th>lib_id</th><th>Value</th><th>Block</th></tr>"
        + "".join(rows)
        + "</table>"
    )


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


def _pcb_section(pcb: dict | None) -> str:
    if not pcb or not pcb.get("built"):
        return ""
    drc = pcb.get("drc") or {}
    stats = pcb.get("stats") or {}
    bad = (drc.get("errors") or 0) > 0
    rows = "".join(
        f'<div class="issue">'
        f'<span class="mono">{_e(str(item.get("severity", "warning")))}</span> '
        f'<strong>{_e(str(item.get("type", "DRC")))}</strong> '
        f'{_e(str(item.get("description", "")))}'
        f"</div>"
        for item in (drc.get("items") or [])[:12]
    )
    return f"""<h2>PCB 阶段</h2>
<div class="card">
  <div class="row">
    <span class="chip">封装 {pcb.get('footprints', 0)}</span>
    <span class="chip">网络 {pcb.get('nets', 0)}</span>
    <span class="chip">走线 {stats.get('tracks', 0)}</span>
    <span class="chip {'err' if bad else 'ok'}">DRC 违规 {drc.get('violations', 0)}</span>
    <span class="chip {'err' if bad else 'ok'}">未连通 {drc.get('unconnected', 0)}</span>
    <a href="pcb.kicad_pcb">下载 .kicad_pcb（与本原理图同一目录）</a>
  </div>
  <div class="grid" style="margin-top:10px">
    <div><img src="pcb/pcb3d.png" alt="PCB 3D" style="width:100%;border-radius:8px"></div>
    <div><img src="pcb/pcb.png" alt="PCB 布线" style="width:100%;border-radius:8px"></div>
  </div>
  {rows}
</div>

"""


def _problem_card(report: dict) -> str:
    items = report.get("problem_summary")
    if not items:
        pool = (
            list(report.get("diagnostics") or [])
            + list(report.get("erc") or [])
            + list(report.get("geom") or [])
            + list(report.get("verify") or [])
        )
        items = summarize_problems(pool, limit=8)
    if not items:
        return '<div class="card"><p class="ok-note">未发现需要处理的问题。</p></div>'
    rows = []
    for item in items:
        cls = "issue" if item.get("severity") == "error" else "issue warn"
        rows.append(
            f'<div class="{cls}"><span class="mono">{_e(item.get("severity_zh"))}</span> '
            f'<strong>{_e(item.get("title"))}</strong>'
            + (f' <span class="muted">{_e(item.get("target"))}</span>' if item.get("target") else "")
            + f'<div>{_e(item.get("detail"))}</div>'
            + (f'<div class="meta">建议: {_e(item.get("fix"))}</div>')
            + "</div>"
        )
    return '<div class="card">' + "".join(rows) + "</div>"


def render_preview(report: dict, svg_text: str = "") -> str:
    spec = report.get("spec", {})
    ir = report.get("ir", {})
    diagnostics = report.get("diagnostics", [])
    erc = report.get("erc", [])
    plan = report.get("plan")
    plan_review = report.get("plan_review")
    review1 = report.get("review1")
    review2 = report.get("review2")
    analysis = report.get("analysis")
    analyzer_diags = report.get("analyzer_diagnostics") or []
    status = report.get("status", "")
    stats = report.get("stats", {})
    artifacts = report.get("artifacts", {})
    layout = report.get("layout") or {}

    errors = [d for d in diagnostics if d.get("severity") == "error"]
    erc_errors = [d for d in erc if d.get("severity") == "error"]
    r1_ok = review1.get("passed") if review1 else None
    r2_ok = review2.get("passed") if review2 else None
    overall_ok = status == "pass"

    files = "".join(
        f'<li><a href="{_e(name)}">{_e(name)}</a></li>'
        for name in artifacts.values()
        if name
    )

    spec_rows = "".join(
        f"<tr><th>{_e(k)}</th><td>{_e('、'.join(v) if isinstance(v, list) else v)}</td></tr>"
        for k, v in spec.items()
    )

    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(spec.get('title') or report.get('run_id'))} · nl2board</title>
<style>{CSS}</style></head><body><div class="wrap">
<div class="row" style="justify-content:space-between;align-items:flex-start">
  <div><h1>{_e(spec.get('title') or '未命名电路')}</h1>
  <div class="sub">run {_e(report.get('run_id'))} · 模式 {_e(report.get('mode'))} · 模型 {_e(report.get('model'))}
  {_layout_note(layout)}</div></div>
  <span class="chip {'ok' if overall_ok else 'err'}">总体: {'通过' if overall_ok else '未通过'}</span>
</div>
<div class="prompt">“{_e(report.get('prompt'))}”</div>
<div class="row">
  {_status_chip('确定性校验', not errors)}
  {_status_chip('ERC', not erc_errors)}
  {_status_chip('网表审查', r1_ok)}
  {_status_chip('视觉审查', r2_ok)}
  {_status_chip('独立分析', not [d for d in analyzer_diags if d.get('severity') == 'error'])}
  <span class="chip">元件 {stats.get('components', 0)}</span>
  <span class="chip">网络 {stats.get('nets', 0)}</span>
  <span class="chip">LLM 调用 {stats.get('llm_calls', 0)}</span>
  <span class="chip">耗时 {stats.get('elapsed_s', 0)}s</span>
</div>

<h2>问题摘要</h2>
{_problem_card(report)}

<h2>原理图</h2>
<div class="sch">{svg_text or '<p class="muted" style="padding:20px">尚无渲染图</p>'}</div>

{_pcb_section(report.get('pcb'))}

<h2>设计规格</h2>
<div class="grid">
  <div class="card"><table>{spec_rows}</table></div>
  <div class="card">
    <h3 style="margin-top:0">约束</h3>
    <ul>{''.join(f'<li>{_e(c)}</li>' for c in spec.get('constraints', [])) or '<li class="muted">无</li>'}</ul>
  </div>
</div>

{_plan_section(plan, plan_review)}

{_analysis_section(analysis, analyzer_diags)}

<h2>元件与网络</h2>
<div class="grid">
  <div class="card">{_component_table(ir.get('components', []))}</div>
  <div class="card">{_net_table(ir.get('nets', []))}</div>
</div>

<h2>确定性校验与 ERC</h2>
<div class="card">{_issues(diagnostics, source='validate')}
<details><summary>KiCad ERC 原始条目 ({len(erc)})</summary>{_issues(erc, source='erc')}</details></div>

<h2>两轮独立审查</h2>
<div class="grid">
  {_review_card(review1, '第一轮 · 网表字段审查')}
  {_review_card(review2, '第二轮 · 原理图视觉建议（非门禁）')}
</div>

<h2>产物</h2>
<div class="grid">
  <div class="card"><ul class="files">{files}</ul></div>
  <div class="card"><h3 style="margin-top:0">原始 IR</h3>
    <details><summary>展开 JSON</summary><pre>{_e(json.dumps(ir, ensure_ascii=False, indent=2))}</pre></details>
  </div>
</div>
<p class="sub" style="margin-top:28px">由 nl2board 生成 · 原理图为确定性代码产物，非 LLM 直接输出的文件文本。</p>
</div></body></html>"""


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
<title>nl2board · 运行记录</title><style>{CSS}</style></head><body><div class="wrap">
<h1>nl2board 运行记录</h1>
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

