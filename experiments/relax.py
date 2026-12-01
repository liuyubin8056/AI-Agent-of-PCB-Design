"""Placement relaxation: nudge parts to align pins and remove detours.

Hill-climbing on the deterministic geometry score, so every accepted move is
provable by a number rather than by a reviewer's opinion.

Run: PYTHONPATH=src python experiments/relax.py <case>
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from nl2board.config import find_kicad_libs  # noqa: E402
from nl2board.elk import layout_design  # noqa: E402
from nl2board.kicadlib import SymbolLibrary  # noqa: E402
from nl2board.layout import pin_abs  # noqa: E402
from nl2board.schema import Design  # noqa: E402

from elk_emit import emit_elk  # noqa: E402
from metrics import metrics, score  # noqa: E402

RUNS = {
    "led": "runs/20261127-203650-5V-电源供电-用限流电阻点亮一个红色-LED-作为电源指示灯",
    "555": "runs/20261127-203215-用-NE555-做一个-1Hz-闪烁的-LED-5V-供电-占空",
    "adder": "runs/20261123-225143-用基础门电路电路芯片搭建一个加法器",
}


def pins_of(design, libs, comp, place, rot):
    cx, cy = place
    info = libs.resolve(comp.lib_id)
    return [
        (p.number, *pin_abs(cx, cy, rot, p)) for p in info.pins_of(comp.unit) if not p.hidden
    ]


def main() -> None:
    case = sys.argv[1] if len(sys.argv) > 1 else "555"
    run = ROOT / RUNS[case]
    design = Design.from_dict(json.loads((run / "02_design.json").read_text(encoding="utf-8")))
    libs = SymbolLibrary(find_kicad_libs())
    layout = layout_design(design.ir, libs, ROOT.parent / "tools" / "elk")

    out = ROOT / "runs/_relax" / f"{case}.kicad_sch"
    out.parent.mkdir(parents=True, exist_ok=True)
    emit_elk(design, libs, out, layout)
    best = score(metrics(out, run / "02_design.json"))
    print("start", best)

    net_pin = {}
    for net in design.ir.nets:
        net_pin[net.name] = [t.split(":") for t in net.pins]
    by_ref = {c.ref: c for c in design.ir.components}

    improved = True
    rounds = 0
    while improved and rounds < 6:
        improved = False
        rounds += 1
        for name, mem in net_pin.items():
            if len(mem) != 2:
                continue
            (r1, p1), (r2, p2) = mem
            if r1 == r2:
                continue
            for mover, anchor_ref, mover_pin, anchor_pin in (
                (r1, r2, p1, p2),
                (r2, r1, p2, p1),
            ):
                comp = by_ref.get(mover)
                if comp is None:
                    continue
                key = comp.key
                if key not in layout.placements:
                    continue
                cx, cy = layout.placements[key]
                rot = layout.rotations.get(key, 0)
                mine = pins_of(design, libs, comp, (cx, cy), rot)
                acomp = by_ref.get(anchor_ref)
                if acomp is None:
                    continue
                arot = layout.rotations.get(acomp.key, 0)
                theirs = pins_of(design, libs, acomp, layout.placements[acomp.key], arot)
                mp = next((p for p in mine if p[0] == mover_pin or p[0] == str(mover_pin)), None)
                ap = next((p for p in theirs if p[0] == anchor_pin or p[0] == str(anchor_pin)), None)
                if mp is None or ap is None:
                    continue
                for nx, ny in ((ap[1], cy), (cx, ap[2])):
                    if abs(nx - cx) < 1e-6 and abs(ny - cy) < 1e-6:
                        continue
                    moved = copy.deepcopy(layout)
                    moved.placements[key] = (round(nx, 2), round(ny, 2))
                    emit_elk(design, libs, out, moved)
                    cand = score(metrics(out, run / "02_design.json"))
                    if cand < best - 1e-6:
                        best = cand
                        layout = moved
                        improved = True
                        print(f"round {rounds}: {mover} -> ({nx:.1f},{ny:.1f}) score {best}")
                        break
                if improved:
                    break
            if improved:
                break

    emit_elk(design, libs, out, layout)
    print("final", best, metrics(out, run / "02_design.json"))


if __name__ == "__main__":
    main()
