"""Offline tests for the PCB review schema and deterministic overrule."""

from __future__ import annotations

import json
from typing import Any

import pytest

from kicad_pcb_agent.pcb_review import (
    _normalise,
    _normalise_full,
    _parse_checklist,
    _parse_issues,
    deterministic_issues,
    review_pcb,
)


def _finding(
    code: str,
    severity: str = "error",
    target: str = "U1",
    evidence: str = "measured evidence",
) -> dict[str, str]:
    return {
        "code": code,
        "severity": severity,
        "category": "connectivity" if code != "A120" else "power",
        "target": target,
        "message": f"{code} 问题",
        "evidence": evidence,
        "fix": f"修复 {code}",
    }


def _full_checklist(fail_ids: set[int] | None = None) -> list[dict[str, Any]]:
    failed = fail_ids or set()
    return [
        {
            "id": i,
            "name": f"检查项 {i}",
            "status": "fail" if i in failed else "pass",
            "evidence": "audit/DRC evidence",
        }
        for i in range(1, 13)
    ]


def _audit(findings: list[dict[str, str]], score: int | None = None) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "warning_count": sum(1 for item in findings if item.get("severity") == "warning"),
    }
    if score is not None:
        summary["score"] = score
    return {"findings": findings, "summary": summary}


class FakeClient:
    def __init__(self, content: str) -> None:
        self.content = content
        self.messages: list[dict[str, Any]] = []
        self.kwargs: dict[str, Any] = {}

    def chat(self, messages: list[dict[str, Any]], **kwargs: Any) -> str:
        self.messages = messages
        self.kwargs = kwargs
        return self.content


def test_parse_issues_priority_and_severity_contract() -> None:
    issues = _parse_issues(
        {
            "issues": [
                {
                    "code": "P101",
                    "severity": "error",
                    "priority": "P1",
                    "category": "power",
                    "target": "VBUS",
                    "message": "主线太细",
                    "evidence": "0.25mm < 0.78mm",
                    "fix": "加宽",
                    "impact": "满载掉压",
                },
                {
                    "code": "P102",
                    "severity": "error",
                    "category": "connectivity",
                    "target": "SYS",
                    "message": "未布通",
                    "evidence": "connected_pads=1/3",
                    "fix": "补线",
                },
                {
                    "code": "P103",
                    "severity": "error",
                    "priority": "P2",
                    "category": "dfm",
                    "target": "J1",
                    "message": "丝印",
                    "evidence": "无极性标记",
                    "fix": "加丝印",
                },
                {
                    "code": "P104",
                    "severity": "warning",
                    "category": "thermal",
                    "target": "U1",
                    "message": "去耦远",
                    "evidence": "12mm",
                    "fix": "移近",
                },
                {
                    "code": "P105",
                    "severity": "error",
                    "priority": "P0",
                    "category": "drc",
                    "target": "GND",
                    "message": "猜测短路",
                    "evidence": "",
                    "fix": "检查",
                },
            ]
        }
    )
    assert [issue["priority"] for issue in issues] == ["P1", "P0", "P2", "P1", "P1"]
    assert [issue["severity"] for issue in issues] == [
        "warning",
        "error",
        "info",
        "warning",
        "warning",
    ]
    assert issues[0]["impact"] == "满载掉压"
    assert issues[1]["evidence"] == "connected_pads=1/3"
    for issue in issues:
        assert {"code", "priority", "severity", "target", "message", "evidence", "impact", "fix"} <= set(issue)


def test_checklist_defaults_and_status_normalisation() -> None:
    assert _parse_checklist({}) == []
    assert _parse_checklist({"checklist": "not-a-list"}) == []
    checklist = _parse_checklist(
        {
            "checklist": [
                {"name": "主芯片/关键器件与需求一致性", "status": "PASS", "evidence": "U1 BQ24075"},
                {"name": "电源链逐段", "status": "失败", "evidence": "VBUS 0/3 pads"},
                {"name": "去耦电容", "status": "n/a", "evidence": "无去耦电容"},
                {"name": "丝印", "status": "unknown", "evidence": ""},
                {"name": "", "status": "pass", "evidence": "x"},
                "not-a-dict",
            ]
        }
    )
    assert [row["status"] for row in checklist] == ["pass", "fail", "na", "na"]
    assert checklist[0]["name"] == "主芯片/关键器件与需求一致性"
    assert checklist[1]["evidence"] == "VBUS 0/3 pads"


def test_normalise_merges_forced_blocker_and_keeps_checklist() -> None:
    audit = _audit(
        [
            _finding("A110", "error", "VBUS", "VBUS connected_pads=0/3"),
            _finding("A120", "warning", "3V3", "0.2mm < 0.5mm"),
        ],
        score=42,
    )
    payload = {
        "verdict": "pass",
        "score": 88,
        "blocking": False,
        "summary": "模型结论",
        "checklist": _full_checklist({2}),
        "issues": [
            {
                "code": "A110",
                "priority": "P2",
                "severity": "info",
                "category": "power",
                "target": "VBUS",
                "message": "模型漏判为小问题",
                "evidence": "",
                "fix": "",
            }
        ],
    }
    result = _normalise_full(payload, audit)
    a110 = next(issue for issue in result["issues"] if issue["code"] == "A110")
    assert (a110["priority"], a110["severity"]) == ("P0", "error")
    assert a110["evidence"] == "VBUS connected_pads=0/3"
    a120 = next(issue for issue in result["issues"] if issue["code"] == "A120")
    assert (a120["priority"], a120["severity"]) == ("P1", "warning")
    assert result["verdict"] == "fail"
    assert result["blocking"] is True
    assert result["score"] == 88  # explicit score is preserved
    failed = next(item for item in result["checklist"] if item["id"] == 2)
    assert failed["status"] == "fail"


