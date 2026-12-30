"""Which of its stops a train has reached: from its fix and its trip's line, not from the clock.

next_by_timetable alone passes a stop when the stop's time passes. A train held at a platform with no delay in the
feed (TfNSW gives none until it leaves) then counts down to a station it has not set out for, and names the one after
once that time is gone (Lee 2026-12-30, train 636 at Canberra; backlog 419). TripLine says which stop is really ahead
and which one the train stands at; next_by_timetable takes that as `place`.

No Home Assistant imports.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import NamedTuple

# At a stop: within this much of it along the line. A platform and a signalling fix can be a train's length apart.
AT_STOP_M = 400.0
# A fix farther than this from the line says nothing about its stops.
MAX_OFF_LINE_M = 1000.0
# Where the line passes one place twice, passes this much farther off than the nearest still count, and the one
# closest to the train's last place is taken.
SAME_PLACE_M = 100.0
_M_PER_DEG = 111194.93


class Place(NamedTuple):
    """ahead: the stop_sequence of the first stop still ahead, None past the last. at: the one the train is at, or
    None. fix_t: when the train was there, epoch."""

    ahead: int | None
    at: int | None
    fix_t: float


class TripLine:
    """One trip's line with its stops placed on it, in the order the trip makes them."""

    def __init__(self, line: Sequence[Sequence[float]], stops: Sequence[tuple[int, Sequence[float] | None]]) -> None:
        """line: (lat, lon) points the way the trip runs. stops: (stop_sequence, (lat, lon) or None) in order; a stop
        with no position, or off the line, is left out."""
        if len(line) < 2:
            raise ValueError("a line needs two points")
        self._kx = _M_PER_DEG * math.cos(math.radians(sum(p[0] for p in line) / len(line)))
        self._xy = [(p[1] * self._kx, p[0] * _M_PER_DEG) for p in line]
        self._cum = [0.0]
        for a, b in zip(self._xy, self._xy[1:]):
            self._cum.append(self._cum[-1] + math.dist(a, b))
        self.stops: list[tuple[int, float]] = []
        after = 0.0
        for seq, at in stops:
            d = self.along(at[0], at[1], after=after) if at is not None else None
            if d is not None:
                self.stops.append((seq, d))
                after = d

    def along(self, lat: float, lon: float, near: float | None = None, after: float = 0.0) -> float | None:
        """Metres along the line of the place nearest the point, None when the line is over MAX_OFF_LINE_M away. near:
        the train's last place, which decides between two passes of one spot. after: nothing before this."""
        x, y = lon * self._kx, lat * _M_PER_DEG
        found: list[tuple[float, float]] = []
        for i, ((ax, ay), (bx, by)) in enumerate(zip(self._xy, self._xy[1:])):
            if self._cum[i + 1] < after:
                continue
            vx, vy = bx - ax, by - ay
            l2 = vx * vx + vy * vy
            length = math.sqrt(l2)
            low = max(0.0, (after - self._cum[i]) / length) if length else 0.0
            t = max(low, min(1.0, ((x - ax) * vx + (y - ay) * vy) / l2)) if length else 0.0
            off = math.hypot(x - ax - t * vx, y - ay - t * vy)
            if off <= MAX_OFF_LINE_M:
                found.append((off, self._cum[i] + t * length))
        if not found:
            return None
        nearest = min(found)
        if near is None:
            return nearest[1]
        return min((f for f in found if f[0] <= nearest[0] + SAME_PLACE_M), key=lambda f: abs(f[1] - near))[1]

    def place(self, d: float, fix_t: float) -> Place:
        """Where a train d metres along the line is among the stops."""
        at = min(((abs(s - d), seq) for seq, s in self.stops if abs(s - d) <= AT_STOP_M), default=(0.0, None))[1]
        ahead = next((seq for seq, s in self.stops if s > d + AT_STOP_M), None)
        return Place(ahead, at, fix_t)
