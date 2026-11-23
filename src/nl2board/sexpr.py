"""Minimal S-expression reader / writer for KiCad text files.

KiCad formats distinguish bare atoms (``hide``, ``yes``, ``334``) from quoted
strings (``"Device:R"``).  We preserve that distinction with two ``str``
subclasses so a round-trip does not corrupt flags.
"""

from __future__ import annotations

import re
from typing import Any, Iterable


class Sym(str):
    """A bare atom (unquoted)."""


class Str(str):
    """A quoted string."""


_TOKEN_RE = re.compile(r'\(|\)|"(?:\\.|[^"\\])*"|[^\s()"]+')


def parse(text: str) -> list[Any]:
    """Parse *text* into nested lists of :class:`Sym` / :class:`Str`."""
    stack: list[list[Any]] = [[]]
    for tok in _TOKEN_RE.findall(text):
        if tok == "(":
            stack.append([])
        elif tok == ")":
            if len(stack) < 2:
                raise ValueError("unbalanced ')' in s-expression")
            node = stack.pop()
            stack[-1].append(node)
        elif tok.startswith('"'):
            stack[-1].append(Str(_unescape(tok[1:-1])))
        else:
            stack[-1].append(Sym(tok))
    if len(stack) != 1:
        raise ValueError("unbalanced '(' in s-expression")
    if len(stack[0]) != 1:
        raise ValueError(f"expected exactly one top-level node, got {len(stack[0])}")
    return stack[0][0]


def _unescape(s: str) -> str:
    return s.replace('\\"', '"').replace("\\\\", "\\")


def _atom(value: str) -> str:
    if value == "" or re.search(r'[\s()"]', value):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value


def dumps(node: Any, indent: int = 0, pretty: bool = True) -> str:
    """Serialize *node* back to text."""
    pad = "\t" * indent if pretty else ""
    if not isinstance(node, list):
        if isinstance(node, Str):
            return '"' + str(node).replace("\\", "\\\\").replace('"', '\\"') + '"'
        return _atom(str(node))
    head = node[0] if node else ""
    # Keep short leaf lists on one line for readability.
    if all(not isinstance(c, list) for c in node) and len(node) <= 4:
        return "(" + " ".join(dumps(c, 0, False) for c in node) + ")"
    sep = "\n" if pretty else " "
    inner = sep.join(pad + "\t" + dumps(c, indent + 1, pretty) for c in node)
    return "(" + ("\n" if pretty else "") + inner + ("\n" + pad if pretty else "") + ")"


def find(node: list[Any], tag: str) -> list[Any] | None:
    for child in node[1:]:
        if isinstance(child, list) and child and child[0] == tag:
            return child
    return None


def find_all(node: list[Any], tag: str) -> list[list[Any]]:
    return [
        child
        for child in node[1:]
        if isinstance(child, list) and child and child[0] == tag
    ]


def walk(node: list[Any]) -> Iterable[list[Any]]:
    yield node
    for child in node[1:]:
        if isinstance(child, list):
            yield from walk(child)
