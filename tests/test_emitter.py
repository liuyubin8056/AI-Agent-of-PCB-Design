"""Emitter tests: file shape plus a real ERC run through kicad-cli."""

from __future__ import annotations

import shutil
import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nl2board.config import find_kicad_cli, find_kicad_libs  # noqa: E402
from nl2board.emitter import SchematicEmitter  # noqa: E402
from nl2board.kicadlib import SymbolLibrary  # noqa: E402
from nl2board.render import KicadTools  # noqa: E402
from nl2board.schema import Design  # noqa: E402

BASE = Path(__file__).resolve().parents[1]
LED = {
    "spec": {"title": "LED 指示灯", "board_type": "led_indicator", "supply": "5V"},
    "ir": {
        "components": [
            {"ref": "R1", "lib_id": "Device:R", "value": "330"},
            {"ref": "D1", "lib_id": "Device:LED", "value": "Red"},
        ],
        "nets": [
            {"name": "+5V", "pins": ["R1:1"], "class": "power"},
            {"name": "LED_A", "pins": ["R1:2", "D1:A"], "class": "signal"},
            {"name": "GND", "pins": ["D1:K"], "class": "power"},
        ],
    },
}


class EmitterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        lib_path = find_kicad_libs()
        if not lib_path:
            raise unittest.SkipTest("KiCad symbol library not available")
        cls.libs = SymbolLibrary(lib_path)

    def setUp(self) -> None:
        # The DSH sandbox denies writes below the OS temp directory, so the
        # tests build inside the checkout instead.
        scratch = Path(__file__).resolve().parent / ".tmp"
        scratch.mkdir(exist_ok=True)
        # tempfile.mkdtemp() mangles non-ASCII workspace paths on Windows, so
        # build a plain unique directory instead.
        self.tmp = scratch / f"case-{uuid.uuid4().hex[:10]}"
        self.tmp.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_emits_kicad8_shell(self) -> None:
        out = self.tmp / "board.kicad_sch"
        design = Design.from_dict(LED)
        result = SchematicEmitter(self.libs).emit(design.spec, design.ir, out)
        text = out.read_text(encoding="utf-8")
        self.assertIn("(version 20231120)", text)
        self.assertIn("lib_symbols", text)
        self.assertIn('"Device:LED"', text)
        self.assertEqual(len(result.pins), 4)
        self.assertTrue(result.symbols)

    def test_erc_is_clean(self) -> None:
        cli = find_kicad_cli()
        if not cli:
            self.skipTest("kicad-cli not available")
        out = self.tmp / "board.kicad_sch"
        design = Design.from_dict(LED)
        SchematicEmitter(self.libs).emit(design.spec, design.ir, out)
        violations = KicadTools(cli).erc(out, self.tmp / "erc.json")
        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
