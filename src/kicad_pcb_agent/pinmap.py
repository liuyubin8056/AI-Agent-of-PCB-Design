"""Stacked-pin bookkeeping.

KiCad symbols routinely hide several package pins on the same coordinate: a
USB-C receptacle draws ``A4/B4/B9`` on top of ``A9`` and marks the aliases
hidden, a charger draws ``BAT`` pins 2/3 on one point.  Electrically the
aliases are already joined by the symbol, but they are *separate pads* on the
footprint, so:

* the netlist round-trip must treat them as one logical pin (otherwise every
  design looks like it is missing half its net), and
* the PCB must put every alias pad on the net (otherwise the physical board
  has floating pads even though the schematic is fine).

This module is the single place that knows the alias groups, so ``verify``,
``validate`` and ``pcb`` cannot disagree about them.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

from .kicadlib import LibraryError, Pin, SymbolLibrary
from .schema import Component, Design, IR, Net

_EPS = 1e-6


def _ref_pins(libs: SymbolLibrary, comp: Component) -> list[Pin]:
    try:
        info = libs.resolve(comp.lib_id)
    except LibraryError:
        return []
    return info.pins_of(comp.unit)


def _groups(pins: list[Pin]) -> list[list[Pin]]:
    """Cluster pins that share one drawing coordinate on the same unit."""
    buckets: dict[tuple[float, float], list[Pin]] = {}
    for pin in pins:
        key = (round(pin.x / _EPS) * _EPS, round(pin.y / _EPS) * _EPS)
        buckets.setdefault(key, []).append(pin)
    return list(buckets.values())


def _canonical(group: list[Pin]) -> Pin:
    """The pin KiCad's netlist keeps visible: prefer a non-hidden member."""
    for pin in group:
        if not pin.hidden:
            return pin
    return group[0]


def _aliases(group: list[Pin]) -> list[str]:
    return [pin.number for pin in group]


@dataclass
class AliasTable:
    """Per-reference stacked groups, resolved once per design."""

    groups: dict[str, list[list[Pin]]] = field(default_factory=dict)
    pin_to_group: dict[tuple[str, str], list[Pin]] = field(default_factory=dict)

    @classmethod
    def build(cls, design: Design, libs: SymbolLibrary) -> "AliasTable":
        return cls.from_components(design.ir.components, libs)

    @classmethod
    def from_components(
        cls, components: list[Component], libs: SymbolLibrary
    ) -> "AliasTable":
        table = cls()
        for comp in components:
            if comp.lib_id.startswith("power:"):
                continue
            pins = _ref_pins(libs, comp)
            if not pins:
                continue
            groups = [g for g in _groups(pins) if len(g) > 1]
            table.groups.setdefault(comp.ref, []).extend(groups)
            for group in groups:
                for pin in group:
                    table.pin_to_group[(comp.ref, pin.number)] = group
        return table

    def canonical(self, ref: str, pin_number: str) -> str:
        group = self.pin_to_group.get((ref, pin_number))
        if not group:
            return pin_number
        return _canonical(group).number

    def aliases(self, ref: str, pin_number: str) -> list[str]:
        group = self.pin_to_group.get((ref, pin_number))
        if not group:
            return [pin_number]
        return _aliases(group)


def physical(design: Design, libs: SymbolLibrary) -> Design:
    """Collapse stacked alias pads to the one copper pad the board really has.

    The netlist needs every alias number (KiCad exports them all), but a board
    only has one copper pad per drawing coordinate.  Keeping every alias in the
    routing plan makes the placer/router treat them as separate pads and breaks
    escape routing, so board construction and PCB audit use this view.
    """
    table = AliasTable.build(design, libs)
    out = _copy_design(design)
    comp_by_ref = {comp.ref: comp for comp in out.ir.components}
    for net in out.ir.nets:
        seen: set[tuple[str, str]] = set()
        keep: list[str] = []
        for token in net.pins:
            ref, _, name = token.partition(":")
            comp = comp_by_ref.get(ref)
            if comp is None or comp.lib_id.startswith("power:"):
                keep.append(token)
                continue
            try:
                pin = libs.resolve(comp.lib_id).pin(name, comp.unit)
            except LibraryError:
                keep.append(token)
                continue
            key = (ref, table.canonical(ref, pin.number))
            if key in seen:
                continue
            seen.add(key)
            keep.append(token)
        net.pins[:] = keep
    return out


