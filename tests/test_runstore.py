from __future__ import annotations

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent.runstore import new_run_id  # noqa: E402


class RunIdReservationTest(unittest.TestCase):
    def test_same_second_runs_get_distinct_directories(self) -> None:
        with TemporaryDirectory() as temp:
            base = Path(temp)
            ids = [new_run_id("parallel job", base) for _ in range(8)]
            self.assertEqual(len(set(ids)), 8)
            for run_id in ids:
                self.assertTrue((base / run_id).is_dir())


if __name__ == "__main__":
    unittest.main()
