"""Read-back verification: the emitted schematic must reproduce the IR netlist.

KiCad's own ERC checks rules, not intent.  This module exports the schematic's
netlist with ``kicad-cli`` and compares the *connectivity* (which pins share a
net) with the design IR.  It is the safety net for the geometric router: if a
wire ever misses a pin, the sets differ and the run is marked failed.
"""

from __future__ import annotations

from pathlib import Path

from . import sexpr
from .kicadlib import LibraryError, SymbolLibrary
from .pinmap import AliasTable
from .schema import IR
from .validate import Diagnostic


def _net_key(pins: set[tuple[str, str]]) -> frozenset[tuple[str, str]]:
    return frozenset(pins)


def _canonical_nets(
    nets: list[frozenset[tuple[str, str]]], table: AliasTable
) -> list[frozenset[tuple[str, str]]]:
    """Collapse stacked/hidden alias pins onto one logical pin.

    KiCad joins pins drawn on the same coordinate automatically and its netlist
    export lists every alias; comparing raw pin numbers therefore reports a
    mismatch on every charger / USB-C design even when it is wired correctly.
    """
    return [
        frozenset((ref, table.canonical(ref, pin)) for ref, pin in net)
        for net in nets
    ]


def _ir_sets(ir: IR, libs: SymbolLibrary) -> list[frozenset[tuple[str, str]]]:
    out: list[frozenset[tuple[str, str]]] = []
    for net in ir.nets:
        pins: set[tuple[str, str]] = set()
        for token in net.pins:
            ref, _, name = token.partition(":")
            try:
                info = libs.resolve(ir.component(ref).lib_id)  # type: ignore[union-attr]
                pin = info.pin(name)
            except (LibraryError, AttributeError, KeyError):
                continue
            pins.add((ref, pin.number))
        if pins:
            out.append(_net_key(pins))
    return out


def _netlist_sets(path: Path) -> list[frozenset[tuple[str, str]]]:
    root = sexpr.parse(Path(path).read_text(encoding="utf-8", errors="replace"))
    nets = sexpr.find(root, "nets")
    out: list[frozenset[tuple[str, str]]] = []
    if not nets:
        return out
    for net in sexpr.find_all(nets, "net"):
        pins: set[tuple[str, str]] = set()
        for node in sexpr.find_all(net, "node"):
            ref = sexpr.find(node, "ref")
            pin = sexpr.find(node, "pin")
            if not ref or not pin:
                continue
            name = str(ref[1])
            if name.startswith("#"):
                continue
            pins.add((name, str(pin[1])))
        if pins:
            out.append(_net_key(pins))
    return out


def check_netlist(ir: IR, libs: SymbolLibrary, netlist_path: Path) -> list[Diagnostic]:
    table = AliasTable.from_components(ir.components, libs)
    expected = _canonical_nets(_ir_sets(ir, libs), table)
    expected_singletons = {net for net in expected if len(net) == 1}
    actual = [
        net
        for net in _canonical_nets(_netlist_sets(netlist_path), table)
        if len(net) > 1 or net in expected_singletons
    ]
    remaining = list(actual)
    problems: list[Diagnostic] = []
    for net in expected:
        if net in remaining:
            remaining.remove(net)
            continue
        label = "/".join(f"{ref}:{pin}" for ref, pin in sorted(net))
        problems.append(
            Diagnostic(
                code="V040",
                severity="error",
                target=label,
                message=f"schematic netlist does not contain the net {label}",
                hint="the router failed to connect this net; check for blocked paths",
                source="verify",
            )
        )
    for net in remaining:
        label = "/".join(f"{ref}:{pin}" for ref, pin in sorted(net))
        problems.append(
            Diagnostic(
                code="V041",
                severity="error",
                target=label,
                message=f"schematic contains an unexpected net {label}",
                hint="two nets were shorted together or a label is duplicated",
                source="verify",
            )
        )
    return problems