def test_score_clamp_and_fallback() -> None:
    def score_for(value: Any) -> int:
        return _normalise_full(
            {"verdict": "pass", "score": value, "issues": []}, _audit([], score=42)
        )["score"]

    assert score_for(150) == 100
    assert score_for(-3) == 0
    assert score_for(87.6) == 88
    assert score_for("abc") == 42
    assert score_for(True) == 42


@pytest.mark.parametrize("code", ["A101", "A103", "A110", "A111", "A120"])
def test_fail_codes_always_force_fail(code: str) -> None:
    audit = _audit([_finding(code, "error", "VBUS")], score=61)
    result = _normalise_full(
        {"verdict": "pass", "summary": "模型认为通过", "issues": [], "checklist": []},
        audit,
    )
    assert result["verdict"] == "fail"
    assert result["blocking"] is True
    assert result["issues"][0]["priority"] == "P0"
    assert result["issues"][0]["severity"] == "error"


def test_a120_warning_is_reported_as_p1_not_blocking() -> None:
    audit = _audit([_finding("A120", "warning", "3V3", "0.2mm < 0.5mm")])
    result = _normalise_full(
        {"verdict": "pass", "summary": "模型认为通过", "issues": [], "checklist": []},
        audit,
    )
    assert result["verdict"] == "warning"
    assert result["blocking"] is False
    assert result["issues"][0]["priority"] == "P1"
    assert result["score"] == 70


def test_any_error_finding_forces_p0() -> None:
    audit = _audit([_finding("KEEP-001", "error", "USB_DP_CON")])
    forced = deterministic_issues(audit)
    assert forced and forced[0]["code"] == "KEEP-001"
    assert forced[0]["priority"] == "P0"


def test_deterministic_issues_keep_old_three_value_normaliser() -> None:
    audit = _audit([_finding("A110", "error", "VBUS")])
    forced = deterministic_issues(audit)
    assert forced and forced[0]["priority"] == "P0"
    verdict, summary, issues = _normalise(
        {"verdict": "pass", "summary": "", "issues": []}, audit
    )
    assert verdict == "fail"
    assert summary
    assert issues[0]["code"] == "A110"


def test_review_pcb_with_fake_client_returns_new_fields() -> None:
    payload = {
        "verdict": "warning",
        "score": 82,
        "blocking": False,
        "summary": "板子可布通，但 I2C 控制未实现。",
        "checklist": _full_checklist({1}),
        "issues": [
            {
                "code": "P101",
                "priority": "P1",
                "severity": "warning",
                "category": "connectivity",
                "target": "U1",
                "message": "需求要求 I2C 充电控制，实际 BQ24075RGT 无 I2C 接口",
                "evidence": "BOM U1=BQ24075RGT；网络表无 SDA/SCL",
                "impact": "无法动态设置充电电流和读取状态",
                "fix": "改用 BQ24295 或增加外部 I2C 充电控制器",
                "checklist_id": 1,
            }
        ],
    }
    client = FakeClient(json.dumps(payload, ensure_ascii=False))
    design = {
        "spec": {
            "title": "充电板",
            "board_type": "charger",
            "supply": "USB 5V",
            "functions": ["5V 输入", "1A 充电"],
            "constraints": ["库中无 BQ24295，选用 BQ24075RGT 替代"],
        },
        "ir": {
            "components": [
                {
                    "ref": "U1",
                    "value": "BQ24075RGT",
                    "lib_id": "kicad_pcb_agent:BQ24075RGT",
                    "footprint": "Package_DFN_QFN:QFN-16",
                    "block": "charger",
                    "notes": "替代 BQ24295",
                }
            ],
            "nets": [
                {"name": "VBUS", "class": "power", "pins": ["J1.1", "U1.1"]},
                {"name": "SDA", "class": "signal", "pins": ["U1.5", "J2.3"]},
            ],
        },
    }
    review = review_pcb(client, "需要 BQ24295，通过 I2C 控制充电", design, None, None, None)
    assert review["gate"] == "pcb"
    assert review["score"] == 82
    assert review["blocking"] is False
    assert review["checklist"][0]["status"] == "fail"
    assert review["issues"][0]["priority"] == "P1"
    assert review["raw"]["payload"] == payload
    assert client.kwargs["stage"] == "pcb_reviewer"
    prompt = client.messages[-1]["content"]
    assert "需求功能" in prompt
    assert "设计约束/已知替代" in prompt
    assert "BQ24075RGT" in prompt
    assert "VBUS [power]" in prompt


def test_review_pcb_offline_has_all_new_fields() -> None:
    audit = _audit([_finding("A110", "error", "VBUS")], score=37)
    review = review_pcb(None, "", {}, audit, None, None)
    assert review["verdict"] == "fail"
    assert review["blocking"] is True
    assert review["checklist"] == []
    assert review["score"] == 37
    assert review["issues"][0]["priority"] == "P0"
    assert review["raw"] == {"offline": True}


def test_review_pcb_offline_a120_warning_does_not_pass() -> None:
    audit = _audit([_finding("A120", "warning", "3V3", "0.2mm < 0.5mm")])
    review = review_pcb(None, "", {}, audit, None, None)
    assert review["verdict"] == "warning"
    assert review["blocking"] is False
    assert review["issues"][0]["priority"] == "P1"


def test_review_pcb_invalid_json_fails_closed() -> None:
    review = review_pcb(FakeClient("not-json"), "", {}, None, None, None)
    assert review["verdict"] == "fail"
    assert review["blocking"] is True
    assert review["checklist"] == []
    assert review["score"] == 0
    assert review["issues"][0]["code"] == "R900"
    assert review["issues"][0]["priority"] == "P0"
    assert len(review["raw"]["attempts"]) == 2
