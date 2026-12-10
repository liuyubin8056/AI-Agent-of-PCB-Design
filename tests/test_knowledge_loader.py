"""Tests for the on-demand PCB knowledge packs and their prompt wiring."""

from __future__ import annotations

import contextlib
import re
import shutil
import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kicad_pcb_agent.knowledge import (  # noqa: E402
    KnowledgePack,
    KnowledgeSelection,
    estimate_tokens,
    load_all,
    select,
)
from kicad_pcb_agent.prompts import design_messages  # noqa: E402

KNOWLEDGE_ROOT = Path(__file__).resolve().parents[1] / "src" / "kicad_pcb_agent" / "knowledge"
TMP_BASE = Path(__file__).resolve().parents[1] / ".pytest-tmp"
TMP_BASE.mkdir(parents=True, exist_ok=True)


@contextlib.contextmanager
def _temp_root():
    """Create a scratch dir with normal inherited ACLs (tempfile's 0700 dir
    is not writable by this sandboxed process on Windows)."""
    root = TMP_BASE / f"case-{uuid.uuid4().hex}"
    root.mkdir(parents=True)
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)

EXPECTED_IDS = {
    "principles",
    "pcb-layout",
    "pcb-power",
    "pcb-usb",
    "pcb-rf",
    "pcb-dfm",
    "pcb-review",
    "pcb-routing",
}

# A refdes is 1-2 uppercase letters followed by 1-3 digits, not embedded in a
# word.  Standard numbers (IPC-2221, UL94, ...) are explicitly allowed below.
REFDES = re.compile(r"(?<![A-Za-z0-9])[A-Z]{1,2}\d{1,3}(?![A-Za-z0-9])")
STANDARD_PREFIXES = ("IPC", "USB", "IEC", "JEDEC", "UL", "ISO", "MIL", "EN", "GB")


def _frontmatter(
    pack_id: str,
    *,
    title: str = "测试包",
    tags: tuple[str, ...] = ("layout",),
    applies_to: tuple[str, ...] = ("design",),
    priority: int = 50,
) -> str:
    tag_block = "tags:\n" + "\n".join(f"  - {tag}" for tag in tags) + "\n" if tags else "tags:\n"
    stage_block = (
        "applies_to:\n" + "\n".join(f"  - {s}" for s in applies_to) + "\n"
        if applies_to
        else "applies_to:\n"
    )
    return (
        "---\n"
        f"id: {pack_id}\n"
        f"title: {title}\n"
        f"{tag_block}"
        f"{stage_block}"
        f"priority: {priority}\n"
        "---\n\n"
    )


