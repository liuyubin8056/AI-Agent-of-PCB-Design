"""The two independent review gates.

Gate 1 (netlist review) is a separate LLM call that only sees the design JSON,
the user request and authoritative pin tables.  Gate 2 (visual review) is a
separate vision call that only sees the rendered PNG plus a compact netlist
summary.  Neither call shares context with the designer.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .kicadlib import SymbolLibrary
from .llm import LLMClient, LLMError, image_message, repair_json_text
from .prompts import (
    fact_sheet,
    review1_messages,
    review2_text,
    REVIEWER2_SYSTEM,
)


@dataclass
class ReviewResult:
    gate: str
    verdict: str
    summary: str = ""
    issues: list[dict] = field(default_factory=list)
    raw: str = ""
    advisory: bool = False

    @property
    def passed(self) -> bool:
        return self.verdict == "pass"

    @property
    def has_errors(self) -> bool:
        return any(i.get("severity") == "error" for i in self.issues)

    def to_dict(self) -> dict:
        return {
            "gate": self.gate,
            "verdict": self.verdict,
            "summary": self.summary,
            "issues": self.issues,
            "passed": self.passed,
            "advisory": self.advisory,
        }


def _normalise(gate: str, data: dict, raw: str) -> ReviewResult:
    verdict = str(data.get("verdict", "")).strip().lower()
    if verdict not in ("pass", "fail"):
        verdict = "fail"
    issues = []
    for item in data.get("issues", []) or []:
        if not isinstance(item, dict):
            continue
        evidence = str(item.get("evidence", "") or "").strip()
        severity = "error" if item.get("severity") == "error" else "warning"
        if severity == "error" and not evidence:
            # No checkable evidence -> a suggestion, never a gate failure.
            severity = "warning"
        issues.append(
            {
                "code": str(item.get("code", "R000")),
                "severity": severity,
                "target": str(item.get("target", "")),
                "message": str(item.get("message", "")),
                "fix": str(item.get("fix", "")),
                "evidence": evidence,
            }
        )
    # The gate is about *evidenced errors*.  A reviewer that only lists cosmetic
    # warnings should not block the pipeline, otherwise taste stalls iterations.
    if any(i["severity"] == "error" for i in issues):
        verdict = "fail"
    elif verdict == "fail":
        verdict = "pass"
    return ReviewResult(
        gate=gate,
        verdict=verdict,
        summary=str(data.get("summary", "")),
        issues=issues,
        raw=raw,
    )


def _as_advisory(result: ReviewResult) -> ReviewResult:
    result.advisory = True
    for issue in result.issues:
        issue["severity"] = "warning"
    if result.verdict == "fail" or result.issues:
        result.verdict = "warning"
    return result


def review_netlist(
    client: LLMClient, libs: SymbolLibrary, user_prompt: str, design_dict: dict
) -> ReviewResult:
    facts = fact_sheet(libs, design_dict)
    messages = review1_messages(user_prompt, design_dict, facts)
    try:
        raw = client.chat(
            messages, json_mode=True, max_tokens=16000, stage="netlist_reviewer"
        )
        data = _parse_json(raw)
    except Exception as exc:  # network or malformed JSON -> does not pass
        return ReviewResult(
            gate="netlist",
            verdict="fail",
            summary=f"review call failed: {type(exc).__name__}: {exc}",
            issues=[
                {
                    "code": "R900",
                    "severity": "error",
                    "target": "reviewer",
                    "message": "netlist reviewer could not produce a verdict",
                    "fix": "check the LLM endpoint, then rerun",
                }
            ],
        )
    return _normalise("netlist", data, raw)


def review_visual(
    client: LLMClient,
    user_prompt: str,
    design_dict: dict,
    png_path: Path,
    analysis: dict | None = None,
) -> ReviewResult:
    messages = [
        {"role": "system", "content": REVIEWER2_SYSTEM},
        image_message(png_path, review2_text(user_prompt, design_dict, analysis)),
    ]
    last_error: Exception | None = None
    for attempt, json_mode in enumerate((True, False, True)):
        try:
            raw = client.chat(
                messages,
                json_mode=json_mode,
                max_tokens=16000 + attempt * 8000,
                stage="visual_reviewer",
            )
            data = _parse_json(raw)
            return _as_advisory(_normalise("visual", data, raw))
        except Exception as exc:  # truncated / empty answer -> retry
            last_error = exc
    return _as_advisory(
        ReviewResult(
            gate="visual",
            verdict="fail",
            summary=f"vision review call failed: {type(last_error).__name__}: {last_error}",
            issues=[
                {
                    "code": "R901",
                    "severity": "error",
                    "target": "reviewer",
                    "message": "visual reviewer could not produce a verdict",
                    "fix": "check vision support of the configured model",
                }
            ],
        )
    )


def _parse_json(raw: str) -> dict:
    """Parse the reviewer answer, repairing fences, trailing commas, truncation."""
    value = repair_json_text(raw)
    if value is not None:
        return value
    raise LLMError("reviewer returned invalid JSON: " + repr(raw[:200]))


def _strip_fence(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    return text
