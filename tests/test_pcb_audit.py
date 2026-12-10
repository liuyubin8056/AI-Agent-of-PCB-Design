"""Offline tests for the deterministic PCB audit.

No KiCad process is started here: the fixture is a real ``.kicad_pcb`` plus the
design IR and DRC report from the BQ24075 charger run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kicad_pcb_agent.pcb_audit import audit, audit_board, audit_to_diagnostics, format_audit
from kicad_pcb_agent.schema import Design

FIXTURES = Path(__file__).parent / "fixtures" / "pcb_bq24075"


@pytest.fixture(scope="module")
def audit_result() -> dict:
    design = Design.from_dict(
        json.loads((FIXTURES / "design.json").read_text(encoding="utf-8"))
    )
    drc = json.loads((FIXTURES / "pcb_drc.json").read_text(encoding="utf-8"))
    stats = json.loads((FIXTURES / "build.json").read_text(encoding="utf-8"))
    return audit_board(design, FIXTURES / "pcb.kicad_pcb", drc, stats.get("stats", {}), None)


def test_audit_has_all_top_level_keys(audit_result: dict) -> None:
    for key in ("board", "summary", "metrics", "nets", "components", "findings", "strengths", "coverage"):
        assert key in audit_result, key
    for key in ("width_mm", "height_mm", "area_mm2", "copper_layers", "layer_count"):
        assert key in audit_result["board"]
    for key in (
        "footprints", "pads", "nets", "tracks", "track_length_mm", "vias", "zones",
        "drc_errors", "drc_warnings", "unconnected", "min_track_width_mm",
        "power_track_min_width_mm", "via_count_per_net_max", "longest_net_mm",
    ):
        assert key in audit_result["metrics"]


def test_board_geometry_matches_fixture(audit_result: dict) -> None:
    board = audit_result["board"]
    assert board["width_mm"] == pytest.approx(78.54, abs=0.01)
    assert board["height_mm"] == pytest.approx(90.85, abs=0.01)
    assert board["area_mm2"] == pytest.approx(7135.4, abs=1.0)
    assert board["layer_count"] == 2


def test_counts_match_the_real_board(audit_result: dict) -> None:
    metrics = audit_result["metrics"]
    assert metrics["footprints"] == 14
    assert metrics["tracks"] == 86
    assert metrics["vias"] == 8
    assert metrics["zones"] == 0
    assert metrics["drc_errors"] == 2  # 1 clearance error + 1 unconnected item
    assert metrics["drc_warnings"] == 1
    assert metrics["unconnected"] == 1
    assert metrics["min_track_width_mm"] == pytest.approx(0.25)


def test_coverage_reports_missing_charger(audit_result: dict) -> None:
    coverage = audit_result["coverage"]
    assert coverage["design_pads"] == 45
    assert "U1" in coverage["missing_components"]
    assert any(token.startswith("U1:") for token in coverage["missing_pads"])
    assert coverage["missing_pads"], "the charger IC never made it onto this board"


def test_power_width_recommendation_is_numeric_and_sensible(audit_result: dict) -> None:
    nets = {net["name"]: net for net in audit_result["nets"]}
    vbus = nets["VBUS"]
    # 1A budget (BQ24075 ILIM=1.5k), IPC-2221 external, 10C rise, 1oz => 0.30mm.
    assert 0.25 <= vbus["recommended_width_mm"] <= 0.4
    assert vbus["tracks"] == 0  # never routed on this fixture board
    assert vbus["current_estimate_a"] == pytest.approx(1.0)
    sys_net = nets["SYS"]
    assert sys_net["min_width_mm"] == pytest.approx(0.25)
    assert 0.25 <= sys_net["recommended_width_mm"] <= 0.4
    power_findings = [f for f in audit_result["findings"] if f["code"] in ("A120", "A121")]
    # This fixture never routed VBUS, so an A120 is not mandatory; the numbers must still be real.
    for finding in power_findings:
        assert "I=" in finding["evidence"] and "basis=" in finding["evidence"]


def _a2_audit() -> dict:
    fixtures = Path(__file__).parent / "fixtures" / "pcb_a2_clean"
    design = Design.from_dict(json.loads((fixtures / "design.json").read_text(encoding="utf-8")))
    drc = json.loads((fixtures / "pcb_drc.json").read_text(encoding="utf-8"))
    return audit_board(design, fixtures / "pcb.kicad_pcb", drc, {"footprints": 14, "tracks": 144}, None)


def test_a2_clean_board_passes_power_audit() -> None:
    result = _a2_audit()
    summary = result["summary"]
    assert summary["verdict"] == "pass"
    # failure_count is authoritative and must not fold info findings in.
    assert summary["failure_count"] == 0
    assert summary["failure_count"] + summary["warning_count"] <= len(result["findings"])
    nets = {net["name"]: net for net in result["nets"]}
    for name in ("VBUS", "VBAT", "SYS", "+3V3"):
        net = nets[name]
        assert net["current_estimate_a"] in (0.6, 1.0), (name, net["current_estimate_a"])
        assert net["recommended_width_mm"] is not None
        assert 0.1 <= net["recommended_width_mm"] <= 0.5
    assert nets["VBUS"]["trunk_min_width_mm"] >= 0.4
    a120 = [f for f in result["findings"] if f["code"] == "A120"]
    assert not a120, [f["evidence"] for f in a120]
    a121 = [f for f in result["findings"] if f["code"] == "A121"]
    assert a121 and all(f["severity"] == "info" for f in a121)
    assert any("主干" in f["message"] for f in a121)


def test_findings_carry_evidence_and_actionable_fix(audit_result: dict) -> None:
    findings = audit_result["findings"]
    assert findings
    families = ("A1", "CONN-", "KEEP-", "PAD-MAP-", "BOARD-", "FUNC-", "CONSTRAINT-", "PWR-", "BUS-", "USB-", "IO-")
    for finding in findings:
        assert finding["code"].startswith(families), finding["code"]
        assert finding["severity"] in ("error", "warning", "info")
        assert finding["target"]
        assert finding["evidence"], finding
        assert finding["fix"], finding
    assert audit_result["summary"]["verdict"] in ("fail", "needs_work", "pass")
    assert 0 <= audit_result["summary"]["score"] <= 100


def test_format_audit_is_compact_chinese_text(audit_result: dict) -> None:
    text = format_audit(audit_result, limit=12)
    assert text.strip()
    assert len(text) <= 6000
    assert "VBUS" in text
    assert "mm" in text


def test_diagnostics_mapping_preserves_severity(audit_result: dict) -> None:
    diagnostics = audit_to_diagnostics(audit_result)
    assert diagnostics
    severities = {d["severity"] for d in diagnostics}
    assert severities <= {"error", "warning", "info"}
    assert all(d["source"] == "pcb_audit" for d in diagnostics)
    assert all(d["hint"] for d in diagnostics)
    errors = [d for d in diagnostics if d["severity"] == "error"]
    assert errors, "an unrouted net must surface as an error diagnostic"


def test_audit_wrapper_accepts_build_result(audit_result: dict) -> None:
    build = json.loads((FIXTURES / "build.json").read_text(encoding="utf-8"))
    build["board"] = str(FIXTURES / "pcb.kicad_pcb")
    build["drc"] = {"path": str(FIXTURES / "pcb_drc.json"), "errors": 2}
    design = Design.from_dict(
        json.loads((FIXTURES / "design.json").read_text(encoding="utf-8"))
    )
    result = audit(build, design)
    assert result["summary"]["verdict"] == "fail"
    assert result["metrics"]["drc_errors"] == 2
