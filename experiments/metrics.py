"""Compatibility shim: metrics moved to nl2board.geom_metrics."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nl2board.geom_metrics import (  # noqa: E402,F401
    _bends,
    _crossings,
    _inside_rects,
    _junctions,
    _labels,
    _rects,
    _wires,
    metrics,
    score,
)

if __name__ == "__main__":
    sch = Path(sys.argv[1])
    design = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    m = metrics(sch, design)
    m["score"] = score(m)
    print(json.dumps(m, ensure_ascii=False, indent=2))
