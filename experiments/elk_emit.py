"""Compatibility shim: the ELK emitter now lives inside the package."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nl2board.elk_emit import (  # noqa: E402,F401
    SERVER,
    _anchor,
    _dogleg,
    _seg_hits,
    _snap,
    _try_route,
    emit_elk,
)

if __name__ == "__main__":
    import json

    from nl2board.config import find_kicad_libs
    from nl2board.kicadlib import SymbolLibrary
    from nl2board.schema import Design

    src = Path(sys.argv[1])
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else src.with_name("elk_schematic.kicad_sch")
    design = Design.from_dict(json.loads(src.read_text(encoding="utf-8")))
    libs = SymbolLibrary(find_kicad_libs())
    result = emit_elk(design, libs, out)
    print(
        f"wrote {result.path} wires={result.wires} junctions={result.junctions} "
        f"labels={result.labels} unconnected={len(result.unconnected)}"
    )
