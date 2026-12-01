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

import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import sexpr
from .kicadlib import LibraryError, Pin, SymbolInfo, SymbolLibrary
from .layout import Placement, Placer, pin_abs, pin_outward
from .router import Rect, Router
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


class SchematicEmitter:
    def __init__(self, libs: SymbolLibrary, project: str = "nl2board"):
        self.libs = libs
        self.project = project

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
        stubs: list[tuple[float, float, float, float]] = []

        placer = Placer(ir, self.libs)
        self._bands = []
        placements = placer.place()
        self._bands = list(getattr(placer, "bands", []) or [])
        counter = {"#PWR": 0, "#FLG": 0}
        locations: dict[str, Loc] = {}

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
                body.append(self._wire(ax, ay, ex, ey))
                stubs.append((ax, ay, ex, ey))
                loc = Loc(comp.ref, info, pin, ax, ay, ex, ey, ox, oy, comp.unit)
                locations[f"{comp.ref}:{pin.number}"] = loc
                if pin.name and pin.name not in ("", "~"):
                    locations[f"{comp.ref}:{pin.name}"] = loc
                points.append((ax, ay))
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
        power_only: set[tuple[str, int]] = set()
        for comp in ir.components:
            info = self._symbol(used, comp.lib_id)
            tokens = [
                f"{comp.ref}:{pin.number}" for pin in info.pins_of(comp.unit) if not pin.hidden
            ]
            if tokens and all(
                token in pin_net
                and self._is_power_net(pin_net[token].name, pin_net[token].cls)
                for token in tokens
            ):
                power_only.add((comp.ref, comp.unit))

        router = Router(obstacles)
        for (sx1, sy1, sx2, sy2) in stubs:
            router.mark(sx1, sy1, sx2, sy2)
        taken: list[tuple[float, float]] = list(points)
        flagged: set[str] = set()
        stats = {"wires": 0, "junctions": 0, "labels": 0}

        ordered_nets = sorted(
            ir.nets, key=lambda n: 0 if self._is_power_net(n.name, n.cls) else 1
        )
        for net in ordered_nets:
            resolved = [locations[t] for t in net.pins if t in locations]
            if not resolved:
                continue
            for loc in resolved:
                emitted.append(EmittedPin(loc.ref, loc.pin, net.name, loc.ax, loc.ay, loc.ex, loc.ey))

            if self._is_power_net(net.name, net.cls):
                lib_id = self._power_lib(net.name)
                if lib_id:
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
                        )
                    for loc in resolved:
                        if (loc.ref, loc.unit) in power_only:
                            continue
                        rail = self._symbol(used, lib_id)
                        natural = (loc.oy > 0.5) if ground else (loc.oy < -0.5)
                        if abs(loc.ox) <= 0.5 and natural:
                            bx, by = loc.ex, loc.ey
                            rx, ry = loc.ex + loc.ox * 7.62, loc.ey + loc.oy * 7.62
                        else:
                            # Lead out sideways, then turn into the natural rail
                            # direction so the symbol and its text stay upright.
                            bx = loc.ex + (loc.ox * 2.54 if abs(loc.ox) > 0.5 else 5.08)
                            by = loc.ey
                            rx = bx
                            ry = by + (7.62 if ground else -7.62)
                        # Rails must not land on top of another symbol's pin: that
                        # would short two nets together in KiCad.
                        for _ in range(8):
                            clash = any(
                                abs(rx - tx) < 5.08 and abs(ry - ty) < 5.08 for tx, ty in taken
                            )
                            if not clash:
                                break
                            ry += 2.54 if ground else -2.54
                        if (bx, by) == (loc.ex, loc.ey):
                            body.append(self._wire(loc.ex, loc.ey, rx, ry))
                            stats["wires"] += 1
                        else:
                            body.append(self._wire(loc.ex, loc.ey, bx, by))
                            body.append(self._wire(bx, by, rx, ry))
                            stats["wires"] += 2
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
                    if net.name not in flagged and anchor_point is not None:
                        flagged.add(net.name)
                        rx, ry, loc, ground = anchor_point
                        flag = self._symbol(used, PWR_FLAG)
                        fx, fy = rx + (-2.54 if ground else 2.54), ry
                        taken.append((fx, fy))
                        router.mark(fx, fy, fx, fy)
                        body.append(self._wire(rx, ry, fx, fy))
                        stats["wires"] += 1
                        body.append(
                            self._instance(
                                flag,
                                "#FLG%02d" % (counter["#FLG"] + 1),
                                "PWR_FLAG",
                                fx,
                                fy,
                                0,
                                root_uuid,
                                hide_reference=True,
                                hide_value=True,
                            )
                        )
                        counter["#FLG"] += 1
                continue

            for (px, py) in taken:
                router.mark(px, py, px, py)
            paths = self._route_net(router, resolved)
            if paths is None:
                for loc in resolved:
                    dx, dy = self._label_offset(loc)
                    lx, ly = loc.ex + dx, loc.ey + dy
                    body.append(self._wire(loc.ex, loc.ey, lx, ly))
                    body.append(self._label(net.name, lx, ly, dx, 0.0))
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
            if ok:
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

    def _detour_path(self, a, b):
        """Route between functional blocks through the free channel between them."""
        (ax, ay), (bx, by) = a, b
        def clear(path) -> bool:
            for (px1, py1), (px2, py2) in zip(path, path[1:]):
                lo_x, hi_x = sorted((px1, px2))
                lo_y, hi_y = sorted((py1, py2))
                for rect in self._bodies:
                    if rect.x1 - 1.27 < hi_x and lo_x < rect.x2 + 1.27 and rect.y1 - 1.27 < hi_y and lo_y < rect.y2 + 1.27:
                        return False
            return True

        best = None
        for cy in self._channel_ys():
            path = [(ax, ay), (ax, cy), (bx, cy), (bx, by)]
            if clear(path):
                cost = abs(ay - cy) + abs(by - cy) + abs(ax - bx)
                if best is None or cost < best[0]:
                    best = (cost, path)
        return best[1] if best else None

    def _route_net(self, router: Router, resolved: list[Loc]) -> list[list[tuple[float, float]]] | None:
        points = [(loc.ex, loc.ey) for loc in resolved]
        router.begin_net()
        if len(points) == 1:
            return None
        if len(points) == 2:
            path = router.route(points[0], points[1])
            if path is None:
                path = self._detour_path(points[0], points[1])
            if path is None:
                path = self._l_path(points[0], points[1], self._obstacles)
            return [path] if path else None

        # Star routing around a trunk point: the pin nearest the centroid is the
        # anchor and every other pin is routed to it.
        cx = sum(p[0] for p in points) / len(points)
        cy = sum(p[1] for p in points) / len(points)
        anchor = min(points, key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2)
        paths: list[list[tuple[float, float]]] = []
        for point in points:
            if point == anchor:
                continue
            path = router.route(anchor, point)
            if path is None:
                return None
            paths.append(path)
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

    def _label_offset(self, loc) -> tuple[float, float]:
        """Label leads leave the stub sideways so they cannot sit on a power lead."""
        if abs(loc.ox) < 0.5:
            return (2.54 if loc.ex < 260 else -2.54), 0.0
        return 0.0, (2.54 if loc.ey < 150 else -2.54)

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
            [Sym("comment"), Sym("1"), Str("nl2board · generated from natural language")],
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
