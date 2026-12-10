from __future__ import annotations

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent.session_store import SessionError, SessionStore  # noqa: E402


class SessionStoreTests(unittest.TestCase):
    def test_persists_context_references_and_role_tagged_messages(self) -> None:
        with TemporaryDirectory() as temp:
            store = SessionStore(Path(temp))
            session = store.create("Circuit review")
            store.update(session["id"], context="Use the lab's 5V supply.")
            reference = store.add_reference(
                session["id"], r"C:\docs\parts.md", "# Parts\n74HC08"
            )
            store.append_message(
                session["id"],
                role="assistant",
                content="Plan prepared",
                run_id="run-1",
                agent_role="planner",
            )

            restored = SessionStore(Path(temp)).get(session["id"])
            self.assertEqual(restored["context"], "Use the lab's 5V supply.")
            self.assertEqual(restored["references"][0]["id"], reference["id"])
            self.assertEqual(restored["messages"][0]["agent_role"], "planner")
            self.assertEqual(restored["messages"][0]["run_id"], "run-1")

    def test_rejects_binary_reference_and_invalid_session_id(self) -> None:
        with TemporaryDirectory() as temp:
            store = SessionStore(Path(temp))
            session = store.create()
            with self.assertRaises(SessionError):
                store.add_reference(session["id"], "image.png", "not text")
            with self.assertRaises(SessionError):
                store.get("../outside")


if __name__ == "__main__":
    unittest.main()
