"""Board-level contract shared by placement, the builder and the audit.

The design IR only says *what* is on the board.  :class:`BoardSpec` is the
single place that says *what the board itself* must be: outline budget, layer
stack, manufacturing minimums, mounting holes, fiducials and keep-out regions.

Everything here is pure data (no ``pcbnew``): the schematic/planning side and
the KiCad builder both import it, so a plan written by one side is read the
same way by the other.  ``design.ir.board`` is a plain dict produced by the
LLM/planner; :meth:`BoardSpec.from_design` merges it over the defaults so a
missing or partial payload can never produce a zero-sized board.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: Default outline budget for a small two-layer board (e.g. 80 x 60 mm).
DEFAULT_MAX_AREA_MM2 = 4800.0

#: Fields that are plain non-negative millimetre values.
_FLOAT_FIELDS = (
    "width_mm",
    "height_mm",
    "max_area_mm2",
    "thickness_mm",
    "min_track_mm",
    "min_clearance_mm",
    "min_via_mm",
    "min_via_drill_mm",
    "edge_clearance_mm",
    "connector_edge_mm",
    "decoupling_max_mm",
    "mounting_hole_mm",
    "mounting_hole_offset_mm",
    "fiducial_mm",
)
_INT_FIELDS = ("layers", "mounting_holes", "fiducials")


@dataclass
class BoardSpec:
    """Board-level design rules and mechanical budget.

    ``width_mm``/``height_mm`` of ``0`` mean "derive from the placement"
    (:func:`kicad_pcb_agent.constraints.board_outline`).  ``keepouts`` and
    ``netclasses`` are stored as loose dicts because they come from the design
    payload and are validated by :meth:`validate` instead of being parsed into
    a rigid schema the model would routinely violate.
    """

    width_mm: float = 0.0
    height_mm: float = 0.0
    max_area_mm2: float = DEFAULT_MAX_AREA_MM2
    layers: int = 2
    thickness_mm: float = 1.6
    min_track_mm: float = 0.15
    min_clearance_mm: float = 0.15
    min_via_mm: float = 0.45
    min_via_drill_mm: float = 0.2
    edge_clearance_mm: float = 0.3
    connector_edge_mm: float = 1.0
    #: Pads of edge connectors (USB-C, JST, castellated) may sit closer to the
    #: outline than copper tracks.  The .kicad_dru companion exempts pads only.
    edge_pads_allowed: bool = True
    #: Largest allowed pin-to-cap distance for a decoupling capacitor.  Audit
    #: uses it for every part, so a 0.1 uF next to a regulator is not magic.
    decoupling_max_mm: float = 5.0
    mounting_holes: int = 4
    mounting_hole_mm: float = 3.2
    mounting_hole_offset_mm: float = 3.2
    fiducials: int = 3
    fiducial_mm: float = 1.0
    keepouts: list[dict] = field(default_factory=list)
    netclasses: list[dict] = field(default_factory=list)

    # ------------------------------------------------------------- constructors
    @classmethod
    def from_dict(cls, data: Any) -> "BoardSpec":
        """Build a spec from a loose dict, keeping defaults for bad values.

        Numeric strings are accepted (``"1.6"``) because planners sometimes
        stringify numbers; anything that cannot be coerced simply keeps the
        default instead of failing the whole run.
        """
        spec = cls()
        if not isinstance(data, dict):
            return spec
        for name in _FLOAT_FIELDS:
            if name not in data or data[name] is None:
                continue
            try:
                value = float(data[name])
            except (TypeError, ValueError):
                continue
            if value == value and abs(value) != float("inf"):
                setattr(spec, name, value)
        for name in _INT_FIELDS:
            if name not in data or data[name] is None:
                continue
            try:
                value = int(data[name])
            except (TypeError, ValueError):
                continue
            if value >= 0:
                setattr(spec, name, value)
        if data.get("edge_pads_allowed") is not None:
            spec.edge_pads_allowed = bool(data["edge_pads_allowed"])
        keepouts = data.get("keepouts")
        if isinstance(keepouts, list):
            spec.keepouts = [k for k in keepouts if isinstance(k, dict)]
        netclasses = data.get("netclasses")
        if isinstance(netclasses, list):
            spec.netclasses = [n for n in netclasses if isinstance(n, dict)]
        return spec

    @classmethod
    def from_design(cls, design: Any) -> "BoardSpec":
        """Read ``design.ir.board`` if present, otherwise return defaults.

        Only the board dict is consulted: refdes-specific knowledge is
        deliberately *not* baked in here, so any circuit gets a valid board.
        """
        ir = getattr(design, "ir", None)
        if ir is None and isinstance(design, dict):
            ir = design.get("ir")
        board = getattr(ir, "board", None)
        if board is None and isinstance(ir, dict):
            board = ir.get("board")
        if isinstance(board, dict):
            return cls.from_dict(board)
        return cls()

    # ---------------------------------------------------------------- factories
    def to_dict(self) -> dict:
        """Serialise every field back to JSON-friendly primitives."""
        out: dict = {}
        for name in _FLOAT_FIELDS:
            out[name] = float(getattr(self, name))
        for name in _INT_FIELDS:
            out[name] = int(getattr(self, name))
        out["edge_pads_allowed"] = bool(self.edge_pads_allowed)
        out["keepouts"] = [dict(k) for k in self.keepouts]
        out["netclasses"] = [dict(n) for n in self.netclasses]
        return out

    # ---------------------------------------------------------------- validation
    def validate(self) -> list[str]:
        """Return human-readable problems; an empty list means "buildable".

        The rules mirror what KiCad/DRC will reject later, so a bad spec is
        caught before a board is built rather than after routing.
        """
        problems: list[str] = []
        if self.width_mm < 0 or self.height_mm < 0:
            problems.append("width_mm/height_mm must be >= 0")
        if (self.width_mm > 0) != (self.height_mm > 0):
            problems.append("width_mm and height_mm must be set together (0 = auto)")
        if self.max_area_mm2 <= 0:
            problems.append("max_area_mm2 must be > 0")
        if self.layers < 2 or self.layers % 2:
            problems.append("layers must be an even number >= 2")
        if not (0.4 <= self.thickness_mm <= 6.0):
            problems.append("thickness_mm must be within 0.4..6.0")
        if not (0.05 <= self.min_track_mm <= 3.0):
            problems.append("min_track_mm must be within 0.05..3.0")
        if not (0.05 <= self.min_clearance_mm <= 3.0):
            problems.append("min_clearance_mm must be within 0.05..3.0")
        if not (0.2 <= self.min_via_mm <= 4.0):
            problems.append("min_via_mm must be within 0.2..4.0")
        if not (0.1 <= self.min_via_drill_mm <= 3.0):
            problems.append("min_via_drill_mm must be within 0.1..3.0")
        if self.min_via_mm <= self.min_via_drill_mm:
            problems.append("min_via_mm must be larger than min_via_drill_mm")
        if not (0.0 <= self.edge_clearance_mm <= 3.0):
            problems.append("edge_clearance_mm must be within 0.0..3.0")
        if self.connector_edge_mm < self.edge_clearance_mm:
            problems.append(
                "connector_edge_mm must be >= edge_clearance_mm "
                "or an edge part cannot reach the outline"
            )
        if self.mounting_holes < 0:
            problems.append("mounting_holes must be >= 0")
        if self.mounting_hole_mm <= 0:
            problems.append("mounting_hole_mm must be > 0")
        if self.mounting_hole_offset_mm < self.mounting_hole_mm / 2:
            problems.append("mounting_hole_offset_mm must clear the hole radius")
        if not (0 <= self.fiducials <= 4):
            problems.append("fiducials must be within 0..4")
        if self.fiducial_mm <= 0:
            problems.append("fiducial_mm must be > 0")
        for index, box in enumerate(self.keepouts):
            try:
                w = float(box.get("w", 0))
                h = float(box.get("h", 0))
                float(box.get("x", 0))
                float(box.get("y", 0))
            except (TypeError, ValueError):
                problems.append(f"keepouts[{index}] has non-numeric coordinates")
                continue
            if w <= 0 or h <= 0:
                problems.append(f"keepouts[{index}] must have positive w/h")
        for index, entry in enumerate(self.netclasses):
            if not str(entry.get("name", "")).strip():
                problems.append(f"netclasses[{index}] is missing a name")
        if self.width_mm > 0 and self.width_mm * self.height_mm > self.max_area_mm2:
            problems.append(
                "explicit width_mm*height_mm exceeds max_area_mm2"
            )
        return problems

    # ------------------------------------------------------------------ helpers
    def keepout_rects(self) -> list[tuple[float, float, float, float]]:
        """Normalise ``keepouts`` to ``(x0, y0, x1, y1)`` rectangles in mm."""
        rects: list[tuple[float, float, float, float]] = []
        for box in self.keepouts:
            if not isinstance(box, dict):
                continue
            try:
                x = float(box.get("x", 0))
                y = float(box.get("y", 0))
                w = float(box.get("w", 0))
                h = float(box.get("h", 0))
            except (TypeError, ValueError):
                continue
            if w > 0 and h > 0:
                rects.append((x, y, x + w, y + h))
        return rects

    def resolved_area_mm2(self) -> float:
        """Area of an explicit outline, or ``0`` when it is auto-sized."""
        if self.width_mm > 0 and self.height_mm > 0:
            return self.width_mm * self.height_mm
        return 0.0
