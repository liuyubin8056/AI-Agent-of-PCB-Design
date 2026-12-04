"""Orthogonal grid router with a bend penalty.

The router works on a 1.27 mm grid (the KiCad connection grid) and treats every
symbol body as a hard obstacle, so a wire can never be drawn through a part.
Turns are expensive, which is what makes series chains come out as a single
straight line whenever their pins face each other.

Only the deterministic emitter uses this module; no LLM output reaches it.
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass

STEP = 1.27
# Include the page margins: power symbols and their leads can sit above or to
# the left of the component field while remaining inside the schematic page.
X0, Y0 = 0.0, 0.0
COLS, ROWS = 215, 149

import os as _os

#: Bend penalty.  Every extra corner costs the reader a stop, so it is priced
#: well above raw length; overridable for experiments.
TURN_COST = float(_os.environ.get("NL2BOARD_TURN_COST", "24"))
WIRE_COST = float(_os.environ.get("NL2BOARD_WIRE_COST", "3"))


@dataclass(frozen=True)
class Rect:
    x1: float
    y1: float
    x2: float
    y2: float

    def expand(self, margin: float) -> "Rect":
        return Rect(self.x1 - margin, self.y1 - margin, self.x2 + margin, self.y2 + margin)

    def cells(self) -> list[tuple[int, int]]:
        i1 = math.floor((self.x1 - X0) / STEP)
        i2 = math.ceil((self.x2 - X0) / STEP)
        j1 = math.floor((self.y1 - Y0) / STEP)
        j2 = math.ceil((self.y2 - Y0) / STEP)
        return [(i, j) for i in range(max(0, i1), min(COLS, i2 + 1)) for j in range(max(0, j1), min(ROWS, j2 + 1))]


def to_cell(x: float, y: float) -> tuple[int, int]:
    return round((x - X0) / STEP), round((y - Y0) / STEP)


def to_mm(i: int, j: int) -> tuple[float, float]:
    return round(X0 + i * STEP, 3), round(Y0 + j * STEP, 3)


class Router:
    def __init__(self, obstacles: list[Rect], merged: bool = True):
        self.blocked: set[tuple[int, int]] = set()
        for rect in obstacles:
            self.blocked.update(rect.cells())
        self.used: dict[tuple[int, int], int] = {}
        self.net = 0

    def begin_net(self) -> None:
        self.net += 1

    def free_cell(self, cell: tuple[int, int]) -> None:
        self.blocked.discard(cell)

    def mark(self, x1: float, y1: float, x2: float, y2: float) -> None:
        """Reserve every grid cell along a segment already committed to copper."""
        i1, j1 = to_cell(x1, y1)
        i2, j2 = to_cell(x2, y2)
        if i1 == i2:
            step = 1 if j2 >= j1 else -1
            for j in range(j1, j2 + step, step):
                self.blocked.add((i1, j))
        elif j1 == j2:
            step = 1 if i2 >= i1 else -1
            for i in range(i1, i2 + step, step):
                self.blocked.add((i, j1))
        else:
            for i in range(min(i1, i2), max(i1, i2) + 1):
                for j in range(min(j1, j2), max(j1, j2) + 1):
                    self.blocked.add((i, j))

    def route(
        self,
        start: tuple[float, float],
        end: tuple[float, float],
        *,
        allow_used: bool = True,
        margin_cells: int = 0,
    ) -> list[tuple[float, float]] | None:
        """Return an orthogonal polyline from *start* to *end*, or ``None``."""
        s = to_cell(*start)
        t = to_cell(*end)
        if s == t:
            return [start, end]
        blocked = self.blocked
        if s in blocked:
            blocked = blocked - {s}
        if t in blocked:
            blocked = blocked - {t}

        # direction 0..4 (4 = not moving yet) so turns can be priced in.
        best: dict[tuple[int, int, int], float] = {}
        prev: dict[tuple[int, int, int], tuple[int, int, int] | None] = {}
        heap: list[tuple[float, int, int, int, int]] = []
        start_state = (s[0], s[1], 4)
        best[start_state] = 0.0
        prev[start_state] = None
        heapq.heappush(heap, (0.0, 0.0, s[0], s[1], 4))
        goal_state: tuple[int, int, int] | None = None
        dirs = ((1, 0), (0, 1), (-1, 0), (0, -1))

        while heap:
            f, g, i, j, d = heapq.heappop(heap)
            state = (i, j, d)
            if g > best.get(state, float("inf")):
                continue
            if (i, j) == t:
                goal_state = state
                break
            for nd, (dx, dy) in enumerate(dirs):
                if d != 4 and nd == (d + 2) % 4:
                    continue
                ni, nj = i + dx, j + dy
                if not (0 <= ni < COLS and 0 <= nj < ROWS):
                    continue
                if (ni, nj) in blocked:
                    continue
                cost = 1.0
                if nd != d and d != 4:
                    cost += TURN_COST
                if allow_used and (ni, nj) in self.used:
                    cost += WIRE_COST
                ng = g + cost
                nstate = (ni, nj, nd)
                if ng < best.get(nstate, float("inf")):
                    best[nstate] = ng
                    prev[nstate] = state
                    heapq.heappush(heap, (ng, ng, ni, nj, nd))

        if goal_state is None:
            return None
        cells: list[tuple[float, float]] = []
        state: tuple[int, int, int] | None = goal_state
        while state is not None:
            i, j = state[0], state[1]
            point = to_mm(i, j)
            if not cells or cells[-1] != point:
                cells.append(point)
            state = prev[state]
        cells.reverse()
        cells[0], cells[-1] = start, end
        for i, j in (s, t):
            self.used[(i, j)] = self.net
        for i in range(1, len(cells) - 1):
            self.used[to_cell(*cells[i])] = self.net
        return _simplify(cells)


def _simplify(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Drop collinear intermediate points."""
    if len(points) < 3:
        return points
    out = [points[0]]
    for i in range(1, len(points) - 1):
        x1, y1 = out[-1]
        x2, y2 = points[i]
        x3, y3 = points[i + 1]
        if (abs(x1 - x2) < 0.01 and abs(x2 - x3) < 0.01) or (abs(y1 - y2) < 0.01 and abs(y2 - y3) < 0.01):
            continue
        out.append(points[i])
    out.append(points[-1])
    return out
