"""Emit both layouts and keep the better one.

The two engines fail in opposite directions: the hand-tuned placer keeps the
555 compact, ELK spreads branches so the adder has four times fewer crossings.
Running both and scoring them costs three seconds and removes the guesswork.

Run: PYTHONPATH=src python experiments/best.py <design.json> <out.kicad_sch>
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from nl2board.config import find_kicad_libs  # noqa: E402
from nl2board.emitter import SchematicEmitter  # noqa: E402
from nl2board.kicadlib import SymbolLibrary  # noqa: E402
from nl2board.schema import Design  # noqa: E402

from elk_emit import emit_elk  # noqa: E402
from metrics import metrics, score  # noqa: E402


def main() -> None:
    design_path = Path(sys.argv[1])
    out = Path(sys.argv[2])
    out.parent.mkdir(parents=True, exist_ok=True)
    design = Design.from_dict(json.loads(design_path.read_text(encoding="utf-8")))
    libs = SymbolLibrary(find_kicad_libs())

    prod = out.with_name(out.stem + ".prod.kicad_sch")
    elk = out.with_name(out.stem + ".elk.kicad_sch")
    SchematicEmitter(libs).emit(design.spec, design.ir, prod)
    emit_elk(design, libs, elk)

    results = {}
    for name, path in (("prod", prod), ("elk", elk)):
        m = metrics(path, design_path)
        results[name] = (score(m), m)

    winner = min(results, key=lambda k: results[k][0])
    shutil.copyfile(prod if winner == "prod" else elk, out)
    for name, (sc, m) in results.items():
        print(
            f"{name:4s} score={sc:7.1f} wires={m['wires']:3d} mm={m['wire_mm']:7.1f} "
            f"cross={m['crossings']:2d} labels={m['labels']}"
        )
    print("winner:", winner, "->", out)


if __name__ == "__main__":
    main()
