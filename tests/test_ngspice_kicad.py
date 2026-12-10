"""KiCad's bundled ngspice must be usable headless when present."""

from __future__ import annotations

import pytest

from kicad_pcb_agent.ngspice_kicad import available, run_operating_point

pytestmark = pytest.mark.skipif(
    not available(), reason="KiCad bundled ngspice is not installed on this host"
)


def test_operating_point_from_bundled_ngspice():
    deck = (
        "* divider\n"
        "V1 in 0 DC 5\n"
        "R1 in out 1k\n"
        "R2 out 0 1k\n"
        ".op\n"
        ".end\n"
    )
    values = run_operating_point(deck)
    assert values["in"] == pytest.approx(5.0, abs=1e-3)
    assert values["out"] == pytest.approx(2.5, abs=1e-3)


def test_parse_print_all_shape():
    from kicad_pcb_agent.ngspice_kicad import parse_print_all

    text = "stdout in = 5.000000e+00\nstdout out = 2.500000e+00\nstdout v1#branch = -0.0025"
    values = parse_print_all(text)
    assert values == pytest.approx({"in": 5.0, "out": 2.5})
