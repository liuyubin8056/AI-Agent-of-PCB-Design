"""Deterministic KiCad 8 schematic emitter.

The emitter is deliberately dumb: it takes the validated IR, asks the symbol
library for real pin geometry, and writes a self-contained ``.kicad_sch``.
No LLM output ever reaches the file syntax layer.

Placement and routing are deterministic (see :mod:`layout` and :mod:`router`):
parts are rotated so connecting pins face their partner and every signal net is
drawn with an orthogonal wire that never crosses a symbol body.  Net labels are
only used when the router genuinely cannot find a path.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import sexpr
from .kicadlib import LibraryError, Pin, SymbolInfo, SymbolLibrary
from .layout import Placement, Placer, pin_abs, pin_outward
from .router import Rect, Router, segment_cells, to_cell
from .schema import IR, Spec
from .sexpr import Str, Sym

STUB = 5.08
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
PWR_FLAG = "power:PWR_FLAG"
GROUND_LIB = {"GND", "GNDREF", "GNDA", "GNDD", "EARTH"}


def _num(value: float) -> str:
    text = f"{value:.3f}".rstrip("0").rstrip(".")
    return text if text not in ("-0", "") else "0"


def _u() -> Str:
    return Str(str(uuid.uuid4()))


def _xy(x: float, y: float) -> list:
    return [Sym("xy"), Sym(_num(x)), Sym(_num(y))]


def _at(x: float, y: float, angle: int = 0) -> list:
    return [Sym("at"), Sym(_num(x)), Sym(_num(y)), Sym(str(angle))]


def _at2(x: float, y: float) -> list:
    """Point-only ``at`` used by junctions and no-connect markers."""
    return [Sym("at"), Sym(_num(x)), Sym(_num(y))]


@dataclass
class Loc:
    """A resolved pin with both its connection point and its stub end."""

    ref: str
    info: SymbolInfo
    pin: Pin
    ax: float
    ay: float
    ex: float
    ey: float
    ox: float
    oy: float
    unit: int = 1


@dataclass
class EmittedPin:
    ref: str
    pin: Pin
    net: str
    x: float
    y: float
    ex: float
    ey: float


@dataclass
class EmitResult:
    path: Path
    pins: list[EmittedPin] = field(default_factory=list)
    symbols: list[str] = field(default_factory=list)
    unconnected: list[str] = field(default_factory=list)
    wires: int = 0
    junctions: int = 0
    labels: int = 0


class EmitError(RuntimeError):
    """Raised when the requested netlist cannot be represented without shorts."""


class SchematicEmitter:
    def __init__(self, libs: SymbolLibrary, project: str = "kicad_pcb_agent", label_mode: bool = False):
        self.libs = libs
        self.project = project
        #: Connect each pin with a named label instead of drawing wires.  Used
        #: as the deterministic fallback when wires would merge unrelated nets.
        self.label_mode = label_mode

    # ------------------------------------------------------------------ public
    def emit(self, spec: Spec, ir: IR, out_path: Path) -> EmitResult:
        out_path = Path(out_path)
        self.project = out_path.stem
        root_uuid = str(uuid.uuid4())
        used: dict[str, SymbolInfo] = {}
        body: list[list] = []
        emitted: list[EmittedPin] = []
        obstacles: list[Rect] = []
        self._obstacles: list[Rect] = obstacles
        self._bodies: list[Rect] = []
        #: Set while a net is being routed; the geometry helpers consult it to
        #: keep different nets off each other's copper and pins.
        self._router: Router | None = None
        self._pin_owner: dict[tuple[int, int], int] = {}
        self._active_owner = 0

        placer = Placer(ir, self.libs)
        self._bands = []
        placements = placer.place()
        self._bands = list(getattr(placer, "bands", []) or [])
        self._lane_used: dict[float, list[tuple[float, float, float]]] = {}
        self._wire_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
        counter = {"#PWR": 0, "#FLG": 0}
        locations: dict[str, Loc] = {}
        pin_locations: list[tuple[str, Loc]] = []
        pin_points: list[tuple[float, float]] = []

        for comp in ir.components:
            info = self._symbol(used, comp.lib_id)
            pl = placements.get(comp.key, Placement(148.59, 105.41, 0))
            cx, cy, rotation = pl.x, pl.y, pl.rotation
            body.append(
                self._instance(
                    info, comp.ref, comp.value, cx, cy, rotation, root_uuid, unit=comp.unit
                )
            )

            visible = [p for p in info.pins_of(comp.unit) if not p.hidden]
            # Adjacent pins on the same side would put their labels on top of
            # each other; alternate the stub length to stagger the text.
            sides: dict[str, list[Pin]] = {}
            for pin in visible:
                ox, oy = pin_outward(rotation, pin)
                if abs(ox) >= abs(oy):
                    key = "R" if ox > 0 else "L"
                else:
                    key = "B" if oy > 0 else "T"
                sides.setdefault(key, []).append(pin)
            stub_len: dict[str, float] = {}
            for key, group in sides.items():
                group.sort(key=lambda p: (p.x, p.y) if key in ("L", "R") else (p.y, p.x))
                for index, pin in enumerate(group):
                    stub_len[pin.number] = STUB + (2.54 if index % 2 else 0.0)

            points: list[tuple[float, float]] = []
            for pin in visible:
                ax, ay = pin_abs(cx, cy, rotation, pin)
                ox, oy = pin_outward(rotation, pin)
                stub = stub_len.get(pin.number, STUB)
                ex, ey = ax + ox * stub, ay + oy * stub
                loc = Loc(comp.ref, info, pin, ax, ay, ex, ey, ox, oy, comp.unit)
                locations[f"{comp.ref}:{pin.number}"] = loc
                pin_locations.append((f"{comp.ref}:{pin.number}", loc))
                if pin.name and pin.name not in ("", "~"):
                    locations[f"{comp.ref}:{pin.name}"] = loc
                points.append((ax, ay))
            pin_points.extend(points)
            if points:
                xs = [p[0] for p in points]
                ys = [p[1] for p in points]
                # Block the symbol body, not just the pin span: a wire squeezing
                # between two pins of a two-pin part looks like it joins the body
                # and gets reported as a short by visual review.
                half = 3.81
                body_rect = Rect(
                        min(min(xs), cx - half),
                        min(min(ys), cy - half),
                        max(max(xs), cx + half),
                        max(max(ys), cy + half),
                    )
                obstacles.append(body_rect)
                self._bodies.append(body_rect)
            for rect in self._text_rects(info, comp.ref, comp.value, cx, cy, rotation, comp.unit):
                # Never let a text box swallow a pin or stub end: that would
                # make the net unroutable instead of merely ugly.
                guarded = Rect(rect.x1 - 1.27, rect.y1 - 1.27, rect.x2 + 1.27, rect.y2 + 1.27)
                if any(
                    guarded.x1 <= px <= guarded.x2 and guarded.y1 <= py <= guarded.y2
                    for px, py in points
                ):
                    continue
                obstacles.append(rect)

        pin_net = {token: net for net in ir.nets for token in net.pins}
        # IR may reference pins by symbol name ("U1:VCC"); alias the number so
        # every later lookup (stub separation, power detection, no-connect)
        # sees the same net for both spellings.
        for comp in ir.components:
            info = self._symbol(used, comp.lib_id)
            for pin in info.pins_of(comp.unit):
                by_name = f"{comp.ref}:{pin.name}"
                if by_name in pin_net:
                    pin_net.setdefault(f"{comp.ref}:{pin.number}", pin_net[by_name])

        def _is_connected(loc) -> bool:
            return (
                f"{loc.ref}:{loc.pin.number}" in pin_net
                or f"{loc.ref}:{loc.pin.name}" in pin_net
            )

        drawn = [(token, loc) for token, loc in pin_locations if _is_connected(loc)]
        self._separate_pin_stubs(drawn, pin_net)
        self._check_pin_coordinates(drawn, pin_net)
        #: Stable net ids: index into the IR nets, independent of routing order.
        net_owner = {id(net): index for index, net in enumerate(ir.nets, 1)}
        self._net_owner = net_owner
        #: schematic cell -> owning net id for every pin anchor / stub end.  A
        #: wire may only end here when it belongs to that net (0 = unconnected).
        self._pin_owner = {}
        for token, loc in drawn:
            net = pin_net.get(token)
            owner = net_owner.get(id(net), 0) if net is not None else 0
            for point in ((loc.ax, loc.ay), (loc.ex, loc.ey)):
                self._pin_owner[to_cell(*point)] = owner
        for _token, loc in drawn:
            body.append(self._wire(loc.ax, loc.ay, loc.ex, loc.ey))
        power_only: set[tuple[str, int]] = set()
        for comp in ir.components:
            info = self._symbol(used, comp.lib_id)
            tokens = [
                f"{comp.ref}:{pin.number}" for pin in info.pins_of(comp.unit) if not pin.hidden
            ]
            connected_nets = {pin_net[token].name for token in tokens if token in pin_net}
            if tokens and all(
                token in pin_net
                and self._is_power_net(pin_net[token].name, pin_net[token].cls)
                for token in tokens
            ) and len(tokens) > 1 and len(connected_nets) == 1:
                power_only.add((comp.ref, comp.unit))

        # Classic routing isolates nets: a foreign wire or pin is impassable,
        # while this net's own copper stays reusable (star trunks share a pin).
        router = Router(obstacles, isolate_nets=True)
        self._router = router
        for token, loc in pin_locations:
            net = pin_net.get(token)
            owner = net_owner.get(id(net), 0) if net is not None else 0
            router.mark(loc.ax, loc.ay, loc.ex, loc.ey, owner=owner)
        taken: list[tuple[float, float]] = list(pin_points)
        flagged: set[str] = set()
        stats = {"wires": 0, "junctions": 0, "labels": 0}

        def _net_rank(net) -> int:
            if self._is_power_net(net.name, net.cls):
                return 0
            bands = {
                self._band_of((locations[t].ex, locations[t].ey))
                for t in net.pins
                if t in locations
            }
            bands.discard(None)
            return 1 if len(bands) > 1 else 2

        ordered_nets = sorted(ir.nets, key=_net_rank)
        for net in ordered_nets:
            resolved = [locations[t] for t in net.pins if t in locations]
            if not resolved:
                continue
            for loc in resolved:
                emitted.append(EmittedPin(loc.ref, loc.pin, net.name, loc.ax, loc.ay, loc.ex, loc.ey))
            # A net that is already driven by a regulator's power output does
            # not need a PWR_FLAG: two power outputs on one net trip ERC
            # pin_to_pin ("power output vs power output").
            driven = any(getattr(loc.pin, "etype", "") == "power_out" for loc in resolved)

            # Power nets without a matching library symbol (SYS, VBAT, ...) must
            # still be drawn: falling through to the signal path keeps them on a
            # wire or a label instead of silently dropping the whole net.
            if self._is_power_net(net.name, net.cls) and self._power_lib(net.name):
                lib_id = self._power_lib(net.name)
                if lib_id:
                    router.begin_net(net_owner.get(id(net), 0))
                    ground = lib_id.split(":")[-1] in GROUND_LIB
                    anchor_point = None
                    bus_locs = [loc for loc in resolved if (loc.ref, loc.unit) in power_only]
                    if bus_locs:
                        # The bus carries the only PWR_FLAG for this net; a second
                        # flag would trip ERC pin_to_pin (power output vs power output).
                        flagged.add(net.name)
                        self._emit_bus(
                            net.name,
                            lib_id,
                            ground,
                            bus_locs,
                            body,
                            used,
                            counter,
                            root_uuid,
                            stats,
                            router,
                            taken,
                            with_flag=not driven,
                        )
                    for loc in resolved:
                        if (loc.ref, loc.unit) in power_only:
                            continue
                        rail = self._symbol(used, lib_id)
                        rx, ry = loc.ex, loc.ey
                        body.append(
                            self._instance(
                                rail,
                                "#PWR%02d" % (counter["#PWR"] + 1),
                                net.name,
                                rx,
                                ry,
                                0,
                                root_uuid,
                                hide_reference=True,
                            )
                        )
                        counter["#PWR"] += 1
                        taken.append((rx, ry))
                        router.mark(rx, ry, rx, ry)
                        if anchor_point is None:
                            anchor_point = (rx, ry, loc, ground)
                    if not driven and net.name not in flagged and anchor_point is not None:
                        flagged.add(net.name)
                        rx, ry, loc, ground = anchor_point
                        flag = self._symbol(used, PWR_FLAG)
                        body.append(
                            self._instance(
                                flag,
                                "#FLG%02d" % (counter["#FLG"] + 1),
                                "PWR_FLAG",
                                rx,
                                ry,
                                0,
                                root_uuid,
                                hide_reference=True,
                                hide_value=True,
                            )
                        )
                        counter["#FLG"] += 1
                continue

            for (px, py) in taken:
                # Reserve the point without claiming it: it may belong to a net
                # routed earlier, and ownership must not be rewritten.
                router.mark(px, py, px, py, claim=False)
            owner = net_owner.get(id(net), 0)
            paths = None if self.label_mode else self._route_net(router, resolved, owner)
            if paths is None:
                for loc in resolved:
                    body.append(self._label(net.name, loc.ex, loc.ey, loc.ox, loc.oy))
                    stats["labels"] += 1
                continue
            for path in paths:
                for (x1, y1), (x2, y2) in zip(path, path[1:]):
                    body.append(self._wire(x1, y1, x2, y2))
                    stats["wires"] += 1
            for x, y in self._junctions(paths):
                body.append(self._junction(x, y))
                stats["junctions"] += 1

        connected: set[str] = set()
        for net in ir.nets:
            connected.update(net.pins)
        unconnected: list[str] = []
        for token, loc in locations.items():
            if token != f"{loc.ref}:{loc.pin.number}":
                continue
            if token in connected or f"{loc.ref}:{loc.pin.name}" in connected:
                continue
            body.append(self._no_connect(loc.ax, loc.ay))
            unconnected.append(token)

        doc: list = [
            Sym("kicad_sch"),
            [Sym("version"), Sym("20231120")],
            [Sym("generator"), Str("eeschema")],
            [Sym("generator_version"), Str("8.0")],
            [Sym("uuid"), Str(root_uuid)],
            [Sym("paper"), Str(self._paper(placer))],
            self._title_block(spec),
            [Sym("lib_symbols")] + [self.libs.embed(lib_id) for lib_id in used],
            *self._frames(getattr(placer, "bands", [])),
            *body,
            [Sym("sheet_instances"), [Sym("path"), Str("/"), [Sym("page"), Str("1")]]],
        ]
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(sexpr.dumps(doc, pretty=True) + "\n", encoding="utf-8")
        return EmitResult(
            path=out_path,
            pins=emitted,
            symbols=sorted(used),
            unconnected=unconnected,
            wires=stats["wires"],
            junctions=stats["junctions"],
            labels=stats["labels"],
        )

    @staticmethod
    def _separate_pin_stubs(pin_locations: list[tuple[str, Loc]], pin_net: dict) -> None:
        # Pins without a net only get a no-connect cross; they cannot short
        # anything, so keeping them in the search makes every unconnected pin
        # look like its own net and no arrangement can ever satisfy it.
        pin_locations = [item for item in pin_locations if item[0] in pin_net]
        if len(pin_locations) < 2:
            return

        def net_key(token: str) -> str:
            net = pin_net.get(token)
            return net.name if net is not None else f"unconnected:{token}"

        eps = 0.001

        def _orient(p, q, r) -> float:
            return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

        def _on_segment(p, q, r) -> bool:
            return (
                min(p[0], r[0]) - eps <= q[0] <= max(p[0], r[0]) + eps
                and min(p[1], r[1]) - eps <= q[1] <= max(p[1], r[1]) + eps
            )

        def _segments_cross(p1, p2, p3, p4) -> bool:
            d1 = _orient(p3, p4, p1)
            d2 = _orient(p3, p4, p2)
            d3 = _orient(p1, p2, p3)
            d4 = _orient(p1, p2, p4)
            if ((d1 > eps and d2 < -eps) or (d1 < -eps and d2 > eps)) and (
                (d3 > eps and d4 < -eps) or (d3 < -eps and d4 > eps)
            ):
                return True
            if abs(d1) <= eps and _on_segment(p3, p1, p4):
                return True
            if abs(d2) <= eps and _on_segment(p3, p2, p4):
                return True
            if abs(d3) <= eps and _on_segment(p1, p3, p2):
                return True
            if abs(d4) <= eps and _on_segment(p1, p4, p2):
                return True
            return False

        def intersects(a: Loc, b: Loc, end: tuple[float, float]) -> bool:
            return _segments_cross(
                (a.ax, a.ay), (a.ex, a.ey), (b.ax, b.ay), end
            )

        def find_conflict() -> tuple[int, int] | None:
            for i, (token, first) in enumerate(pin_locations):
                for j in range(i + 1, len(pin_locations)):
                    other_token, second = pin_locations[j]
                    if net_key(token) != net_key(other_token) and intersects(
                        first, second, (second.ex, second.ey)
                    ):
                        return i, j
            return None

        for _ in range(len(pin_locations) ** 2):
            conflict = find_conflict()
            if conflict is None:
                return

            choices = []
            for index in conflict:
                token, loc = pin_locations[index]
                base_length = math.hypot(loc.ex - loc.ax, loc.ey - loc.ay)
                for step in range(-4, 9):
                    length = base_length + step * 1.27
                    if length < 2.54:
                        continue
                    end = (loc.ax + loc.ox * length, loc.ay + loc.oy * length)
                    old_end = (loc.ex, loc.ey)
                    loc.ex, loc.ey = end
                    has_conflict = any(
                        net_key(token) != net_key(other_token)
                        and intersects(loc, other, (other.ex, other.ey))
                        for other_token, other in pin_locations
                        if other is not loc
                    )
                    loc.ex, loc.ey = old_end
                    if not has_conflict:
                        choices.append((abs(length - base_length), token, index, end))
            if not choices:
                # Facing pins (e.g. the two ends of a dual potentiometer) need
                # asymmetric short stubs: any single move is still inside the
                # other stub, so shrink both at once.
                a_index, b_index = conflict
                a_token, a_loc = pin_locations[a_index]
                b_token, b_loc = pin_locations[b_index]
                fixed = False

                # Preferred: leave the symbol sideways instead of along the
                # pin axis, so the stub never re-enters the body.
                centres = [loc.ax for _, loc in pin_locations]
                cx = sum(centres) / len(centres)
                for index, loc in ((a_index, a_loc), (b_index, b_loc)):
                    px, py = -loc.oy, loc.ox
                    if (loc.ax + px - cx) ** 2 < (loc.ax - px - cx) ** 2:
                        px, py = -px, -py
                    loc.ex, loc.ey = loc.ax + px * 2.54, loc.ay + py * 2.54
                if not any(
                    net_key(token) != net_key(other_token)
                    and _segments_cross(
                        (loc.ax, loc.ay),
                        (loc.ex, loc.ey),
                        (other_loc.ax, other_loc.ay),
                        (other_loc.ex, other_loc.ey),
                    )
                    for index, (token, loc) in enumerate(pin_locations)
                    for other_index, (other_token, other_loc) in enumerate(pin_locations)
                    if other_index > index
                ):
                    fixed = True
                for length_a in (1.27, 2.54, 3.81, 5.08, 6.35):
                    for length_b in (1.27, 2.54, 3.81, 5.08, 6.35):
                        a_loc.ex = a_loc.ax + a_loc.ox * length_a
                        a_loc.ey = a_loc.ay + a_loc.oy * length_a
                        b_loc.ex = b_loc.ax + b_loc.ox * length_b
                        b_loc.ey = b_loc.ay + b_loc.oy * length_b
                        ok = True
                        for index, (token, loc) in enumerate(pin_locations):
                            for other_index, (other_token, other_loc) in enumerate(
                                pin_locations
                            ):
                                if other_index <= index:
                                    continue
                                if net_key(token) == net_key(other_token):
                                    continue
                                if _segments_cross(
                                    (loc.ax, loc.ay),
                                    (loc.ex, loc.ey),
                                    (other_loc.ax, other_loc.ay),
                                    (other_loc.ex, other_loc.ey),
                                ):
                                    ok = False
                                    break
                            if not ok:
                                break
                        if ok:
                            fixed = True
                            break
                    if fixed:
                        break
                if fixed:
                    continue
                raise EmitError(
                    f"pin stubs from different nets intersect: "
                    f"{a_token} ({net_key(a_token)}) and "
                    f"{b_token} ({net_key(b_token)})"
                )

            _delta, _token, index, end = min(choices)
            pin_locations[index][1].ex, pin_locations[index][1].ey = end

        raise EmitError("could not separate pin stubs from different nets")

    @staticmethod
    def _check_pin_coordinates(pin_locations: list[tuple[str, Loc]], pin_net: dict) -> None:
        occupied: dict[tuple[float, float], tuple[str, str]] = {}
        for token, loc in pin_locations:
            net = pin_net.get(token)
            connection = net.name if net is not None else f"unconnected:{token}"
            for point in ((loc.ax, loc.ay), (loc.ex, loc.ey)):
                coordinate = (round(point[0], 3), round(point[1], 3))
                previous = occupied.get(coordinate)
                if previous is not None and previous[1] != connection:
                    raise EmitError(
                        f"pins from different nets share schematic coordinate "
                        f"{coordinate}: {previous[0]} ({previous[1]}) and "
                        f"{token} ({connection})"
                    )
                occupied[coordinate] = (token, connection)

    # ------------------------------------------------------------------ frames
    BLOCK_LABELS = {
        "power": "电源与去耦",
        "supply": "电源与去耦",
        "vcc": "电源与去耦",
        "decoupling": "电源与去耦",
        "interface": "对外接口",
        "io": "对外接口",
        "connector": "对外接口",
        "timing": "定时 / 振荡",
        "oscillator": "定时 / 振荡",
        "logic": "逻辑运算",
        "output": "输出负载",
        "load": "输出负载",
        "control": "控制",
        "protection": "保护",
        "misc": "其它",
    }

    _BLOCK_HINTS = (
        (("main", "主"), "主电路"),
        (("output", "led", "load", "输出", "指示"), "输出 / 指示"),
        (("power", "supply", "vcc"), "电源单元"),
        (("decoup", "电容"), "去耦电容"),
        (("timing", "oscillat", "rc", "定时", "振荡"), "定时 / 振荡"),
        (("logic", "gate", "adder", "逻辑", "门"), "逻辑运算"),
        (("interface", "conn", "io", "接口", "端子"), "对外接口"),
        (("control", "reset", "控制", "复位"), "控制"),
        (("protect", "esd", "保护"), "保护"),
    )

    def _block_label(self, name: str) -> str:
        text = (name or "misc").strip().lower()
        for keys, label in self._BLOCK_HINTS:
            if any(key in text for key in keys):
                return label
        return (name or "misc").replace("_", " ").strip() or "其它"

    @staticmethod
    def _paper(placer) -> str:
        page = getattr(placer, "page", None)
        if page in ("A4", "A3", "A2", "A1"):
            return page
        bands = getattr(placer, "bands", None) or []
        if bands and max(band[4] for band in bands) > 190.0:
            return "A3"
        return "A4"

    def _frames(self, bands: list[tuple[str, float, float, float, float]]) -> list[list]:
        """Blue frames with a caption per functional block, like a hand-drawn sheet."""
        nodes: list[list] = []
        for name, x1, y1, x2, y2 in bands:
            label = self._block_label(name)
            nodes.append(
                [
                    Sym("rectangle"),
                    [Sym("start"), Sym(_num(x1)), Sym(_num(y1))],
                    [Sym("end"), Sym(_num(x2)), Sym(_num(y2))],
                    [
                        Sym("stroke"),
                        [Sym("width"), Sym("0.254")],
                        [Sym("type"), Sym("default")],
                        [Sym("color"), Sym("0"), Sym("0"), Sym("255"), Sym("1")],
                    ],
                    [Sym("fill"), [Sym("type"), Sym("none")]],
                    [Sym("uuid"), _u()],
                ]
            )
            nodes.append(
                [
                    Sym("text"),
                    Str(label),
                    [Sym("exclude_from_sim"), Sym("no")],
                    [Sym("at"), Sym(_num(x1 + 2.54)), Sym(_num(y1 + 8.89)), Sym("0")],
                    [
                        Sym("effects"),
                        [
                            Sym("font"),
                            [Sym("size"), Sym("2.54"), Sym("2.54")],
                            [Sym("color"), Sym("0"), Sym("0"), Sym("255"), Sym("1")],
                        ],
                        [Sym("justify"), Sym("left"), Sym("bottom")],
                    ],
                    [Sym("uuid"), _u()],
                ]
            )
        return nodes

    # ------------------------------------------------------------------ routing
    def _l_path(self, a, b, obstacles: list[Rect]):
        """Two-segment orthogonal fallback when A* gives up (long cross-band runs)."""
        (ax, ay), (bx, by) = a, b
        for path in (
            [(ax, ay), (bx, ay), (bx, by)],
            [(ax, ay), (ax, by), (bx, by)],
        ):
            ok = True
            for (x1, y1), (x2, y2) in zip(path, path[1:]):
                if x1 == x2 and y1 == y2:
                    continue
                lo_x, hi_x = sorted((x1, x2))
                lo_y, hi_y = sorted((y1, y2))
                for rect in obstacles:
                    if rect.x1 - 1.27 < hi_x and lo_x < rect.x2 + 1.27 and rect.y1 - 1.27 < hi_y and lo_y < rect.y2 + 1.27:
                        ok = False
                        break
                if not ok:
                    break
            router = getattr(self, "_router", None)
            if ok and (router is None or not router.isolate_nets or self._path_clear(path)):
                return path
        return None

    def _channel_ys(self) -> list[float]:
        """Horizontal free channels: above the first band, between bands, below the last."""
        bands = getattr(self, "_bands", [])
        if not bands:
            return []
        channels: list[float] = []
        ordered = sorted(bands, key=lambda b: b[2])
        channels.append(ordered[0][2] - 7.62)
        for upper, lower in zip(ordered, ordered[1:]):
            channels.append(round((upper[4] + lower[2]) / 2.0 / 1.27) * 1.27)
        channels.append(ordered[-1][4] + 7.62)
        return channels

    def _band_of(self, point: tuple[float, float]) -> str | None:
        for name, x1, y1, x2, y2 in self._bands:
            if x1 - 5.0 <= point[0] <= x2 + 5.0 and y1 - 5.0 <= point[1] <= y2 + 5.0:
                return name
        return None

    def _channel_xs(self) -> list[float]:
        """Vertical lanes in the gaps between side-by-side functional blocks."""
        bands = getattr(self, "_bands", [])
        if not bands:
            return []
        spans = sorted((b[1], b[3]) for b in bands)
        lanes: list[float] = []
        for (_, right), (left, _) in zip(spans, spans[1:]):
            if left - right >= 5.08:
                lanes.append(round((left + right) / 2.0 / 1.27) * 1.27)
        if not lanes:
            for base in (bands[0][1] - 7.62, bands[-1][3] + 7.62):
                lanes.append(round(base / 1.27) * 1.27)
        return sorted(set(lanes))

    def _lane_clear(self, x: float, y1: float, y2: float) -> bool:
        lo, hi = sorted((y1, y2))
        for used_x, items in self._lane_used.items():
            if abs(used_x - x) >= 2.54:
                continue
            for ulo, uhi in items:
                if lo < uhi + 2.0 and ulo < hi + 2.0:
                    return False
        return True

    def _use_lane(self, x: float, y1: float, y2: float) -> None:
        self._lane_used.setdefault(x, []).append(tuple(sorted((y1, y2))))

    def _channel_route(self, a, b):
        """Allocate a vertical lane between functional columns (H-V-H)."""
        if not self._bands:
            return None
        (ax, ay), (bx, by) = a, b
        best = None
        for base in self._channel_xs():
            for offset in (0.0, 2.54, -2.54, 5.08, -5.08):
                lane_x = base + offset
                if lane_x < 15.0 or lane_x > 405.0:
                    continue
                if not self._lane_clear(lane_x, ay, by):
                    continue
                path = [(ax, ay), (lane_x, ay), (lane_x, by), (bx, by)]
                if not self._path_clear(path):
                    continue
                cross = self._path_crossings(path)
                cost = (
                    abs(ax - lane_x)
                    + abs(bx - lane_x)
                    + abs(ay - by)
                    + abs(offset) * 3.0
                    + cross * 40.0
                )
                if best is None or cost < best[0]:
                    best = (cost, lane_x, path)
            if best:
                break
        if best is None:
            return None
        _cost, lane_x, path = best
        self._use_lane(lane_x, ay, by)
        # The caller claims the whole path once it is accepted; marking only the
        # lane left the horizontal legs invisible to later nets.
        return path

    def _path_crossings(self, path) -> int:
        count = 0
        for (ax, ay), (bx, by) in zip(path, path[1:]):
            horizontal = abs(ay - by) < 1e-6
            for (cx, cy), (dx, dy) in self._wire_segments:
                other_h = abs(cy - dy) < 1e-6
                if horizontal == other_h:
                    continue
                if horizontal:
                    hx1, hx2, hy = sorted((ax, bx)) + [ay]
                    vx = cx
                    vy1, vy2 = sorted((cy, dy))
                    if hx1 < vx < hx2 and vy1 < hy < vy2:
                        count += 1
                else:
                    vy1, vy2, vx = sorted((ay, by)) + [ax]
                    hy = cy
                    hx1, hx2 = sorted((cx, dx))
                    if vy1 < hy < vy2 and hx1 < vx < hx2:
                        count += 1
        return count

    def _remember(self, paths) -> None:
        for path in paths:
            self._wire_segments.extend(zip(path, path[1:]))

    def _path_clear(self, path) -> bool:
        router = getattr(self, "_router", None)
        isolate = router is not None and router.isolate_nets
        owner = getattr(self, "_active_owner", 0)
        pin_owner = getattr(self, "_pin_owner", {})
        for (px1, py1), (px2, py2) in zip(path, path[1:]):
            lo_x, hi_x = sorted((px1, px2))
            lo_y, hi_y = sorted((py1, py2))
            for rect in self._bodies:
                if (
                    rect.x1 - 1.27 < hi_x
                    and lo_x < rect.x2 + 1.27
                    and rect.y1 - 1.27 < hi_y
                    and lo_y < rect.y2 + 1.27
                ):
                    return False
            if not isolate:
                continue
            for cell in segment_cells(px1, py1, px2, py2):
                # A cell holds a pin of another net, or copper already owned by
                # another net: crossing or ending there would short them.
                if pin_owner.get(cell, owner) != owner:
                    return False
                used_owner = router.used.get(cell)
                if used_owner is not None and used_owner != owner:
                    return False
        return True

    def _detour_path(self, a, b):
        """Route between functional blocks through the free channel between them."""
        (ax, ay), (bx, by) = a, b
        best = None
        for cy in self._channel_ys():
            path = [(ax, ay), (ax, cy), (bx, cy), (bx, by)]
            if self._path_clear(path):
                cost = abs(ay - cy) + abs(by - cy) + abs(ax - bx)
                if best is None or cost < best[0]:
                    best = (cost, path)
        return best[1] if best else None

    def _mark_path(self, path) -> None:
        """Commit every cell of an accepted path to the current net."""
        router = getattr(self, "_router", None)
        if router is None:
            return
        owner = getattr(self, "_active_owner", router.net)
        for (x1, y1), (x2, y2) in zip(path, path[1:]):
            router.mark(x1, y1, x2, y2, owner=owner)

    def _route_net(
        self, router: Router, resolved: list[Loc], owner: int = 0
    ) -> list[list[tuple[float, float]]] | None:
        self._router = router
        self._active_owner = owner
        points = [(loc.ex, loc.ey) for loc in resolved]
        router.begin_net(owner)
        if len(points) == 1:
            return None
        # Never start or stop on copper / a pin that belongs to another net;
        # falling back to labels is safer than a short.
        for point in points:
            cell = to_cell(*point)
            if self._pin_owner.get(cell, owner) != owner:
                return None
            used = router.used.get(cell)
            if used is not None and used != owner:
                return None
        if len(points) == 2:
            band_a = self._band_of(points[0])
            band_b = self._band_of(points[1])
            path = None
            cross_block = bool(band_a and band_b and band_a != band_b)
            if cross_block:
                path = self._channel_route(points[0], points[1])
                if path is None:
                    path = self._detour_path(points[0], points[1])
            if path is None:
                path = router.route(points[0], points[1])
            if path is None:
                path = self._detour_path(points[0], points[1])
            if path is None:
                path = self._l_path(points[0], points[1], self._obstacles)
            if path:
                self._mark_path(path)
                self._remember([path])
                return [path]
            return None

        # Star routing around a trunk point: the pin nearest the centroid is the
        # anchor and every other pin is routed to it.  A failed branch rolls the
        # whole net back so a half-drawn star never blocks later nets.
        cx = sum(p[0] for p in points) / len(points)
        cy = sum(p[1] for p in points) / len(points)
        anchor = min(points, key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2)
        state = router.snapshot()
        paths: list[list[tuple[float, float]]] = []
        for point in points:
            if point == anchor:
                continue
            path = router.route(anchor, point)
            if path is None:
                router.restore(state)
                return None
            self._mark_path(path)
            paths.append(path)
        self._remember(paths)
        return paths

    @staticmethod
    def _junctions(paths: list[list[tuple[float, float]]]) -> list[tuple[float, float]]:
        segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
        for path in paths:
            segments.extend(zip(path, path[1:]))
        counts: dict[tuple[float, float], int] = {}
        for a, b in segments:
            for point in (a, b):
                counts[point] = counts.get(point, 0) + 1
        out = [point for point, count in counts.items() if count >= 3]
        # A wire ending in the middle of another wire also needs a junction dot.
        for point, _count in counts.items():
            for a, b in segments:
                if point in (a, b):
                    continue
                if _on_segment(point, a, b):
                    out.append(point)
                    break
        seen: set[tuple[float, float]] = set()
        unique: list[tuple[float, float]] = []
        for point in out:
            if point not in seen:
                seen.add(point)
                unique.append(point)
        return unique

    # ------------------------------------------------------------------- nodes
    def _symbol(self, used: dict[str, SymbolInfo], lib_id: str) -> SymbolInfo:
        if lib_id not in used:
            used[lib_id] = self.libs.resolve(lib_id)
        return used[lib_id]

    def _emit_bus(
        self,
        net_name: str,
        lib_id: str,
        ground: bool,
        locs: list[Loc],
        body: list[list],
        used: dict,
        counter: dict,
        root_uuid: str,
        stats: dict,
        router: Router,
        taken: list[tuple[float, float]],
        with_flag: bool = True,
    ) -> None:
        """One trunk line + one symbol for a group of supply-only parts.

        The docked power section otherwise needs a rail symbol on every pin
        (12 of them for a three-chip adder).  A short trunk turns that into one
        upright symbol plus one flag per net, which reads like a real supply
        bus and keeps the ERC power-driver happy.
        """
        snap = lambda v: round(v / 1.27) * 1.27
        stub_ys = [loc.ey for loc in locs]
        stub_xs = [loc.ex for loc in locs]
        trunk_y = snap((max(stub_ys) + 7.62) if ground else (min(stub_ys) - 7.62))
        x0 = snap(min(stub_xs) - 5.08)
        x1 = snap(max(stub_xs))
        for loc in locs:
            body.append(self._wire(loc.ex, loc.ey, loc.ex, trunk_y))
            stats["wires"] += 1
            router.mark(loc.ex, loc.ey, loc.ex, trunk_y)
            taken.append((loc.ex, trunk_y))
        body.append(self._wire(x0, trunk_y, x1, trunk_y))
        stats["wires"] += 1
        router.mark(x0, trunk_y, x1, trunk_y)
        for x in sorted({loc.ex for loc in locs}):
            if x0 < x < x1:
                body.append(self._junction(x, trunk_y))
                stats["junctions"] += 1

        rail = self._symbol(used, lib_id)
        body.append(
            self._instance(
                rail,
                "#PWR%02d" % (counter["#PWR"] + 1),
                net_name,
                x0,
                trunk_y,
                0,
                root_uuid,
                hide_reference=True,
            )
        )
        counter["#PWR"] += 1
        taken.append((x0, trunk_y))
        router.mark(x0, trunk_y, x0, trunk_y)

        if not with_flag:
            return
        flag = self._symbol(used, PWR_FLAG)
        fx = snap(x0 - 5.08)
        body.append(self._wire(x0, trunk_y, fx, trunk_y))
        stats["wires"] += 1
        router.mark(x0, trunk_y, fx, trunk_y)
        body.append(
            self._instance(
                flag,
                "#FLG%02d" % (counter["#FLG"] + 1),
                "PWR_FLAG",
                fx,
                trunk_y,
                0,
                root_uuid,
                hide_reference=True,
                hide_value=True,
            )
        )
        counter["#FLG"] += 1
        taken.append((fx, trunk_y))

    def _power_lib(self, net_name: str) -> str | None:
        key = net_name.strip().upper()
        for name, lib_id in POWER_LIB.items():
            if key == name.upper():
                try:
                    self.libs.resolve(lib_id)
                except LibraryError:
                    return None
                return lib_id
        return None

    def _is_power_net(self, name: str, cls: str) -> bool:
        return cls == "power" or self._power_lib(name) is not None

    @staticmethod
    def _rail_rotation(lib_id: str, ox: float, oy: float) -> int:
        """Turn a power symbol so its graphic points away from the component."""
        up = oy < -0.5
        down = oy > 0.5
        right = ox > 0.5
        left = ox < -0.5
        if lib_id == "power:GND":
            if up:
                return 180
            if right:
                return 90
            if left:
                return 270
            return 0
        # +5V / +3V3 / VCC style rails are drawn pointing up by default.
        if down:
            return 180
        if right:
            return 270
        if left:
            return 90
        return 0

    def _text_rects(
        self,
        info: SymbolInfo,
        ref: str,
        value: str,
        x: float,
        y: float,
        rotation: int,
        unit: int,
    ) -> list[Rect]:
        """Approximate the drawn reference/value boxes.

        Text is not a KiCad obstacle, so wires happily run through a value
        string.  Feeding the boxes to the router as extra obstacles keeps
        signals out of the labels without touching the pins themselves.
        """
        if info.lib_id in POWER_LIB.values():
            return []
        visible = info.pins_of(unit)
        rotated = [pin_abs(0.0, 0.0, rotation, p) for p in visible]
        horizontal = len({round(p[0], 3) for p in rotated}) > 1
        if len(visible) > 2:
            pts = [pin_abs(x, y, rotation, pin) for pin in visible]
            min_x = min(px for px, _ in pts)
            max_x = max(px for px, _ in pts)
            min_y = min(py for _, py in pts)
            max_y = max(py for _, py in pts)
            cx = (min_x + max_x) / 2
            ats = [(cx, min_y - 5.08), (cx, max_y + 6.35)]
            justify = None
        elif horizontal:
            ats = [(x, y - 5.08), (x, y + 5.08)]
            justify = None
        else:
            ats = [(x - 4.572, y - 1.27), (x - 4.572, y + 1.27)]
            justify = "right"
        rects: list[Rect] = []
        for text, (tx, ty) in zip((ref, value), ats):
            if not text or str(text).startswith("#"):
                continue
            width = min(max(len(str(text)) * 1.016 + 1.27, 2.54), 25.4)
            height = 2.54
            if justify == "right":
                rects.append(Rect(tx - width, ty - height / 2, tx, ty + height / 2))
            else:
                rects.append(Rect(tx - width / 2, ty - height / 2, tx + width / 2, ty + height / 2))
        return rects

    def _instance(
        self,
        info: SymbolInfo,
        ref: str,
        value: str,
        x: float,
        y: float,
        rotation: int,
        root_uuid: str,
        *,
        hide_reference: bool = False,
        hide_value: bool = False,
        unit: int = 1,
    ) -> list:
        is_rail = info.lib_id in POWER_LIB.values()
        is_gnd = info.lib_id == "power:GND"
        visible_pins = info.pins_of(unit)
        rotated = [pin_abs(0.0, 0.0, rotation, p) for p in visible_pins]
        horizontal = len({round(p[0], 3) for p in rotated}) > 1
        if is_rail:
            ref_at = (x, y - 8.89)
            value_at = (x, y + 5.08) if is_gnd else (x, y - 5.08)
            justify = None
        elif ref.upper().startswith("J"):
            ref_at, value_at = (x, y - 6.35), (x, y + 6.35)
            justify = None
        elif len(visible_pins) > 2:
            # IC-like symbol: park the texts at the free upper-left/lower-left
            # corners of the pin bounding box, outside the body and its labels.
            pts = [pin_abs(x, y, rotation, pin) for pin in visible_pins]
            min_x = min(px for px, _ in pts)
            max_x = max(px for px, _ in pts)
            min_y = min(py for _, py in pts)
            max_y = max(py for _, py in pts)
            cx = (min_x + max_x) / 2
            ref_at, value_at = (cx, min_y - 2.54), (cx, max_y + 6.35)
            justify = None
        elif horizontal:
            ref_at, value_at = (x, y - 5.08), (x, y + 5.08)
            justify = None
        else:
            ref_at, value_at = (x - 4.572, y - 1.27), (x - 4.572, y + 1.27)
            justify = "right"
        text_angle = (-rotation) % 360
        if text_angle == 180:
            text_angle = 0
        props: list[list] = [
            self._prop("Reference", ref, *ref_at, hide=hide_reference or ref.startswith("#"), justify=justify, angle=text_angle),
            self._prop("Value", value, *value_at, hide=hide_value, justify=justify, angle=text_angle),
            self._prop("Footprint", "", x, y, hide=True),
            self._prop("Datasheet", "", x, y, hide=True),
        ]
        if info.description:
            props.append(self._prop("Description", info.description, x, y, hide=True))
        pin_nodes = []
        for pin in info.pins_of(unit):
            pin_nodes.append([Sym("pin"), Str(pin.number), [Sym("uuid"), _u()]])
        return [
            Sym("symbol"),
            [Sym("lib_id"), Str(info.lib_id)],
            _at(x, y, rotation),
            [Sym("unit"), Sym(str(unit))],
            [Sym("exclude_from_sim"), Sym("no")],
            [Sym("in_bom"), Sym("yes")],
            [Sym("on_board"), Sym("yes")],
            [Sym("dnp"), Sym("no")],
            [Sym("uuid"), _u()],
            *props,
            *pin_nodes,
            [
                Sym("instances"),
                [
                    Sym("project"),
                    Str(self.project),
                    [
                        Sym("path"),
                        Str("/" + root_uuid),
                        [Sym("reference"), Str(ref)],
                        [Sym("unit"), Sym(str(unit))],
                    ],
                ],
            ],
        ]

    def _prop(
        self, name: str, value: str, x: float, y: float, *, hide: bool, justify: str | None = None, angle: int = 0
    ) -> list:
        effects: list = [Sym("effects"), [Sym("font"), [Sym("size"), Sym("1.27"), Sym("1.27")]]]
        if justify:
            effects.append([Sym("justify"), Sym(justify)])
        if hide:
            effects.append([Sym("hide"), Sym("yes")])
        return [Sym("property"), Str(name), Str(value), _at(x, y, angle), effects]

    def _wire(self, x1: float, y1: float, x2: float, y2: float) -> list:
        return [
            Sym("wire"),
            [Sym("pts"), _xy(x1, y1), _xy(x2, y2)],
            [Sym("stroke"), [Sym("width"), Sym("0")], [Sym("type"), Sym("default")]],
            [Sym("uuid"), _u()],
        ]

    def _junction(self, x: float, y: float) -> list:
        return [
            Sym("junction"),
            _at2(x, y),
            [Sym("diameter"), Sym("0")],
            [Sym("color"), Sym("0"), Sym("0"), Sym("0"), Sym("0")],
            [Sym("uuid"), _u()],
        ]

    def _rail_anchor(self, resolved, lib_id: str):
        ground = lib_id.split(":")[-1] in GROUND_LIB
        fallback = None
        for loc in resolved:
            if abs(loc.ox) > 0.5:
                continue
            down = loc.oy > 0.5
            if down == ground:
                return loc
            fallback = fallback or loc
        return fallback or resolved[0]

    def _global_label(self, text: str, x: float, y: float, ox: float, oy: float) -> list:
        justify = ["right", "bottom"] if ox < 0 else ["left", "bottom"]
        return [
            Sym("global_label"),
            Str(text),
            [Sym("shape"), Sym("input")],
            _at(x, y, 0),
            [
                Sym("effects"),
                [Sym("font"), [Sym("size"), Sym("1.27"), Sym("1.27")]],
                [Sym("justify")] + [Sym(j) for j in justify],
            ],
            [Sym("uuid"), _u()],
        ]

    def _pin_label(self, body: list, text: str, loc: "Loc") -> None:
        ex, ey, ox, oy = loc.ex, loc.ey, loc.ox, loc.oy
        if abs(ox) > 0.5:
            my = ey - 2.54
            body.append(self._wire(ex, ey, ex, my))
            bx = ex + ox * 5.08
            body.append(self._wire(ex, my, bx, my))
            body.append(self._global_label(text, bx, my, ox, 0.0))
        else:
            ty = ey + oy * 5.08
            body.append(self._wire(ex, ey, ex, ty))
            body.append(self._global_label(text, ex, ty, 1.0, 0.0))

    def _label(self, text: str, x: float, y: float, ox: float, oy: float) -> list:
        # Horizontal text stays readable in the rasterised preview; vertical
        # pins are separated by staggered stub lengths instead of rotated text.
        justify = ["right", "bottom"] if ox < 0 else ["left", "bottom"]
        return [
            Sym("label"),
            Str(text),
            _at(x, y, 0),
            [
                Sym("effects"),
                [Sym("font"), [Sym("size"), Sym("1.27"), Sym("1.27")]],
                [Sym("justify")] + [Sym(j) for j in justify],
            ],
            [Sym("uuid"), _u()],
        ]

    def _no_connect(self, x: float, y: float) -> list:
        return [Sym("no_connect"), _at2(x, y), [Sym("uuid"), _u()]]

    def _title_block(self, spec: Spec) -> list:
        return [
            Sym("title_block"),
            [Sym("title"), Str(spec.title)],
            [Sym("date"), Str("2026-11-20")],
            [Sym("rev"), Str("A")],
            [Sym("company"), Str("")],
            [Sym("comment"), Sym("1"), Str("kicad_pcb_agent · generated from natural language")],
        ]


def _on_segment(point: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> bool:
    px, py = point
    ax, ay = a
    bx, by = b
    if abs(ax - bx) < 0.01:  # vertical
        if abs(px - ax) > 0.01:
            return False
        return min(ay, by) + 0.01 < py < max(ay, by) - 0.01
    if abs(ay - by) < 0.01:  # horizontal
        if abs(py - ay) > 0.01:
            return False
        return min(ax, bx) + 0.01 < px < max(ax, bx) - 0.01
    return False
