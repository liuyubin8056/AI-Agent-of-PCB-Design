"""Functional-contract checks: does the netlist implement the requested circuit?

The PCB audit used to answer "is this board geometrically legal?".  That is not
the same question as "does this board work".  This module derives a small,
*component-class based* contract from the design (rails, regulator feedback,
enable polarity, bus pull-ups, USB-C CC, decoupling, connector-to-MCU paths)
and turns every unmet item into a finding with a failure mode.

Nothing here names a reference designator.  The rules are expressed with pin
roles and component classes, so they apply to any design that uses the same
kind of part.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from .config import functional_advisory
from .schema import Design

# Pin roles are matched by normalised name.  The list is intentionally about
# *roles* (feedback, enable, bus, supply) rather than one vendor's spelling.
_FB_PINS = ("FB", "ADJ", "SENSE", "VSENSE", "VFB", "FEEDBACK")
_EN_PINS = ("EN", "ENABLE", "SHDN", "SD", "UVLO", "EN/UVLO", "RUN", "ON/OFF")
_POWER_PIN_RE = re.compile(
    r"^(VDD|VCC|VIN|VBAT|V\+|AVDD|DVDD|VDDIO|VDDA|3V3|5V|1V8|VREG|VOUT)$",
    re.I,
)
_GROUND_PINS = {"GND", "VSS", "0V", "AGND", "DGND", "EP", "EPAD", "PAD"}
_CONNECTOR_RE = re.compile(r"^(J|P|CN|CON|X)\d", re.I)
_I2C_NET_RE = re.compile(r"(^|[_\-])(SDA|SCL)([_\-]|$)", re.I)
_CC_NET_RE = re.compile(r"(^|[_\-])CC[12]?([_\-]|$)", re.I)

# Reference voltages for common adjustable regulators.  This is component-class
# data, not a board-specific patch: a new regulator only needs one row here.
_VREF = {
    "ADP3336": 1.178,
    "ADP3338": 1.178,
    "LM317": 1.25,
    "LM1117": 1.25,
    "LM1086": 1.25,
    "AMS1117": 1.25,
    "TPS7A": 0.8,
    "TPS621": 0.8,
    "MP1584": 0.8,
    "MP2307": 0.925,
}
_DEFAULT_VREF = 1.2

_VALUE_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([pnumkKMGRr]?)\s*([FfΩ]?)\s*$")


def parse_value(text: Any) -> float | None:
    """Parse ``120k``, ``4.7k``, ``100nF``, ``10uF``, ``22R`` into SI units."""

    raw = str(text or "").strip().replace("μ", "u").replace("µ", "u")
    if not raw:
        return None
    # Values often arrive with tolerances/power ratings: "470R 0.5W 1%".
    # Parse the first token; a trailing note must not discard the resistance
    # (that made a 12V->3.3V divider invisible to the DC solver).
    raw = raw.split()[0]
    match = _VALUE_RE.match(raw)
    if not match:
        return None
    number = float(match.group(1))
    suffix = match.group(2)
    unit = match.group(3)
    if suffix in ("", "R", "r"):
        return number
    if suffix == "k" or suffix == "K":
        return number * 1e3
    if suffix == "M":
        return number * 1e6
    if suffix == "G":
        return number * 1e9
    if suffix == "m":
        return number * 1e-3
    if suffix == "u":
        return number * 1e-6
    if suffix == "n":
        return number * 1e-9
    if suffix == "p":
        return number * 1e-12
    return number if unit else None


def _plain(name: Any) -> str:
    text = str(name or "").strip()
    text = text.replace("~{", "").replace("}", "")
    return text.upper()


def _rail_voltage(name: str) -> float | None:
    text = _plain(name)
    match = re.search(r"(\d+)V(\d+)", text.replace(".", ""))
    if match:
        return float(f"{match.group(1)}.{match.group(2)}")
    match = re.search(r"([0-9]+(?:\.[0-9]+)?)V", text)
    if match:
        return float(match.group(1))
    if text in ("VBUS", "VIN", "VCC", "VDD") or text.startswith("+5"):
        return 5.0
    return None


def _is_power_name(name: str) -> bool:
    norm = _plain(name)
    return (
        norm in {"VBUS", "VIN", "VCC", "VDD", "GND", "VSS"}
        or norm.startswith("+")
        or norm.startswith("V")
        and any(ch.isdigit() for ch in norm)
    )


def _is_active_low(name: str) -> bool:
    raw = str(name or "")
    return raw.strip().startswith("~") or _plain(raw) in {"SHDN", "SD", "ENABLE"}


# A linear resistor network is a poor model for these classes.  Detecting them
# does not disable the checks; it marks the result advisory so an opt-in switch
# can downgrade a heuristic miss instead of blocking a sound design.
_COMPLEX_LIB_HINTS = (
    "switching",
    "regulator_switched",
    "diode",
    "mosfet",
    "transistor",
    "q_npn",
    "q_pnp",
    "q_nmos",
    "q_pmos",
    "bjt",
    "opamp",
    "operationalamplifier",
    "comparator",
    "triac",
    "scr",
    "igbt",
)


def is_complex_topology(design: Design) -> bool:
    """True when part of the design is non-linear for the internal DC model."""
    for comp in design.ir.components:
        lib = str(comp.lib_id or "").lower()
        if any(hint in lib for hint in _COMPLEX_LIB_HINTS):
            return True
    return False


@dataclass
class ContractCheck:
    id: str
    status: str  # pass | fail | warning | unknown
    severity: str
    target: str
    message: str
    evidence: str = ""
    failure_mode: str = "unknown"
    measured: Any = None
    limit: Any = None
    advisory: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "severity": self.severity,
            "target": self.target,
            "message": self.message,
            "evidence": self.evidence,
            "failure_mode": self.failure_mode,
            "measured": self.measured,
            "limit": self.limit,
            "advisory": self.advisory,
        }


@dataclass
class FunctionalContract:
    rails: dict[str, float] = field(default_factory=dict)
    checks: list[ContractCheck] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    downgraded: bool = False

    @property
    def failed(self) -> list[ContractCheck]:
        return [c for c in self.checks if c.status == "fail"]

    @property
    def passed(self) -> bool:
        return not self.failed

    def to_dict(self) -> dict[str, Any]:
        return {
            "rails": dict(self.rails),
            "checks": [c.to_dict() for c in self.checks],
            "warnings": list(self.warnings),
            "downgraded": self.downgraded,
            "summary": {
                "total": len(self.checks),
                "pass": sum(1 for c in self.checks if c.status == "pass"),
                "warning": sum(1 for c in self.checks if c.status == "warning"),
                "fail": sum(1 for c in self.checks if c.status == "fail"),
                "passed": self.passed,
            },
        }


class _View:
    """Small read-only view over the design for pin/net/value queries."""

    def __init__(self, design: Design, libs: Any = None):
        self.design = design
        self.libs = libs
        self.comps = {c.ref: c for c in design.ir.components}
        self.nets: dict[str, set[str]] = {}
        for net in design.ir.nets:
            self.nets[net.name] = {str(p) for p in net.pins}
        self._pins: dict[str, dict[str, str]] = {}
        self._pin_roles: dict[str, list[tuple[str, str]]] = {}
        if libs is not None:
            for comp in design.ir.components:
                try:
                    info = libs.resolve(comp.lib_id)
                except Exception:
                    continue
                for pin in info.pins_of(comp.unit):
                    name = _plain(pin.name)
                    if name and name not in ("~",):
                        self._pins.setdefault(comp.ref, {})[name] = str(pin.number)
                        self._pin_roles.setdefault(comp.ref, []).append((name, str(pin.name)))

    def pin_number(self, ref: str, name: str) -> str | None:
        return self._pins.get(ref, {}).get(_plain(name))

    def pin_names(self, ref: str) -> list[str]:
        return [name for name, _ in self._pin_roles.get(ref, [])]

    def value(self, ref: str) -> str:
        return str(self.comps[ref].value or "")

    def lib_id(self, ref: str) -> str:
        return str(self.comps[ref].lib_id or "")

    def net_of(self, ref: str, *names: str) -> str | None:
        wanted = {_plain(n) for n in names}
        for net, pins in self.nets.items():
            for pin in pins:
                if ":" not in pin:
                    continue
                pref, pname = pin.rsplit(":", 1)
                if pref == ref and _plain(pname) in wanted:
                    return net
        return None

    def net_of_pin(self, ref: str, pin: str) -> str | None:
        return self.net_of(ref, pin)

    def pins_on(self, net: str) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for pin in self.nets.get(net, set()):
            if ":" not in pin:
                continue
            ref, pname = pin.rsplit(":", 1)
            out.append((ref, pname))
        return out

    def refs_on(self, net: str) -> set[str]:
        return {ref for ref, _ in self.pins_on(net)}

    def other_pin(self, ref: str, net: str) -> tuple[str, str] | None:
        for other_ref, pname in self.pins_on(net):
            if other_ref == ref:
                continue
            return other_ref, pname
        return None

    def other_net_of(self, ref: str, net: str) -> str | None:
        """For a two-pin part on *net*, return the net on its other pin."""

        for other_net, pins in self.nets.items():
            if other_net == net:
                continue
            if any(p.rsplit(":", 1)[0] == ref for p in pins):
                return other_net
        return None

    def resistor_between(self, net_a: str, net_b: str) -> list[str]:
        found: list[str] = []
        for ref, comp in self.comps.items():
            if not str(comp.lib_id).startswith("Device:R"):
                continue
            pins = self.nets.get(net_a, set())
            if not any(p.rsplit(":", 1)[0] == ref for p in pins):
                continue
            if any(p.rsplit(":", 1)[0] == ref for p in self.nets.get(net_b, set())):
                found.append(ref)
        return found


def _vref_for(lib_id: str) -> float:
    for key, value in _VREF.items():
        if key.lower() in lib_id.lower():
            return value
    return _DEFAULT_VREF


def _check_regulators(view: _View, contract: FunctionalContract) -> None:
    for ref, comp in view.comps.items():
        lib = view.lib_id(ref)
        if not lib.startswith("Regulator_"):
            continue
        out_net = view.net_of(ref, "OUT", "VOUT", "VO")
        fb_net = view.net_of(ref, *_FB_PINS)
        if out_net and fb_net:
            top = view.resistor_between(out_net, fb_net)
            bottom = view.resistor_between(fb_net, "GND")
            r_top = parse_value(view.value(top[0])) if top else None
            r_bot = parse_value(view.value(bottom[0])) if bottom else None
            vref = _vref_for(lib)
            if r_top and r_bot and r_bot > 0:
                measured = vref * (1.0 + r_top / r_bot)
                target_v = _rail_voltage(out_net) or _rail_voltage(view.design.spec.supply)
                ok = target_v is None or abs(measured - target_v) <= max(0.05, target_v * 0.03)
                contract.checks.append(
                    ContractCheck(
                        "PWR-FB-001",
                        "pass" if ok else "fail",
                        "error",
                        f"{ref} / {out_net}",
                        (
                            f"反馈分压 {top[0] if top else '?'}={r_top:.0f}Ω / "
                            f"{bottom[0] if bottom else '?'}={r_bot:.0f}Ω → "
                            f"{measured:.3f}V" + (f"，目标 {target_v:.2f}V" if target_v else "")
                        ),
                        evidence=f"vref={vref:.3f}V, Rtop={r_top:.0f}Ω, Rbot={r_bot:.0f}Ω",
                        failure_mode="wrong_value",
                        measured=round(measured, 3),
                        limit=round(target_v, 3) if target_v else None,
                    )
                )
                if not ok:
                    contract.warnings.append(
                        f"{ref}: feedback divider yields {measured:.3f}V; adjust the resistor ratio"
                    )
            else:
                contract.checks.append(
                    ContractCheck(
                        "PWR-FB-001",
                        "fail",
                        "error",
                        ref,
                        "可调稳压器缺少输出-FB 上分压或 FB-GND 下分压电阻",
                        evidence=f"out_net={out_net}, fb_net={fb_net}, top={top}, bottom={bottom}",
                        failure_mode="missing_block",
                    )
                )

        en_net = view.net_of(ref, *_EN_PINS)
        if en_net:
            en_pins = [n for n in view.pin_names(ref) if _plain(n) in {_plain(x) for x in _EN_PINS}]
            active_low = any(_is_active_low(n) for n in en_pins)
            rail_v = _rail_voltage(en_net)
            tied_to_input = bool(rail_v and rail_v >= 2.5)
            if active_low and tied_to_input:
                contract.checks.append(
                    ContractCheck(
                        "PWR-EN-001",
                        "fail",
                        "error",
                        f"{ref} / {en_net}",
                        f"低有效使能脚 {en_pins[0] if en_pins else 'EN'} 直接接 {en_net}，器件被永久关断",
                        evidence=f"enable_net={en_net}, active_low=True, rail={rail_v}V",
                        failure_mode="wrong_topology",
                    )
                )
            elif active_low and _plain(en_net) in _GROUND_PINS:
                contract.checks.append(
                    ContractCheck(
                        "PWR-EN-001",
                        "pass",
                        "error",
                        f"{ref} / {en_net}",
                        "低有效使能脚接地，器件处于使能状态",
                        evidence=f"enable_net={en_net}, active_low=True",
                        failure_mode="wrong_topology",
                    )
                )
            elif not view.pins_on(en_net):
                contract.checks.append(
                    ContractCheck(
                        "PWR-EN-001",
                        "fail",
                        "error",
                        ref,
                        "使能/关断脚未连接",
                        evidence=f"{ref} enable pin has no net",
                        failure_mode="missing_block",
                    )
                )


def _check_buses(view: _View, contract: FunctionalContract) -> None:
    i2c = [n for n in view.nets if _I2C_NET_RE.search(n) and len(view.pins_on(n)) >= 2]
    power_nets = [n for n in view.nets if _is_power_name(n) or _rail_voltage(n)]
    ground = next((n for n in view.nets if _plain(n) in _GROUND_PINS), "GND")
    for net in i2c:
        pulls = []
        for rail in power_nets:
            if rail == net:
                continue
            for ref in view.resistor_between(net, rail):
                value = parse_value(view.value(ref))
                if value and 1000 <= value <= 10000:
                    pulls.append((ref, value))
        if not pulls:
            contract.checks.append(
                ContractCheck(
                    "BUS-PU-001",
                    "fail",
                    "error",
                    net,
                    "I2C 网络缺少 1k–10k 上拉电阻",
                    evidence=f"net={net}, pins={sorted(view.nets.get(net, []))}",
                    failure_mode="missing_block",
                )
            )
        else:
            contract.checks.append(
                ContractCheck(
                    "BUS-PU-001",
                    "pass",
                    "error",
                    net,
                    f"I2C 上拉 {pulls[0][0]}={pulls[0][1] / 1000:.1f}k",
                    evidence=str(pulls),
                    failure_mode="wrong_value",
                    measured=pulls[0][1],
                    limit="1k..10k",
                )
            )

    for net in view.nets:
        if not _CC_NET_RE.search(net):
            continue
        pulls = []
        for ref in view.resistor_between(net, ground):
            value = parse_value(view.value(ref))
            if value:
                pulls.append((ref, value))
        if not pulls:
            contract.checks.append(
                ContractCheck(
                    "USB-CC-001",
                    "fail",
                    "error",
                    net,
                    "USB-C CC 网络缺少对地 Rd 电阻",
                    evidence=f"net={net}",
                    failure_mode="missing_block",
                )
            )
        else:
            value = pulls[0][1]
            ok = 4500 <= value <= 5500
            contract.checks.append(
                ContractCheck(
                    "USB-CC-001",
                    "pass" if ok else "fail",
                    "error",
                    net,
                    f"CC 对地电阻 {pulls[0][0]}={value / 1000:.1f}k" + ("" if ok else "，应为 5.1k"),
                    evidence=str(pulls),
                    failure_mode="wrong_value",
                    measured=value,
                    limit="4.5k..5.5k",
                )
            )


def _check_decoupling(view: _View, contract: FunctionalContract) -> None:
    caps = [
        ref
        for ref, comp in view.comps.items()
        if str(comp.lib_id).startswith("Device:C")
    ]
    for ref, comp in view.comps.items():
        lib = view.lib_id(ref)
        if lib.startswith(("Device:", "Connector:", "power:")):
            continue
        for name in view.pin_names(ref):
            if not _POWER_PIN_RE.match(_plain(name)):
                continue
            net = view.net_of(ref, name)
            if not net or _plain(net) in _GROUND_PINS:
                continue
            nearby = [
                cap
                for cap in caps
                if net in view.nets and any(p.rsplit(":", 1)[0] == cap for p in view.nets[net])
                and (parse_value(view.value(cap)) or 0) >= 1e-7
            ]
            if not nearby:
                contract.checks.append(
                    ContractCheck(
                        "PWR-DEC-001",
                        "warning",
                        "warning",
                        f"{ref}:{name}",
                        f"电源脚 {name} ({net}) 未找到 ≥100nF 去耦电容",
                        evidence=f"caps_on_net=[]",
                        failure_mode="missing_block",
                    )
                )


def _check_io_paths(view: _View, contract: FunctionalContract) -> None:
    for net, pins in view.nets.items():
        if _plain(net) in _GROUND_PINS or _is_power_name(net):
            continue
        refs = {ref for ref, _ in view.pins_on(net)}
        connectors = {r for r in refs if _CONNECTOR_RE.match(r)}
        actives = {r for r in refs if r not in connectors and view.lib_id(r).startswith(("RF_Module:", "MCU_", "Sensor_", "Interface_"))}
        if connectors and not actives:
            # A connector may reach the MCU through a series resistor; one
            # passive hop is still a valid signal path (USB D+/D-, I2C, ...).
            for ref in list(refs):
                if not view.lib_id(ref).startswith("Device:R"):
                    continue
                other = view.other_net_of(ref, net)
                if not other:
                    continue
                for other_ref, _ in view.pins_on(other):
                    if view.lib_id(other_ref).startswith(("RF_Module:", "MCU_", "Sensor_", "Interface_")):
                        actives.add(other_ref)
        if connectors and not actives:
            contract.checks.append(
                ContractCheck(
                    "IO-PATH-001",
                    "warning",
                    "warning",
                    net,
                    "连接器信号未落到主控/传感器/接口器件",
                    evidence=f"net={net}, refs={sorted(refs)}",
                    failure_mode="wrong_topology",
                )
            )


def build_contract(
    design: Design, libs: Any = None, downgrade: bool | None = None
) -> FunctionalContract:
    """Derive the functional contract and evaluate every check."""

    view = _View(design, libs)
    contract = FunctionalContract()
    for net in view.nets:
        voltage = _rail_voltage(net)
        if voltage and _is_power_name(net):
            contract.rails[net] = voltage
    _check_regulators(view, contract)
    _check_buses(view, contract)
    _check_decoupling(view, contract)
    _check_io_paths(view, contract)
    advisory = functional_advisory() if downgrade is None else bool(downgrade)
    if advisory and is_complex_topology(design):
        for check in contract.checks:
            check.advisory = True
            if check.status == "fail":
                check.status = "warning"
                check.severity = "warning"
                check.evidence = (
                    (check.evidence + " " if check.evidence else "")
                    + "[advisory: non-linear/complex topology]"
                )
        contract.downgraded = True
        contract.warnings.append(
            "functional checks downgraded to warnings: non-linear/complex topology "
            "(KICAD_PCB_AGENT_FUNCTIONAL_ADVISORY)"
        )
    contract.checks.sort(key=lambda c: (c.status != "fail", c.id, c.target))
    return contract
