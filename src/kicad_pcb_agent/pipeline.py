"""End-to-end pipeline: natural language -> IR -> KiCad schematic -> reviews."""

from __future__ import annotations

import json
import os
import shutil
import time
import traceback
from contextvars import ContextVar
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
from .pinmap import expand
from .review import ReviewResult, review_netlist, review_visual
from .runstore import RunStore, new_run_id
from .schema import Design, IR, Net, SchemaError
from .verify import check_netlist
from . import external
from .validate import Diagnostic, erc_to_diagnostics, errors_of, format_diagnostics, validate

#: Per-run sinks.  ``ContextVar`` keeps concurrent web jobs from stealing each
#: other's log lines while still allowing plain CLI use (both default to None).
_LOGGER: ContextVar[Callable[[str], None] | None] = ContextVar("kicad_pcb_agent_logger", default=None)
_EVENT_SINK: ContextVar[Callable[[dict], None] | None] = ContextVar(
    "kicad_pcb_agent_event_sink", default=None
)
LOGGER: Callable[[str], None] | None = None  # legacy alias, not used by runs
EVENT_SINK: Callable[[dict], None] | None = None  # legacy alias, not used by runs


def _event(kind: str, title: str, **detail) -> None:
    """Publish one agent-trace event (stage / thought / llm / tool / review)."""
    sink = _EVENT_SINK.get()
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
    #: Streaming callbacks; the web server passes one pair per background job.
    logger: Callable[[str], None] | None = field(default=None, repr=False, compare=False)
    event_sink: Callable[[dict], None] | None = field(default=None, repr=False, compare=False)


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
    pcb_dirty: bool = False,
    pcb_review_failed: bool = False,
    pcb_blocked: bool = False,
    visual_failed: bool = False,
    visual_unavailable: bool = False,
) -> str:
    if deterministic_failed or gated_analyzer:
        return "fail"
    if pcb_blocked:
        return "fail"
    if visual_failed:
        return "fail"
    if pcb_review_failed:
        return "fail"
    #: A board that exists but still trips DRC is not a pass: routing findings
    #: are surfaced in the PCB review panel instead of being buried in a log.
    if pcb_dirty:
        return "warning"
    if reviews_enabled and (review1 is None or review2 is None):
        # A deterministic pass with an unreachable vision endpoint is not a
        # signed-off schematic, but it is not a hard failure either.
        return "warning" if visual_unavailable else "incomplete"
    if review1 is not None and not review1.passed:
        return "fail"
    if review2 is not None and (
        review2.verdict != "pass"
        or any(issue.get("severity") == "warning" for issue in review2.issues)
    ):
        return "warning"
    return "pass"


def _visual_diagnostics(result) -> list[Diagnostic]:
    """Promote visual-review errors to gate blockers (warnings stay advisory)."""
    out: list[Diagnostic] = []
    for issue in getattr(result, "issues", []) or []:
        if str(issue.get("severity", "")) != "error":
            continue
        out.append(
            Diagnostic(
                code=str(issue.get("code") or "V100"),
                severity="error",
                target=str(issue.get("target") or "schematic"),
                message=str(issue.get("message") or "视觉审查发现问题"),
                hint=str(issue.get("fix") or ""),
                source="visual",
            )
        )
    return out


def _visual_warnings(result) -> list[Diagnostic]:
    """Visual warnings are adopted once by the repair loop, then kept."""
    out: list[Diagnostic] = []
    for issue in getattr(result, "issues", []) or []:
        if str(issue.get("severity", "")) != "warning":
            continue
        out.append(
            Diagnostic(
                code=str(issue.get("code") or "V200"),
                severity="warning",
                target=str(issue.get("target") or "schematic"),
                message=str(issue.get("message") or "视觉审查建议"),
                hint=str(issue.get("fix") or ""),
                source="visual",
            )
        )
    return out


def _visual_unavailable(result) -> bool:
    """True when the reviewer did not produce a verdict (endpoint/vision issue)."""
    return any(
        str(issue.get("code")) == "R901"
        for issue in (getattr(result, "issues", []) or [])
    )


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
    if engine == "labels":
        return SchematicEmitter(libs, project=schematic.stem, label_mode=True).emit(
            design.spec, design.ir, schematic
        )
    if engine in _ENGINE_OPTIONS:
        opts, dock = _ENGINE_OPTIONS[engine]
        return emit_elk(design, libs, schematic, elk_options=opts, dock_connectors=dock)
    return emitter.emit(design.spec, design.ir, schematic)


def _infer_blocks(design, libs) -> None:
    """Give components a functional ``block`` name when the model left it blank.

    Schematic frames and the classic placer group parts by block.  A model that
    omits the field would otherwise produce one giant "misc" sheet with several
    identical captions, which reads like a generator bug on the demo page.
    The rules are deliberately shallow and only fill *empty* values.
    """
    comps = design.ir.components
    if not comps or any((comp.block or "").strip() for comp in comps):
        return
    by_ref = {comp.ref: comp for comp in comps}
    nets_of: dict[str, list[str]] = {}
    names_of: dict[str, set[str]] = {}
    for net in design.ir.nets:
        for token in net.pins:
            ref, _, name = token.partition(":")
            nets_of.setdefault(ref, []).append(net.name)
            comp = by_ref.get(ref)
            if comp is None:
                continue
            try:
                pin = libs.resolve(comp.lib_id).pin(name, comp.unit)
            except Exception:  # noqa: BLE001 - inference is best effort
                continue
            names_of.setdefault(ref, set()).add((pin.name or "").upper())
    blocks: dict[str, str] = {}
    for comp in comps:
        names = names_of.get(comp.ref, set())
        nets = {name.upper() for name in nets_of.get(comp.ref, [])}
        if comp.ref.upper().startswith("J"):
            blocks[comp.ref] = (
                "USB 输入" if "VBUS" in names or nets & {"VBUS", "USB_VBUS"} else "对外接口"
            )
        elif names & {"BAT", "VBAT"}:
            blocks[comp.ref] = "充电管理"
        elif names & {"VOUT"} and names & {"VIN"}:
            blocks[comp.ref] = "稳压输出"
    for comp in comps:  # passives follow the IC they share the most nets with
        if comp.ref in blocks:
            continue
        best, score = "", 0
        for other in comps:
            if other.ref not in blocks:
                continue
            shared = set(nets_of.get(comp.ref, [])) & set(nets_of.get(other.ref, []))
            if len(shared) > score:
                best, score = blocks[other.ref], len(shared)
        comp.block = best or "其它"
    for comp in comps:
        comp.block = blocks.get(comp.ref, comp.block or "其它")


