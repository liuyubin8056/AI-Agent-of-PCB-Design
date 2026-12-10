"""S-expression round-trip tests."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent import sexpr  # noqa: E402
from kicad_pcb_agent.sexpr import Str, Sym  # noqa: E402


class SexprTests(unittest.TestCase):
    def test_atoms_keep_their_type(self) -> None:
        doc = sexpr.parse('(kicad_sch (version 20231120) (pin_names hide) (uuid "abc"))')
        self.assertIsInstance(doc[1][1], Sym)
        self.assertEqual(str(doc[1][1]), "20231120")
        self.assertIsInstance(sexpr.find(doc, "uuid")[1], Str)

    def test_quoted_strings_round_trip(self) -> None:
        doc = sexpr.parse('(label "Net with space" (at 1 2 0))')
        text = sexpr.dumps(doc)
        self.assertIn('"Net with space"', text)
        self.assertEqual(sexpr.dumps(sexpr.parse(text)), text)

    def test_escaped_quote(self) -> None:
        doc = sexpr.parse(r'(x "a\"b")')
        self.assertEqual(sexpr.dumps(doc), r'(x "a\"b")')

    def test_walk_visits_nested_nodes(self) -> None:
        doc = sexpr.parse("(a (b 1) (c (b 2)))")
        found = [node for node in sexpr.walk(doc) if node and node[0] == "b"]
        self.assertEqual(len(found), 2)


if __name__ == "__main__":
    unittest.main()
