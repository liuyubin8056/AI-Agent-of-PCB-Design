"""End-to-end pipeline: natural language -> IR -> KiCad schematic -> reviews."""

from __future__ import annotations

import json
import shutil
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import html as html_mod
from .config import RUNS_DIR, find_kicad_cli, find_kicad_libs, llm_config
from .elk_emit import emit_elk
from .emitter import SchematicEmitter
from .geom_metrics import metrics as geom_metrics, score as geom_score, series_alignment
from .geom_audit import audit_schematic
from .diagnostics_i18n import localize_review, summarize as summarize_problems
from .kicadlib import SymbolLibrary
from .llm import LLMClient, LLMConfig, LLMError
from .prompts import (
    blocks_text,
    build_catalog,
    design_messages,
    missing_named_parts,
    modify_messages,
    repair_messages,
)
from .render import KicadError, KicadTools, pdf_to_png
from .planner import Plan, PlanError, PlanReview, generate_plan, review_plan
from .review import ReviewResult, review_netlist, review_visual
from .runstore import RunStore, new_run_id
from .schema import Design, IR, Net, SchemaError
from .verify import check_netlist
from . import external
from .validate import Diagnostic, erc_to_diagnostics, errors_of, format_diagnostics, validate

#: Optional sink for progress lines (the web app streams these to the browser).
LOGGER: Callable[[str], None] | None = None
EVENT_SINK: Callable[[dict], None] | None = None


def _event(kind: str, title: str, **detail) -> None:
    """Publish one agent-trace event (stage / thought / llm / tool / review)."""
    sink = EVENT_SINK
    if sink is None:
        return
    payload = {"kind": kind, "title": title}
    payload.update(detail)
    try:
        sink(payload)
    except Exception:  # a broken sink must never kill a run
        pass


def _emit_payload(payload: dict) -> None:
    """Adapt the LLM client's single-dict callback to ``_event``."""
    data = dict(payload)
    kind = data.pop("kind", "info")
    title = data.pop("title", "")
    _event(kind, title, **data)


@dataclass
class Options:
    mode: str = "block"  # "block" uses the reusable block hints, "free" does not
    review: bool = True
    max_repairs: int = 2
    fresh: bool = False
    model: str | None = None
    run_id: str | None = None
    #: Start from an existing design and apply ``instruction`` instead of
    #: generating from scratch (used by the web UI's "modify" box).
    seed_design: dict | None = None
    instruction: str | None = None
    parent_run: str | None = None
    #: Ask for a reviewed build plan before the netlist (plan-mode stage).
    plan: bool = True
    #: ERC / rendering backend: "auto" prefers KiCAD-MCP-Server, "cli" is
    #: kicad-cli only, "mcp" refuses to fall back silently.
    backend: str = "auto"
    #: Also build a PCB (footprints + placement + routing + DRC).
    pcb: bool = False
    #: Re-ask the model when the drawing has geometry errors (out of page,
    #: overlapping symbols, stacked labels) instead of silently publishing it.
    regenerate_on_geom: bool = True
    #: Run the vendored kicad-happy analyzer for a second, deterministic opinion.
    analyzer: bool = True
    #: Promote the analyzer's high-value rules (short / single-pin / passive
    #: drive) into the pass/fail decision instead of only reporting them.
    strict_analyzer: bool = False
    #: Layout engine: "classic" (greedy placer), "elk" (layered ELK) or "auto"
    #: (emit both, keep the one with the lower geometry score).
    layout: str = "auto"
    session_id: str | None = None
    session_context: str = ""
    reference_files: list[dict] = field(default_factory=list)


def _soften_plan_review(review: PlanReview) -> PlanReview:
    """Turn a failed/unavailable plan review into advisory notes.

    The plan reviewer is a second opinion on the *plan*, not a gate on the
    electrical result: the schematic still has to pass ERC, netlist round-trip
    and both later reviews.  When the reviewer model times out or keeps
    returning empty content, blocking the whole run for it wastes the work
    that was already done, so demote its findings to warnings.
    """
    issues: list[dict] = []
    for issue in review.issues:
        item = dict(issue)
        item["severity"] = "warning"
        issues.append(item)
    if not issues:
        issues.append(
            {
                "code": "P108",
                "severity": "warning",
                "target": "plan review",
                "message": "计划评审模型未返回可用结果，本次跳过评审。",
                "fix": "需要时可稍后重跑以补上计划评审。",
            }
        )
    return PlanReview(
        verdict="pass",
        summary=review.summary or "plan review kept as advisory notes",
        issues=issues,
    )


def _final_status(
    *,
    deterministic_failed: bool,
    gated_analyzer: bool,
    reviews_enabled: bool,
    review1: ReviewResult | None,
    review2: ReviewResult | None,
) -> str:
    if deterministic_failed or gated_analyzer:
        return "fail"
    if reviews_enabled and (review1 is None or review2 is None):
        return "incomplete"
    if review1 is not None and not review1.passed:
        return "fail"
    if review2 is not None and (
        review2.verdict != "pass"
        or any(issue.get("severity") == "warning" for issue in review2.issues)
    ):
        return "warning"
    return "pass"


