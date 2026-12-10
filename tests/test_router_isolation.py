"""Router isolation tests: different nets never share copper or pin anchors.

These cover the cross-net short fixed for the classic schematic engine: a
second net must not reuse, cross or terminate on the first net's cells, while
the same net may still share its own anchor (star routing).
"""

from __future__ import annotations

import json
import shutil
import stat
import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent.config import find_kicad_cli, find_kicad_libs  # noqa: E402
from kicad_pcb_agent.emitter import SchematicEmitter  # noqa: E402
from kicad_pcb_agent.kicadlib import SymbolLibrary  # noqa: E402
from kicad_pcb_agent.render import KicadTools  # noqa: E402
from kicad_pcb_agent.router import Router, segment_cells, to_cell  # noqa: E402
from kicad_pcb_agent.schema import Design  # noqa: E402
from kicad_pcb_agent.verify import check_netlist  # noqa: E402

BASE = Path(__file__).resolve().parents[1]
SEED = BASE / "runs" / "20261208-180035-基于BQ24295的Li-ion充电板-支持5V-USB输入-具" / "05_repair2.json"

HAVE_CLI = find_kicad_cli() is not None
HAVE_LIBS = find_kicad_libs() is not None


def remove_tree(path: Path) -> None:
    """Best-effort cleanup that also copes with read-only kicad-cli output."""
    for item in path.rglob("*"):
        try:
            item.chmod(stat.S_IWRITE)
        except OSError:
            pass
    shutil.rmtree(path, ignore_errors=True)


def path_cells(path):
    cells = set()
    for (x1, y1), (x2, y2) in zip(path, path[1:]):
        cells.update(segment_cells(x1, y1, x2, y2))
    return cells


class RouterIsolationTest(unittest.TestCase):
    def test_second_net_never_crosses_first_net(self) -> None:
        router = Router([], isolate_nets=True)
        router.begin_net(1)
        router.mark(50.8, 0.0, 50.8, 100.0)  # a wall owned by net 1
        net1 = {cell for cell, owner in router.used.items() if owner == 1}
        self.assertTrue(net1)

        router.begin_net(2)
        path = router.route((0.0, 50.8), (100.0, 50.8))
        self.assertIsNotNone(path)
        cells = path_cells(path)
        self.assertFalse(cells & net1, "net 2 reused net 1 copper")
        # Net 2's own cells are registered so a third net sees the same wall.
        self.assertTrue(all(router.used.get(cell) == 2 for cell in cells))

    def test_same_net_may_reuse_its_anchor(self) -> None:
        router = Router([], isolate_nets=True)
        router.begin_net(1)
        anchor = (0.0, 0.0)
        first = router.route(anchor, (50.8, 0.0))
        second = router.route(anchor, (0.0, 50.8))
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertEqual(router.used[to_cell(*anchor)], 1)

    def test_endpoints_on_foreign_copper_or_pin_are_rejected(self) -> None:
        # Minimal emitter state: no bodies, one foreign pin and one foreign wire.
        emitter = object.__new__(SchematicEmitter)
        router = Router([], isolate_nets=True)
        router.begin_net(1)
        router.mark(10.16, 0.0, 40.64, 0.0, owner=2)  # foreign wire along y = 0
        emitter._router = router
        emitter._active_owner = 1
        emitter._bodies = []
        emitter._pin_owner = {to_cell(25.4, 12.7): 2}  # foreign pin anchor

        # Path straight through / ending on another net's wire is refused.
        self.assertFalse(emitter._path_clear([(0.0, 0.0), (50.8, 0.0)]))
        # Path passing through another net's pin anchor is refused even when
        # that pin has no wire.
        self.assertFalse(emitter._path_clear([(0.0, 12.7), (50.8, 12.7)]))
        # Path ending on another net's pin is refused.
        self.assertFalse(emitter._path_clear([(0.0, 12.7), (25.4, 12.7)]))
        # A clean row with only net 1's own (empty) state is accepted.
        self.assertTrue(emitter._path_clear([(0.0, 25.4), (50.8, 25.4)]))


@unittest.skipUnless(
    HAVE_CLI and HAVE_LIBS and SEED.is_file(),
    "kicad-cli, KiCad symbol libraries or the seed design are unavailable",
)
class ClassicSeedTest(unittest.TestCase):
    def test_seed_classic_netlist_matches_and_erc_clean(self) -> None:
        design = Design.from_dict(json.loads(SEED.read_text(encoding="utf-8")))
        libs = SymbolLibrary(find_kicad_libs())
        tmp = BASE / f".pytest-router-{uuid.uuid4().hex}"
        tmp.mkdir()
        self.addCleanup(remove_tree, tmp)
        sch = tmp / "seed_classic.kicad_sch"
        result = SchematicEmitter(libs, project=sch.stem, label_mode=False).emit(
            design.spec, design.ir, sch
        )
        # The classic engine must still draw real copper, not fall back to an
        # all-label sheet, or this regression is only half fixed.
        self.assertGreater(result.wires, 10)
        self.assertLess(result.labels, 10)
        net = tmp / "seed_classic.net"
        tools = KicadTools()
        tools.export_netlist(sch, net)
        self.assertEqual(check_netlist(design.ir, libs, net), [])
        erc = tools.erc(sch, tmp / "seed_classic.erc.json")
        errors = [v for v in erc if str(v.get("severity", "")).lower() == "error"]
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
