"""Grid-search a few ELK option sets and report deterministic geometry scores.

Run: PYTHONPATH=src python experiments/tune_elk.py
The winner is printed; copy it into ``elk.BLOCK_OPTIONS`` only if it beats the
current production score too.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nl2board import elk  # noqa: E402
from nl2board.config import find_kicad_libs  # noqa: E402
from nl2board.kicadlib import SymbolLibrary  # noqa: E402
from nl2board.schema import Design  # noqa: E402

sys.path.insert(0, str(ROOT / "experiments"))
from elk_emit import emit_elk  # noqa: E402
from metrics import metrics, score  # noqa: E402

CASES = {
    "555": (
        ROOT / "runs/20261127-203215-用-NE555-做一个-1Hz-闪烁的-LED-5V-供电-占空/02_design.json",
        ROOT / "runs/20261127-203215-用-NE555-做一个-1Hz-闪烁的-LED-5V-供电-占空/schematic.kicad_sch",
    ),
    "led": (
        ROOT / "runs/20261127-203650-5V-电源供电-用限流电阻点亮一个红色-LED-作为电源指示灯/02_design.json",
        ROOT / "runs/20261127-203650-5V-电源供电-用限流电阻点亮一个红色-LED-作为电源指示灯/schematic.kicad_sch",
    ),
    "adder": (
        ROOT / "runs/20261123-225143-用基础门电路电路芯片搭建一个加法器/02_design.json",
        None,
    ),
}

BASE = dict(elk.BLOCK_OPTIONS)

VARIANTS = {
    "current": {},
    "roomy": {
        "elk.spacing.nodeNode": "40",
        "elk.layered.spacing.nodeNodeBetweenLayers": "55",
        "elk.layered.nodePlacement.bk.fixedAlignment": "BALANCED",
    },
    "straight": {
        "elk.layered.nodePlacement.favorStraightEdges": "true",
        "elk.layered.crossingMinimization.semiInteractive": "false",
        "elk.spacing.edgeNode": "20",
    },
    "compact": {
        "elk.spacing.nodeNode": "20",
        "elk.layered.spacing.nodeLayerNodeLayer": "25",
        "elk.layered.spacing.nodeNodeBetweenLayers": "28",
    },
}


def main() -> None:
    libs = SymbolLibrary(find_kicad_libs())
    out_dir = ROOT / "runs/_tune"
    out_dir.mkdir(parents=True, exist_ok=True)
    table = []
    for name, extra in VARIANTS.items():
        elk.BLOCK_OPTIONS.clear()
        elk.BLOCK_OPTIONS.update(BASE)
        elk.BLOCK_OPTIONS.update(extra)
        total = 0.0
        row = {"variant": name}
        for case, (design_path, prod_sch) in CASES.items():
            design = Design.from_dict(json.loads(design_path.read_text(encoding="utf-8")))
            sch = out_dir / f"{case}_{name}.kicad_sch"
            emit_elk(design, libs, sch)
            m = metrics(sch, design_path)
            row[case] = score(m)
            if prod_sch is not None:
                row[f"{case}_prod"] = score(metrics(prod_sch, design_path))
            total += row[case]
        row["total"] = round(total, 1)
        table.append(row)
        print(json.dumps(row, ensure_ascii=False))
    best = min(table, key=lambda r: r["total"])
    print("BEST:", best["variant"], best["total"])


if __name__ == "__main__":
    main()