def _with_session_context(prompt: str, options: Options) -> str:
    sections = [prompt]
    if options.session_context.strip():
        sections.append(
            "SESSION CONTEXT (user-provided background):\n" + options.session_context.strip()
        )
    for reference in options.reference_files:
        name = str(reference.get("name") or "reference")
        content = str(reference.get("content") or "")
        sections.append(
            f"REFERENCE FILE {name!r} (user-provided background):\n"
            f"<reference>\n{content}\n</reference>"
        )
    return "\n\n".join(sections)


class PipelineError(RuntimeError):
    pass


def _layout_score(path, design, libs) -> float:
    """Geometry score plus a penalty for series nets drawn as detours."""
    base = geom_score(geom_metrics(path))
    try:
        aligned, total = series_alignment(path, design, libs)
    except Exception:
        return base
    return round(base + 25 * (total - aligned), 1)


#: engine name -> (extra ELK options, dock connectors)
_ENGINE_OPTIONS: dict[str, tuple[dict | None, bool]] = {
    "elk": (None, False),
    "elk-flat": ({"elk.layered.considerModelOrder.strategy": "NONE"}, False),
    "elk-dock": (None, True),
    "elk-ports": ({"elk.portConstraints": "FIXED_ORDER"}, False),
}


def _emit_with(design, libs, emitter, engine: str, schematic: Path):
    """Emit the design with one engine into ``schematic``."""
    if engine in _ENGINE_OPTIONS:
        opts, dock = _ENGINE_OPTIONS[engine]
        return emit_elk(design, libs, schematic, elk_options=opts, dock_connectors=dock)
    return emitter.emit(design.spec, design.ir, schematic)


def _candidate_score(path: Path, design, libs, tools, workdir: Path) -> tuple[float, int]:
    """Score a candidate, but never let an electrically wrong one win.

    Geometry metrics cannot see a shorted net, so every candidate is checked
    against the netlist it produces; a mismatch pushes it behind everything
    that is wired correctly.
    """
    from .verify import check_netlist

    score = _layout_score(path, design, libs)
    try:
        net = workdir / f"{path.stem}.net"
        tools.export_netlist(path, net)
        bad = len(check_netlist(design.ir, libs, net))
    except Exception:
        return score + 10000.0, -1
    if bad:
        return score + 10000.0 * (1 + bad), bad
    return score, 0


def _emit_best(design, libs, emitter, options: "Options", schematic: Path, tools=None):
    """Emit one or both layouts and keep the geometrically better one.

    The two engines fail differently: the classic placer keeps a 555 compact
    while ELK spreads branches, cutting crossings on gate-level designs.  In
    ``auto`` we pay the extra ~3s to draw both and compare deterministic
    metrics instead of guessing.
    """
    requested = options.layout if options.layout in ("classic", "elk", "auto") else "auto"
    # Tiny series chains (LED + resistor + connector) are what the classic
    # placer does best: it aligns the chain into one straight run, while ELK
    # layers it into a loop that scores well on length but reads worse.
    if requested == "auto" and len(design.ir.components) <= 4:
        requested = "classic"
    if requested == "classic":
        return emitter.emit(design.spec, design.ir, schematic), "classic", {
            "requested": requested,
            "engine": "classic",
            "scores": {},
        }
    if requested == "elk":
        return emit_elk(design, libs, schematic), "elk", {
            "requested": requested,
            "engine": "elk",
            "scores": {},
        }

    classic_path = schematic.with_name("schematic.classic.kicad_sch")
    classic_result = emitter.emit(design.spec, design.ir, classic_path)
    workdir = schematic.parent
    score, bad = (_candidate_score(classic_path, design, libs, tools, workdir)
                  if tools is not None else (_layout_score(classic_path, design, libs), 0))
    if bad:
        _log(f"      classic netlist mismatch: {bad}")
    candidates: dict[str, tuple] = {"classic": (classic_path, classic_result, score)}
    variants = dict(_ENGINE_OPTIONS)
    for name, (opts, dock) in variants.items():
        path = schematic.with_name(f"schematic.{name}.kicad_sch")
        try:
            result = emit_elk(design, libs, path, elk_options=opts, dock_connectors=dock)
        except Exception as exc:  # node missing, ELK crash, ...
            _log(f"      layout variant {name} unavailable ({exc})")
            continue
        score, bad = (_candidate_score(path, design, libs, tools, workdir)
                      if tools is not None else (_layout_score(path, design, libs), 0))
        if bad:
            _log(f"      {name} netlist mismatch: {bad}")
        candidates[name] = (path, result, score)

    winner = min(candidates, key=lambda k: candidates[k][2])
    path, result, _ = candidates[winner]
    if path != schematic:
        shutil.copyfile(path, schematic)
    return result, winner, {
        "requested": requested,
        "engine": winner,
        "scores": {k: v[2] for k, v in candidates.items()},
        "variants": list(candidates),
    }


