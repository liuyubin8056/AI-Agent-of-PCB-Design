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
from .kicadlib import SymbolLibrary
from .llm import LLMClient, LLMConfig, LLMError
from .prompts import (
    blocks_text,
    build_catalog,
    design_messages,
    modify_messages,
    repair_messages,
)
from .render import KicadError, KicadTools, pdf_to_png
from .planner import Plan, PlanReview, generate_plan, review_plan
from .review import review_netlist, review_visual
from .runstore import RunStore, new_run_id
from .schema import Design, IR, Net, SchemaError
from .verify import check_netlist
from . import external
from .validate import Diagnostic, erc_to_diagnostics, errors_of, format_diagnostics, validate

#: Optional sink for progress lines (the web app streams these to the browser).
LOGGER: Callable[[str], None] | None = None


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
    #: Run the vendored kicad-happy analyzer for a second, deterministic opinion.
    analyzer: bool = True
    #: Promote the analyzer's high-value rules (short / single-pin / passive
    #: drive) into the pass/fail decision instead of only reporting them.
    strict_analyzer: bool = False
    #: Layout engine: "classic" (greedy placer), "elk" (layered ELK) or "auto"
    #: (emit both, keep the one with the lower geometry score).
    layout: str = "auto"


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
) -> dict | None:
    """Ask for a patched design; degrade gracefully when the model returns nothing."""
    messages = repair_messages(design_dict, issues, catalog)
    try:
        return client.chat_json(messages)
    except LLMError as exc:
        _log(f"      repair call failed ({exc}); retrying without catalog")
    try:
        return client.chat_json(repair_messages(design_dict, issues, ""))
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
        prompt, catalog, blocks_text() if mode == "block" else "", plan_brief
    )
    design: Design | None = None
    diagnostics: list[Diagnostic] = []
    payload: dict = {}
    for attempt in range(max_repairs + 1):
        try:
            payload = client.chat_json(messages)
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
        payload = _repair(client, catalog, design.to_dict(), result.issues)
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
        design.to_dict(), instruction, catalog, blocks_text() if mode == "block" else ""
    )
    diagnostics: list[Diagnostic] = []
    payload: dict = design.to_dict()
    for attempt in range(max_repairs + 1):
        try:
            payload = client.chat_json(messages)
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
    store.record(prompt=prompt, mode=options.mode, model=options.model or llm_config()["model"])
    _log(f"[1/6] 解析需求 -> 电路 IR   (run {run_id})")

    catalog = build_catalog(libs, prompt)
    store.save_text("00_symbol_catalog.txt", catalog)
    cfg = llm_config()
    if options.model:
        cfg["model"] = options.model
    client = LLMClient(
        LLMConfig(**cfg),
        use_cache=not options.fresh,
        log_path=store.path("llm_calls.jsonl"),
    )
    plan: Plan | None = None
    plan_review: PlanReview | None = None
    plan_brief = ""
    if options.plan and not options.seed_design:
        _log("      规划（plan mode）：先出计划，再审计划，最后才画图")
        blocks_hint = blocks_text() if options.mode == "block" else ""
        plan = generate_plan(client, prompt, catalog, blocks_hint)
        if plan is not None:
            plan_review = review_plan(client, prompt, plan)
            if plan_review is not None and not plan_review.passed:
                errors = [
                    i.get("message", "")
                    for i in plan_review.issues
                    if i.get("severity") == "error"
                ]
                if errors:
                    feedback = prompt + "\n\n上一位评审否掉了这份计划，请修正：" + "\n".join(f"- {e}" for e in errors)
                    plan = generate_plan(client, feedback, catalog, blocks_hint) or plan
                    plan_review = review_plan(client, prompt, plan)
            store.save_json("01_plan.json", plan.to_dict())
            if plan_review is not None:
                store.save_json("01_plan_review.json", plan_review.to_dict())
            plan_brief = plan.brief()
            _log(
                f"      plan: blocks={len(plan.blocks)} parts={len(plan.parts)} "
                f"review={(plan_review.verdict if plan_review else 'n/a')}"
            )

    design, diagnostics, payload = (
        apply_change(
            client,
            libs,
            Design.from_dict(options.seed_design),
            options.instruction or prompt,
            catalog,
            store,
            options.max_repairs,
            options.mode,
        )
        if options.seed_design
        else generate_design(
            client, libs, prompt, catalog, store, options.max_repairs, options.mode, plan_brief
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
        design, review1 = _review1_loop(
            client, libs, prompt, design, catalog, store, options.max_repairs
        )
        store.save_json("02_design_reviewed.json", design.to_dict())
        diagnostics = validate(design, libs)
        store.save_json("02_diagnostics_reviewed.json", [d.to_dict() for d in diagnostics])
        _log(f"      verdict={review1.verdict} issues={len(review1.issues)}")
    else:
        _log("[2/6] 跳过第一轮审批 (--no-review)")

    _log("[3/6] 发射 KiCad 原理图 + ERC")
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
        erc_items = tools.erc(schematic, store.path("erc.json"))
        erc_diags = erc_to_diagnostics(erc_items)
        store.save_json("05_erc_diagnostics.json", [d.to_dict() for d in erc_diags])
        erc_errors = [d for d in erc_diags if d.is_error]
        _log(f"      ERC violations={len(erc_items)} errors={len(erc_errors)}")
        if not erc_errors or attempt >= options.max_repairs:
            break
        _log(f"      ERC repair ({attempt + 1}/{options.max_repairs})")
        payload = _repair(
            client, catalog, design.to_dict(), [d.to_dict() for d in erc_diags if d.is_error]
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

    _log("[4/6] 导出 PDF / SVG / 网表 / BOM")
    artifacts: dict[str, str] = {"schematic": schematic.name, "erc": "erc.json"}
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

    review2 = None
    if options.review and png:
        _log("[5/6] 子智能体第二轮审批（渲染图视觉审查）")
        review2 = review_visual(client, prompt, design.to_dict(), png, analysis_summary)
        store.save_json("06_review_visual.json", review2.to_dict())
        _log(f"      verdict={review2.verdict} issues={len(review2.issues)}")
    elif options.review:
        _log("[5/6] 无渲染图，跳过视觉审查")

    _log("[6/6] 生成 HTML 预览")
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
    r1_ok = review1.passed if review1 else True
    r2_ok = review2.passed if review2 else True
    verify_errors = [d for d in verify_diags if d.is_error]
    analyzer_errors = [d for d in analyzer_diags if d.is_error]
    deterministic_failed = bool(validation_errors or erc_errors or verify_errors)
    gated_analyzer = bool(options.strict_analyzer and analyzer_errors)
    reviews_failed = not (r1_ok and r2_ok)
    # Tri-state (see docs §4.2): a missing render/review is "incomplete", never
    # a silent pass; warnings are reported but do not block a deterministic pass.
    if deterministic_failed or gated_analyzer:
        status = "fail"
    elif options.review and (review1 is None or review2 is None):
        status = "incomplete"
    elif reviews_failed:
        status = "fail"
    elif any(i.get("severity") == "warning" for i in (review2.issues if review2 else [])):
        status = "warning"
    else:
        status = "pass"

    report = {
        "run_id": run_id,
        "prompt": prompt,
        "mode": options.mode,
        "backend": tools.backend(),
        "model": client.cfg.model,
        "spec": design.spec.to_dict(),
        "ir": design.ir.to_dict(),
        "diagnostics": [d.to_dict() for d in diagnostics],
        "verify": [d.to_dict() for d in verify_diags],
        "analysis": analysis_summary,
        "analyzer_diagnostics": [d.to_dict() for d in analyzer_diags],
        "erc": [d.to_dict() for d in erc_diags],
        "plan": plan.to_dict() if plan else None,
        "plan_review": plan_review.to_dict() if plan_review else None,
        "review1": review1.to_dict() if review1 else None,
        "review2": review2.to_dict() if review2 else None,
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
