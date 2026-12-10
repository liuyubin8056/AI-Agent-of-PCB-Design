"""Plan stage: decide *what* to build before writing the netlist.

Inspired by "plan mode" workflows: the expensive mistakes in schematic
generation are structural (missing block, wrong part family, forgotten
decoupling, no way to connect the board to the outside world), not typos in a
pin name.  Asking the model for a short, reviewable plan first - and having a
second agent attack that plan - catches those before any geometry exists.

An unapproved or unavailable plan review blocks design generation; approved
plans are stored with the run and shown in the HTML report.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .llm import LLMClient, LLMError, parse_json_text
from .schema import SchemaError


class PlanError(RuntimeError):
    """The planner could not produce a usable plan (LLM, transport or schema)."""


@dataclass
class PlanPart:
    ref: str
    lib_id: str
    value: str = ""
    role: str = ""
    unit: int = 1

    @classmethod
    def from_dict(cls, data: Any) -> "PlanPart":
        if not isinstance(data, dict):
            raise SchemaError("plan.parts[] must be an object")
        ref = str(data.get("ref", "")).strip()
        lib_id = str(data.get("lib_id", "")).strip()
        if not ref or not lib_id:
            raise SchemaError("plan.parts[] needs ref and lib_id")
        unit = data.get("unit", 1)
        try:
            unit = max(1, int(unit))
        except (TypeError, ValueError) as exc:
            raise SchemaError("plan.parts[].unit must be an integer") from exc
        return cls(
            ref=ref,
            lib_id=lib_id,
            value=str(data.get("value", "")),
            role=str(data.get("role", "")),
            unit=unit,
        )

    def to_dict(self) -> dict:
        return {
            "ref": self.ref,
            "lib_id": self.lib_id,
            "value": self.value,
            "role": self.role,
            "unit": self.unit,
        }


@dataclass
class PlanBlock:
    name: str
    purpose: str = ""
    refs: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Any) -> "PlanBlock":
        if not isinstance(data, dict):
            raise SchemaError("plan.blocks[] must be an object")
        name = str(data.get("name", "")).strip()
        if not name:
            raise SchemaError("plan.blocks[].name is required")
        return cls(
            name=name,
            purpose=str(data.get("purpose", "")),
            refs=[str(r) for r in data.get("refs", []) or []],
            checks=[str(c) for c in data.get("checks", []) or []],
        )

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "purpose": self.purpose,
            "refs": list(self.refs),
            "checks": list(self.checks),
        }


@dataclass
class Plan:
    summary: str = ""
    blocks: list[PlanBlock] = field(default_factory=list)
    parts: list[PlanPart] = field(default_factory=list)
    rails: list[str] = field(default_factory=list)
    interfaces: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    acceptance: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Any) -> "Plan":
        if not isinstance(data, dict):
            raise SchemaError("plan must be an object")
        blocks = [PlanBlock.from_dict(b) for b in data.get("blocks", []) or []]
        parts = [PlanPart.from_dict(p) for p in data.get("parts", []) or []]
        if not parts and not blocks:
            raise SchemaError("plan needs at least one block or part")
        return cls(
            summary=str(data.get("summary", "")),
            blocks=blocks,
            parts=parts,
            rails=[str(x) for x in data.get("rails", []) or []],
            interfaces=[str(x) for x in data.get("interfaces", []) or []],
            assumptions=[str(x) for x in data.get("assumptions", []) or []],
            risks=[str(x) for x in data.get("risks", []) or []],
            acceptance=[str(x) for x in data.get("acceptance", []) or []],
        )

    def to_dict(self) -> dict:
        return {
            "summary": self.summary,
            "blocks": [b.to_dict() for b in self.blocks],
            "parts": [p.to_dict() for p in self.parts],
            "rails": list(self.rails),
            "interfaces": list(self.interfaces),
            "assumptions": list(self.assumptions),
            "risks": list(self.risks),
            "acceptance": list(self.acceptance),
        }

    def brief(self) -> str:
        """Compact checklist handed to the design stage."""
        lines = ["BUILD PLAN (agreed before layout; follow it, adjust only with reason):"]
        if self.summary:
            lines.append(f"summary: {self.summary}")
        for block in self.blocks:
            refs = ",".join(block.refs) or "-"
            lines.append(f"- block {block.name} [{refs}]: {block.purpose}")
        if self.parts:
            lines.append("parts:")
            for part in self.parts:
                unit = f" unit={part.unit}" if part.unit != 1 else ""
                role = f" ({part.role})" if part.role else ""
                lines.append(
                    f"  {part.ref} = {part.lib_id}{unit} value={part.value or '?'}{role}"
                )
        if self.rails:
            lines.append("rails: " + ", ".join(self.rails))
        if self.interfaces:
            lines.append("interfaces: " + ", ".join(self.interfaces))
        if self.acceptance:
            lines.append("acceptance:")
            lines.extend(f"  - {item}" for item in self.acceptance)
        return "\n".join(lines)


PLAN_SYSTEM = """You are the planning engineer for kicad_pcb_agent, a natural-language to KiCad compiler.

Do NOT write a netlist and do NOT place parts on a page. Write the build plan a
human reviewer would approve before layout starts:

1. Decompose the request into functional blocks (supply, timing, logic, output,
   interface, protection ...). Name each block and say what it must accomplish.
2. Choose concrete parts for every block. lib_id MUST come from the CATALOG
   below; never invent a lib_id. Give each part a ref, a value and a short role.
   Reuse the OPTIONAL BLOCKS where they fit instead of inventing new circuits.
3. List the rails and how the board connects to the outside world (connectors for
   inputs/outputs/power). A board with no connector has nothing driving it.
4. Write the acceptance checks a reviewer should apply (current limiting,
   decoupling, reset, unused inputs tied off, polarity, connector pinout ...).