def _make_tools(options: "Options", cli: Path | None) -> KicadTools:
    """Build the checker backend, preferring KiCAD-MCP-Server when present."""
    mcp = None
    if options.backend in ("auto", "mcp"):
        try:
            from .mcp_kicad import KicadMCP, find_server_dir

            if find_server_dir() is None:
                if options.backend == "mcp":
                    _log("      MCP requested but tools/KiCAD-MCP-Server is not built")
            else:
                mcp = KicadMCP()
                mcp.start()
        except Exception as exc:  # missing node, bad python bridge, ...
            mcp = None
            _log(f"      MCP unavailable: {exc}")
    tools = KicadTools(cli, mcp=mcp)
    if mcp is not None:
        _log(f"      backend: KiCAD-MCP-Server ({mcp.directory.name})")
    return tools

def _log(message: str) -> None:
    print(message, flush=True)
    if LOGGER is not None:
        try:
            LOGGER(message)
        except Exception:  # a broken sink must never kill a run
            pass


def _strip_power_symbols(design: Design) -> Design:
    """Drop ``power:*`` components the planner may have asked for.

    The emitter always draws its own rails and PWR_FLAGs; a second, model-chosen
    power symbol would sit on the sheet as an unconnected duplicate and break
    the netlist round-trip.
    """
    refs = {c.ref for c in design.ir.components if c.lib_id.startswith("power:")}
    if not refs:
        return design
    components = [c for c in design.ir.components if c.ref not in refs]
    nets: list[Net] = []
    for net in design.ir.nets:
        pins = [pin for pin in net.pins if pin.split(":", 1)[0] not in refs]
        if pins:
            nets.append(Net(net.name, pins, net.cls))
    no_connect = [pin for pin in design.ir.no_connect if pin.split(":", 1)[0] not in refs]
    return Design(design.spec, IR(components, nets, no_connect))


def _design_from_payload(payload: dict) -> Design:
    return _strip_power_symbols(Design.from_dict(payload))


def _repair(
    client: LLMClient,
    catalog: str,
    design_dict: dict,
    issues: list[dict],
    stage: str = "design_repair",
) -> dict | None:
    """Ask for a patched design; degrade gracefully when the model returns nothing."""
    messages = repair_messages(design_dict, issues, catalog)
    try:
        return client.chat_json(messages, stage=stage)
    except LLMError as exc:
        _log(f"      repair call failed ({exc}); retrying without catalog")
    try:
        return client.chat_json(repair_messages(design_dict, issues, ""), stage=stage)
    except LLMError as exc:
        _log(f"      repair unavailable ({exc}); keeping current design")
        return None


def generate_design(
    client: LLMClient,
    libs: SymbolLibrary,
    prompt: str,
    catalog: str,
    store: RunStore,
    max_repairs: int,
    mode: str = "block",
    plan_brief: str = "",
) -> tuple[Design, list[Diagnostic], dict]:
    messages = design_messages(
        prompt,
        catalog,
        blocks_text(prompt=prompt) if mode == "block" else "",
        plan_brief,
    )
    design: Design | None = None
    diagnostics: list[Diagnostic] = []
    payload: dict = {}
    for attempt in range(max_repairs + 1):
        try:
            payload = client.chat_json(
                messages, stage="designer" if attempt == 0 else "design_repair"
            )
        except LLMError as exc:
            _log(f"  attempt {attempt}: model returned no usable JSON ({exc})")
            if attempt >= max_repairs:
                raise PipelineError(f"model kept returning empty/invalid JSON: {exc}") from exc
            messages = list(messages) + [
                {
                    "role": "user",
                    "content": (
                        "Your previous reply was empty or invalid. Reply again with ONLY the "
                        "JSON object described by the contract: top-level keys "
                        '"spec" and "ir", never nested.'
                    ),
                }
            ]
            continue
        store.save_json(f"01_design_attempt{attempt}.json", payload)
        try:
            design = _design_from_payload(payload)
        except SchemaError as exc:
            issue = {
                "code": "SCHEMA",
                "severity": "error",
                "target": "design",
                "message": str(exc),
                "hint": "return the exact JSON shape from the contract",
            }
            _log(f"  attempt {attempt}: schema error: {exc}")
            messages = repair_messages(payload if isinstance(payload, dict) else {}, [issue], catalog)
            continue
        diagnostics = validate(design, libs)
        bad = errors_of(diagnostics)
        missing = missing_named_parts(prompt, design.ir.components)
        if missing and attempt < max_repairs:
            _log("  missing named part(s): " + ", ".join(missing))
            issue = {
                "code": "V034",
                "severity": "error",
                "target": "design",
                "message": "request names " + ", ".join(missing)
                + " but the design has no such component",
                "hint": "add the named device from the catalog and wire it to power, ground and its bus",
            }
            messages = repair_messages(design.to_dict(), [issue], catalog)
            continue
        if not bad:
            return design, diagnostics, payload
        _log(f"  attempt {attempt}: {len(bad)} validation error(s)")
        messages = repair_messages(
            design.to_dict(), [d.to_dict() for d in diagnostics], catalog
        )
    if design is None:
        raise PipelineError(
            "the model never produced a schema-valid design:\n" + format_diagnostics(diagnostics)
        )
    _log("  validation errors remain after repairs: " + format_diagnostics(errors_of(diagnostics)))
    return design, diagnostics, payload


