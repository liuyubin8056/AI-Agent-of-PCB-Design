"""Compare the production layout with the ELK layout on the golden set.

Hard gates first (ERC / netlist round-trip are checked elsewhere); this script
only looks at geometry, which is what "looks messy" really means.

Run: PYTHONPATH=src python experiments/compare.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from nl2board.config import find_kicad_libs  # noqa: E402
from nl2board.kicadlib import SymbolLibrary  # noqa: E402
from nl2board.schema import Design  # noqa: E402

from elk_emit import emit_elk  # noqa: E402
from metrics import metrics, score  # noqa: E402

CASES = {
    "led": ROOT / "runs/20261127-203650-5V-电源供电-用限流电阻点亮一个红色-LED-作为电源指示灯",
    "555": ROOT / "runs/20261127-203215-用-NE555-做一个-1Hz-闪烁的-LED-5V-供电-占空",
    "adder": ROOT / "runs/20261123-225143-用基础门电路电路芯片搭建一个加法器",
}


def main() -> None:
    libs = SymbolLibrary(find_kicad_libs())
    rows = []
    for name, run in CASES.items():
        design_path = run / "02_design.json"
        if not design_path.exists():
            continue
        design = Design.from_dict(json.loads(design_path.read_text(encoding="utf-8")))
        elk_sch = ROOT / "runs/_elk" / f"{name}.kicad_sch"
        emit_elk(design, libs, elk_sch)
        e = metrics(elk_sch, design_path)
        row = {
            "case": name,
            "components": e["components"],
            "elk_wires": e["wires"],
            "elk_mm": e["wire_mm"],
            "elk_cross": e["crossings"],
            "elk_labels": e["labels"],
            "elk_score": score(e),
        }
        prod = run / "schematic.kicad_sch"
        if prod.exists():
            p = metrics(prod, design_path)
            row.update(
                prod_wires=p["wires"],
                prod_mm=p["wire_mm"],
                prod_cross=p["crossings"],
                prod_labels=p["labels"],
                prod_score=score(p),
            )
            row["winner"] = "elk" if row["elk_score"] < row["prod_score"] else "prod"
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False))
    wins = sum(1 for r in rows if r.get("winner") == "elk")
    print(f"elk wins {wins}/{len(rows)}")


if __name__ == "__main__":
    main()