def _write(root: Path, name: str, text: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class FrontmatterTests(unittest.TestCase):
    def test_block_frontmatter_is_parsed(self) -> None:
        with _temp_root() as root:
            _write(
                root,
                "demo.md",
                _frontmatter(
                    "demo-pack",
                    title="示例包",
                    tags=("layout", "板框"),
                    applies_to=("pcb", "design"),
                    priority=80,
                )
                + "正文标记 " + "x" * 20,
            )
            packs = load_all(root)
            self.assertEqual([pack.id for pack in packs], ["demo-pack"])
            pack = packs[0]
            self.assertIsInstance(pack, KnowledgePack)
            self.assertEqual(pack.title, "示例包")
            self.assertEqual(pack.tags, ("layout", "板框"))
            self.assertEqual(pack.applies_to, ("pcb", "design"))
            self.assertEqual(pack.priority, 80)
            self.assertEqual(pack.path, "demo.md")
            self.assertIn("正文标记", pack.body)
            self.assertNotIn("---", pack.body)
            self.assertGreater(pack.token_estimate, 0)

    def test_file_without_frontmatter_is_ignored(self) -> None:
        with _temp_root() as root:
            _write(root, "plain.md", "# 没有 frontmatter\n\n正文\n")
            _write(root, "ok.md", _frontmatter("ok") + "正文")
            self.assertEqual([pack.id for pack in load_all(root)], ["ok"])

    def test_cache_refreshes_when_file_changes(self) -> None:
        with _temp_root() as root:
            path = _write(root, "demo.md", _frontmatter("demo") + "第一版")
            first = load_all(root)
            self.assertIn("第一版", first[0].body)
            path.write_text(path.read_text(encoding="utf-8") + "\n第二版", encoding="utf-8")
            second = load_all(root)
            self.assertIn("第二版", second[0].body)


class SelectionTests(unittest.TestCase):
    def test_stage_hit_outranks_tag_hits(self) -> None:
        with _temp_root() as root:
            _write(
                root,
                "a.md",
                _frontmatter("a-stage", tags=("zeta",), applies_to=("design",), priority=1) + "A",
            )
            _write(
                root,
                "b.md",
                _frontmatter("b-tag", tags=("zeta",), applies_to=("review",), priority=99) + "B",
            )
            selection = select("design", prompt="zeta", root=root)
            self.assertEqual(selection.ids[0], "a-stage")

    def test_more_tag_hits_outrank_higher_priority(self) -> None:
        with _temp_root() as root:
            _write(
                root,
                "a.md",
                _frontmatter("a-one", tags=("zeta",), applies_to=("design",), priority=100) + "A",
            )
            _write(
                root,
                "b.md",
                _frontmatter(
                    "b-two", tags=("zeta", "omega"), applies_to=("design",), priority=1
                )
                + "B",
            )
            selection = select("design", prompt="zeta omega", root=root)
            self.assertEqual(selection.ids[:2], ("b-two", "a-one"))

    def test_equal_scores_break_by_id(self) -> None:
        with _temp_root() as root:
            _write(root, "z.md", _frontmatter("z-pack", tags=("zeta",)) + "Z")
            _write(root, "a.md", _frontmatter("a-pack", tags=("zeta",)) + "A")
            selection = select("design", prompt="zeta", root=root)
            self.assertEqual(selection.ids, ("a-pack", "z-pack"))

    def test_budget_keeps_packs_whole_and_skips_overflow(self) -> None:
        with _temp_root() as root:
            small_body = "小包正文"
            _write(
                root,
                "a.md",
                _frontmatter("a-small", tags=(), priority=90) + small_body,
            )
            _write(
                root,
                "z.md",
                _frontmatter("z-big", tags=(), priority=10) + "x" * 400,
            )
            small_rendered = f"## 测试包\n\n{small_body}"
            budget = estimate_tokens(small_rendered) + 3
            selection = select("design", budget_tokens=budget, root=root)
            self.assertEqual(selection.ids, ("a-small",))
            self.assertEqual(selection.text, small_rendered)
            self.assertLessEqual(selection.rendered_tokens, budget)

    def test_empty_and_missing_directories_are_safe(self) -> None:
        with _temp_root() as root:
            self.assertEqual(load_all(root), [])
            empty = select("review", root=root)
            self.assertIsInstance(empty, KnowledgeSelection)
            self.assertEqual(empty.packs, ())
            self.assertEqual(empty.ids, ())
            self.assertEqual(empty.text, "")
            missing = select("review", root=root / "does-not-exist")
            self.assertEqual(missing.ids, ())

    def test_zero_budget_selects_nothing(self) -> None:
        with _temp_root() as root:
            _write(root, "a.md", _frontmatter("a") + "A")
            self.assertEqual(select("design", budget_tokens=0, root=root).ids, ())

    def test_applies_to_all_matches_every_stage(self) -> None:
        with _temp_root() as root:
            _write(root, "p.md", _frontmatter("principles", applies_to=("all",)) + "P")
            self.assertEqual(select("review", root=root).ids, ("principles",))


class ShippedPackTests(unittest.TestCase):
    def test_expected_packs_load(self) -> None:
        packs = load_all(KNOWLEDGE_ROOT)
        self.assertEqual({pack.id for pack in packs}, EXPECTED_IDS)

    def test_each_pack_is_15_to_55_lines_with_references(self) -> None:
        for pack in load_all(KNOWLEDGE_ROOT):
            path = KNOWLEDGE_ROOT / pack.path
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertGreaterEqual(len(lines), 15, msg=f"{pack.id}: {len(lines)} lines")
            self.assertLessEqual(len(lines), 55, msg=f"{pack.id}: {len(lines)} lines")
            self.assertIn("http", pack.body, msg=f"{pack.id} has no reference URL")

    def test_no_refdes_leaks_into_knowledge_bodies(self) -> None:
        hits: list[str] = []
        for pack in load_all(KNOWLEDGE_ROOT):
            for match in REFDES.finditer(pack.body):
                token = match.group(0)
                if not token.upper().startswith(STANDARD_PREFIXES):
                    hits.append(f"{pack.id}: {token}")
        self.assertEqual(hits, [], msg="refdes leaked into knowledge: " + ", ".join(hits))

    def test_review_selection_contains_review_and_usb_packs(self) -> None:
        selection = select(
            "review",
            prompt="USB 差分 90Ω、DRC、天线净空",
            budget_tokens=6000,
            root=KNOWLEDGE_ROOT,
        )
        self.assertIn("pcb-review", selection.ids)
        self.assertIn("pcb-usb", selection.ids)
        self.assertLessEqual(selection.rendered_tokens, 6000)


class PromptWiringTests(unittest.TestCase):
    def test_design_messages_accepts_knowledge_and_keeps_legacy_call(self) -> None:
        system = design_messages("x", "CATALOG", "", knowledge="PACK-BODY")[0]["content"]
        self.assertIn("AVAILABLE KNOWLEDGE PACKS: principles", system)
        self.assertIn("REFERENCE KNOWLEDGE", system)
        self.assertIn("PACK-BODY", system)

        legacy = design_messages("x", "CATALOG", "")[0]["content"]
        self.assertIn("AVAILABLE KNOWLEDGE PACKS:", legacy)
        self.assertNotIn("REFERENCE KNOWLEDGE", legacy)

    def test_knowledge_section_includes_pack_ids(self) -> None:
        from kicad_pcb_agent.prompts import knowledge_section

        text = knowledge_section("design", "BODY")
        self.assertIn("pcb-layout", text)
        self.assertIn("pcb-usb", text)
        self.assertIn("BODY", text)
        self.assertNotIn("BODY", knowledge_section("design", ""))


if __name__ == "__main__":
    unittest.main()
