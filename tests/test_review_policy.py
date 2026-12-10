from kicad_pcb_agent.review_policy import apply_evidence_policy, design_repair_issues


def test_unsupported_p0_is_downgraded() -> None:
    issues = [{"code": "", "priority": "P0", "severity": "error", "evidence": ""}]
    out = apply_evidence_policy(issues)
    assert out[0]["priority"] == "P1"
    assert out[0]["severity"] == "warning"
    assert "policy_note" in out[0]


def test_supported_p0_stays() -> None:
    issues = [{"code": "KEEP-001", "priority": "P0", "severity": "error", "evidence": "track crosses zone"}]
    out = apply_evidence_policy(issues)
    assert out[0]["priority"] == "P0"


def test_design_repair_only_returns_design_modes() -> None:
    issues = [
        {"failure_mode": "wrong_value", "code": "PWR-FB-001"},
        {"failure_mode": "unrouted", "code": "CONN-001"},
        {"failure_mode": "dfm", "code": "KEEP-001"},
    ]
    assert [i["code"] for i in design_repair_issues(issues)] == ["PWR-FB-001"]