def _review1_loop(
    client: LLMClient,
    libs: SymbolLibrary,
    prompt: str,
    design: Design,
    catalog: str,
    store: RunStore,
    max_repairs: int,
):
    result = review_netlist(client, libs, prompt, design.to_dict())
    store.save_json("03_review_netlist.json", result.to_dict())
    attempt = 0
    while not result.passed and result.has_errors and attempt < max_repairs:
        attempt += 1
        _log(f"  netlist review failed; repairing ({attempt}/{max_repairs})")
        payload = _repair(
            client, catalog, design.to_dict(), result.issues, stage="netlist_repair"
        )
        if payload is None:
            _log("      no repair produced; keeping the reviewed design")
            break
        store.save_json(f"03_repair_review{attempt}.json", payload)
        try:
            design = _design_from_payload(payload)
        except SchemaError as exc:
            _log(f"  repair produced invalid schema: {exc}")
            continue
        diagnostics = validate(design, libs)
        store.save_json(f"03_repair_review{attempt}_diagnostics.json", [d.to_dict() for d in diagnostics])
        if errors_of(diagnostics):
            _log("  repaired design still has validation errors")
        result = review_netlist(client, libs, prompt, design.to_dict())
        store.save_json(f"03_review_netlist_{attempt}.json", result.to_dict())
    return design, result


def apply_change(
    client: LLMClient,
    libs: SymbolLibrary,
    design: Design,
    instruction: str,
    catalog: str,
    store: RunStore,
    max_repairs: int,
    mode: str = "block",
) -> tuple[Design, list[Diagnostic], dict]:
    """Ask the model for a full revised design that satisfies *instruction*."""
    messages = modify_messages(
        design.to_dict(),
        instruction,
        catalog,
        blocks_text(prompt=instruction) if mode == "block" else "",
    )
    diagnostics: list[Diagnostic] = []
    payload: dict = design.to_dict()
    for attempt in range(max_repairs + 1):
        try:
            payload = client.chat_json(
                messages, stage="design_modifier" if attempt == 0 else "design_repair"
            )
        except LLMError as exc:
            _log(f"  attempt {attempt}: no usable JSON ({exc})")
            if attempt >= max_repairs:
                raise PipelineError(f"model kept returning empty/invalid JSON: {exc}") from exc
            continue
        store.save_json(f"01_modify_attempt{attempt}.json", payload)
        try:
            design = _design_from_payload(payload)
        except SchemaError as exc:
            issue = {
                "code": "SCHEMA",
                "severity": "error",
                "target": "design",
                "message": str(exc),
                "hint": "return the exact JSON shape from the contract",
            }
            _log(f"  modify attempt {attempt}: schema error: {exc}")
            messages = repair_messages(payload if isinstance(payload, dict) else {}, [issue], catalog)
            continue
        diagnostics = validate(design, libs)
        bad = errors_of(diagnostics)
        if not bad:
            return design, diagnostics, payload
        _log(f"  modify attempt {attempt}: {len(bad)} validation error(s)")
        messages = repair_messages(design.to_dict(), [d.to_dict() for d in diagnostics], catalog)
    _log("  modify still has validation errors: " + format_diagnostics(errors_of(diagnostics)))
    return design, diagnostics, payload


