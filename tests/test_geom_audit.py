"""Geometry audit + paper selection tests (no LLM, real emitter + library)."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent.config import find_kicad_libs  # noqa: E402
from kicad_pcb_agent.diagnostics_i18n import describe, summarize  # noqa: E402
from kicad_pcb_agent.emitter import SchematicEmitter  # noqa: E402
from kicad_pcb_agent.geom_audit import audit_schematic  # noqa: E402
from kicad_pcb_agent.kicadlib import SymbolLibrary  # noqa: E402
from kicad_pcb_agent.layout import Placer  # noqa: E402
from kicad_pcb_agent.schema import Design  # noqa: E402

BASE = Path(__file__).resolve().parents[1]
LED = json.loads((BASE / "examples" / "led_5v.json").read_text(encoding="utf-8"))


class PaperTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            cls.libs = SymbolLibrary(find_kicad_libs())
        except Exception as exc:  # pragma: no cover - library missing
            raise unittest.SkipTest(str(exc))

    def test_small_design_stays_on_a4(self) -> None:
        design = Design.from_dict(LED)
        placer = Placer(design.ir, self.libs)
        placer.place()
        self.assertEqual(placer.page, "A4")

    def test_every_symbol_inside_page(self) -> None:
        design = Design.from_dict(LED)
        placer = Placer(design.ir, self.libs)
        place = placer.place()
        width, height = placer.page_size
        for key, loc in place.items():
            self.assertGreater(loc.x, 5.0, key)
            self.assertLess(loc.x, width - 5.0, key)
            self.assertGreater(loc.y, 5.0, key)
            self.assertLess(loc.y, height - 5.0, key)


class AuditTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            cls.libs = SymbolLibrary(find_kicad_libs())
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(str(exc))

    def test_clean_led_has_no_geometry_errors(self) -> None:
        out = BASE / "runs" / "_test_geom" / "schematic.kicad_sch"
        out.parent.mkdir(parents=True, exist_ok=True)
        design = Design.from_dict(LED)
        SchematicEmitter(self.libs).emit(design.spec, design.ir, out)
        diags = audit_schematic(out, design.ir, self.libs)
        errors = [d for d in diags if d.severity == "error"]
        self.assertEqual(errors, [], [str(d) for d in errors])


class I18nTest(unittest.TestCase):
    def test_known_code_is_chinese(self) -> None:
        desc = describe({"code": "V010", "severity": "error", "target": "NET1"})
        self.assertNotEqual(desc["title"], "V010")
        self.assertRegex(desc["title"], r"[一-鿿]")

    def test_errors_sort_before_warnings(self) -> None:
        items = summarize(
            [
                {"code": "G106", "severity": "warning", "target": "page"},
                {"code": "G101", "severity": "error", "target": "U1"},
            ]
        )
        self.assertEqual(items[0]["code"], "G101")


if __name__ == "__main__":
    unittest.main()


class GateTest(unittest.TestCase):
    def test_geometry_error_fails_the_run(self) -> None:
        from kicad_pcb_agent.pipeline import _final_status

        status = _final_status(
            deterministic_failed=True,
            gated_analyzer=False,
            reviews_enabled=True,
            review1=None,
            review2=None,
        )
        self.assertEqual(status, "fail")

    def test_preview_renders_chinese_problem_summary(self) -> None:
        from kicad_pcb_agent.diagnostics_i18n import summarize
        from kicad_pcb_agent.html import render_preview

        report = {
            "run_id": "t",
            "prompt": "p",
            "mode": "free",
            "model": "m",
            "spec": {},
            "ir": {"components": [], "nets": []},
            "diagnostics": [],
            "erc": [],
            "geom": [
                {"code": "G101", "severity": "error", "target": "U1", "message": "out"},
            ],
            "problem_summary": summarize(
                [{"code": "G101", "severity": "error", "target": "U1", "message": "out"}]
            ),
            "stats": {},
            "artifacts": {},
            "status": "fail",
        }
        html = render_preview(report, svg_text="<svg></svg>")
        self.assertIn("问题摘要", html)
        self.assertIn("元件超出边框", html)
