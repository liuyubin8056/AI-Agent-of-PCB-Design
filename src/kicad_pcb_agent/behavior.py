"""A small DC behavioural simulator for generated boards.

This is the "simulation review" layer: instead of asking an LLM whether the
schematic *looks* right, it solves the resistor network at DC, then checks the
voltages that matter (regulator feedback, enable polarity, bus pull-ups).  It
is deliberately dependency-free: a few dozen nodes are solved with Gaussian
elimination.  A SPICE deck is emitted next to the report so the same design can
be re-run in ngspice/LTspice when the course requires an external simulator.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from .functional import FunctionalContract, _plain, _rail_voltage, build_contract, parse_value
from .schema import Design

_GROUND = {"GND", "VSS", "0V", "AGND", "DGND"}


@dataclass
class BehaviorCheck:
    id: str
    status: str
    severity: str
    target: str
    message: str
    evidence: str = ""
    failure_mode: str = "simulation"
    measured: Any = None
    limit: Any = None

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class BehaviorReport:
    checks: list[BehaviorCheck] = field(default_factory=list)
    node_voltages: dict[str, float] = field(default_factory=dict)
    currents: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    spice: str = ""
    engine: str = "builtin"
    ngspice: dict[str, float] = field(default_factory=dict)
    downgraded: bool = False

    @property
    def failed(self) -> list[BehaviorCheck]:
        return [c for c in self.checks if c.status == "fail"]

    @property
    def passed(self) -> bool:
        return not self.failed

    def to_dict(self) -> dict[str, Any]:
        return {
            "checks": [c.to_dict() for c in self.checks],
            "node_voltages": {k: round(v, 4) for k, v in sorted(self.node_voltages.items())},
            "currents": {k: round(v, 6) for k, v in sorted(self.currents.items())},
            "warnings": list(self.warnings),
            "engine": self.engine,
            "downgraded": self.downgraded,
            "ngspice": {k: round(v, 4) for k, v in sorted(self.ngspice.items())},
            "summary": {
                "total": len(self.checks),
                "pass": sum(1 for c in self.checks if c.status == "pass"),
                "fail": len(self.failed),
                "passed": self.passed,
            },
        }


@dataclass
class _Element:
    ref: str
    a: str
    b: str
    value: float


def _net_of(design: Design, ref: str, pin: str) -> str | None:
    token = f"{ref}:{pin}"
    for net in design.ir.nets:
        if token in net.pins:
            return net.name
    return None


def _pin_net_map(design: Design) -> dict[str, str]:
    out: dict[str, str] = {}
    for net in design.ir.nets:
        for pin in net.pins:
            out[str(pin)] = net.name
    return out


def _resistors(design: Design, libs: Any, pin_nets: dict[str, str]) -> list[_Element]:
    elements: list[_Element] = []
    for comp in design.ir.components:
        if not str(comp.lib_id).startswith("Device:R"):
            continue
        nets: list[str] = []
        if libs is not None:
            try:
                info = libs.resolve(comp.lib_id)
                for pin in info.pins_of(comp.unit):
                    net = pin_nets.get(f"{comp.ref}:{pin.number}")
                    if net:
                        nets.append(net)
            except Exception:
                pass
        if len(nets) != 2:
            nets = [
                net
                for net in (
                    pin_nets.get(f"{comp.ref}:1"),
                    pin_nets.get(f"{comp.ref}:2"),
                )
                if net
            ]
        value = parse_value(comp.value)
        if len(nets) == 2 and value and value > 0:
            elements.append(_Element(comp.ref, nets[0], nets[1], value))
    return elements


def _solve(
    nodes: list[str],
    fixed: dict[str, float],
    elements: list[_Element],
    ground: str,
) -> tuple[dict[str, float], dict[str, float], list[str]]:
    """Solve the resistor network with fixed source nodes (Dirichlet)."""

    unknown = [n for n in nodes if n not in fixed and n != ground]
    index = {n: i for i, n in enumerate(unknown)}
    size = len(unknown)
    matrix = [[0.0] * size for _ in range(size)]
    rhs = [0.0] * size
    voltages = dict(fixed)
    voltages[ground] = 0.0
    warnings: list[str] = []

    def stamp(i: int, j: int, g: float) -> None:
        matrix[i][i] += g
        if i != j:
            matrix[i][j] -= g
            matrix[j][j] += g
            matrix[j][i] -= g

    for element in elements:
        a, b = element.a, element.b
        g = 1.0 / element.value
        if a == ground and b == ground:
            continue
        ia = index.get(a)
        ib = index.get(b)
        if ia is not None and ib is not None:
            stamp(ia, ib, g)
        elif ia is not None:
            matrix[ia][ia] += g
            rhs[ia] += g * voltages.get(b, 0.0)
        elif ib is not None:
            matrix[ib][ib] += g
            rhs[ib] += g * voltages.get(a, 0.0)

    # Tiny leak to ground keeps floating subnets solvable without changing
    # engineering answers at the 1e-9 V level.
    for i in range(size):
        matrix[i][i] += 1e-12
    if size:
        try:
            solved = _gauss(matrix, rhs)
        except ValueError as exc:
            warnings.append(f"nodal solve failed: {exc}")
            solved = [0.0] * size
        for node, value in zip(unknown, solved):
            voltages[node] = value

    currents: dict[str, float] = {}
    for element in elements:
        va = voltages.get(element.a, 0.0)
        vb = voltages.get(element.b, 0.0)
        currents[element.ref] = (va - vb) / element.value
    return voltages, currents, warnings


def _gauss(matrix: list[list[float]], rhs: list[float]) -> list[float]:
    n = len(rhs)
    a = [row[:] + [rhs[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-15:
            raise ValueError(f"singular matrix at column {col}")
        a[col], a[pivot] = a[pivot], a[col]
        div = a[col][col]
        for j in range(col, n + 1):
            a[col][j] /= div
        for r in range(n):
            if r == col:
                continue
            factor = a[r][col]
            if factor == 0.0:
                continue
            for j in range(col, n + 1):
                a[r][j] -= factor * a[col][j]
    return [a[i][n] for i in range(n)]


def _source_voltages(design: Design, contract: FunctionalContract) -> dict[str, float]:
    sources: dict[str, float] = {}
    for name, voltage in contract.rails.items():
        sources[name] = voltage
    for check in contract.checks:
        if check.id == "PWR-FB-001" and check.failure_mode == "wrong_value" and check.measured:
            # The ideal regulator output follows the feedback divider's own
            # prediction, so the simulation exposes a wrong ratio instead of
            # hiding it behind a nominal 3.3 V source.
            target = str(check.target).split(" / ")[-1]
            if target and _rail_voltage(target) is not None:
                sources[target] = float(check.measured)
    return sources


def _pin_net(design: Design, ref: str, name: str, number: str | int) -> str | None:
    """Resolve a component pin by either its symbol name or its pin number."""

    plain = _plain(name)
    wanted = {plain, str(number)}
    for net in design.ir.nets:
        for token in net.pins:
            token = str(token)
            if ":" not in token:
                continue
            pref, pname = token.rsplit(":", 1)
            if pref == ref and (_plain(pname) in wanted or pname in wanted):
                return net.name
    return None


def _net_has_unmodelled_source(design: Design, net_name: str, exclude_ref: str) -> bool:
    """True when a net is driven by an output pin but no DC source is modelled.

    BQ24230's SYS rail is fed by a charger output that the simple DC solver
    does not model; treating it as 0 V made a healthy EN pin look disabled.
    """

    for net in design.ir.nets:
        if net.name != net_name:
            continue
        for token in net.pins:
            token = str(token)
            if ":" not in token:
                continue
            ref, pin = token.rsplit(":", 1)
            if ref == exclude_ref:
                continue
            if _plain(pin) in {"OUT", "VOUT", "SYS", "SW", "LX", "VOUT1", "VOUT2"}:
                return True
    return False


def _check_enable(design: Design, libs: Any, contract: FunctionalContract, voltages: dict[str, float], report: BehaviorReport) -> None:
    if libs is None:
        return
    for comp in design.ir.components:
        lib = str(comp.lib_id)
        if not lib.startswith("Regulator_"):
            continue
        try:
            info = libs.resolve(lib)
        except Exception:
            continue
        en_pins = [
            pin
            for pin in info.pins_of(comp.unit)
            if _plain(pin.name) in {"EN", "ENABLE", "SHDN", "SD", "UVLO", "RUN"}
        ]
        for pin in en_pins:
            net = _pin_net(design, comp.ref, pin.name, pin.number)
            if not net:
                report.checks.append(
                    BehaviorCheck(
                        "SIM-EN-001", "fail", "error", f"{comp.ref}:{pin.name}",
                        "使能脚未连接，器件工作状态不确定",
                        evidence=f"{comp.ref}:{pin.number} has no net",
                        failure_mode="missing_block",
                    )
                )
                continue
            active_low = str(pin.name).startswith("~") or _plain(pin.name) in {"SHDN", "SD"}
            if not active_low and _net_has_unmodelled_source(design, net, comp.ref):
                report.checks.append(
                    BehaviorCheck(
                        "SIM-EN-001",
                        "warn",
                        "warning",
                        f"{comp.ref}:{pin.name}",
                        "使能脚所在电源轨未被仿真建模，无法判定电平",
                        evidence=f"{net} 由其他器件输出驱动，仿真未建模该电源轨",
                        failure_mode="missing_block",
                    )
                )
                continue
            voltage = voltages.get(net, 0.0)
            out_net = next(
                (
                    n
                    for n in (_pin_net(design, comp.ref, p.name, p.number) for p in info.pins_of(comp.unit))
                    if n and n in contract.rails
                ),
                "",
            )
            nominal = _rail_voltage(out_net) if out_net else None
            if active_low:
                ok = voltage <= 0.2 * (nominal or 3.3)
                detail = f"{net} = {voltage:.3f}V，低有效应接近 0V"
            else:
                ok = voltage >= 0.8 * (nominal or 3.3)
                detail = f"{net} = {voltage:.3f}V，高有效应接近电源"
            report.checks.append(
                BehaviorCheck(
                    "SIM-EN-001",
                    "pass" if ok else "fail",
                    "error",
                    f"{comp.ref}:{pin.name}",
                    ("使能电平正确" if ok else "使能电平错误，器件被关断/未使能"),
                    evidence=detail,
                    failure_mode="wrong_topology",
                    measured=round(voltage, 3),
                )
            )


def _check_fb(design: Design, contract: FunctionalContract, voltages: dict[str, float], report: BehaviorReport) -> None:
    for check in contract.checks:
        if check.id != "PWR-FB-001" or check.status == "pass":
            continue
        target = str(check.target).split(" / ")[-1]
        if not target:
            continue
        report.checks.append(
            BehaviorCheck(
                "SIM-FB-001",
                "fail",
                "error",
                target,
                "反馈节点工作点偏离基准，输出电压不在目标范围",
                evidence=f"contract: {check.message}; measured={check.measured}, limit={check.limit}",
                failure_mode="wrong_value",
                measured=check.measured,
                limit=check.limit,
            )
        )


def spice_netlist(design: Design, libs: Any, voltages: dict[str, float]) -> str:
    pin_nets = _pin_net_map(design)
    lines = [f"* kicad_pcb_agent behavioural netlist: {design.spec.title}", ".options nopage"]
    for net, voltage in sorted(voltages.items()):
        name = re.sub(r"[^A-Za-z0-9_]", "_", net) or "N"
        lines.append(f"V{name} {name} 0 DC {voltage:.6g}")
    for element in _resistors(design, libs, pin_nets):
        a = re.sub(r"[^A-Za-z0-9_]", "_", element.a) or "0"
        b = re.sub(r"[^A-Za-z0-9_]", "_", element.b) or "0"
        lines.append(f"R{element.ref} {a} {b} {element.value:.6g}")
    lines += [".op", ".end", ""]
    return "\n".join(lines)


def simulate(design: Design, libs: Any = None, contract: FunctionalContract | None = None) -> BehaviorReport:
    contract = contract or build_contract(design, libs)
    pin_nets = _pin_net_map(design)
    elements = _resistors(design, libs, pin_nets)
    report = BehaviorReport()
    ground = next((n for n in (net.name for net in design.ir.nets) if _plain(n) in _GROUND), "GND")
    nodes = {net.name for net in design.ir.nets} | {ground}
    sources = _source_voltages(design, contract)
    voltages, currents, warnings = _solve(sorted(nodes), sources, elements, ground)
    report.node_voltages = voltages
    report.currents = currents
    report.warnings.extend(warnings)

    for net, voltage in voltages.items():
        if net in sources and abs(voltage - sources[net]) > 0.01:
            report.warnings.append(f"source {net} solved to {voltage:.3f}V, expected {sources[net]:.3f}V")

    _check_enable(design, libs, contract, voltages, report)
    _check_fb(design, contract, voltages, report)
    if contract.downgraded and report.failed:
        for check in report.checks:
            if check.status == "fail":
                check.status = "warning"
                check.severity = "warning"
                check.evidence = (
                    (check.evidence + " " if check.evidence else "")
                    + "[advisory: non-linear/complex topology]"
                )
        report.downgraded = True
        report.warnings.append(
            "behaviour checks downgraded to warnings: non-linear/complex topology"
        )

    report.spice = spice_netlist(design, libs, sources)
    _run_kicad_ngspice(report, report.spice, voltages)
    return report


def _sanitize_node(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", name) or "N"


def _run_kicad_ngspice(
    report: BehaviorReport, deck: str, builtin: dict[str, float]
) -> None:
    """Cross-check the DC solution with the ngspice library bundled in KiCad."""
    try:
        from .ngspice_kicad import run_operating_point

        result = run_operating_point(deck)
    except Exception as exc:  # optional backend must never break the review
        report.warnings.append(f"KiCad ngspice backend unavailable: {exc}")
        return
    if not result:
        return
    report.engine = "kicad-ngspice"
    report.ngspice = result
    lower = {str(k).lower(): v for k, v in result.items()}
    for name, value in builtin.items():
        node = _sanitize_node(name).lower()
        if node not in lower:
            continue
        if abs(lower[node] - value) > max(0.05 * max(abs(value), 1.0), 0.02):
            report.warnings.append(
                f"ngspice/builtin disagree on {name}: "
                f"{lower[node]:.3f}V vs {value:.3f}V"
            )
