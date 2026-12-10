"""Adapter for the vendored kicad-happy analyzer.

The analyzer is a pure-stdlib script that reads a ``.kicad_sch`` and emits
deterministic findings with ``rule_id`` / ``confidence`` / ``evidence_source``.
It covers the layer ERC does not: power trees, decoupling, ESD, sourcing
evidence, test points and *geometric* connectivity near-misses.

It never replaces ERC here; its findings are reported next to ours and can
only influence ``status`` when ``--strict-analyzer`` is used.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from .validate import Diagnostic

#: Rule ids that are "normal" for a teaching project without a BOM lock; they
#: must not turn a run red (see docs/external-reference-evaluation.md §1.3).
NOISE_RULES = {
    "DS-001",
    "DS-002",
    "DS-003",
    "SS-001",
    "sourcing_gate",
    "LC-007",
}

#: Rules worth promoting to errors when strict mode is on.
STRICT_RULES = {"SP-001", "NT-001", "RS-001"}


def find_analyzer() -> Path | None:
    env = os.environ.get("KICAD_PCB_AGENT_ANALYZER")
    if env and Path(env).exists():
        return Path(env)
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / ".agents" / "skills" / "kicad" / "scripts" / "analyze_schematic.py"
        if candidate.exists():
            return candidate
    return None


def analyze_schematic(schematic: Path, out_json: Path) -> dict:
    """Run the analyzer; stdout/stderr go to a log file (no pipes)."""
    analyzer = find_analyzer()
    if analyzer is None:
        raise RuntimeError("kicad analyzer not found (set KICAD_PCB_AGENT_ANALYZER)")
    out_json = Path(out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    log = out_json.with_suffix(".log")
    with open(log, "w", encoding="utf-8") as handle:
        proc = subprocess.run(
            [
                sys.executable,
                str(analyzer),
                str(Path(schematic)),
                "--compact",
                "-o",
                str(out_json),
            ],
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=handle,
            cwd=str(analyzer.parent),
        )
    if proc.returncode != 0 or not out_json.exists():
        raise RuntimeError(f"analyzer failed (exit {proc.returncode}); see {log}")
    return json.loads(out_json.read_text(encoding="utf-8"))


def _target(finding: dict) -> str:
    for key in ("nets", "pins", "components"):
        values = finding.get(key) or []
        if values:
            return ",".join(str(v) for v in values[:3])
    return str(finding.get("detector", "analyzer"))


def to_diagnostics(analysis: dict, strict: bool = False) -> list[Diagnostic]:
    """Map analyzer findings onto the project's Diagnostic type."""
    diagnostics: list[Diagnostic] = []
    gates: list[dict] = list(analysis.get("findings") or [])
    # Geometric near-misses live in their own list; surface them as errors
    # because KiCad will silently ignore such "looks connected" wires.
    connectivity = analysis.get("connectivity_issues") or {}
    if isinstance(connectivity, dict):
        buckets = (
            "unconnected_pins",
            "single_pin_nets",
            "single_pin_net_findings",
            "multi_driver_nets",
        )
        for bucket in buckets:
            for issue in connectivity.get(bucket) or []:
                if isinstance(issue, dict):
                    text = str(issue.get("message") or issue.get("net") or bucket)
                    target = str(issue.get("net") or issue.get("pin") or bucket)
                else:
                    text = str(issue)
                    target = bucket
                gates.append(
                    {
                        "rule_id": "GEO-001",
                        "severity": "error",
                        "confidence": "deterministic",
                        "summary": text,
                        "nets": [target],
                    }
                )

    for finding in gates:
        rule = str(finding.get("rule_id", "AN-000"))
        upstream = str(finding.get("severity", "info")).lower()
        if rule in NOISE_RULES:
            severity = "warning"
        elif upstream == "error":
            severity = "error" if (strict and rule in STRICT_RULES) else "warning"
        elif upstream == "warning":
            severity = "warning"
        else:
            severity = "info"
        diagnostics.append(
            Diagnostic(
                code=f"AN:{rule}",
                severity=severity,
                target=_target(finding),
                message=str(finding.get("summary") or finding.get("description") or rule),
                hint=str(finding.get("evidence_source", "")),
                source="analyzer",
            )
        )
    return diagnostics


def _connectivity_count(analysis: dict) -> int:
    data = analysis.get("connectivity_issues") or {}
    if not isinstance(data, dict):
        return len(data) if isinstance(data, list) else 0
    buckets = ("unconnected_pins", "single_pin_nets", "single_pin_net_findings", "multi_driver_nets")
    return sum(len(data.get(bucket) or []) for bucket in buckets)


def summary(analysis: dict) -> dict:
    """Compact view for report.json and the HTML preview."""
    stats = analysis.get("statistics") or {}
    bom_lock = analysis.get("bom_lock") or {}
    coverage = analysis.get("test_coverage") or {}
    return {
        "schema_version": analysis.get("schema_version"),
        "total_findings": (analysis.get("summary") or {}).get("total_findings"),
        "by_severity": (analysis.get("summary") or {}).get("by_severity"),
        "trust_level": (analysis.get("trust_summary") or {}).get("trust_level"),
        "provenance_pct": (analysis.get("trust_summary") or {}).get("provenance_coverage_pct"),
        "components": stats.get("total_components"),
        "nets": stats.get("total_nets"),
        "wires": stats.get("total_wires"),
        "power_rails": stats.get("power_rails") or [],
        "bom_lock": bom_lock,
        "test_coverage": coverage,
        "connectivity_issues": _connectivity_count(analysis),
    }
