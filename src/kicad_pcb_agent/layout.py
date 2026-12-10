"""Connectivity-aware placement for the deterministic emitter.

Strategy: the most connected symbol becomes the hub in the middle of the sheet
and every other part is placed next to a neighbour it is actually wired to.
After the positions are fixed each part is rotated so that the pins which carry
the connecting nets point at their partner, which is what lets the router draw
series chains as a single straight wire.

Parts are keyed by ``ref@unit`` because a multi-unit package (74HC86, 74HC00,
...) contributes one placed symbol per gate; all units share the same reference
designator, exactly like in KiCad.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .kicadlib import LibraryError, Pin, SymbolLibrary
from .schema import IR

PAPER_SIZES = {"A4": (297.0, 210.0), "A3": (420.0, 297.0),
               "A2": (594.0, 420.0), "A1": (841.0, 594.0)}

POWER_LIB = {
    "GND": "power:GND",
    "+5V": "power:+5V",
    "+3V3": "power:+3V3",
    "+3.3V": "power:+3V3",
    "+12V": "power:+12V",
    "+9V": "power:+9V",
    "VCC": "power:VCC",
    "VDD": "power:VDD",
    "VBUS": "power:VBUS",
    "-5V": "power:-5V",
}

GROUND_NAMES = {"GND", "GNDA", "GNDD", "GNDREF", "EARTH", "0V"}


@dataclass(frozen=True)
class Placement:
    x: float
    y: float
    rotation: int = 0


def is_power_net(name: str, cls: str) -> bool:
    return cls == "power" or name.strip().upper() in POWER_LIB


def rotate_point(x: float, y: float, rotation: int) -> tuple[float, float]:
    """Rotate a symbol-local point (y up) into sheet offsets (y down)."""
    vx, vy = x, -y
    rad = math.radians(rotation)
    return round(vx * math.cos(rad) + vy * math.sin(rad), 3), round(
        -vx * math.sin(rad) + vy * math.cos(rad), 3
    )


def pin_abs(cx: float, cy: float, rotation: int, pin: Pin) -> tuple[float, float]:
    dx, dy = rotate_point(pin.x, pin.y, rotation)
    return round(cx + dx, 3), round(cy + dy, 3)


def pin_outward(rotation: int, pin: Pin) -> tuple[float, float]:
    ox, oy = pin.outward
    rad = math.radians(rotation)
    return round(ox * math.cos(rad) + oy * math.sin(rad), 3), round(
        -ox * math.sin(rad) + oy * math.cos(rad), 3
    )


#: Stack series chains vertically inside a block.  Off by default: the power
#: symbols of the chain ends then land between the parts, so the drawing needs
#: a dedicated chain router before this becomes a win.
_VERTICAL_CHAINS = False


class Placer:
    def __init__(self, ir: IR, libs: SymbolLibrary):
        self.ir = ir
        self.libs = libs
        self.bands: list[tuple[str, float, float, float, float]] = []
        self.page = "A4"
        self.page_size = PAPER_SIZES["A4"]
        self._forced_rot: dict[str, int] = {}
        self._info: dict[str, object] = {}
        self._token_key: dict[str, str] | None = None

    # ------------------------------------------------------------------ helpers
    def _symbol(self, lib_id: str):
        if lib_id not in self._info:
            try:
                self._info[lib_id] = self.libs.resolve(lib_id)
            except LibraryError:
                self._info[lib_id] = None
        return self._info[lib_id]

    def token_map(self) -> dict[str, str]:
        """``U1:3`` -> ``U1@2`` so nets can be mapped onto placed units."""
        if self._token_key is None:
            mapping: dict[str, str] = {}
            for comp in self.ir.components:
                info = self._symbol(comp.lib_id)
                if info is None:
                    continue
                for pin in info.pins_of(comp.unit):
                    mapping[f"{comp.ref}:{pin.number}"] = comp.key
                    if pin.name and pin.name not in ("", "~"):
                        mapping.setdefault(f"{comp.ref}:{pin.name}", comp.key)
            self._token_key = mapping
        return self._token_key

    def key_of(self, token: str) -> str:
        return self.token_map().get(token, f"{token.split(':', 1)[0]}@1")

    def _is_power_only(self, comp) -> bool:
        """True when every connected pin of this unit sits on a power net."""
        info = self._symbol(comp.lib_id)
        if info is None:
            return False
        tokens = {f"{comp.ref}:{p.number}" for p in info.pins_of(comp.unit)}
        tokens |= {f"{comp.ref}:{p.name}" for p in info.pins_of(comp.unit) if p.name not in ("", "~")}
        touched = False
        for net in self.ir.nets:
            if not (tokens & set(net.pins)):
                continue
            touched = True
            if not is_power_net(net.name, net.cls):
                return False
        return touched

    def _bbox(self, comp, place):
        info = self._symbol(comp.lib_id)
        pins = info.pins_of(comp.unit) if info else []
        if not pins:
            return None
        x, y = place[comp.key]
        xs = [x + p.x for p in pins]
        ys = [y + p.y for p in pins]
        return min(xs), min(ys), max(xs), max(ys)

    def _pack_clusters(self, comps, place: dict[str, tuple[float, float]]) -> None:
        """Pack one chip per horizontal band so its gates stay together.

        Connectivity BFS ignores packaging: gates of U1 can end up three rows
        apart while U2's sit in between.  Grouping by ref keeps each chip's
        gates adjacent and shortens the wiring between them.
        """
        snap = lambda v: round(v / 1.27) * 1.27
        by_ref: dict[str, list] = {}
        for comp in comps:
            by_ref.setdefault(comp.ref, []).append(comp)
        if not by_ref:
            return

        cluster_of = {c.key: c.ref for c in comps}
        edges: dict[str, dict[str, int]] = {ref: {} for ref in by_ref}
        for net in self._signal_nets():
            refs = sorted({cluster_of[self.key_of(t)] for t in net.pins})
            for a in refs:
                for b in refs:
                    if a != b:
                        edges[a][b] = edges[a].get(b, 0) + 1

        start = max(by_ref, key=lambda r: (sum(edges[r].values()), r))
        order = [start]
        seen = {start}
        queue = [start]
        while queue:
            current = queue.pop(0)
            for nxt, _weight in sorted(edges[current].items(), key=lambda kv: (-kv[1], kv[0])):
                if nxt not in seen:
                    seen.add(nxt)
                    order.append(nxt)
                    queue.append(nxt)
        order += [ref for ref in by_ref if ref not in seen]

        def size(comp) -> tuple[float, float]:
            info = self._symbol(comp.lib_id)
            pins = info.pins_of(comp.unit) if info else []
            if not pins:
                return 20.32, 20.32
            xs = [p.x for p in pins]
            ys = [p.y for p in pins]
            return (
                max(max(xs) - min(xs) + 2 * 7.62, 12.7),
                max(max(ys) - min(ys) + 2 * 7.62, 12.7),
            )

        y = 38.1
        for ref in order:
            members = sorted(by_ref[ref], key=lambda c: (c.unit, c.key))
            x, row_h = 25.4, 0.0
            for comp in members:
                w, h = size(comp)
                if x + w > 271.78:
                    x, y, row_h = 25.4, y + row_h + 7.62, 0.0
                place[comp.key] = (snap(x + w / 2), snap(y + h / 2))
                x += w + 7.62
                row_h = max(row_h, h)
            y += row_h + 15.24

    def _dock_power_parts(self, comps, place: dict[str, tuple[float, float]]) -> None:
        """Collect supply-only parts into one tidy lane at the bottom-left.

        Units that only touch +5V/GND have no signal edge, so connectivity
        placement drops them wherever the queue ends - typically a lonely
        corner.  Giving them one aligned row reads as a deliberate
        "power / decoupling" section instead of leftovers.
        """
        power_only = [
            c for c in comps if self._is_power_only(c) and not c.ref.upper().startswith("J")
        ]
        if not power_only:
            return
        snap = lambda v: round(v / 1.27) * 1.27
        units = sorted(
            [c for c in power_only if not c.ref.upper().startswith("C")],
            key=lambda c: (c.ref, c.unit),
        )
        caps = sorted(
            [c for c in power_only if c.ref.upper().startswith("C")],
            key=lambda c: (c.ref, c.unit),
        )
        y = 160.02
        x = 40.64
        # Pair each supply unit with one decoupling cap: cap on the left, the
        # chip's VCC/GND unit on the right, one group per chip.
        for index, unit in enumerate(units):
            if index < len(caps):
                place[caps[index].key] = (snap(x), snap(y))
                x += 15.24
            place[unit.key] = (snap(x), snap(y))
            x += 33.02
        for rest in caps[len(units):]:
            place[rest.key] = (snap(x), snap(y))
            x += 22.86


    def _series_chain(self, members):
        """Return members ordered as a single series chain, or ``None``.

        A two-pin part (resistor, capacitor, LED, diode) carries the signal
        straight through, so stacking a resistor and its LED vertically gives
        the one-straight-wire drawing a human would sketch.  ELK's layered flow
        cannot express that, so this small pattern is handled directly.
        """
        if not 2 <= len(members) <= 4:
            return None
        refs = {c.ref for c in members}
        pins_of = {}
        for comp in members:
            info = self._symbol(comp.lib_id)
            if info is None:
                return None
            pins = [p for p in info.pins_of(comp.unit) if not p.hidden]
            if len(pins) != 2:
                return None
            pins_of[comp.ref] = pins
        adjacency: dict[str, set[str]] = {ref: set() for ref in refs}
        for net in self.ir.nets:
            if len(net.pins) != 2:
                continue
            a, b = (token.split(":", 1)[0] for token in net.pins)
            if a in refs and b in refs and a != b:
                adjacency[a].add(b)
                adjacency[b].add(a)
        if any(len(v) > 2 for v in adjacency.values()):
            return None
        if sum(1 for v in adjacency.values() if len(v) == 1) != 2:
            return None
        if any(len(v) == 0 for v in adjacency.values()):
            return None
        start = min(r for r, v in adjacency.items() if len(v) == 1)
        chain = [start]
        seen = {start}
        while len(chain) < len(refs):
            nxt = [n for n in adjacency[chain[-1]] if n not in seen]
            if len(nxt) != 1:
                return None
            chain.append(nxt[0])
            seen.add(nxt[0])
        by_ref = {c.ref: c for c in members}
        return [by_ref[r] for r in chain if r in by_ref]

    def _block_bands(self, comps, compact: bool = False):
        """Pack functional blocks into columns, then frames each block.

        Paper is a consequence of the drawing, never an assumption: blocks are
        packed tightly first, and only if the result still cannot fit A4 do we
        move up the paper ladder (A4 -> A3 -> A2 -> A1).  Large designs pack
        into several columns instead of falling back to free placement, which
        is what used to push parts outside the frame.
        """
        if len(comps) < 2:
            return None
        groups: dict[str, list] = {}
        for comp in comps:
            name = (comp.block or "misc").strip() or "misc"
            groups.setdefault(name, []).append(comp)

        first = (comps[0].block or "misc").strip() or "misc"
        weight: dict[str, int] = {name: 0 for name in groups}
        block_of = {c.ref: ((c.block or "misc").strip() or "misc") for c in comps}
        for net in self.ir.nets:
            names = {block_of[token.split(":", 1)[0]] for token in net.pins}
            for name in names:
                if name != first:
                    weight[name] += 1
        order = [first] + sorted(
            (n for n in groups if n != first), key=lambda n: (-weight[n], n)
        )

        # Tight defaults: the old 19mm title + 5mm padding wasted ~30% of the
        # sheet before a single part was drawn.
        title_h, pad, gap_x, gap_y = 13.97, 3.81, 8.89, 5.08
        row_limit = 62.0           # keeps a block narrow enough for A3 columns
        col_gap = 7.62             # between block columns
        block_gap = 5.08           # between blocks inside one column
        col_height = 162.0         # usable A4 height below the border

        # One row list per block, wrapped at row_limit.
        block_rows: list[tuple[str, list[list]]] = []
        for name in order:
            members = sorted(groups[name], key=lambda c: (c.ref, c.unit))
            rows: list[list] = []
            row: list = []
            x = pad
            for comp in members:
                w, h = self._item_size(comp)
                if x + w > row_limit and row:
                    rows.append(row)
                    row = []
                    x = pad
                row.append((comp, x, w, h))
                x += w + gap_x
            if row:
                rows.append(row)
            block_rows.append((name, rows))

        # Try the smallest sheet first and only grow when the packed drawing
        # genuinely does not fit.  Within a sheet, columns wrap into rows so
        # the page is filled before a bigger one is considered.
        chosen = None
        for name in ("A4", "A3", "A2", "A1"):
            pw, ph = PAPER_SIZES[name]
            packed = self._pack_blocks(block_rows, name)
            if packed is not None:
                chosen = (name, packed)
                break
        if chosen is None:
            pcx = 297.0
            chosen = ("A4", (self._pack_blocks(block_rows, "A4", force=True)))

        paper, (place, rects) = chosen
        width = max(r[3] for r in rects) - min(r[1] for r in rects)
        if width < 60.0:
            width = 60.0
        self.page = paper
        paper_w, paper_h = PAPER_SIZES[paper]
        min_x = min(r[1] for r in rects)
        shift_x = round(((paper_w - width) / 2.0 - min_x) / 1.27) * 1.27
        if shift_x:
            place = {key: (round(x + shift_x, 2), y) for key, (x, y) in place.items()}
            rects = [
                (n, x1 + shift_x, y1, x2 + shift_x, y2)
                for n, x1, y1, x2, y2 in rects
            ]
        self.page = paper
        self.page_size = (paper_w, paper_h)
        return place, rects

    # Geometry for the column packer: tight enough to use the sheet, loose
    # enough that frames and value strings do not touch.
    TITLE_H = 13.97
    PAD = 3.81
    GAP_X = 15.24
    GAP_Y = 10.16
    COL_GAP = 10.16
    BLOCK_GAP = 10.16

    def _pack_blocks(self, block_rows, paper: str, force: bool = False):
        """Flow blocks left-to-right, wrap columns, and return placements.

        Returns ``(place, rects)`` when the drawing fits the sheet, else None.
        """
        paper_w, paper_h = PAPER_SIZES[paper]
        x0, y0 = 12.7, 20.32
        usable_w = paper_w - 2 * 12.7
        usable_h = paper_h - 38.0 if not force else 900.0
        place: dict[str, tuple[float, float]] = {}
        rects: list[tuple[str, float, float, float, float]] = []
        cursor_x, cursor_y = x0, y0
        row_bottom = y0

        def block_size(rows: list[list]) -> tuple[float, float]:
            width = max((i[1] + i[2] for row in rows for i in row), default=40.0)
            height = self.TITLE_H + self.PAD + sum(
                max(i[3] for i in row) + self.GAP_Y for row in rows
            )
            return width + 2 * self.PAD, height + 5.08

        def draw(name: str, rows: list[list]) -> None:
            nonlocal cursor_x, cursor_y, row_bottom
            width, height = block_size(rows)
            fx1, fy1 = cursor_x, cursor_y
            row_y = fy1 + self.TITLE_H + self.PAD
            for row in rows:
                rh = max(i[3] for i in row)
                for comp, ix, iw, ih in row:
                    place[comp.key] = (
                        round((fx1 + self.PAD + ix + iw / 2) / 1.27) * 1.27,
                        round((row_y + rh / 2) / 1.27) * 1.27,
                    )
                row_y += rh + self.GAP_Y
            rects.append((name, fx1, fy1, fx1 + width, fy1 + height))
            cursor_x = fx1 + width + self.COL_GAP
            row_bottom = max(row_bottom, fy1 + height + self.BLOCK_GAP)
            cursor_y = fy1

        for name, rows in block_rows:
            pending = list(rows)
            part = 1
            while pending:
                take: list[list] = []
                used = 0.0
                while pending:
                    rh = max(i[3] for i in pending[0]) + self.GAP_Y
                    if take and used + rh + self.TITLE_H + self.PAD + 5.08 > usable_h:
                        break
                    take.append(pending.pop(0))
                    used += rh
                need_w, need_h = block_size(take)
                if cursor_x + need_w > x0 + usable_w:
                    cursor_x = x0
                    cursor_y = row_bottom + self.BLOCK_GAP
                    row_bottom = cursor_y
                if cursor_y + need_h > y0 + usable_h:
                    return None if not force else (place, rects)
                label = name if part == 1 else f"{name}（续{part}）"
                draw(label, take)
                part += 1
                if cursor_y > y0 + usable_h - 10.0:
                    cursor_x = x0
                    cursor_y = row_bottom + self.BLOCK_GAP
                    row_bottom = cursor_y

        if not force:
            max_x = max(r[3] for r in rects)
            max_y = max(r[4] for r in rects)
            if max_x > paper_w - 10.0 or max_y > paper_h - 8.0:
                return None
        return place, rects

    def _item_size(self, comp) -> tuple[float, float]:
        info = self._symbol(comp.lib_id)
        w = h = 10.16
        if info is not None:
            pins = info.pins_of(comp.unit)
            if pins:
                w = max(max(p.x for p in pins) - min(p.x for p in pins), 2.54) + 2 * 6.35
                # Vertical room must also clear a power stub + its symbol.
                h = max(max(p.y for p in pins) - min(p.y for p in pins), 2.54) + 2 * 12.7
        return round(w, 2), round(h, 2)

    @staticmethod
    def _choose_paper(width: float, height: float) -> str:
        """Smallest sheet that holds the drawing (content rules the paper)."""
        for name, (w, h) in PAPER_SIZES.items():
            if width + 2 * 12.7 <= w and height + 2 * 18.0 <= h:
                return name

        return "A1"

    def _is_decoupling_block(name: str) -> bool:
        text = name.lower()
        return any(word in text for word in ("power", "decoup", "电源", "去耦", "supply"))


    def _place_chain(self, chain, members, name, y, left, pad, title_h, gap_y, place, rects) -> bool:
        """Stack a series chain in one column, pins facing each other.

        A chain such as +5V -> R1 -> D1 -> GND reads best as a vertical run:
        the top element's free pin points up (rail symbol above), the bottom
        element's free pin points down (ground below) and the shared pins meet
        without detours.
        """
        if chain is None or len(chain) < 2 or len(chain) != len(members):
            return False
        index = {c.key: c for c in chain}
        tokens = {f"{c.ref}:{p.name}": c.key for c in chain for p in (self._symbol(c.lib_id).pins_of(c.unit) if self._symbol(c.lib_id) else [])}
        tokens.update({f"{c.ref}:{p.number}": c.key for c in chain for p in (self._symbol(c.lib_id).pins_of(c.unit) if self._symbol(c.lib_id) else [])})
        links: list[tuple[str, str, str, str]] = []
        for net in self.ir.nets:
            if len(net.pins) != 2:
                continue
            ta, tb = net.pins
            a, b = tokens.get(ta), tokens.get(tb)
            if a in index and b in index and a != b:
                links.append((a, ta, b, tb))
        if len(links) != len(chain) - 1:
            return False
        neighbours: dict[str, list[tuple[str, str, str]]] = {c.key: [] for c in chain}
        for a, ta, b, tb in links:
            neighbours[a].append((b, ta, tb))
            neighbours[b].append((a, tb, ta))
        if any(len(v) > 2 for v in neighbours.values()):
            return False

        chain_refs = {c.ref for c in chain}

        def free_net(key: str):
            """Name of the net leaving the chain at this element (rail net)."""
            ref = index[key].ref
            for net in self.ir.nets:
                if not any(t.split(":", 1)[0] == ref for t in net.pins):
                    continue
                inside = [t for t in net.pins if t.split(":", 1)[0] in chain_refs]
                if len(inside) == 1:
                    return net.name
            return ""

        ends = [key for key, nb in neighbours.items() if len(nb) == 1]
        if len(ends) != 2:
            return False
        high = lambda n: any(k in n.upper() for k in ("+5", "+3", "VCC", "VDD", "VBUS", "+12"))
        top = ends[0]
        if high(free_net(ends[1])) and not high(free_net(ends[0])):
            top = ends[1]
        order = [top]
        prev = None
        while len(order) < len(chain):
            cur = order[-1]
            nxt = [nb[0] for nb in neighbours[cur] if nb[0] != prev]
            if not nxt:
                return False
            prev, cur = cur, nxt[0]
            order.append(cur)

        def rot_for(comp, down_token, up_token) -> int | None:
            info = self._symbol(comp.lib_id)
            if info is None:
                return None
            best, best_score = None, None
            for rot in (0, 180, 90, 270):
                low = up = None
                for pin in info.pins_of(comp.unit):
                    if pin.hidden:
                        continue
                    pt = pin_abs(0.0, 0.0, rot, pin)
                    if f"{comp.ref}:{pin.name}" == down_token or f"{comp.ref}:{pin.number}" == down_token:
                        low = pt[1]
                    if f"{comp.ref}:{pin.name}" == up_token or f"{comp.ref}:{pin.number}" == up_token:
                        up = pt[1]
                if low is None or up is None:
                    continue
                score = low - up
                if best_score is None or score > best_score:
                    best, best_score = rot, score
            return best

        for i, key in enumerate(order):
            comp = index[key]
            nb = neighbours[key]
            info = self._symbol(comp.lib_id)
            if info is None:
                return False
            visible = [p for p in info.pins_of(comp.unit) if not p.hidden]
            if len(visible) != 2:
                return False
            forward_pin = back_pin = None
            for other, mine, theirs in nb:
                if i < len(order) - 1 and other == order[i + 1]:
                    forward_pin = mine
                if i > 0 and other == order[i - 1]:
                    back_pin = mine
            other_pin = None
            for pin in visible:
                token = f"{comp.ref}:{pin.name}"
                if token not in (forward_pin, back_pin):
                    other_pin = token
                    break
            rot = rot_for(comp, forward_pin or other_pin, back_pin or other_pin)
            if rot is None:
                return False
            self._forced_rot[comp.key] = rot

        widths = []
        for comp in chain:
            info = self._symbol(comp.lib_id)
            rot = self._forced_rot.get(comp.key, 0)
            pts = [pin_abs(0.0, 0.0, rot, p) for p in info.pins_of(comp.unit) if not p.hidden]
            widths.append(max(abs(x) for x, _ in pts) * 2 + 2 * 7.62)
        cx = left + pad + max(widths) / 2
        cursor = y + title_h
        for comp in chain:
            info = self._symbol(comp.lib_id)
            rot = self._forced_rot.get(comp.key, 0)
            pts = [pin_abs(0.0, 0.0, rot, p) for p in info.pins_of(comp.unit) if not p.hidden]
            h = (max(py for _, py in pts) - min(py for _, py in pts)) + 2 * 7.62
            place[comp.key] = (round(cx / 1.27) * 1.27, round((cursor + h / 2) / 1.27) * 1.27)
            cursor += h + 15.24
        rects.append((name, left, y, cx + max(widths) / 2 + pad, cursor + pad))
        return True

    def _place_connectors(self, comps, place: dict[str, tuple[float, float]]) -> None:
        """Park connectors next to the part they actually feed.

        A connector whose pins are all on supply nets has no signal edge, so
        connectivity placement cannot see it.  Place it to the right of its
        first power consumer so its left-facing pins remain inside the router
        grid and point toward the circuit.
        """
        connectors = [c for c in comps if c.ref.upper().startswith("J")]
        if not connectors:
            return
        snap = lambda v: round(v / 1.27) * 1.27
        net_refs: dict[str, list[str]] = {}
        my_nets: dict[str, set[str]] = {}
        for net in self.ir.nets:
            refs = [token.split(":", 1)[0] for token in net.pins]
            for ref in refs:
                my_nets.setdefault(ref, set()).add(net.name)
            if is_power_net(net.name, net.cls):
                net_refs[net.name] = refs

        index = 0
        anchor_slots: dict[tuple[float, float], int] = {}
        for comp in sorted(connectors, key=lambda c: c.key):
            anchor = None
            for name in sorted(my_nets.get(comp.ref, ())):
                for ref in net_refs.get(name, ()):
                    if ref == comp.ref:
                        continue
                    for other in comps:
                        if (
                            other.ref == ref
                            and other.key in place
                            and not self._is_power_only(other)
                        ):
                            anchor = place[other.key]
                            break
                    if anchor:
                        break
                if anchor:
                    break
            if anchor is None:
                anchor = (63.5, 63.5 + 30.48 * index)
                index += 1
                slot = 0
            else:
                slot = anchor_slots.get(anchor, 0)
                anchor_slots[anchor] = slot + 1
            place[comp.key] = (
                snap(anchor[0] + 30.48),
                snap(anchor[1] + 30.48 + 12.7 * slot),
            )

    def _signal_nets(self):
        return [n for n in self.ir.nets if not is_power_net(n.name, n.cls)]

    # -------------------------------------------------------------------- place
    def place(self) -> dict[str, Placement]:
        comps = self._intent_order(list(self.ir.components))
        if not comps:
            return {}
        signal = self._signal_nets()
        adjacency: dict[str, set[str]] = {c.key: set() for c in comps}
        for net in signal:
            keys = {self.key_of(t) for t in net.pins}
            for key in keys:
                adjacency.setdefault(key, set()).update(keys - {key})

        pin_count = {c.key: 0 for c in comps}
        for net in self.ir.nets:
            for token in net.pins:
                key = self.key_of(token)
                pin_count[key] = pin_count.get(key, 0) + 1

        place: dict[str, tuple[float, float]] = {}
        candidates = comps
        hub = max(
            candidates,
            key=lambda c: (len(adjacency.get(c.key, ())), pin_count.get(c.key, 0), c.key),
        )
        centre_x, centre_y = 148.59, 105.41
        bands = self._block_bands(comps)
        if bands is not None:
            place, rects = bands
            self.bands = rects
            rotations = {
                c.key: self._forced_rot.get(
                    c.key, 0 if c.ref.upper().startswith("J") else self._best_rotation(c, place, signal)
                )
                for c in comps
            }
            return self._finish(place, rotations)

        place[hub.key] = (centre_x, centre_y)

        def signal_weight(a: str, b: str) -> int:
            return sum(
                1
                for net in signal
                if any(self.key_of(t) == a for t in net.pins)
                and any(self.key_of(t) == b for t in net.pins)
            )

        order: list[str] = []
        queue: list[str] = [hub.key]
        seen = set(place)
        while queue:
            current = queue.pop(0)
            nxt = sorted(adjacency.get(current, ()), key=lambda k: (-signal_weight(current, k), k))
            for key in nxt:
                if key not in seen:
                    seen.add(key)
                    order.append(key)
                    queue.append(key)
        for comp in comps:
            if comp.key not in seen:
                seen.add(comp.key)
                order.append(comp.key)

        by_key = {c.key: c for c in comps}
        by_token: dict[str, tuple[float, float]] = {}
        for comp in comps:
            info = self._symbol(comp.lib_id)
            if info is None:
                continue
            for pin in info.pins_of(comp.unit):
                ox, oy = pin.outward
                for token in (f"{comp.ref}:{pin.name}", f"{comp.ref}:{pin.number}"):
                    by_token[token] = (ox, oy)

        def snap(value: float) -> float:
            return round(value / 1.27) * 1.27

        if len(comps) > 8:
            # Dense sheets: greedy neighbour placement cannot see symbol sizes and
            # ends up stacking bodies.  Pack rows sized by each symbol's pin bbox.
            clustered = self._cluster_order([c for c in comps if not self._is_power_only(c)])
            self._pack_rows(comps, clustered, by_key, place)
            self._dock_power_parts(comps, place)
            self._place_connectors(comps, place)
            rotations = {c.key: self._forced_rot.get(c.key, self._best_rotation(c, place, signal)) for c in comps}
            for c in comps:
                if c.ref.upper().startswith("J"):
                    rotations[c.key] = 0
            return self._finish(place, rotations)

        small = len(comps) <= 3
        min_gap = 30.48 if small else 38.1
        distances = (33.02, 40.64, 48.26, 55.88) if small else (45.72, 53.34, 60.96, 68.58)
        placed: list[tuple[float, float]] = [(centre_x, centre_y)]

        def free(spot: tuple[float, float]) -> bool:
            x, y = spot
            if not (25.4 <= x <= 271.78 and 25.4 <= y <= 184.15):
                return False
            # Stay clear of the title block in the lower right corner.
            if x > 170.18 and y > 140.0:
                return False
            return all(math.dist(spot, other) >= min_gap for other in placed)

        for key in order:
            comp = by_key[key]
            directions: list[tuple[float, float]] = []
            for net in signal:
                if not any(self.key_of(t) == key for t in net.pins):
                    continue
                for anchor in sorted(adjacency.get(key, ())):
                    if anchor not in place:
                        continue
                    if not any(self.key_of(t) == anchor for t in net.pins):
                        continue
                    for token in net.pins:
                        if self.key_of(token) == anchor and token in by_token:
                            directions.append(by_token[token])
            if not directions:
                directions = [(1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0)]
                # Power-only parts (bulk/decoupling caps) have no signal neighbour;
                # park them next to the hub instead of in a far corner.
                if hub.key not in adjacency.get(key, set()):
                    place.setdefault(key, (centre_x, centre_y))
            ordered: list[tuple[float, float]] = []
            seen_dirs: set[tuple[float, float]] = set()
            for ox, oy in directions:
                for cand in ((ox, oy), (-oy, ox), (oy, -ox), (-ox, -oy)):
                    cand_key = (round(cand[0], 3), round(cand[1], 3))
                    if cand_key not in seen_dirs:
                        seen_dirs.add(cand_key)
                        ordered.append(cand_key)

            spot: tuple[float, float] | None = None
            for distance in distances:
                for ax, ay in [place[a] for a in sorted(adjacency.get(key, ())) if a in place]:
                    for ox, oy in ordered:
                        cand = (snap(ax + ox * distance), snap(ay + oy * distance))
                        if free(cand):
                            spot = cand
                            break
                    if spot:
                        break
                if spot:
                    break
            if spot is None:
                for ix in range(-6, 7):
                    for iy in range(-6, 7):
                        cand = (snap(centre_x + ix * 25.4), snap(centre_y + iy * 25.4))
                        if free(cand):
                            spot = cand
                            break
                    if spot:
                        break
            place[key] = spot or (centre_x, centre_y)
            placed.append(place[key])

        # Decoupling-style parts (one power pin + one signal pin) must not sit
        # directly on top of the chip pins they serve; nudge them sideways so
        # their lead and the chip's own power lead cannot overlap.
        decoup: set[str] = set()
        for comp in comps:
            info = self._symbol(comp.lib_id)
            if info is None:
                continue
            pins = info.pins_of(comp.unit)
            if len(pins) != 2:
                continue
            # Only capacitors get the sideways nudge; a diode with one power
            # pin is a series part in a chain and must stay on the chain axis.
            if (getattr(info, "ref_prefix", "") or "") != "C":
                continue
            kinds: list[bool | None] = []
            for pin in pins:
                kind: bool | None = None
                for net in self.ir.nets:
                    if any(
                        tok in net.pins
                        for tok in (f"{comp.ref}:{pin.name}", f"{comp.ref}:{pin.number}")
                    ):
                        kind = is_power_net(net.name, net.cls)
                        break
                kinds.append(kind)
            if kinds.count(True) == 1 and kinds.count(False) == 1:
                decoup.add(comp.key)
        for key in sorted(decoup):
            # Repeat the sideways slide: one step can still leave the part inside
            # the chip's pin column, which makes its lead read as part of the rail.
            for _ in range(2):
                x, y = place[key]
                moved = False
                for other in sorted(place):
                    if other == key:
                        continue
                    ox, oy = place[other]
                    if abs(x - ox) < 30.48 and abs(y - oy) > 12.7:
                        for dx in (20.32, -20.32):
                            cand = (snap(x + dx), y)
                            if all(
                                math.dist(cand, pos) >= min_gap
                                for other_key, pos in place.items()
                                if other_key != key
                            ):
                                place[key] = cand
                                moved = True
                                break
                        break
                if not moved:
                    break

        self._place_connectors(comps, place)
        rotations: dict[str, int] = {}
        for comp in comps:
            rotations[comp.key] = self._forced_rot.get(
                comp.key, 0 if comp.ref.upper().startswith("J") else self._best_rotation(comp, place, signal)
            )
        return self._finish(place, rotations)

    # --------------------------------------------------------- intent helpers
    def _intent_order(self, comps):
        """Sort components so blocks follow the model's declared order."""
        intent = self.ir.layout
        if not intent.blocks:
            return comps
        ranks = {b.name: (b.order or 999, i) for i, b in enumerate(intent.blocks)}

        def rank(comp):
            name = comp.block or ""
            return ranks.get(name, (999, 999))

        return sorted(comps, key=lambda c: (rank(c), c.key))

    def _ref_keys(self, ref: str) -> list[str]:
        return [c.key for c in self.ir.components if c.ref == ref]

    def _union_bbox(self, keys, place):
        boxes = []
        for c in self.ir.components:
            if c.key in keys:
                box = self._bbox(c, place)
                if box:
                    boxes.append(box)
        if not boxes:
            return None
        return (min(b[0] for b in boxes), min(b[1] for b in boxes),
                max(b[2] for b in boxes), max(b[3] for b in boxes))

    def _blocked(self, key: str, spot, place, rotations) -> bool:
        """Rough overlap test against every other placed symbol."""
        comp = next((c for c in self.ir.components if c.key == key), None)
        if comp is None:
            return False
        test = dict(place)
        test[key] = spot
        box = self._bbox(comp, test)
        if not box:
            return False
        if not (10.0 <= box[0] and box[2] <= 287.0 and 10.0 <= box[1] and box[3] <= 200.0):
            return True
        for other in self.ir.components:
            if other.key == key or other.key not in place:
                continue
            ob = self._bbox(other, place)
            if not ob:
                continue
            if box[0] < ob[2] + 2.0 and box[2] + 2.0 > ob[0] and box[1] < ob[3] + 2.0 and box[3] + 2.0 > ob[1]:
                return True
        return False

    def _finish(self, place, rotations):
        """Apply route-B layout hints after the deterministic placement.

        Hints are soft unless they are inherently positional (edge/fixed).
        Every dropped or unsatisfied hint becomes a warning, never a failed run.
        """
        intent = self.ir.layout
        rotations = dict(rotations)

        for c in intent.constraints:
            kind = type(c).__name__
            if kind == "FixedHint":
                keys = self._ref_keys(c.ref)
                if not keys:
                    intent.warnings.append(f"fixed {c.ref}: unknown component")
                    continue
                for key in keys:
                    place[key] = (c.x, c.y)
                    rotations[key] = c.rot
            elif kind == "EdgeHint":
                keys = self._ref_keys(c.ref)
                if not keys:
                    intent.warnings.append(f"edge {c.ref}: unknown component")
                    continue
                box = self._union_bbox(keys, place)
                if box is None:
                    continue
                dx = dy = 0.0
                if c.side == "left":
                    dx = 18.0 - box[0]
                elif c.side == "right":
                    dx = 279.0 - box[2]
                elif c.side == "top":
                    dy = 18.0 - box[1]
                elif c.side == "bottom":
                    dy = 192.0 - box[3]
                moved = True
                for key in keys:
                    x, y = place[key]
                    if self._blocked(key, (x + dx, y + dy), place, rotations):
                        moved = False
                        break
                if moved:
                    for key in keys:
                        x, y = place[key]
                        place[key] = (x + dx, y + dy)
                else:
                    intent.warnings.append(f"edge {c.ref}: no room at {c.side}, kept in place")
            elif kind == "KeepoutHint":
                box = (c.x, c.y, c.x + c.w, c.y + c.h)
                for comp in self.ir.components:
                    b = self._bbox(comp, place)
                    if not b or not (b[0] < box[2] and b[2] > box[0] and b[1] < box[3] and b[3] > box[1]):
                        continue
                    moved = False
                    for dy in (c.h + 6.0, -(c.h + 6.0)):
                        for dx in (0.0, c.w + 6.0, -(c.w + 6.0)):
                            x, y = place[comp.key]
                            cand = (x + dx, y + dy)
                            if not self._blocked(comp.key, cand, place, rotations):
                                place[comp.key] = cand
                                moved = True
                                break
                        if moved:
                            break
                    if not moved:
                        intent.warnings.append(
                            f"keepout: no room for {comp.ref}; kept in place")
            elif kind == "NearHint":
                a_keys, b_keys = self._ref_keys(c.a), self._ref_keys(c.b)
                if not a_keys or not b_keys:
                    intent.warnings.append(f"near {c.a}/{c.b}: unknown component")
                    continue
                ax = sum(place[k][0] for k in a_keys) / len(a_keys)
                ay = sum(place[k][1] for k in a_keys) / len(a_keys)
                bx = sum(place[k][0] for k in b_keys) / len(b_keys)
                by = sum(place[k][1] for k in b_keys) / len(b_keys)
                if ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5 <= c.max_mm:
                    continue
                moved = False
                for dx, dy in ((c.max_mm * 0.75, 0.0), (-c.max_mm * 0.75, 0.0),
                               (0.0, c.max_mm * 0.75), (0.0, -c.max_mm * 0.75)):
                    cand = (ax + dx, ay + dy)
                    if all(not self._blocked(k, cand, place, rotations) for k in b_keys):
                        for k in b_keys:
                            place[k] = cand
                        moved = True
                        break
                if not moved:
                    intent.warnings.append(
                        f"near {c.a}/{c.b}: could not reach {c.max_mm}mm without overlap")

        return {key: Placement(*pos, rotations.get(key, 0)) for key, pos in place.items()}

    def _cluster_order(self, comps) -> list[str]:
        """Order keys so each chip's units stay adjacent, chips follow signal flow."""
        by_ref: dict[str, list] = {}
        for comp in comps:
            by_ref.setdefault(comp.ref, []).append(comp)
        cluster_of = {c.key: c.ref for c in comps}
        edges: dict[str, dict[str, int]] = {ref: {} for ref in by_ref}
        for net in self._signal_nets():
            refs = sorted({cluster_of[self.key_of(t)] for t in net.pins})
            for a in refs:
                for b in refs:
                    if a != b:
                        edges[a][b] = edges[a].get(b, 0) + 1
        start = max(by_ref, key=lambda r: (sum(edges[r].values()), r))
        order = [start]
        seen = {start}
        queue = [start]
        while queue:
            current = queue.pop(0)
            for nxt, _weight in sorted(edges[current].items(), key=lambda kv: (-kv[1], kv[0])):
                if nxt not in seen:
                    seen.add(nxt)
                    order.append(nxt)
                    queue.append(nxt)
        order += [ref for ref in by_ref if ref not in seen]
        keys: list[str] = []
        for ref in order:
            keys.extend(c.key for c in sorted(by_ref[ref], key=lambda c: (c.unit, c.key)))
        return keys

    def _pack_rows(self, comps, order, by_key, place: dict[str, tuple[float, float]]) -> None:
        left, right, top = 25.4, 203.2, 38.1
        gap_x, gap_y = 15.24, 20.32
        x, y, row_h = left, top, 0.0
        for key in order:
            comp = by_key[key]
            info = self._symbol(comp.lib_id)
            w = h = 20.32
            if info is not None:
                pins = info.pins_of(comp.unit)
                if pins:
                    xs = [p.x for p in pins]
                    ys = [p.y for p in pins]
                    w = max(max(xs) - min(xs) + 2 * 7.62, 12.7)
                    h = max(max(ys) - min(ys) + 2 * 7.62, 12.7)
            w, h = round(w, 2), round(h, 2)
            if x + w > right:
                x, y, row_h = left, y + row_h + gap_y, 0.0
            place[key] = (self._snap(x + w / 2), self._snap(y + h / 2))
            x += w + gap_x
            row_h = max(row_h, h)

        # Barycentre pass: inside every row, order parts by the average x of the
        # neighbours they connect to in other rows.  Two rows swapped this way
        # straighten most of the long diagonal wiring.
        neighbours: dict[str, set[str]] = {key: set() for key in place}
        for net in self._signal_nets():
            keys = {self.key_of(t) for t in net.pins}
            for key in keys:
                neighbours.setdefault(key, set()).update(keys - {key})
        rows: dict[float, list[str]] = {}
        for key, (px, py) in place.items():
            rows.setdefault(round(py, 2), []).append(key)
        for py, keys in rows.items():
            if len(keys) < 2:
                continue
            xs = sorted(place[key][0] for key in keys)

            def bary(key: str) -> float:
                xs_near = [
                    place[n][0]
                    for n in neighbours.get(key, ())
                    if n in place and abs(place[n][1] - py) > 1.0
                ]
                return sum(xs_near) / len(xs_near) if xs_near else place[key][0]

            # Keep one chip's units contiguous: sort clusters by their average
            # barycentre, then lay the units of each cluster in their old order.
            groups: dict[str, list[str]] = {}
            for key in keys:
                groups.setdefault(key.split("@", 1)[0], []).append(key)

            def cluster_bary(ref: str) -> float:
                members = groups[ref]
                return sum(bary(key) for key in members) / len(members)

            ordered: list[str] = []
            for ref in sorted(groups, key=cluster_bary):
                ordered.extend(sorted(groups[ref], key=lambda k: place[k][0]))
            for key, px in zip(ordered, xs):
                place[key] = (px, py)

    @staticmethod
    def _snap(value: float) -> float:
        return round(value / 1.27) * 1.27

    def _best_rotation(self, comp, place, signal) -> int:
        info = self._symbol(comp.lib_id)
        if info is None:
            return 0
        key = comp.key
        if key not in place:
            return 0
        targets: list[tuple[Pin, tuple[float, float], tuple[float, float], float]] = []
        px, py = place[key]
        for net in signal:
            tokens = [t for t in net.pins if self.key_of(t) == key]
            if not tokens:
                continue
            others = sorted({self.key_of(t) for t in net.pins} - {key})
            for other in others:
                if other not in place:
                    continue
                ox, oy = place[other]
                vx, vy = ox - px, oy - py
                norm = math.hypot(vx, vy) or 1.0
                for token in tokens:
                    try:
                        pin = info.pin(token.split(":", 1)[1], comp.unit)
                    except LibraryError:
                        continue
                    targets.append((pin, (vx / norm, vy / norm), (ox, oy), 1.0))
        # Power pins should end up pointing where a reader expects them:
        # ground down, supplies up.  This also keeps every rail symbol upright.
        for net in self.ir.nets:
            if not is_power_net(net.name, net.cls):
                continue
            ground = net.name.strip().upper() in GROUND_NAMES
            want = (0.0, 1.0) if ground else (0.0, -1.0)
            for token in net.pins:
                if self.key_of(token) != key:
                    continue
                try:
                    pin = info.pin(token.split(":", 1)[1], comp.unit)
                except LibraryError:
                    continue
                targets.append((pin, want, (px, py), 2.5))
        if not targets:
            return 0

        def score_of(rotation: int) -> float:
            total = 0.0
            for pin, (tx, ty), (nx, ny), weight in targets:
                ox, oy = pin_outward(rotation, pin)
                total += weight * (1.0 - (ox * tx + oy * ty))
                # Estimated lead length: pin offset + stub, compared with the
                # neighbour's centre.  Tie-breaks rotations that point just as well.
                rx, ry = rotate_point(pin.x, pin.y, rotation)
                ex, ey = px + rx + ox * 5.08, py - ry + oy * 5.08
                total += 0.004 * (abs(ex - nx) + abs(ey - ny))
            return total

        rotations = (0, 90, 180, 270)
        best = min(rotations, key=score_of)

        # A two-terminal part holding one power net and one signal net looks best
        # when its power terminal is horizontal: the rail then becomes a label on
        # the far side instead of an upright symbol fighting with a neighbour.
        pins = info.pins_of(comp.unit)
        if len(pins) == 2:
            kinds = []
            for pin in pins:
                tokens = [t for t in (f"{comp.ref}:{pin.name}", f"{comp.ref}:{pin.number}")]
                net_kind = None
                for net in self.ir.nets:
                    if any(tok in net.pins for tok in tokens):
                        net_kind = is_power_net(net.name, net.cls)
                        break
                kinds.append(net_kind)
            if kinds.count(True) == 1 and kinds.count(False) == 1:
                power_pin = pins[kinds.index(True)]
                pname = ""
                for net in self.ir.nets:
                    if any(
                        tok in net.pins
                        for tok in (f"{comp.ref}:{power_pin.name}", f"{comp.ref}:{power_pin.number}")
                    ):
                        pname = net.name.strip().upper()
                        break
                ground = pname in GROUND_NAMES
                ox, oy = pin_outward(best, power_pin)
                unnatural = (ground and oy < -0.5) or ((not ground) and oy > 0.5)
                if unnatural:
                    # Turn the part sideways so its power terminal can leave
                    # horizontally and become a label instead of a rail symbol
                    # that would collide with the neighbouring pin row.
                    best = min((90, 270), key=score_of)

        return best
