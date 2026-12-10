from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent.config import find_kicad_libs  # noqa: E402
from kicad_pcb_agent.kicadlib import LibraryError, SymbolLibrary  # noqa: E402
from kicad_pcb_agent.prompts import _concepts, blocks_text, build_catalog  # noqa: E402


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


class NamedDeviceCoverageTest(unittest.TestCase):
    def test_catalog_puts_named_devices_first(self) -> None:
        libs = SymbolLibrary(find_kicad_libs())
        try:
            catalog = build_catalog(
                libs,
                "ESP32-S3 传感器扩展板，包含 I2C 温度传感器和 OLED 接口",
            )
        except LibraryError as exc:  # pragma: no cover - environment dependent
            self.skipTest(f"symbol library unavailable: {exc}")
        for lib_id in (
            "MCU_Espressif:ESP32-S3",
            "Display_Graphic:OLED",
            "Sensor_Temperature:LM75B",
        ):
            self.assertIn(lib_id, catalog)

    def test_missing_named_parts_flags_missing_brain(self) -> None:
        from kicad_pcb_agent.prompts import missing_named_parts

        class Fake:
            def __init__(self, lib_id: str) -> None:
                self.lib_id = lib_id

        prompt = "ESP32-S3 板子，带 OLED 和温度传感器"
        self.assertEqual(
            missing_named_parts(prompt, [Fake("Connector_Generic:Conn_01x04")]),
            ["ESP32", "OLED", "温度传感器"],
        )
        self.assertEqual(
            missing_named_parts(
                prompt,
                [
                    Fake("RF_Module:ESP32-S3-WROOM-1"),
                    Fake("Display_Graphic:ER_OLEDM0.91_1x-I2C"),
                    Fake("Sensor_Temperature:LM75B"),
                ],
            ),
            [],
        )


class ChargerBoardCatalogTest(unittest.TestCase):
    """A named charger that the stock library lacks must still be buildable.

    The failing run asked for a BQ24295-based Li-ion board; KiCad ships no
    BQ24295, so the catalog needs the nearest power-path sibling (BQ24230 /
    BQ2407x) plus the fixed 3.3V rail and USB input the request depends on.
    """

    PROMPT = (
        "基于BQ24295的Li-ion充电板，支持5V USB输入，具备电源路径管理，"
        "输出一路稳定的3.3V给外部负载，充电电流可配置为500mA。"
    )

    def setUp(self) -> None:
        try:
            self.libs = SymbolLibrary(find_kicad_libs())
        except LibraryError as exc:  # pragma: no cover - environment dependent
            self.skipTest(f"symbol library unavailable: {exc}")

    def test_catalog_offers_a_power_path_charger(self) -> None:
        catalog = build_catalog(self.libs, self.PROMPT)
        self.assertRegex(catalog, r"Battery_Management:BQ24|Power_Management:BQ24230RGT")

    def test_catalog_offers_fixed_3v3_rail_and_usb_input(self) -> None:
        catalog = build_catalog(self.libs, self.PROMPT)
        self.assertRegex(catalog, r"Regulator_Linear:(AMS1117-3\.3|AP2112K-3\.3|LD1117S33)")
        self.assertIn("USB_C_Receptacle", catalog)

    def test_absent_part_falls_back_to_nearest_prefix_match(self) -> None:
        self.assertIn("Power_Management:BQ24230RGT", " ".join(self.libs.search(["BQ24230"])))
        self.assertEqual(self.libs.search(["BQ24295"]), [])
