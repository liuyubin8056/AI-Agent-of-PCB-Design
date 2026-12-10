"""On-demand PCB knowledge packs.

A pack is one Markdown file with a small *block-style* YAML frontmatter::

    ---
    id: pcb-layout
    title: 布局与板框预算
    tags:
      - layout
      - 板框
    applies_to:
      - pcb
    priority: 80
    ---

    body ...

The parser is deliberately hand-written: PyYAML is not a project dependency and
the grammar is tiny.  Only scalar values and block lists (``key:`` followed by
indented ``- item`` lines) are supported.  Files without frontmatter are ignored,
so a stray README in the knowledge tree can never break loading.

The selector ranks packs by (stage/applies_to hit, tag hits, priority, id) so the
same inputs always produce the same pack order.  A pack is either included whole
or skipped; it is never cut in the middle.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

# ``loader.py`` already lives in the knowledge root.
DEFAULT_ROOT = Path(__file__).resolve().parent

_LIST_KEYS = frozenset({"tags", "applies_to"})
_SCALAR_KEYS = frozenset({"id", "title", "priority"})
_FRONTMATTER = re.compile(
    r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S
)
_LIST_ITEM = re.compile(r"^\s{1,4}-\s+(.*?)\s*$")
_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_WORD = re.compile(r"[A-Za-z0-9_]+")


@dataclass(frozen=True)
class KnowledgePack:
    """One loadable knowledge document."""

    id: str
    title: str
    tags: tuple[str, ...]
    applies_to: tuple[str, ...]
    priority: int
    body: str
    path: str
    token_estimate: int


@dataclass(frozen=True)
class KnowledgeSelection:
    """The packs selected for one prompt plus their rendered form."""

    packs: tuple[KnowledgePack, ...]
    text: str
    ids: tuple[str, ...]
    rendered_tokens: int


def estimate_tokens(text: str) -> int:
    """Cheap deterministic token estimate (CJK chars + words + punctuation).

    It is only used for budgeting, not for billing.  Whitespace is free, so
    joining rendered blocks with blank lines does not change the total.
    """
    if not text:
        return 0
    cjk = len(_CJK.findall(text))
    words = _WORD.findall(text)
    word_chars = sum(len(word) for word in words)
    other = sum(1 for ch in text if not ch.isspace()) - cjk - word_chars
    other = max(0, other)
    return max(1, int(round(cjk * 1.0 + len(words) * 1.3 + other * 0.25)))


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _inline_list(value: str) -> tuple[str, ...]:
    """Tolerate ``tags: [a, b]`` even though the project style is block lists."""
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return tuple(part.strip().strip("\"'") for part in value.split(",") if part.strip())


def _parse_frontmatter(text: str) -> tuple[dict[str, object], str]:
    """Split a Markdown document into (metadata, body).

    Returns empty metadata when the file has no frontmatter block.
    """
    if text.startswith("\ufeff"):
        text = text[1:]
    match = _FRONTMATTER.match(text)
    if not match:
        return {}, text

    meta: dict[str, object] = {}
    current_list: str | None = None
    items: list[str] = []

    for line in match.group(1).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        item = _LIST_ITEM.match(line)
        if item is not None and current_list is not None:
            value = _unquote(item.group(1))
            if value:
                items.append(value)
            continue

        if ":" not in stripped:
            # A continuation line of a folded scalar; this loader does not use
            # folded scalars, so ignore it rather than guessing.
            continue

        if current_list is not None:
            meta[current_list] = tuple(items)

        key, _, raw_value = stripped.partition(":")
        key = key.strip()
        raw_value = raw_value.strip()
        items = []
        current_list = None

        if key in _LIST_KEYS:
            current_list = key
            if raw_value:
                meta[key] = _inline_list(raw_value)
                current_list = None
            else:
                meta[key] = ()
        elif key in _SCALAR_KEYS:
            meta[key] = _unquote(raw_value)

    if current_list is not None:
        meta[current_list] = tuple(items)

    return meta, text[match.end():]


def _as_tuple(value: object) -> tuple[str, ...]:
    if isinstance(value, tuple):
        return tuple(str(item).strip() for item in value if str(item).strip())
    if isinstance(value, str):
        return tuple(part.strip() for part in value.split(",") if part.strip())
    return ()


def _as_int(value: object, fallback: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return fallback


_CACHE: dict[str, tuple[tuple[tuple[str, int, int], ...], tuple[KnowledgePack, ...]]] = {}
_CACHE_LOCK = threading.Lock()


def _signature(files: list[Path]) -> tuple[tuple[str, int, int], ...]:
    signature: list[tuple[str, int, int]] = []
    for path in files:
        try:
            stat = path.stat()
        except OSError:
            continue
        signature.append((str(path), stat.st_mtime_ns, stat.st_size))
    return tuple(signature)


def load_all(root: Path | None = None) -> list[KnowledgePack]:
    """Load every ``*.md`` pack below *root* (mtime-cached).

    A missing directory is not an error: it means "no knowledge installed" and
    the caller gets an empty list.
    """
    base = Path(root) if root is not None else DEFAULT_ROOT
    try:
        if not base.is_dir():
            return []
        files = sorted(
            (path for path in base.rglob("*.md") if path.is_file()),
            key=lambda path: str(path),
        )
    except OSError:
        return []

    cache_key = str(base)
    signature = _signature(files)

    with _CACHE_LOCK:
        cached = _CACHE.get(cache_key)
        if cached is not None and cached[0] == signature:
            return list(cached[1])

        packs: list[KnowledgePack] = []
        seen: set[str] = set()
        for path in files:
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            meta, body = _parse_frontmatter(text)
            if not meta:
                continue
            body = body.strip()
            if not body:
                continue
            try:
                relative = path.relative_to(base).as_posix()
            except ValueError:  # pragma: no cover - defensive
                relative = path.name
            pack_id = str(meta.get("id") or relative[:-3].replace("/", "-")).strip()
            if not pack_id or pack_id in seen:
                continue
            title = str(meta.get("title") or pack_id).strip()
            packs.append(
                KnowledgePack(
                    id=pack_id,
                    title=title,
                    tags=_as_tuple(meta.get("tags")),
                    applies_to=_as_tuple(meta.get("applies_to")),
                    priority=_as_int(meta.get("priority"), 50),
                    body=body,
                    path=relative,
                    token_estimate=estimate_tokens(body),
                )
            )
            seen.add(pack_id)

        result = tuple(packs)
        _CACHE[cache_key] = (signature, result)
        return list(result)


def _stage_hit(pack: KnowledgePack, stage: str) -> bool:
    applies = {item.casefold() for item in pack.applies_to}
    return bool(stage) and (stage in applies or "all" in applies or "*" in applies)


def _render(pack: KnowledgePack) -> str:
    return f"## {pack.title}\n\n{pack.body}"


def select(
    stage: str,
    prompt: str = "",
    extra_tags: Iterable[str] = (),
    budget_tokens: int = 2000,
    root: Path | None = None,
) -> KnowledgeSelection:
    """Select the knowledge packs relevant to one stage/prompt.

    Ranking is stable and total:

    1. pack ``applies_to`` contains the stage (or ``all``/``*``);
    2. number of pack tags present in ``prompt`` + ``extra_tags``;
    3. higher ``priority``;
    4. lexicographically smaller ``id``.

    Packs are appended in that order while the rendered text stays inside
    ``budget_tokens``.  A pack that does not fit is skipped whole.
    """
    if budget_tokens <= 0:
        return KnowledgeSelection((), "", (), 0)

    packs = load_all(root)
    if not packs:
        return KnowledgeSelection((), "", (), 0)

    stage_key = str(stage or "").strip().casefold()
    haystack = " ".join(
        [str(prompt or "")] + [str(tag) for tag in extra_tags if str(tag).strip()]
    ).casefold()

    ranked = []
    for pack in packs:
        tag_hits = sum(
            1 for tag in pack.tags if tag and tag.casefold() in haystack
        )
        ranked.append(
            (
                0 if _stage_hit(pack, stage_key) else 1,
                -tag_hits,
                -pack.priority,
                pack.id,
                pack,
            )
        )
    ranked.sort(key=lambda row: row[:4])

    selected: list[KnowledgePack] = []
    parts: list[str] = []
    for *_, pack in ranked:
        block = _render(pack)
        candidate = "\n\n".join(parts + [block])
        if estimate_tokens(candidate) > budget_tokens:
            continue
        parts.append(block)
        selected.append(pack)

    text = "\n\n".join(parts)
    return KnowledgeSelection(
        packs=tuple(selected),
        text=text,
        ids=tuple(pack.id for pack in selected),
        rendered_tokens=estimate_tokens(text),
    )


__all__ = [
    "DEFAULT_ROOT",
    "KnowledgePack",
    "KnowledgeSelection",
    "estimate_tokens",
    "load_all",
    "select",
]