def run(prompt: str, options: Options | None = None) -> dict:
    options = options or Options()
    model_prompt = _with_session_context(prompt, options)
    model_instruction = _with_session_context(options.instruction or prompt, options)
    started = time.time()
    cli = find_kicad_cli()
    libdir = find_kicad_libs()
    if not cli:
        raise PipelineError("kicad-cli not found (set KICAD_CLI)")
    if not libdir:
        raise PipelineError("KiCad symbol library not found")
    libs = SymbolLibrary(libdir)

    run_id = options.run_id or new_run_id(prompt, RUNS_DIR)
    store = RunStore(RUNS_DIR, run_id)
    store.record(
        prompt=prompt,
        mode=options.mode,
        model=options.model or llm_config()["model"],
        session_id=options.session_id,
    )
    _log(f"[1/6] 解析需求 -> 电路 IR   (run {run_id})")
    _event("stage", "解析需求", step=1, total=6, run_id=run_id)

    catalog = build_catalog(libs, prompt)
    store.save_text("00_symbol_catalog.txt", catalog)
    cfg = llm_config()
    if options.model:
        cfg["model"] = options.model
    client = LLMClient(
        LLMConfig(**cfg),
        use_cache=not options.fresh,
        log_path=store.path("llm_calls.jsonl"),
        trace_path=store.path("prompt_trace.jsonl"),
        reference_context=bool(options.session_context or options.reference_files),
        on_event=_emit_payload,
    )
    plan: Plan | None = None
    plan_review: PlanReview | None = None
    plan_brief = ""
    if options.plan and not options.seed_design:
        _log("      规划（plan mode）：先出计划，再审计划，最后才画图")
        _event("stage", "生成电路计划", step=1, total=6)
        blocks_hint = blocks_text(prompt=model_prompt) if options.mode == "block" else ""
        try:
            plan = generate_plan(client, model_prompt, catalog, blocks_hint)
            plan_review = review_plan(client, model_prompt, plan)
            if any(str(i.get("code")) == "P107" for i in plan_review.issues):
                _log("      计划评审模型无响应，跳过评审继续生成")
                _event(
                    "warning",
                    "计划评审不可用，已跳过",
                    detail="plan reviewer returned no content",
                )
                plan_review = _soften_plan_review(plan_review)
        except PlanError as exc:
            _event("error", "计划阶段失败", detail=str(exc)[:600])
            raise PipelineError(
                f"计划阶段失败：{exc}（run {run_id}）"
            ) from exc
        except LLMError as exc:
            _event("error", "计划阶段失败", detail=str(exc)[:600])
            raise PipelineError(
                "模型返回的 JSON 无法解析（已自动尝试修复围栏、尾逗号、裸换行与截断）："
                + str(exc)
                + f"（run {run_id}）"
            ) from exc
        _event(
            "plan",
            "电路计划",
            summary=plan.summary,
            blocks=[{"name": b.name, "purpose": b.purpose, "refs": b.refs} for b in plan.blocks],
            parts=[{"ref": p.ref, "lib_id": p.lib_id, "value": p.value, "role": p.role} for p in plan.parts],
            verdict=plan_review.verdict,
            issues=[i.get("message", "") for i in plan_review.issues],
        )
        if not plan_review.passed:
            feedback_items = [
                i.get("message", "")
                for i in plan_review.issues
                if i.get("message")
            ]
            if not feedback_items and plan_review.summary:
                feedback_items.append(plan_review.summary)
            feedback = model_prompt + "\n\n上一位评审否掉了这份计划，请修正：\n" + "\n".join(
                f"- {item}" for item in feedback_items
            )
            plan = generate_plan(client, feedback, catalog, blocks_hint) or plan
            plan_review = review_plan(client, model_prompt, plan)
        store.save_json("01_plan.json", plan.to_dict())
        store.save_json("01_plan_review.json", plan_review.to_dict())
        _log(
            f"      plan: blocks={len(plan.blocks)} parts={len(plan.parts)} "
            f"review={plan_review.verdict}"
        )
        if not plan_review.passed:
            _log("      计划评审仍有意见，按建议继续生成")
            _event("warning", "计划评审仍有意见", detail=plan_review.summary)
            plan_review = _soften_plan_review(plan_review)
            store.save_json("01_plan_review.json", plan_review.to_dict())
        plan_brief = plan.brief()

    design, diagnostics, payload = (
        apply_change(
            client,
            libs,
            Design.from_dict(options.seed_design),
            model_instruction,
            catalog,
            store,
            options.max_repairs,
            options.mode,
        )
        if options.seed_design
        else generate_design(
            client,
            libs,
            model_prompt,
            catalog,
            store,
            options.max_repairs,
            options.mode,
            plan_brief,
        )
    )
    store.save_json("02_design.json", design.to_dict())
    store.save_json("02_diagnostics.json", [d.to_dict() for d in diagnostics])
    _log(
        f"      components={len(design.ir.components)} nets={len(design.ir.nets)} "
        f"errors={len(errors_of(diagnostics))}"
    )

    review1 = None
    if options.review:
        _log("[2/6] 子智能体第一轮审批（网表字段）")
        _event("stage", "子智能体审查电路结构", step=2, total=6)
        design, review1 = _review1_loop(
            client, libs, model_prompt, design, catalog, store, options.max_repairs
        )
        store.save_json("02_design_reviewed.json", design.to_dict())
        diagnostics = validate(design, libs)
        store.save_json("02_diagnostics_reviewed.json", [d.to_dict() for d in diagnostics])
        _log(f"      verdict={review1.verdict} issues={len(review1.issues)}")
    else:
        _log("[2/6] 跳过第一轮审批 (--no-review)")

    _log("[3/6] 发射 KiCad 原理图 + ERC")
    _event("stage", "生成并校验原理图", step=3, total=6)
    tools = _make_tools(options, cli)
    schematic = store.path("schematic.kicad_sch")
    emitter = SchematicEmitter(libs)
    erc_items: list[dict] = []
    emit_result = None
    layout_info: dict = {"requested": options.layout, "engine": "classic", "scores": {}}
    chosen_engine: str | None = None
    for attempt in range(options.max_repairs + 1):
        if chosen_engine is None:
            emit_result, chosen_engine, layout_info = _emit_best(
                design, libs, emitter, options, schematic, tools
            )
            layout_info["requested"] = options.layout
            _log(
                "      layout engine={engine} score={score} ({detail})".format(
                    engine=layout_info["engine"],
                    score=layout_info["scores"].get(layout_info["engine"], "-"),
                    detail=", ".join(
                        f"{k}={v}" for k, v in layout_info["scores"].items()
                    )
                    or "single engine",
                )
            )
        else:
            emit_result = _emit_with(design, libs, emitter, chosen_engine, schematic)
        store.save_json(
            "04_emit.json",
            {
                "symbols": emit_result.symbols,
                "unconnected": emit_result.unconnected,
                "pins": [
                    {
                        "ref": p.ref,
                        "pin": p.pin.number,
                        "name": p.pin.name,
                        "net": p.net,
                        "x": p.x,
                        "y": p.y,
                    }
                    for p in emit_result.pins
                ],
            },
        )
        round_geom = audit_schematic(schematic, design.ir, libs)
        round_errors = [d for d in round_geom if d.is_error]
        if round_errors and options.regenerate_on_geom and attempt < options.max_repairs:
            _log(
                f"      geometry errors={len(round_errors)}; regenerating "
                f"({attempt + 1}/{options.max_repairs})"
            )
            _event(
                "tool",
                "几何审查拦截",
                tool="geom-audit",
                summary=f"{len(round_errors)} 个几何错误，重新生成",
                violations=[d.message for d in round_errors[:6]],
            )
            payload = _repair(
                client,
                catalog,
                design.to_dict(),
                [d.to_dict() for d in round_errors],
                stage="geom_repair",
            )
            if payload is not None:
                store.save_json(f"04_repair_geom{attempt}.json", payload)
                try:
                    design = _design_from_payload(payload)
                except SchemaError as exc:
                    _log(f"      geom repair invalid: {exc}")
                else:
                    diagnostics = validate(design, libs)
                    store.save_json(
                        f"04_repair_geom{attempt}_diagnostics.json",
                        [d.to_dict() for d in diagnostics],
                    )
                    if not errors_of(diagnostics):
                        continue
        erc_items = tools.erc(schematic, store.path("erc.json"))
        erc_diags = erc_to_diagnostics(erc_items)
        store.save_json("05_erc_diagnostics.json", [d.to_dict() for d in erc_diags])
        erc_errors = [d for d in erc_diags if d.is_error]
        _log(f"      ERC violations={len(erc_items)} errors={len(erc_errors)}")
        _event(
            "tool",
            "kicad-cli sch erc",
            tool="kicad-cli",
            summary=f"{len(erc_items)} 条违规 / {len(erc_errors)} 个错误",
            violations=[d.message for d in erc_diags[:8]],
        )
        if not erc_errors or attempt >= options.max_repairs:
            break
        _log(f"      ERC repair ({attempt + 1}/{options.max_repairs})")
        payload = _repair(
            client,
            catalog,
            design.to_dict(),
            [d.to_dict() for d in erc_diags if d.is_error],
            stage="erc_repair",
        )
        if payload is None:
            break
        store.save_json(f"05_repair_erc{attempt}.json", payload)
        try:
            design = _design_from_payload(payload)
        except SchemaError as exc:
            _log(f"      repair invalid: {exc}")
            break
        diagnostics = validate(design, libs)
        store.save_json(f"05_repair_erc{attempt}_diagnostics.json", [d.to_dict() for d in diagnostics])

    erc_diags = erc_to_diagnostics(erc_items)
    erc_errors = [d for d in erc_diags if d.is_error]

    _log("[3b/6] 几何审查（越界 / 重叠 / 标签堆叠）")
    _event("stage", "几何审查", step=3, total=6)
    geom_diags = audit_schematic(schematic, design.ir, libs)
    geom_errors = [d for d in geom_diags if d.is_error]

    if geom_errors:
        _log(f"      几何问题 {len(geom_errors)} 个，尝试换布局引擎重画")
        alternative = "elk-flat" if layout_info["engine"] != "elk-flat" else "classic"
        try:
            alt_emit = _emit_with(design, libs, emitter, alternative, schematic)
            alt_diags = audit_schematic(schematic, design.ir, libs)
            alt_errors = [d for d in alt_diags if d.is_error]
            if len(alt_errors) < len(geom_errors):
                _log(
                    f"      {alternative}: {len(alt_errors)} 个几何问题（原 {len(geom_errors)}），采用"
                )
                emit_result = alt_emit
                chosen_engine = alternative
                layout_info["engine"] = alternative
                geom_diags, geom_errors = alt_diags, alt_errors
            else:
                _log(f"      {alternative}: {len(alt_errors)} 个几何问题，回退原图")
                emit_result = _emit_with(
                    design, libs, emitter, layout_info["engine"], schematic
                )
        except Exception as exc:  # noqa: BLE001 - diagnostics must never kill a run
            _log(f"      换引擎失败：{exc}")

    store.save_json("05b_geom_diagnostics.json", [d.to_dict() for d in geom_diags])
    _event(
        "tool",
        "几何审查",
        tool="geom-audit",
        summary=f"{len(geom_diags)} 个问题 / {len(geom_errors)} 个错误",
        violations=[d.message for d in geom_diags[:8]],
    )

    _log("[4/6] 导出 PDF / SVG / 网表 / BOM")
    _event("stage", "导出图纸与网表", step=4, total=6)
    artifacts: dict[str, str] = {
        "schematic": schematic.name,
        "erc": "erc.json",
        "prompt_trace": "prompt_trace.jsonl",
    }
    pdf = png = svg_path = None
    try:
        pdf = tools.export_pdf(schematic, store.path("schematic.pdf"))
        artifacts["pdf"] = pdf.name
    except KicadError as exc:
        _log(f"      PDF export failed: {exc}")
    try:
        svg_path = tools.export_svg(schematic, store.path("svg"))
        artifacts["svg"] = f"svg/{svg_path.name}"
    except KicadError as exc:
        _log(f"      SVG export failed: {exc}")
    try:
        png = tools.render_png(schematic, store.path("schematic.png"))
        artifacts["png"] = png.name
    except Exception as exc:  # MCP renderer and pymupdf both unavailable
        _log(f"      render failed: {exc}")
    if png is None and pdf:
        try:
            png = pdf_to_png(pdf, store.path("schematic.png"))
            artifacts["png"] = png.name
        except Exception as exc:  # pymupdf missing or broken
            _log(f"      PDF->PNG failed: {exc}")
    verify_diags: list[Diagnostic] = []
    try:
        net = tools.export_netlist(schematic, store.path("netlist.net"))
        artifacts["netlist"] = net.name
        verify_diags = check_netlist(design.ir, libs, net)
        store.save_json("07_netlist_check.json", [d.to_dict() for d in verify_diags])
        problems = [d for d in verify_diags if d.is_error]
        _log(f"      netlist round-trip: {len(problems)} mismatch(es)")
        _event(
            "tool",
            "网表回读校验",
            tool="nl2board.verify",
            summary=f"{len(problems)} 处不一致",
            mismatches=[f"{d.code} {d.target}: {d.message}" for d in problems[:8]],
        )
        for diag in problems[:4]:
            _log(f"        {diag.code} {diag.target}: {diag.message}")
    except KicadError as exc:
        _log(f"      netlist export failed: {exc}")
    try:
        bom = tools.export_bom(schematic, store.path("bom.csv"))
        artifacts["bom"] = bom.name
    except KicadError as exc:
        _log(f"      BOM export failed: {exc}")

    analysis_summary = None
    analyzer_diags: list[Diagnostic] = []
    if options.analyzer:
        _log("[4b/6] kicad-happy 独立分析（电源树/去耦/ESD/几何连通）")
        _event("stage", "独立规则分析", step=4, total=6)
        try:
            analysis = external.analyze_schematic(schematic, store.path("08_analyzer.json"))
            analysis_summary = external.summary(analysis)
            analyzer_diags = external.to_diagnostics(analysis, strict=options.strict_analyzer)
            store.save_json("08_analyzer_summary.json", analysis_summary)
            store.save_json(
                "08_analyzer_diagnostics.json", [d.to_dict() for d in analyzer_diags]
            )
            _log(
                f"      findings={analysis_summary.get('total_findings')} "
                f"trust={analysis_summary.get('trust_level')} "
                f"rails={len(analysis_summary.get('power_rails') or [])} "
                f"geo_issues={len(analysis_summary.get('connectivity_issues') or [])}"
            )
        except Exception as exc:  # analyzer missing/broken must not kill a run
            _log(f"      analyzer skipped: {exc}")
    else:
        _log("[4b/6] 跳过独立分析 (--no-analyzer)")

    pcb_result = None
    if options.pcb:
        _log("[4c/6] PCB 封装、布局与布线（pcbnew + A* 正交走线）")
        _event("stage", "PCB 布局布线", step=4, total=6)
        try:
            from .pcb import build_pcb

            pcb_dir = store.path("pcb")
            pcb_dir.mkdir(parents=True, exist_ok=True)
            pcb_result = build_pcb(design, libs, pcb_dir)
            # Keep the finished board next to the schematic so the run folder
            # can be opened directly from KiCad without hunting inside pcb/.
            board_file = Path(str(pcb_result.get("board") or ""))
            if board_file.is_file():
                target = store.path("pcb.kicad_pcb")
                shutil.copyfile(board_file, target)
                pcb_result["board_workspace"] = str(target)
            for key, name in (("preview", "pcb.png"), ("preview3d", "pcb3d.png")):
                src = Path(str(pcb_result.get(key) or ""))
                if src.is_file():
                    shutil.copyfile(src, store.path(name))
            store.save_json("10_pcb.json", pcb_result)
            drc = pcb_result.get("drc") or {}
            _log(
                f"      footprints={pcb_result.get('footprints')} "
                f"tracks={(pcb_result.get('stats') or {}).get('tracks')} "
                f"drc_errors={drc.get('errors')} unconnected={drc.get('unconnected')}"
            )
            _event(
                "tool",
                "KiCad PCB DRC",
                tool="kicad-cli pcb drc",
                errors=drc.get("errors"),
                unconnected=drc.get("unconnected"),
                preview=pcb_result.get("preview"),
            )
        except Exception as exc:  # PCB stage must never kill the schematic run
            _log(f"      PCB stage skipped: {exc}")
            _event("warning", "PCB 阶段失败", message=str(exc))

    review2 = None
    if options.review and png:
        _log("[5/6] 子智能体第二轮审批（渲染图视觉审查）")
        _event("stage", "渲染视觉审查", step=5, total=6)
        review2 = review_visual(client, model_prompt, design.to_dict(), png, analysis_summary)
        store.save_json("06_review_visual.json", review2.to_dict())
        _log(f"      verdict={review2.verdict} issues={len(review2.issues)}")
    elif options.review:
        _log("[5/6] 无渲染图，跳过视觉审查")

    _log("[6/6] 生成 HTML 预览")
    _event("stage", "生成可视化报告", step=6, total=6)
    svg_text = ""
    if svg_path and svg_path.exists():
        svg_text = svg_path.read_text(encoding="utf-8", errors="replace")
        for marker in ("<?xml", "<!DOCTYPE"):
            while marker in svg_text:
                start = svg_text.find(marker)
                end = svg_text.find(">", start)
                if end < 0:
                    break
                svg_text = svg_text[:start] + svg_text[end + 1 :]
        svg_text = svg_text.strip()

    validation_errors = errors_of(diagnostics)
    verify_errors = [d for d in verify_diags if d.is_error]
    analyzer_errors = [d for d in analyzer_diags if d.is_error]
    deterministic_failed = bool(validation_errors or erc_errors or verify_errors or geom_errors)
    gated_analyzer = bool(options.strict_analyzer and analyzer_errors)
    status = _final_status(
        deterministic_failed=deterministic_failed,
        gated_analyzer=gated_analyzer,
        reviews_enabled=options.review,
        review1=review1,
        review2=review2,
    )
    _event(
        "result",
        "运行完成",
        status=status,
        schematic=str(schematic),
        components=len(design.ir.components),
        nets=len(design.ir.nets),
        erc_violations=len(erc_items),
        erc_errors=len(erc_errors),
    )

    report = {
        "run_id": run_id,
        "prompt": prompt,
        "session_id": options.session_id,
        "mode": options.mode,
        "backend": tools.backend(),
        "model": client.cfg.model,
        "spec": design.spec.to_dict(),
        "ir": design.ir.to_dict(),
        "diagnostics": [d.to_dict() for d in diagnostics],
        "verify": [d.to_dict() for d in verify_diags],
        "analysis": analysis_summary,
        "analyzer_diagnostics": [d.to_dict() for d in analyzer_diags],
        "pcb": pcb_result,
        "erc": [d.to_dict() for d in erc_diags],
        "geom": [d.to_dict() for d in geom_diags],
        "problem_summary": summarize_problems(
            list(validation_errors)
            + list(erc_errors)
            + list(verify_errors)
            + list(geom_diags)
            + list(analyzer_diags)
            + [
                {**issue, "severity": "warning", "source": name}
                for name, review in (("review1", review1), ("review2", review2))
                if review
                for issue in review.to_dict().get("issues", [])
            ]
            + [
                {**item, "severity": "warning", "source": "pcb"}
                for item in (pcb_result or {}).get("drc", {}).get("items", [])[:4]
            ],
            limit=8,
        ),
        "plan": plan.to_dict() if plan else None,
        "plan_review": plan_review.to_dict() if plan_review else None,
        "reviews_enabled": options.review,
        "review1": localize_review(review1.to_dict()) if review1 else None,
        "review2": localize_review(review2.to_dict()) if review2 else None,
        "layout": layout_info,
        "emit": {
            "symbols": emit_result.symbols if emit_result else [],
            "unconnected": emit_result.unconnected if emit_result else [],
            "wires": emit_result.wires if emit_result else 0,
            "junctions": emit_result.junctions if emit_result else 0,
            "labels": emit_result.labels if emit_result else 0,
        },
        "artifacts": artifacts,
        "stats": {
            "components": len(design.ir.components),
            "nets": len(design.ir.nets),
            "llm_calls": client.calls,
            "prompt_trace_calls": client.trace_calls,
            "elapsed_s": round(time.time() - started, 1),
        },
        "status": status,
        "parent_run": options.parent_run,
        "instruction": options.instruction,
    }
    preview = store.write_preview(html_mod.render_preview(report, svg_text))
    store.save_json("09_report.json", report)
    store.record(
        prompt=prompt,
        mode=options.mode,
        model=client.cfg.model,
        status=status,
        title=design.spec.title,
        spec=design.spec.to_dict(),
        stats=report["stats"],
        artifacts=artifacts,
        parent_run=options.parent_run,
        instruction=options.instruction,
        session_id=options.session_id,
    )
    store.finish(status)
    index = html_mod.render_index(RUNS_DIR)
    report["preview"] = str(preview)
    report["index"] = str(index)
    report["store"] = str(store.dir)
    _log(f"      preview: {preview}")
    return report


def emit_only(design_path: Path, out_dir: Path) -> Path:
    libs = SymbolLibrary(find_kicad_libs())
    design = Design.from_dict(__import__("json").loads(Path(design_path).read_text(encoding="utf-8")))
    out_dir.mkdir(parents=True, exist_ok=True)
    result = SchematicEmitter(libs).emit(design.spec, design.ir, out_dir / "schematic.kicad_sch")
    return result.path