@dataclass
class Coverage:
    """Result of expanding the IR to physical pads."""

    expanded: Design
    added_pins: dict[str, list[str]] = field(default_factory=dict)
    dropped_nc: dict[str, list[str]] = field(default_factory=dict)
    hidden_unconnected: list[str] = field(default_factory=list)
    visible_unconnected: list[str] = field(default_factory=list)

    @property
    def added_total(self) -> int:
        return sum(len(v) for v in self.added_pins.values())


def _copy_design(design: Design) -> Design:
    return copy.deepcopy(design)


def expand(design: Design, libs: SymbolLibrary) -> Coverage:
    """Add every stacked alias pad to the net that already owns one alias.

    The returned design is a deep copy; the caller decides where to use it.
    ``visible_unconnected`` lists pins a human must actually wire (they have no
    alias on a net and no no-connect marker), which is what the repair loop
    should feed back to the model.
    """
    table = AliasTable.build(design, libs)
    out = _copy_design(design)
    added: dict[str, list[str]] = {}
    dropped: dict[str, list[str]] = {}
    no_connect = list(out.ir.no_connect)
    connected: set[tuple[str, str]] = set()

    comp_by_ref = {comp.ref: comp for comp in out.ir.components}
    for net in out.ir.nets:
        seen = {token.partition(":")[0] + ":" + token.partition(":")[2] for token in net.pins}
        extra: list[str] = []
        for token in list(net.pins):
            ref, _, name = token.partition(":")
            comp = comp_by_ref.get(ref)
            if comp is None or comp.lib_id.startswith("power:"):
                continue
            try:
                info = libs.resolve(comp.lib_id)
                pin = info.pin(name, comp.unit)
            except LibraryError:
                continue
            connected.add((ref, pin.number))
            # A pin the symbol marks no-connect must never sit on a net: KiCad
            # drops that pad from the netlist, so the drawing would silently
            # lose a connection (V040).  Split it out deterministically.
            if getattr(pin, "etype", "") == "no_connect":
                if token in net.pins:
                    net.pins.remove(token)
                dropped.setdefault(net.name, []).append(token)
                if f"{ref}:{pin.number}" not in no_connect:
                    no_connect.append(f"{ref}:{pin.number}")
                continue
            group = table.pin_to_group.get((ref, pin.number))
            if group is None:
                continue
            for alias in group:
                key = f"{ref}:{alias.number}"
                connected.add((ref, alias.number))
                if key not in seen:
                    seen.add(key)
                    extra.append(key)
        if extra:
            net.pins.extend(extra)
            added[net.name] = extra

    for token in list(no_connect):
        ref, _, name = token.partition(":")
        comp = comp_by_ref.get(ref)
        if comp is None or comp.lib_id.startswith("power:"):
            continue
        try:
            info = libs.resolve(comp.lib_id)
            pin = info.pin(name, comp.unit)
        except LibraryError:
            continue
        connected.add((ref, pin.number))
        group = table.pin_to_group.get((ref, pin.number)) or [pin]
        for alias in group:
            connected.add((ref, alias.number))
            key = f"{ref}:{alias.number}"
            if key not in no_connect:
                no_connect.append(key)

    out.ir.no_connect = list(dict.fromkeys(no_connect))
    coverage = Coverage(expanded=out, added_pins=added, dropped_nc=dropped)

    hidden: list[str] = []
    visible: list[str] = []
    for comp in out.ir.components:
        if comp.lib_id.startswith("power:"):
            continue
        for pin in _ref_pins(libs, comp):
            key = (comp.ref, pin.number)
            if key in connected:
                continue
            label = f"{comp.ref}:{pin.number}"
            if pin.hidden or pin.etype == "no_connect":
                hidden.append(label)
            else:
                visible.append(label)

    return Coverage(
        expanded=out,
        added_pins=added,
        hidden_unconnected=hidden,
        visible_unconnected=visible,
    )
