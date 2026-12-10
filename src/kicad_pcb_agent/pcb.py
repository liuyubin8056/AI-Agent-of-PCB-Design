"""PCB stage: footprint assignment, board build, DRC and a preview render.

The schematic stage owns *what* is connected; this module owns *where it sits
on a board*.  Geometry (real footprint outlines, pad coordinates, track
endpoints) is delegated to KiCad's own Python API via
``tools/kicad_pcb/build_board.py``, so tracks always land on real pads.

Typical use::

    from kicad_pcb_agent.pcb import build_pcb
    result = build_pcb(design, libs, workdir=Path("runs/_pcb"))
    print(result["drc"], result["stats"])
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

from .board_contract import BoardSpec
from .dru import write_dru
from .config import PROJECT_ROOT, find_kicad_cli, find_kicad_libs
from .footprints import FOOTPRINT_DIR, choose_footprint, validate_footprint
from .kicadlib import SymbolLibrary
from .pcb_audit import audit_board
from .schema import Design
from .sexpr import parse

# NOTE: footprint selection also honours each symbol's KiCad fp_filters.

BUILDER = PROJECT_ROOT / "tools" / "kicad_pcb" / "build_board.py"
VIA_REPAIR = PROJECT_ROOT / "tools" / "kicad_pcb" / "via_repair.py"


def find_kicad_python() -> Path:
    """Locate the Python that ships with KiCad (it has the ``pcbnew`` module)."""
    for env in ("KICAD_PYTHON", "KICAD_PCB_AGENT_KICAD_PYTHON"):
        value = os.environ.get(env)
        if value and Path(value).exists():
            return Path(value)
    cli = find_kicad_cli()
    if cli is not None:
        for name in ("python.exe", "python3", "python"):
            candidate = cli.parent / name
            if candidate.exists():
                return candidate
    for candidate in (
        Path(r"F:\KiCard\bin\python.exe"),
        Path(r"C:\Program Files\KiCad\10.0\bin\python.exe"),
        Path(r"C:\Program Files\KiCad\9.0\bin\python.exe"),
        Path(r"C:\Program Files\KiCad\8.0\bin\python.exe"),
    ):
        if candidate.exists():
            return candidate
    return Path("python3" if os.name != "nt" else "python")


def footprint_for(
    comp, pins: list, libs: SymbolLibrary | None = None
) -> tuple[str, str] | None:
    """Pick a real library footprint for one component.

    Symbols carry KiCad's own ``fp_filters``; those are authoritative and are
    tried first (see :mod:`kicad_pcb_agent.footprints`).  Remaining cases fall back to
    the symbol identity (library id / reference prefix / pin count).  Power
    symbols have no physical package and return ``None``.
    """
    lib_id = comp.lib_id
    if lib_id.startswith("power:"):
        return None
    chosen = choose_footprint(comp, pins, libs)
    if chosen is not None:
        return chosen
    table = (
        ("Device:R", "Resistor_SMD", "R_0805_2012Metric"),
        ("Device:C", "Capacitor_SMD", "C_0805_2012Metric"),
        ("Device:LED", "LED_SMD", "LED_0805_2012Metric"),
        ("Device:D", "Diode_SMD", "D_SOD-123"),
        ("Device:Crystal", "Crystal", "Crystal_HC49-4H_Vertical"),
        ("Device:Q_NPN", "Package_TO_SOT_SMD", "SOT-23"),
        ("Device:Q_PNP", "Package_TO_SOT_SMD", "SOT-23"),
        ("Timer:NE555", "Package_DIP", "DIP-8_W7.62mm"),
    )
    for prefix, lib, name in table:
        if lib_id.startswith(prefix):
            return lib, name
    if re.match(r"^(74LS|74HC|74AHC|CD4)", lib_id.split(":")[-1]):
        count = len({p.number for p in pins})
        package = "DIP-16_W7.62mm" if count > 14 else "DIP-14_W7.62mm"
        return "Package_DIP", package
    if lib_id.startswith("Connector"):
        count = len({p.number for p in pins}) or 2
        return "Connector_PinHeader_2.54mm", f"PinHeader_1x{count:02d}_P2.54mm_Vertical"
    if lib_id.startswith("Amplifier") or lib_id.startswith("Regulator"):
        return "Package_DIP", "DIP-8_W7.62mm"
    return None


def _pin_numbers(info, pin_name: str, unit: int) -> list[str]:
    """All pad numbers carrying *pin_name* on one unit.

    KiCad symbols may stack several physical pins under one name (a regulator's
    OUT is often pins 1/2/3).  ``SymbolInfo.pin`` deliberately returns the first
    match for token resolution, but a net token names the *pin*, so every
    stacked pad must join that net or the package is left half-connected.
    """
    want = pin_name.strip().strip("~{}").upper()
    numbers: list[str] = []
    for pin in info.pins_of(unit):
        name = (pin.name or "").strip().strip("~{}").upper()
        if name and name == want:
            numbers.append(str(pin.number))
    if not numbers:
        numbers.append(str(info.pin(pin_name, unit).number))
    return list(dict.fromkeys(numbers))


def _net_pads(design: Design, libs: SymbolLibrary) -> list[dict]:
    """Translate ``REF:PINNAME`` tokens into ``REF:PINNUMBER`` pads.

    Multi-unit packages share one footprint, so a pin token may be a plain pad
    number ("U1:3") or a symbol pin name ("U1:CLK") that belongs to one unit.
    Both forms resolve to the same physical pad; a name shared by stacked pins
    resolves to every one of those pads.
    """
    units: dict[str, list] = {}
    for comp in design.ir.components:
        units.setdefault(comp.ref, []).append(comp)

    nets = []
    for net in design.ir.nets:
        pads: list[str] = []
        for token in net.pins:
            ref, _, pin_name = token.partition(":")
            if not pin_name:
                continue
            if pin_name.isdigit():
                pads.append(f"{ref}:{pin_name}")
                continue
            resolved = False
            for comp in units.get(ref, []):
                try:
                    info = libs.resolve(comp.lib_id)
                    numbers = _pin_numbers(info, pin_name, comp.unit)
                except Exception:
                    continue
                pads.extend(f"{ref}:{number}" for number in numbers)
                resolved = True
                break
            if not resolved:
                continue
        pads = list(dict.fromkeys(pads))
        if len(pads) >= 2:
            nets.append({"name": net.name, "pads": pads})
    return nets


def make_plan(design: Design, libs: SymbolLibrary) -> tuple[dict, list[str]]:
    footprints: list[dict] = []
    skipped: list[str] = []
    seen_refs: set[str] = set()
    for comp in design.ir.components:
        if comp.ref in seen_refs:  # multi-unit package -> one physical footprint
            continue
        seen_refs.add(comp.ref)
        info = libs.resolve(comp.lib_id)
        pins = info.pins_of(comp.unit)
        choice = footprint_for(comp, pins, libs)
        if choice is None:
            skipped.append(comp.ref)
            continue
        check = validate_footprint(comp, pins, libs)
        if not check.get("ok"):
            raise ValueError(
                f"{comp.ref} {comp.lib_id}: footprint {check.get('library')}:"
                f"{check.get('name')} does not cover symbol pins "
                f"{check.get('missing') or 'at all'}"
            )
        lib, name = choice
        footprints.append(
            {
                "lib": lib,
                "name": name,
                "ref": comp.ref,
                "value": comp.value,
                "rot": 0,
            }
        )

    by_ref: dict[str, str] = {}
    for fp in footprints:
        by_ref[fp["ref"]] = fp["ref"]

    # Order components by net adjacency inside each group, so a series chain
    # (R1 -> D1) is placed side by side and its track stays a straight run.
    neighbours: dict[str, list[str]] = {ref: [] for ref in by_ref}
    for net in design.ir.nets:
        refs = [token.split(":", 1)[0] for token in net.pins]
        for a in refs:
            for b in refs:
                if a != b and b in neighbours and a in neighbours:
                    neighbours[a].append(b)
    groups: list[dict] = []
    seen: dict[str, dict] = {}
    for comp in design.ir.components:
        if comp.ref not in by_ref:
            continue
        block = comp.block or "main"
        group = seen.get(block)
        if group is None:
            group = {"name": block, "refs": []}
            seen[block] = group
            groups.append(group)
        if comp.ref not in group["refs"]:
            group["refs"].append(comp.ref)

    for group in groups:
        refs = [r for r in dict.fromkeys(group["refs"]) if r in neighbours]
        if len(refs) < 2:
            continue
        start = max(refs, key=lambda r: len(neighbours[r]))
        order: list[str] = [start]
        seen_refs = {start}
        while len(order) < len(refs):
            nxt = None
            for ref in order:
                for other in neighbours[ref]:
                    if other in refs and other not in seen_refs:
                        nxt = other
                        break
                if nxt:
                    break
            if nxt is None:
                nxt = next(r for r in refs if r not in seen_refs)
            order.append(nxt)
            seen_refs.add(nxt)
        group["refs"] = order

    plan = {
        "footprint_dir": str(FOOTPRINT_DIR),
        "footprints": footprints,
        "nets": _net_pads(design, libs),
        "groups": groups,
        "power_widths": power_widths(design),
    }
    layout = design.ir.layout.to_dict()
    if layout:
        plan["layout"] = layout
    plan["board"] = BoardSpec.from_design(design).to_dict()
    return plan, skipped


def _ipc_width_mm(current_a: float, delta_t: float = 10.0, oz: float = 1.0) -> float:
    """IPC-2221 external-layer width for *current_a* at *delta_t* rise (1oz cu)."""
    area_mil2 = (current_a / (0.048 * delta_t**0.44)) ** (1.0 / 0.725)
    return area_mil2 / (oz * 1.378) * 0.0254


_DEFAULT_POWER_CURRENT_A = 2.0
_LOW_CURRENT_RAILS = ("+3V3", "+3.3V", "3V3", "VCC", "AVDD", "DVDD")
#: Rails that must always get a power-class width, even when the design IR
#: left ``cls`` empty (the model usually does).
_FORCED_POWER_RAILS = {
    "VBUS": 1.0,
    "GND": 1.0,
    "SYS": 1.0,
    "BAT": 1.0,
    "VIN": 1.0,
    "VOUT": 1.0,
    "+5V": 1.0,
    "5V": 1.0,
}


def power_widths(design: Design) -> dict[str, float]:
    """Per-net track width for power nets, rounded up to the 0.05mm grid.

    The router feeds these back into ``pcb_plan.json`` so a 2A rail is not laid
    down with the same 0.25mm track as a 3V3 signal.
    """
    widths: dict[str, float] = {}
    for net in design.ir.nets:
        upper = net.name.upper()
        forced = _FORCED_POWER_RAILS.get(upper)
        if net.cls != "power" and forced is None:
            continue
        if forced is not None:
            current = forced
        else:
            current = 0.5 if upper in _LOW_CURRENT_RAILS else _DEFAULT_POWER_CURRENT_A
        need = max(0.25, _ipc_width_mm(current))
        widths[net.name] = float(math.ceil(need / 0.05) * 0.05)
    return widths


def _run(cmd: list[str], log: Path, cwd: Path | None = None) -> int:
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w", encoding="utf-8", errors="replace") as handle:
        return subprocess.run(
            [str(c) for c in cmd],
            stdout=handle,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            cwd=str(cwd) if cwd else None,
        ).returncode


def _write_project_rules(board_path: Path) -> None:
    """KiCad keeps DRC constraints in the .kicad_pro, not in the board.

    Write the 4/4mil (0.10mm) JLCPCB class the router targets, so the DRC
    report judges the board by the rules that were actually used.
    """
    project = {
        "board": {
            "design_settings": {
                "rules": {
                    "min_clearance": 0.1,
                    "min_track_width": 0.1,
                    "min_via_diameter": 0.45,
                    "min_through_hole_diameter": 0.2,
                    "min_annular_width": 0.1,
                    "min_hole_clearance": 0.15,
                    "copper_edge_clearance": 0.3,
                    "min_copper_edge_clearance": 0.3,
                    "solder_mask_min_width": 0.1,
                }
            }
        },
        "net_settings": {
            "classes": [
                {
                    "name": "Default",
                    "clearance": 0.1,
                    "track_width": 0.25,
                    "via_diameter": 0.45,
                    "via_drill": 0.2,
                    "microvia_diameter": 0.3,
                    "microvia_drill": 0.1,
                    "diff_pair_width": 0.2,
                    "diff_pair_gap": 0.25,
                    "wire_width": 0.1524,
                    "bus_width": 0.3048,
                    "line_style": 0,
                    "priority": 0,
                    "schematic_color": "0000FF00",
                    "pcb_color": "0000FF00",
                }
            ]
        },
    }
    try:
        board_path.with_suffix(".kicad_pro").write_text(
            json.dumps(project, indent=2), encoding="utf-8"
        )
    except OSError:
        pass


def build_pcb(
    design: Design,
    libs: SymbolLibrary,
    workdir: Path,
    kicad_cli: Path | None = None,
    kicad_python: Path | None = None,
) -> dict:
    """Build ``pcb.kicad_pcb`` plus DRC report and a preview PDF/PNG."""
    workdir.mkdir(parents=True, exist_ok=True)
    cli = Path(kicad_cli) if kicad_cli else find_kicad_cli()
    python = Path(kicad_python) if kicad_python else find_kicad_python()

    plan, skipped = make_plan(design, libs)
    (workdir / "pcb_plan.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    board_path = workdir / "pcb.kicad_pcb"
    code = _run(
        [python, BUILDER, workdir / "pcb_plan.json", board_path],
        workdir / "build_board.log",
        PROJECT_ROOT,
    )
    result: dict = {
        "board": str(board_path),
        "footprints": len(plan["footprints"]),
        "nets": len(plan["nets"]),
        "skipped": skipped,
        "built": code == 0,
        "stats": {},
        "drc": {"violations": None, "errors": None, "path": None},
        "preview": None,
        "log": str(workdir / "build_board.log"),
        "audit": None,
        "coverage": None,
    }
    if code != 0:
        result["error"] = f"board build failed (exit code {code})"
        return result
    try:
        result["stats"] = json.loads(
            (workdir / "build_board.log").read_text(encoding="utf-8").strip().splitlines()[-1]
        )
    except Exception:
        result["stats"] = {}
    result["intent_failures"] = list(result["stats"].get("intent_failures") or [])

    _write_project_rules(board_path)
    write_dru(board_path, BoardSpec.from_dict(plan.get("board") or {}))
    drc_json = workdir / "pcb_drc.json"
    drc_payload: dict = {}
    repairs: list[dict] = []
    # The grid router cannot see the clearance of copper it did not lay, so a
    # via can land next to a foreign track.  Repair those vias, then re-run
    # DRC; bounded so a stubborn board cannot loop forever.
    for attempt in range(3):
        _run(
            [python, VIA_REPAIR, board_path, "--target", "0.12"],
            workdir / f"via_repair_{attempt}.log",
            PROJECT_ROOT,
        )
        try:
            line = (workdir / f"via_repair_{attempt}.log").read_text(
                encoding="utf-8", errors="replace"
            ).strip().splitlines()[-1]
            repairs.append(json.loads(line))
        except Exception:
            repairs.append({})
        _run(
            [cli, "pcb", "drc", "--format", "json", "--exit-code-violations",
             "-o", drc_json, board_path],
            workdir / "pcb_drc.log",
        )
        try:
            drc_payload = json.loads(drc_json.read_text(encoding="utf-8"))
        except Exception as exc:  # pragma: no cover - diagnostic only
            result["drc"]["error"] = str(exc)
            break
        violations = drc_payload.get("violations", [])
        unconnected = drc_payload.get("unconnected_items", [])
        errors = sum(1 for v in violations if v.get("severity") == "error") + len(unconnected)
        if errors == 0 or repairs[-1].get("moved_vias", 0) == 0:
            break
    if drc_payload:
        violations = drc_payload.get("violations", [])
        unconnected = drc_payload.get("unconnected_items", [])
        result["drc"] = {
            "violations": len(violations) + len(unconnected),
            "errors": sum(1 for v in violations if v.get("severity") == "error")
            + len(unconnected),
            "unconnected": len(unconnected),
            "path": str(drc_json),
            "items": violations + unconnected,
            "repairs": repairs,
        }

    try:
        audit = audit_board(design, board_path, drc_payload, result["stats"], libs)
        result["audit"] = audit
        result["coverage"] = audit.get("coverage")
    except Exception as exc:  # pragma: no cover - audit must not break a build
        result["audit_error"] = f"{type(exc).__name__}: {exc}"

    pdf = workdir / "pcb.pdf"
    _run(
        [cli, "pcb", "export", "pdf", "--layers",
         "F.Cu,B.Cu,F.Silkscreen,Edge.Cuts", "-o", pdf, board_path],
        workdir / "pcb_pdf.log",
    )
    if pdf.exists():
        try:
            import pymupdf

            doc = pymupdf.open(pdf)
            pix = doc[0].get_pixmap(dpi=150)
            png = workdir / "pcb.png"
            pix.save(png)
            result["preview"] = str(png)
        except Exception as exc:  # pragma: no cover
            result["preview_error"] = str(exc)
    png3d = workdir / "pcb3d.png"
    _run(
        [cli, "pcb", "render", "--width", "1400", "--height", "900",
         "-o", png3d, board_path],
        workdir / "pcb_render.log",
    )
    if png3d.exists():
        result["preview3d"] = str(png3d)

    return result


def _main(argv: list[str]) -> int:  # pragma: no cover - manual CLI
    if len(argv) != 3:
        print("usage: python -m kicad_pcb_agent.pcb <design.json> <workdir>")
        return 2
    design = Design.from_dict(json.loads(Path(argv[1]).read_text(encoding="utf-8")))
    libs = SymbolLibrary(find_kicad_libs())
    print(json.dumps(build_pcb(design, libs, Path(argv[2])), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main(sys.argv))
