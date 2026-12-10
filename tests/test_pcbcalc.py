import unittest

from kicad_pcb_agent import pcbcalc


class TraceWidthTests(unittest.TestCase):
    def test_external_1a_thin(self):
        w = pcbcalc.trace_width(1.0)
        self.assertAlmostEqual(w.width_mm, 0.30, delta=0.03)

    def test_internal_is_wider(self):
        ext = pcbcalc.trace_width(2.0)
        internal = pcbcalc.trace_width(2.0, internal=True)
        self.assertGreater(internal.width_mm, ext.width_mm)

    def test_more_current_more_width(self):
        self.assertLess(pcbcalc.trace_width(0.5).width_mm, pcbcalc.trace_width(3).width_mm)

    def test_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            pcbcalc.trace_width(0)
        with self.assertRaises(ValueError):
            pcbcalc.trace_width(1, temp_rise_c=0)


class ImpedanceTests(unittest.TestCase):
    def test_microstrip_monotonic(self):
        z_narrow = pcbcalc.microstrip_impedance(6, 6)
        z_wide = pcbcalc.microstrip_impedance(24, 6)
        self.assertGreater(z_narrow, z_wide)

    def test_width_for_50_ohm(self):
        r = pcbcalc.width_for_impedance(50, 6)
        self.assertTrue(r["within_tolerance"])
        self.assertAlmostEqual(r["impedance_ohm"], 50, delta=1.0)
        self.assertTrue(6 < r["width_mil"] < 20)

    def test_stripline_narrower_than_microstrip(self):
        ms = pcbcalc.width_for_impedance(50, 6, trace_type="microstrip")
        sl = pcbcalc.width_for_impedance(50, 6, trace_type="stripline")
        self.assertLess(sl["width_mil"], ms["width_mil"])

    def test_differential_target(self):
        r = pcbcalc.width_for_differential(100, 6, 12)
        self.assertTrue(r["within_tolerance"])
        self.assertAlmostEqual(r["achieved_ohm"], 100, delta=2.0)

    def test_stackup_report(self):
        rep = pcbcalc.stackup_report(height_mil=31.5)
        self.assertEqual(rep["layers"], 2)
        self.assertTrue(rep["single_ended"]["within_tolerance"])
        self.assertTrue(rep["differential"]["within_tolerance"])


class RuleTests(unittest.TestCase):
    def test_rule_table(self):
        ids = [r.id for r in pcbcalc.RULES]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("PCB-001", ids)
        self.assertIn("PCB-010", ids)

    def test_markdown(self):
        text = pcbcalc.rules_markdown()
        self.assertIn("| PCB-001", text)
        self.assertIn("DRC", text)


if __name__ == "__main__":
    unittest.main()