def _candidate_metrics(
    path: Path, design, libs, tools, workdir: Path) -> dict:
    """Deterministically score one candidate: netlist round-trip + ERC + layout.

    Geometry alone cannot see an open net.  A candidate is only usable when its
    exported netlist matches the IR *and* KiCad's ERC reports no error; the
    layout score is the tie-breaker between usable candidates.
    """
    metrics: dict = {
        "score": 0.0,
        "mismatch": 0,
        "erc_errors": 0,
        "erc_violations": 0,
        "clean": False,
    }
    metrics["score"] = _layout_score(path, design, libs)
    if tools is None:
        metrics["clean"] = True
        return metrics
    from .verify import check_netlist

    try:
        net = workdir / f"{path.stem}.net"
        tools.export_netlist(path, net)
        metrics["mismatch"] = len(check_netlist(design.ir, libs, net))
    except Exception as exc:  # noqa: BLE001 - a broken candidate must not win
        metrics["mismatch"] = 999
        metrics["error"] = f"netlist: {exc}"
    try:
        items = tools.erc(path, workdir / f"{path.stem}.erc.json")
        metrics["erc_violations"] = len(items or [])
        metrics["erc_errors"] = len(
            [d for d in erc_to_diagnostics(items or []) if d.is_error]
        )
    except Exception as exc:  # noqa: BLE001
        metrics["error"] = (metrics.get("error", "") + f" erc: {exc}").strip()
    metrics["clean"] = metrics["mismatch"] == 0 and metrics["erc_errors"] == 0
    return metrics


