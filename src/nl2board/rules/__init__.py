"""PCB rule registry.

Importing this package registers the built-in catalog.  Additional rule modules
only need to be imported here; the audit layer calls :func:`evaluate`.
"""

from __future__ import annotations

from .base import RULES, Finding, Rule, RuleContext, evaluate, register
from . import board, connectivity, constraints, functional, padmap  # noqa: F401  (registration side effects)

__all__ = ["RULES", "Finding", "Rule", "RuleContext", "evaluate", "register"]
