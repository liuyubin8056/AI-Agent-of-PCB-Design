"""PCB stage: footprint assignment, board build, DRC and a preview render.

The schematic stage owns *what* is connected; this module owns *where it sits
on a board*.  Geometry (real footprint outlines, pad coordinates, track
endpoints) is delegated to KiCad's own Python API via
``tools/kicad_pcb/build_board.py``, so tracks always land on real pads.

Typical use::

    from nl2board.pcb import build_pcb
    result = build_pcb(design, libs, workdir=Path("runs/_pcb"))
    print(result["drc"], result["stats"])
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from .config import PROJECT_ROOT, find_kicad_cli, find_kicad_libs
from .kicadlib import SymbolLibrary
from .schema import Design
from .sexpr import parse

FOOTPRINT_DIR = Path(r"F:\KiCard\share\kicad\footprints")
BUILDER = PROJECT_ROOT / "tools" / "kicad_pcb" / "build_board.py"


def find_kicad_python() -> Path:
    """Locate the Python that ships with KiCad (it has the ``pcbnew`` module)."""
    for env in ("KICAD_PYTHON", "NL2BOARD_KICAD_PYTHON"):
        value = os.environ.get(env)
        if value and Path(value).exists():
            return Path(value)
    for candidate in (
        Path(r"F:\KiCard\bin\python.exe"),
        Path(r"C:\Program Files\KiCad\10.0\bin\python.exe"),
        Path(r"C:\Program Files\KiCad\9.0\bin\python.exe"),
        Path(r"C:\Program Files\KiCad\8.0\bin\python.exe"),
    ):
        if candidate.exists():
            return candidate
    return Path("python")


def footprint_for(comp, pins: list) -> tuple[str, str] | None:
    """Pick a real library footprint for one component.

    The IR does not carry footprints yet, so choose from the symbol identity
    (library id / reference prefix / pin count).  Power symbols have no
    physical package and return ``None``.
    """
    lib_id = comp.lib_id
    if lib_id.startswith("power:"):
        return None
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


def _net_pads(design: Design, libs: SymbolLibrary) -> list[dict]:
    """Translate ``REF:PINNAME`` tokens into ``REF:PINNUMBER`` pads.

    Multi-unit packages share one footprint, so a pin token may be a plain pad
    number ("U1:3") or a symbol pin name ("U1:CLK") that belongs to one unit.
    Both forms resolve to the same physical pad.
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
            for comp in units.get(ref, []):
                try:
                    info = libs.resolve(comp.lib_id)
                    pin = info.pin(pin_name, comp.unit)
                except Exception:
                    continue
                pads.append(f"{ref}:{pin.number}")
                break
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
        choice = footprint_for(comp, pins)
        if choice is None:
            skipped.append(comp.ref)
            continue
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
    }
    return plan, skipped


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
    }
    if code != 0:
        return result
    try:
        result["stats"] = json.loads(
            (workdir / "build_board.log").read_text(encoding="utf-8").strip().splitlines()[-1]
        )
    except Exception:
        result["stats"] = {}

    drc_json = workdir / "pcb_drc.json"
    _run(
        [cli, "pcb", "drc", "--format", "json", "--exit-code-violations",
         "-o", drc_json, board_path],
        workdir / "pcb_drc.log",
    )
    try:
        payload = json.loads(drc_json.read_text(encoding="utf-8"))
        violations = payload.get("violations", [])
        unconnected = payload.get("unconnected_items", [])
        result["drc"] = {
            "violations": len(violations) + len(unconnected),
            "errors": sum(1 for v in violations if v.get("severity") == "error")
            + len(unconnected),
            "unconnected": len(unconnected),
            "path": str(drc_json),
            "items": (violations + unconnected)[:40],
        }
    except Exception as exc:  # pragma: no cover - diagnostic only
        result["drc"]["error"] = str(exc)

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
        print("usage: python -m nl2board.pcb <design.json> <workdir>")
        return 2
    design = Design.from_dict(json.loads(Path(argv[1]).read_text(encoding="utf-8")))
    libs = SymbolLibrary(find_kicad_libs())
    print(json.dumps(build_pcb(design, libs, Path(argv[2])), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main(sys.argv))