5. Named devices are mandatory: if the request names a part family (ESP32-S3,
   STM32, OLED, LM75, DS18B20, SHT31, BME280 ...), the plan MUST contain a part
   with the matching catalog lib_id. A plan that quietly drops the named IC for
   connectors and passives is wrong even if it is otherwise buildable.
6. Implement every requested function exactly once. Do not add parts whose only
   purpose is an unrequested extra indicator, second status LED, spare test
   point or duplicate branch - those are the most common source of floating
   wires. Each block must map to a phrase in the request.
7. List assumptions and the top risks.

Be specific and compact. Return JSON only:
{"summary": "...",
 "blocks": [{"name": "power", "purpose": "...", "refs": ["U1"], "checks": ["..."]}],
 "parts": [{"ref": "U1", "lib_id": "74HC86", "value": "74HC86", "role": "...", "unit": 1}],
 "rails": ["+5V", "GND"],
 "interfaces": ["J1: inputs A,B,CIN"],
 "assumptions": ["..."], "risks": ["..."], "acceptance": ["..."]}
"""

PLAN_CRITIC_SYSTEM = """You are an independent reviewer of a build plan. You did not write it.

Check, in order:
1. COVERAGE: every function in the user request has a block; no block is decoration.
2. PARTS: each lib_id is plausible for its role, values are sane for the stated
   supply (LED resistors, timing RC, decoupling), and no obvious part is missing.
3. CONNECTIVITY: inputs and outputs reach connectors or defined rails; chips have
   power and ground; unconnected logic inputs are called out.
4. FEASIBILITY: the plan can be drawn with the catalog symbols; flag invented or
   unsuitable parts.
4b. NAMED PARTS: if the request names a device family, the plan must include it
   (P106 error when the named IC/mode is missing or replaced by a connector).
5. NO DUPLICATION: one function is implemented once. Two branches doing the same
   job (e.g. two LED+resistor indicator chains, two identical RC timers) is a P105
   error - the part count grows and the extra branch is often left dangling.
6. CLAIMS: do not promise numeric ranges, independent controls, or rail-to-rail
   output unless the parts and topology support them; state assumptions instead.

Return JSON only:
{"verdict": "pass" | "fail",
 "issues": [{"code": "P1xx", "severity": "error"|"warning",
             "target": "block or ref", "message": "...", "fix": "..."}],
 "summary": "one sentence"}
Use error only for problems that would make the resulting circuit wrong or
impossible to build; style preferences are warnings.
"""


def plan_messages(user_prompt: str, catalog: str, blocks: str) -> list[dict]:
    system = (
        PLAN_SYSTEM
        + "\n\nCATALOG (authoritative lib_id values):\n"
        + catalog
        + "\n\nOPTIONAL BLOCKS (reuse and renumber):\n"
        + (blocks or "(none)")
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user_prompt},
    ]


def plan_critic_messages(user_prompt: str, plan: Plan) -> list[dict]:
    return [
        {"role": "system", "content": PLAN_CRITIC_SYSTEM},
        {
            "role": "user",
            "content": (
                f"USER REQUEST:\n{user_prompt}\n\nBUILD PLAN:\n"
                + _dump(plan.to_dict())
            ),
        },
    ]


def _dump(data: Any) -> str:
    import json

    return json.dumps(data, ensure_ascii=False, indent=2)


def generate_plan(
    client: LLMClient,
    prompt: str,
    catalog: str,
    blocks: str,
    attempts: int = 2,
) -> Plan:
    """Ask for a plan, retrying once with the schema error as feedback."""
    messages = plan_messages(prompt, catalog, blocks)
    last_error = ""
    for _ in range(attempts):
        try:
            raw = client.chat(messages, max_tokens=6000, stage="planner")
            return Plan.from_dict(parse_json_text(raw))
        except (SchemaError, LLMError, json.JSONDecodeError) as exc:
            last_error = str(exc)
            messages = messages + [
                {
                    "role": "user",
                    "content": f"Your previous plan was rejected: {last_error}\n"
                    "Return the corrected JSON plan only.",
                }
            ]

    raise PlanError(last_error or "plan model returned no content")


@dataclass
class PlanReview:
    verdict: str = "pass"
    summary: str = ""
    issues: list[dict] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.verdict == "pass" and not any(
            i.get("severity") == "error" for i in self.issues
        )

    def to_dict(self) -> dict:
        return {
            "verdict": self.verdict,
            "summary": self.summary,
            "issues": list(self.issues),
            "passed": self.passed,
        }


def review_plan(client: LLMClient, prompt: str, plan: Plan, attempts: int = 2) -> PlanReview:
    messages = plan_critic_messages(prompt, plan)
    last: PlanReview | None = None
    for _ in range(attempts):
        try:
            payload = client.chat_json(messages, max_tokens=4000, stage="plan_reviewer")
        except (LLMError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        verdict = payload.get("verdict")
        issues = payload.get("issues")
        if (
            verdict not in {"pass", "fail"}
            or not isinstance(issues, list)
            or any(
                not isinstance(issue, dict)
                or issue.get("severity") not in {"error", "warning"}
                for issue in issues
            )
        ):
            continue
        last = PlanReview(
            verdict=verdict,
            summary=str(payload.get("summary", "")),
            issues=issues,
        )
        if last.passed or any(i.get("severity") == "error" for i in last.issues):
            return last
    if last is not None:
        return last
    return PlanReview(
        verdict="fail",
        summary="plan review unavailable",
        issues=[
            {
                "code": "P107",
                "severity": "error",
                "target": "plan review",
                "message": "The plan reviewer did not return valid JSON.",
                "fix": "Retry plan review before generating a schematic.",
            }
        ],
    )
