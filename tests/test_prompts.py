from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nl2board.config import find_kicad_libs  # noqa: E402
from nl2board.kicadlib import SymbolLibrary  # noqa: E402
from nl2board.prompts import _concepts, blocks_text, build_catalog  # noqa: E402


class PromptRetrievalTests(unittest.TestCase):
    def test_connector_synonyms_keep_both_symbol_and_library_search_terms(self) -> None:
        terms = _concepts("输入排针连接器")
        self.assertIn("Conn_01x02", terms)
        self.assertIn("Connector", terms)

    def test_only_relevant_knowledge_blocks_are_sent(self) -> None:
        blocks = blocks_text(prompt="5V 点亮一个红色 LED")
        self.assertIn("power_led", blocks)
        self.assertNotIn("mcu_minimal", blocks)
        self.assertNotIn("ldo_5v", blocks)
        self.assertIn("ldo_5v", blocks_text(prompt="5V regulator"))

    def test_square_wave_prompt_retrieves_timer_and_potentiometer(self) -> None:
        lib_path = find_kicad_libs()
        if not lib_path:
            self.skipTest("KiCad symbol library not available")
        catalog = build_catalog(
            SymbolLibrary(lib_path),
            "做一个产生方波、可调节幅值、频率和占空比的电路发生器",
        )
        self.assertIn("Timer:NE555P", catalog)
        self.assertIn("Device:R_Potentiometer", catalog)


if __name__ == "__main__":
    unittest.main()
