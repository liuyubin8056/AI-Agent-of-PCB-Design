"""Footprint selection must cover every symbol pin, not just look plausible."""

from __future__ import annotations

from types import SimpleNamespace

from kicad_pcb_agent.config import find_kicad_libs
from kicad_pcb_agent.footprints import choose_footprint, validate_footprint
from kicad_pcb_agent.kicadlib import SymbolLibrary


def _libs() -> SymbolLibrary:
    return SymbolLibrary(find_kicad_libs())


def test_ne555d_uses_soic_not_smaller_dip() -> None:
    libs = _libs()
    info = libs.resolve("Timer:NE555D")
    comp = SimpleNamespace(lib_id="Timer:NE555D", ref="U1", value="NE555D", unit=1)
    choice = choose_footprint(comp, info.pins_of(1), libs)
    assert choice == ("Package_SO", "SOIC-8_3.9x4.9mm_P1.27mm")
    assert validate_footprint(comp, info.pins_of(1), libs)["ok"] is True


def test_ne555p_uses_dip8() -> None:
    libs = _libs()
    info = libs.resolve("Timer:NE555P")
    comp = SimpleNamespace(lib_id="Timer:NE555P", ref="U1", value="NE555P", unit=1)
    assert choose_footprint(comp, info.pins_of(1), libs) == (
        "Package_DIP",
        "DIP-8_W7.62mm",
    )


def test_validate_reports_missing_pad_numbers(monkeypatch) -> None:
    libs = _libs()
    info = libs.resolve("Timer:NE555D")
    comp = SimpleNamespace(lib_id="Timer:NE555D", ref="U1", value="NE555D", unit=1)
    # Simulate the historical bug: the search picked a 4-pad DIP package.
    monkeypatch.setattr(
        "kicad_pcb_agent.footprints.choose_footprint",
        lambda *args, **kwargs: ("Package_DIP", "DIP-4_W7.62mm"),
    )
    monkeypatch.setattr(
        "kicad_pcb_agent.footprints._footprint_pads",
        lambda library, name: {"1", "2", "3", "4"},
    )
    result = validate_footprint(comp, info.pins_of(1), libs)
    assert result["ok"] is False
    assert result["missing"] == ["5", "6", "7", "8"]