def _emit_best(design, libs, emitter, options: "Options", schematic: Path, tools=None):
    """Emit candidate layouts and keep the best *electrically clean* one.

    The engines fail differently: the classic placer keeps a 555 compact while
    ELK spreads branches.  In ``auto`` we pay the extra seconds to draw the
    candidates and compare deterministic metrics, but a candidate that leaves
    pins dangling (netlist mismatch) or trips ERC can never win on looks.
    """
    requested = options.layout if options.layout in ("classic", "elk", "auto") else "auto"
    # Tiny series chains (LED + resistor + connector) are what the classic
    # placer does best: it aligns the chain into one straight run, while ELK
    # layers it into a loop that scores well on length but reads worse.
    if requested == "auto" and len(design.ir.components) <= 4:
        requested = "classic"

    workdir = schematic.parent
    candidates: dict[str, tuple[Path, object, dict]] = {}
    if requested in ("classic", "elk"):
        result = _emit_with(design, libs, emitter, requested, schematic)
        candidates[requested] = (
            schematic,
            result,
            _candidate_metrics(schematic, design, libs, tools, workdir),
        )
    else:
        classic_path = schematic.with_name("schematic.classic.kicad_sch")
        classic_result = _emit_with(design, libs, emitter, "classic", classic_path)
        candidates["classic"] = (
            classic_path,
            classic_result,
            _candidate_metrics(classic_path, design, libs, tools, workdir),
        )
        # Deterministic fallback: one labelled stub per pin.  It cannot short
        # two nets by an accidental wire crossing, so a real board with awkward
        # geometry still lands on a netlist-exact drawing.
        label_path = schematic.with_name("schematic.labels.kicad_sch")
        try:
            label_result = _emit_with(design, libs, emitter, "labels", label_path)
            candidates["labels"] = (
                label_path,
                label_result,
                _candidate_metrics(label_path, design, libs, tools, workdir),
            )
        except Exception as exc:  # noqa: BLE001 - fallback must never abort
            _log(f"      layout variant labels unavailable ({exc})")
        for name, (opts, dock) in _ENGINE_OPTIONS.items():
            path = schematic.with_name(f"schematic.{name}.kicad_sch")
            try:
                result = emit_elk(design, libs, path, elk_options=opts, dock_connectors=dock)
            except Exception as exc:  # node missing, ELK crash, ...
                _log(f"      layout variant {name} unavailable ({exc})")
                continue
            candidates[name] = (
                path,
                result,
                _candidate_metrics(path, design, libs, tools, workdir),
            )

    #: When several candidates are electrically clean, prefer the one that is
    #: easiest to read: hand-routed classic wiring, then ELK, labels last.
    _PREF = {"classic": 0, "elk": 1, "elk-flat": 2, "elk-dock": 3, "elk-ports": 4, "labels": 5}

    def _rank(item):
        name, (_path, _result, m) = item
        return (
            0 if m["clean"] else 1,
            m["mismatch"],
            m["erc_errors"],
            _PREF.get(name, 9),
            0,
        )

    winner, (path, result, metrics) = min(candidates.items(), key=_rank)
    for name, (_path, _result, m) in candidates.items():
        _log(
            f"      candidate {name}: netlist_mismatch={m['mismatch']} "
            f"erc_errors={m['erc_errors']} score={m['score']}"
        )
    if not metrics["clean"]:
        _log(
            "      WARNING: no candidate passed netlist+ERC; keeping the least-bad "
            f"{winner} and entering repair"
        )
    if path != schematic:
        shutil.copyfile(path, schematic)
    return result, winner, {
        "requested": requested,
        "engine": winner,
        "clean": metrics["clean"],
        "scores": {k: v[2]["score"] for k, v in candidates.items()},
        "metrics": {k: v[2] for k, v in candidates.items()},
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
    logger = _LOGGER.get()
    if logger is not None:
        try:
            logger(message)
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


def _knowledge(stage: str, prompt: str, budget: int = 1200) -> str:
    """Load only the knowledge packs relevant to this stage and prompt.

    The packs are advisory prose; a missing or broken pack must never stop a run.
    """
    try:
        from .knowledge import select

        return select(stage, prompt=prompt, budget_tokens=budget).text
    except Exception:
        return ""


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


def _contract_diagnostics(design: Design, libs: SymbolLibrary) -> list[Diagnostic]:
    """Turn functional-contract failures into design diagnostics.

    These are behavioural checks (feedback divider, enable polarity, bus
    pull-ups, CC resistors, decoupling), not geometry, so they must block the
    design before a PCB is ever built.
    """
    from .functional import build_contract

    try:
        contract = build_contract(design, libs)
    except Exception as exc:  # never let an optional check kill a run
        return [
            Diagnostic(
                "FUNC-000",
                "warning",
                "design",
                f"functional contract unavailable: {exc}",
                source="functional",
            )
        ]
    out: list[Diagnostic] = []
    for check in contract.checks:
        if check.status not in ("fail", "warning"):
            continue
        out.append(
            Diagnostic(
                check.id,
                "error" if check.status == "fail" else "warning",
                check.target,
                check.message,
                hint=check.evidence,
                source="functional",
            )
        )
    return out


def _name_diagnostics(design: Design, libs: SymbolLibrary) -> list[Diagnostic]:
    """Surface symbol/net naming problems while the schematic can still change."""
    from .names import check_names

    try:
        issues = check_names(design, libs)
    except Exception as exc:  # optional check, never kill a run
        return [
            Diagnostic(
                "NAME-000",
                "warning",
                "design",
                f"name check unavailable: {exc}",
                source="names",
            )
        ]
    return [
        Diagnostic(
            issue.code,
            issue.severity,
            issue.target,
            issue.message,
            hint=issue.evidence,
            source="names",
        )
        for issue in issues
    ]


def _record_behavior(
    store: RunStore, design: Design, libs: SymbolLibrary
) -> "BehaviorReport | None":
    """Run the built-in DC operating-point check and persist its artifacts."""
    from .behavior import simulate

    try:
        report = simulate(design, libs)
    except Exception as exc:
        _log(f"  behaviour simulation unavailable: {exc}")
        return None
    store.save_json("07_behavior.json", report.to_dict())
    if report.spice:
        store.save_text("07_behavior.cir", report.spice)
    return report


def _behavior_diagnostics(report: "BehaviorReport") -> list[Diagnostic]:
    return [
        Diagnostic(
            check.id,
            check.severity if check.severity in {"error", "warning"} else "error",
            check.target,
            check.message,
            hint=check.evidence,
            source="simulation",
        )
        for check in report.failed
    ]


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
    knowledge = _knowledge("design", prompt)
    messages = design_messages(
        prompt,
        catalog,
        blocks_text(prompt=prompt) if mode == "block" else "",
        plan_brief,
        knowledge,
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
            messages = repair_messages(
                payload if isinstance(payload, dict) else {}, [issue], catalog, knowledge
            )
            continue
        diagnostics = validate(design, libs)
        diagnostics.extend(_contract_diagnostics(design, libs))
        diagnostics.extend(_name_diagnostics(design, libs))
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
            messages = repair_messages(design.to_dict(), [issue], catalog, knowledge)
            continue
        if not bad:
            report = _record_behavior(store, design, libs)
            if report is not None:
                behavior_bad = _behavior_diagnostics(report)
                if behavior_bad:
                    diagnostics.extend(behavior_bad)
                    _log(f"  attempt {attempt}: {len(behavior_bad)} behaviour error(s)")
                    messages = repair_messages(
                        design.to_dict(),
                        [d.to_dict() for d in behavior_bad],
                        catalog,
                        knowledge,
                    )
                    continue
            return design, diagnostics, payload
        _log(f"  attempt {attempt}: {len(bad)} validation error(s)")
        messages = repair_messages(
            design.to_dict(), [d.to_dict() for d in diagnostics], catalog, knowledge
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
    _LOGGER.set(options.logger)
    _EVENT_SINK.set(options.event_sink)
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

    from .design_brief import apply_brief_to_design, build_brief

    brief = build_brief(model_prompt)
    store.save_json("00_design_brief.json", brief.to_dict())
    if brief.text():
        plan_brief = "\n\n".join(part for part in (plan_brief, brief.text()) if part)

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
    _infer_blocks(design, libs)
    board_notes = apply_brief_to_design(design, brief)
    for note in board_notes:
        _log(f"      brief: {note}")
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
        apply_brief_to_design(design, brief)
        store.save_json("02_design_reviewed.json", design.to_dict())
        diagnostics = validate(design, libs)
        store.save_json("02_diagnostics_reviewed.json", [d.to_dict() for d in diagnostics])
        _log(f"      verdict={review1.verdict} issues={len(review1.issues)}")
    else:
        _log("[2/6] 跳过第一轮审批 (--no-review)")

    _log("[3/6] 发射 KiCad 原理图 + ERC / 网表回读")
    _event("stage", "生成并校验原理图", step=3, total=6)
    tools = _make_tools(options, cli)
    schematic = store.path("schematic.kicad_sch")
    emitter = SchematicEmitter(libs)
    #: Emit from the electrically complete IR: stacked hidden pads sit on their
    #: net and no-connect pins are split out of nets, so what we draw is what
    #: the PCB and the netlist round-trip see.  The model's own IR stays intact
    #: for diagnostics and repair prompts.
    coverage = expand(design, libs)
    if coverage.dropped_nc:
        _log(
            "      no-connect pins removed from nets: "
            + ", ".join(t for pins in coverage.dropped_nc.values() for t in pins)
        )
    design = coverage.expanded
    erc_items: list[dict] = []
    erc_diags: list[Diagnostic] = []
    verify_diags: list[Diagnostic] = []
    geom_diags: list[Diagnostic] = []
    emit_result = None
    repairs: list[dict] = []
    pending_repair: dict | None = None
    netlist_path = store.path("netlist.net")
    layout_info: dict = {"requested": options.layout, "engine": "classic", "scores": {}}
    chosen_engine: str | None = None
    schematic_clean = False
    rounds_used = 0
    all_errors: list[Diagnostic] = []
    visual_blockers: list[Diagnostic] = []
    visual_warnings: list[Diagnostic] = []
    visual_notes: list[str] = []
    visual_unavailable = False
    visual_adoptions = 0
    visual_reviews = 0
    review2 = None
    #: The schematic must be rebuilt until *both* the deterministic checks and
    #: the visual reviewer are clean.  Keep enough budget for an ERC/netlist
    #: round, a visual round and one warning-adoption round.
    max_rounds = max(options.max_repairs, 4)
    best_error_count: int | None = None
    stalled_rounds = 0

    for attempt in range(max_rounds + 1):
        rounds_used = attempt + 1
        stage = None
        if chosen_engine is None:
            emit_result, chosen_engine, layout_info = _emit_best(
                design, libs, emitter, options, schematic, tools
            )
            layout_info["requested"] = options.layout
            _log(
                "      layout engine={engine} clean={clean} score={score} ({detail})".format(
                    engine=layout_info["engine"],
                    clean=layout_info.get("clean"),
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
                "engine": chosen_engine,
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

        geom_diags = audit_schematic(schematic, design.ir, libs)
        geom_errors = [d for d in geom_diags if d.is_error]
        erc_items = tools.erc(schematic, store.path("erc.json"))
        erc_diags = erc_to_diagnostics(erc_items)
        erc_errors = [d for d in erc_diags if d.is_error]
        verify_diags = []
        try:
            net = tools.export_netlist(schematic, netlist_path)
            verify_diags = check_netlist(design.ir, libs, net)
        except KicadError as exc:
            _log(f"      netlist export failed: {exc}")
        verify_errors = [d for d in verify_diags if d.is_error]
        design_errors = errors_of(validate(design, libs))
        all_errors = design_errors + geom_errors + erc_errors + verify_errors

        if pending_repair is not None:
            pending_repair["after"] = len(all_errors)
            repairs.append(pending_repair)
            pending_repair = None

        store.save_json("05_erc_diagnostics.json", [d.to_dict() for d in erc_diags])
        store.save_json("05b_geom_diagnostics.json", [d.to_dict() for d in geom_diags])
        store.save_json("07_netlist_check.json", [d.to_dict() for d in verify_diags])
        _log(
            f"      校验 设计={len(design_errors)} 几何={len(geom_errors)} "
            f"ERC={len(erc_errors)} 网表={len(verify_errors)}"
        )
        _event(
            "tool",
            "原理图全量校验",
            tool="kicad_pcb_agent",
            summary=(
                f"设计 {len(design_errors)} / 几何 {len(geom_errors)} / "
                f"ERC {len(erc_errors)} / 网表 {len(verify_errors)}"
            ),
            violations=[d.message for d in all_errors[:8]],
        )

        if not all_errors:
            # The drawing is electrically clean; now make the rendered page
            # pass an independent visual review before PCB work may start.
            if not options.review:
                schematic_clean = True
                break
            gate_png = None
            try:
                gate_png = tools.render_png(schematic, store.path("schematic.png"))
            except Exception:
                try:
                    gate_pdf = tools.export_pdf(schematic, store.path("schematic.pdf"))
                    gate_png = pdf_to_png(gate_pdf, store.path("schematic.png"))
                except Exception as exc:
                    _log(f"      视觉审查无法渲染（不视为通过）: {exc}")
            if gate_png is None:
                visual_unavailable = True
                visual_notes.append("原理图渲染失败，视觉审查未能执行；确定性检查已通过")
                schematic_clean = True
                break
            review2 = None
            try:
                review2 = review_visual(
                    client, model_prompt, design.to_dict(), gate_png, None
                )
                store.save_json("06_review_visual.json", review2.to_dict())
                visual_reviews += 1
            except Exception as exc:
                _log(f"      视觉审查调用失败: {exc}")
            if review2 is None or _visual_unavailable(review2):
                # An unreachable vision endpoint must not be mistaken for an
                # approved drawing.  Deterministic checks still gate the PCB;
                # the run is reported as a warning, never as a silent pass.
                visual_unavailable = True
                visual_notes.append("视觉审查服务不可用；确定性检查已通过，但未做视觉签核")
                _log("      视觉审查不可用：不记为视觉通过，最终状态降级为 warning")
                review2 = None
                schematic_clean = True
                break
            visual_errors = _visual_diagnostics(review2)
            visual_warnings = _visual_warnings(review2)
            _log(
                f"      视觉审查 verdict={review2.verdict} "
                f"errors={len(visual_errors)} warnings={len(visual_warnings)}"
            )
            if visual_errors:
                if attempt >= max_rounds:
                    _log(
                        f"      视觉审查仍有 {len(visual_errors)} 个 error，"
                        "原理图不视为通过，PCB 将被阻断"
                    )
                    visual_blockers = visual_errors
                    break
                all_errors = visual_errors
                stage = "visual_repair"
            elif visual_warnings and visual_adoptions < 1 and attempt < max_rounds:
                # Adopt the reviewer's concrete suggestions once.  On the next
                # pass the deterministic gate runs again; if only harmless
                # warnings remain they are recorded, not looped forever.
                visual_adoptions += 1
                all_errors = visual_warnings
                stage = "visual_repair"
                _log(
                    f"      采纳视觉审查建议 {len(visual_warnings)} 条，返工一轮"
                )
            else:
                schematic_clean = True
                if visual_warnings:
                    visual_notes.append(
                        f"视觉建议 {len(visual_warnings)} 条已复核，保留为非阻断意见"
                    )
                break

        # Deterministic errors (or adopted visual warnings) must be repaired.
        count = len(all_errors)
        if stage != "visual_repair":
            if best_error_count is not None and count >= best_error_count:
                stalled_rounds += 1
            else:
                stalled_rounds = 0
            best_error_count = count if best_error_count is None else min(best_error_count, count)
            if stalled_rounds >= 2:
                _log(
                    f"      连续 {stalled_rounds + 1} 轮错误数没有下降"
                    f"（仍有 {count} 个），停止无效返工"
                )
                break
        if attempt >= max_rounds:
            _log(f"      自动返工 {max_rounds} 轮后仍有 {len(all_errors)} 个问题")
            break

        if stage is None:
            stage = (
                "erc_repair"
                if erc_errors
                else "geom_repair"
                if geom_errors
                else "netlist_repair"
                if verify_errors
                else "design_repair"
            )
        _log(
            f"      自动返工 {attempt + 1}/{max_rounds}（{stage}，"
            f"{len(all_errors)} 个问题）"
        )
        _event(
            "tool",
            "自动返工",
            tool="llm",
            summary=f"第 {attempt + 1} 轮：按 {stage} 报告修补设计（{len(all_errors)} 个问题）",
            violations=[d.message for d in all_errors[:6]],
        )
        payload = _repair(
            client,
            catalog,
            design.to_dict(),
            [d.to_dict() for d in all_errors][:24],
            stage=stage,
        )
        if payload is None:
            repairs.append(
                {
                    "round": attempt + 1,
                    "stage": stage.replace("_repair", ""),
                    "before": count,
                    "after": count,
                    "summary": "模型未返回可用的修补",
                }
            )
            if stage == "visual_repair" and not any(
                d.is_error for d in all_errors
            ):
                # Only advisory warnings remained and the repair model could
                # not produce a fix: accept the electrically clean drawing
                # and keep the cosmetic notes instead of failing the release.
                schematic_clean = True
                visual_notes.append(
                    f"视觉建议 {count} 条未能自动修复，已记录为改进项"
                )
            break
        store.save_json(f"05_repair{attempt}.json", payload)
        try:
            design = _design_from_payload(payload)
        except SchemaError as exc:
            repairs.append(
                {
                    "round": attempt + 1,
                    "stage": stage.replace("_repair", ""),
                    "before": count,
                    "after": count,
                    "summary": f"修补 JSON 无效：{exc}",
                }
            )
            break
        diagnostics = validate(design, libs)
        store.save_json(
            f"05_repair{attempt}_diagnostics.json",
            [d.to_dict() for d in diagnostics],
        )
        pending_repair = {
            "round": attempt + 1,
            "stage": stage.replace("_repair", ""),
            "before": count,
            "after": 0,
            "summary": f"按 {stage} 报告修补设计",
        }

    _log(
        f"      原理图门禁：{'通过（0 错误）' if schematic_clean else '未通过'}"
        f"，返工 {len(repairs)} 轮"
    )

    artifacts: dict[str, str] = {
        "erc": "erc.json",
        "prompt_trace": "prompt_trace.jsonl",
    }
    pdf = png = svg_path = None
    analysis_summary = None
    analyzer_diags: list[Diagnostic] = []
    if not schematic_clean:
        # The run is a diagnostic result, not a deliverable.  Withhold every
        # drawing artifact so a schematic full of ERC errors cannot be opened
        # or screenshotted as if it were the answer.
        withheld = len(all_errors) or len(visual_blockers) or 1
        # Remove drawings that an earlier interrupted attempt (or a reused run
        # id) may have left here: a withheld run must not expose a board.
        for stale in (
            "schematic.pdf",
            "schematic.png",
            "pcb.kicad_pcb",
            "pcb.png",
            "pcb3d.png",
            "bom.csv",
            "netlist.net",
        ):
            try:
                store.path(stale).unlink(missing_ok=True)
            except OSError:
                pass
        for stale_dir in ("svg", "pcb"):
            shutil.rmtree(store.path(stale_dir), ignore_errors=True)
        artifacts["withheld"] = "schematic-not-clean"
        _log(
            "[4/6] 原理图未通过门禁：不导出 PDF/SVG/PNG/网表/BOM，"
            f"仅保留错误报告（{withheld} 项）"
        )
        _event(
            "gate",
            "原理图未通过，已阻止交付",
            reason="原理图返工后仍有错误；图纸与 PCB 均未生成，请查看错误报告",
            remaining=withheld,
        )
    else:
        artifacts["schematic"] = schematic.name
        _log("[4/6] 导出 PDF / SVG / 网表 / BOM")
        _event("stage", "导出图纸与网表", step=4, total=6)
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
        artifacts["netlist"] = netlist_path.name
        problems = [d for d in verify_diags if d.is_error]
        _log(f"      netlist round-trip: {len(problems)} mismatch(es)")
        _event(
            "tool",
            "网表回读校验",
            tool="kicad_pcb_agent.verify",
            summary=f"{len(problems)} 处不一致",
            mismatches=[f"{d.code} {d.target}: {d.message}" for d in problems[:8]],
        )
        try:
            bom = tools.export_bom(schematic, store.path("bom.csv"))
            artifacts["bom"] = bom.name
        except KicadError as exc:
            _log(f"      BOM export failed: {exc}")

        if options.analyzer:
            _log("[4b/6] kicad-happy 独立分析（电源树/去耦/ESD/几何连通）")
            _event("stage", "独立规则分析", step=4, total=6)
            try:
                analysis = external.analyze_schematic(
                    schematic, store.path("08_analyzer.json")
                )
                analysis_summary = external.summary(analysis)
                analyzer_diags = external.to_diagnostics(
                    analysis, strict=options.strict_analyzer
                )
                store.save_json("08_analyzer_summary.json", analysis_summary)
                store.save_json(
                    "08_analyzer_diagnostics.json",
                    [d.to_dict() for d in analyzer_diags],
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
    pcb_audit: dict | None = None
    pcb_review = None
    pcb_schematic_change = False
    pcb_blocked = bool(options.pcb and not schematic_clean)
    pcb_blocked_reason = (
        f"视觉审查仍有 {len(visual_blockers)} 个 error，按流程不进入 PCB 绘制"
        if pcb_blocked and visual_blockers
        else "原理图仍有确定性错误（设计/几何/ERC/网表），按流程不进入 PCB 绘制"
        if pcb_blocked
        else None
    )
    if options.pcb and not pcb_blocked:
        #: Functional contract, DC behaviour and name hygiene are cheaper to
        #: fix on the schematic than after copper exists.  This gate is the
        #: "catch it before the PCB" half of the rebuild policy.
        try:
            from .pcb_rebuild import pre_pcb_gate

            gate = pre_pcb_gate(design, libs)
            store.save_json("09_pre_pcb_gate.json", gate.to_dict())
            if not gate.ok:
                pcb_blocked = True
                pcb_blocked_reason = (
                    "功能契约/行为仿真/命名检查未通过，按流程不进入 PCB；"
                    "请先在原理图阶段修正"
                )
                _event(
                    "gate",
                    "PCB 已阻断（原理图级问题）",
                    reason=pcb_blocked_reason,
                    violations=[
                        f"{e.get('code')} {e.get('target')}: {e.get('message')}"
                        for e in gate.errors[:8]
                    ],
                )
                _log(
                    f"[4c/6] PCB 已阻断：{len(gate.errors)} 个原理图级问题，"
                    "先修原理图再重跑"
                )
        except Exception as exc:  # noqa: BLE001 - gate is advisory, not fatal
            _log(f"[4c/6] pre-PCB gate skipped: {exc}")

    if pcb_blocked:
        _log("[4c/6] PCB 绘制已阻断：原理图未通过校验，先返工原理图")
        _event(
            "gate",
            "PCB 已阻断",
            reason=pcb_blocked_reason,
            remaining=len(all_errors),
        )
    elif options.pcb:
        _log("[4c/6] PCB 封装、布局与布线（pcbnew + A* 正交走线）")
        _event("stage", "PCB 布局布线", step=4, total=6)
        try:
            from .pcb import build_pcb
            from .pinmap import expand as _expand_pins

            #: Keep every alias pad in the board view.  A symbol may stack
            #: several *distinct* footprint pads on one drawing coordinate
            #: (MSOP-8 OUT = 1/2/3); collapsing them to a canonical pin would
            #: leave pads 2/3 floating.  ``pcb._net_pads`` already expands a
            #: symbol pin name to every pad number and de-duplicates, so the
            #: physical view is only needed by netlist comparison, not here.
            board_design = _expand_pins(design, libs).expanded
            pcb_dir = store.path("pcb")
            pcb_dir.mkdir(parents=True, exist_ok=True)
            pcb_result = build_pcb(board_design, libs, pcb_dir)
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
            try:
                from .pcb_audit import audit as _audit_board

                pcb_audit = _audit_board(pcb_result, board_design, libs, pcb_dir)
                store.save_json("11_pcb_audit.json", pcb_audit)
                pcb_summary = (pcb_audit or {}).get("summary") or {}
                pcb_finding_count = (
                    (pcb_summary.get("failure_count") or 0)
                    + (pcb_summary.get("warning_count") or 0)
                    + (pcb_summary.get("info_count") or 0)
                )
                _log(
                    "      PCB 审查 verdict={verdict} findings={findings} "
                    "score={score}".format(
                        verdict=pcb_summary.get("verdict"),
                        findings=pcb_finding_count,
                        score=pcb_summary.get("score"),
                    )
                )
                _event(
                    "tool",
                    "PCB 深度审查",
                    tool="kicad_pcb_agent.pcb_audit",
                    summary=pcb_summary.get("headline")
                    or f"{pcb_finding_count} 条发现",
                    findings=[
                        f"{f.get('severity')} {f.get('category')}: "
                        f"{f.get('title') or f.get('message') or f.get('code')}"
                        for f in (pcb_audit or {}).get("findings", [])[:8]
                    ],
                )
            except Exception as exc:  # noqa: BLE001 - audit is advisory here
                _log(f"      PCB audit failed: {exc}")
            if options.review:
                try:
                    from .pcb_review import review_pcb

                    preview_png = pcb_result.get("preview")
                    pcb_review = review_pcb(
                        client,
                        model_prompt,
                        design.to_dict(),
                        pcb_audit or {},
                        png_path=Path(preview_png) if preview_png else None,
                        drc=drc,
                    )
                    store.save_json("11_pcb_review.json", pcb_review)
                    try:
                        from .review_policy import design_repair_issues

                        feedback_issues = list((pcb_review or {}).get("issues") or [])
                        store.save_json(
                            "11_pcb_feedback.json",
                            {
                                "blocking": bool((pcb_review or {}).get("blocking")),
                                "design_repair": design_repair_issues(feedback_issues),
                                "layout_repair": [
                                    issue
                                    for issue in feedback_issues
                                    if str(issue.get("failure_mode") or "")
                                    in {"unrouted", "dfm", "unmet_constraint"}
                                ],
                            },
                        )
                    except Exception as exc:  # noqa: BLE001 - feedback is advisory
                        _log(f"      PCB feedback classification failed: {exc}")
                    _log(
                        f"      PCB 评审 verdict={(pcb_review or {}).get('verdict')} "
                        f"issues={len((pcb_review or {}).get('issues') or [])}"
                    )
                    try:
                        from .pcb_rebuild import decide_rebuild

                        rebuild = decide_rebuild(pcb_review, pcb_audit, drc)
                        store.save_json("12_pcb_rebuild.json", rebuild.to_dict())
                        if rebuild.action == "schematic_change":
                            pcb_schematic_change = True
                            _log(
                                "      PCB 审查要求修改原理图：已停止自动改图，"
                                "保留原理图/PCB 一致性"
                            )
                            _event(
                                "warning",
                                "PCB 审查要求修改原理图",
                                message=rebuild.message,
                                issues=[
                                    f"{i.get('code')} {i.get('message')}"
                                    for i in rebuild.design_issues[:8]
                                ],
                            )
                        elif rebuild.action == "relayout" and pcb_result:
                            old_order = os.environ.get("KICAD_PCB_AGENT_ROUTE_ORDER")
                            os.environ["KICAD_PCB_AGENT_ROUTE_ORDER"] = rebuild.retry_order
                            try:
                                candidate = build_pcb(
                                    board_design, libs, pcb_dir / "retry"
                                )
                            finally:
                                if old_order is None:
                                    os.environ.pop("KICAD_PCB_AGENT_ROUTE_ORDER", None)
                                else:
                                    os.environ["KICAD_PCB_AGENT_ROUTE_ORDER"] = old_order
                            new_drc = candidate.get("drc") or {}
                            old_score = int(drc.get("errors") or 0) * 10 + int(
                                drc.get("unconnected") or 0
                            )
                            new_score = int(new_drc.get("errors") or 0) * 10 + int(
                                new_drc.get("unconnected") or 0
                            )
                            store.save_json("12_pcb_retry.json", candidate)
                            if new_score < old_score:
                                pcb_result = candidate
                                drc = new_drc
                                board_file = Path(str(candidate.get("board") or ""))
                                if board_file.is_file():
                                    shutil.copyfile(
                                        board_file, store.path("pcb.kicad_pcb")
                                    )
                                    pcb_result["board_workspace"] = str(
                                        store.path("pcb.kicad_pcb")
                                    )
                                for key, name in (
                                    ("preview", "pcb.png"),
                                    ("preview3d", "pcb3d.png"),
                                ):
                                    src = Path(str(candidate.get(key) or ""))
                                    if src.is_file():
                                        shutil.copyfile(src, store.path(name))
                                pcb_audit = _audit_board(
                                    candidate, board_design, libs, pcb_dir / "retry"
                                )
                                store.save_json("10_pcb.json", candidate)
                                store.save_json("11_pcb_audit.json", pcb_audit)
                                _event(
                                    "tool",
                                    "PCB 自动重建",
                                    tool="kicad_pcb_agent.pcb",
                                    summary=(
                                        f"网序 {rebuild.retry_order}："
                                        f"{old_score} -> {new_score}（越小越好）"
                                    ),
                                    errors=new_drc.get("errors"),
                                    unconnected=new_drc.get("unconnected"),
                                )
                                _log(
                                    "      PCB 自动重建已采用更优布局："
                                    f"{old_score} -> {new_score}"
                                )
                            else:
                                _log(
                                    "      PCB 自动重建未优于原板，保留原板："
                                    f"{old_score} <= {new_score}"
                                )
                    except Exception as exc:  # noqa: BLE001 - rebuild is best effort
                        _log(f"      PCB rebuild decision failed: {exc}")
                except Exception as exc:  # noqa: BLE001
                    _log(f"      PCB review failed: {exc}")
        except Exception as exc:  # PCB stage must never kill the schematic run
            _log(f"      PCB stage skipped: {exc}")
            _event("warning", "PCB 阶段失败", message=str(exc))

    if options.review and png and review2 is None:
        _log("[5/6] 子智能体第二轮审批（渲染图视觉审查）")
        _event("stage", "渲染视觉审查", step=5, total=6)
        review2 = review_visual(client, model_prompt, design.to_dict(), png, analysis_summary)
        visual_reviews += 1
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
    pcb_drc = (pcb_result or {}).get("drc") or {}
    pcb_dirty = bool(
        pcb_result
        and (int(pcb_drc.get("errors") or 0) > 0 or int(pcb_drc.get("unconnected") or 0) > 0)
    )
    deterministic_failed = bool(validation_errors or erc_errors or verify_errors or geom_errors)
    gated_analyzer = bool(options.strict_analyzer and analyzer_errors)
    pcb_review_failed = bool(
        pcb_schematic_change
        or (
            pcb_review
            and (
                pcb_review.get("blocking")
                or str(pcb_review.get("verdict") or "").lower() == "fail"
            )
        )
    )
    pcb_hidden = bool(pcb_result and (pcb_dirty or pcb_review_failed))
    if pcb_hidden:
        for _name in ("pcb.png", "pcb3d.png"):
            _target = store.path(_name)
            if _target.is_file():
                _target.unlink()
        pcb_result["preview"] = None
        pcb_result["preview3d"] = None
        _log("      PCB 未通过 DRC/评审：隐藏板图，仅保留源文件与审查报告")
    status = _final_status(
        deterministic_failed=deterministic_failed,
        gated_analyzer=gated_analyzer,
        reviews_enabled=options.review,
        review1=review1,
        review2=review2,
        pcb_dirty=pcb_dirty,
        pcb_review_failed=pcb_review_failed,
        pcb_blocked=pcb_blocked,
        visual_failed=bool(visual_blockers),
        visual_unavailable=visual_unavailable,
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

    gate = {
        "schematic_clean": schematic_clean,
        "schematic_errors": len(
            list(validation_errors)
            + list(erc_errors)
            + list(verify_errors)
            + list(geom_errors)
        )
        + len(visual_blockers),
        "repair_rounds": len(repairs),
        "pcb_drawn": pcb_result is not None,
        "pcb_blocked": pcb_blocked,
        "pcb_dirty": pcb_dirty,
        "pcb_hidden": pcb_hidden,
        "pcb_review_blocking": pcb_review_failed,
        "pcb_schematic_change_required": pcb_schematic_change,
        "pcb_drc_errors": (pcb_result or {}).get("drc", {}).get("errors") if pcb_result else None,
        "reason": (
            pcb_blocked_reason
            if pcb_blocked
            else "PCB 未通过 DRC/评审，板图已隐藏，仅保留审查报告"
            if pcb_hidden
            else "确定性检查 0 错误，但视觉审查不可用（未做视觉签核）"
            if visual_unavailable
            else "原理图 0 错误，已通过门禁"
            if schematic_clean
            else "视觉审查未通过"
            if visual_blockers
            else "原理图返工后仍有错误"
        ),
        "visual_unavailable": visual_unavailable,
        "visual_notes": visual_notes,
        "visual_reviews": visual_reviews,
        "visual_adoptions": visual_adoptions,
        "intent_failures": list((pcb_result or {}).get("intent_failures") or []),
    }
    pcb_audit_diags: list[dict] = []
    if pcb_audit:
        try:
            from .pcb_audit import audit_to_diagnostics

            pcb_audit_diags = audit_to_diagnostics(pcb_audit)
        except Exception:  # noqa: BLE001 - advisory only
            pcb_audit_diags = []
    pipeline_info = {
        "generation": {
            "attempts": len(list(store.dir.glob("01_*attempt*.json"))) or 1,
        },
        "review_netlist": {
            "verdict": review1.verdict if review1 else None,
            "issues": len(review1.issues) if review1 else 0,
        },
        "schematic_gate": {
            "rounds": rounds_used,
            "clean": schematic_clean,
            "errors": gate["schematic_errors"],
            "design": len(validation_errors),
            "geometry": len(geom_errors),
            "erc": len(erc_errors),
            "netlist": len(verify_errors),
            "repairs": repairs,
            "visual_reviews": visual_reviews,
            "visual_adoptions": visual_adoptions,
            "visual_unavailable": visual_unavailable,
            "visual_warnings": len(visual_warnings),
            "visual_notes": visual_notes,
        },
        "pcb": {
            "drawn": pcb_result is not None,
            "blocked": pcb_blocked,
            "drc_errors": pcb_drc.get("errors"),
            "unconnected": pcb_drc.get("unconnected"),
            "footprints": (pcb_result or {}).get("footprints"),
            "intent": design.ir.layout.to_dict(),
            "intent_failures": gate["intent_failures"],
            "audit_verdict": ((pcb_audit or {}).get("summary") or {}).get("verdict")
            or (pcb_audit or {}).get("verdict"),
        },
        "review_visual": {
            "verdict": review2.verdict if review2 else None,
            "issues": len(review2.issues) if review2 else 0,
            "unavailable": visual_unavailable,
            "adoptions": visual_adoptions,
        },
    }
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
        "pcb_audit": pcb_audit,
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
            ]
            + [{**item, "source": "pcb_audit"} for item in pcb_audit_diags],
            limit=8,
        ),
        "plan": plan.to_dict() if plan else None,
        "plan_review": plan_review.to_dict() if plan_review else None,
        "reviews_enabled": options.review,
        "review1": localize_review(review1.to_dict()) if review1 else None,
        "review2": localize_review(review2.to_dict()) if review2 else None,
        "gate": gate,
        "repairs": repairs,
        "pipeline": pipeline_info,
        "pcb_review": pcb_review,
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
