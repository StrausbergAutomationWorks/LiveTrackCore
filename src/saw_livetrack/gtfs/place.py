"""Which of its stops a train has reached: from its fix and its trip's line, not from the clock.

next_by_timetable alone passes a stop when the stop's time passes. A train held at a platform with no delay in the
feed (TfNSW gives none until it leaves) then counts down to a station it has not set out for, and names the one after
once that time is gone (Lee 2026-12-30, train 636 at Canberra; backlog 419). TripLine says which stop is really ahead
and which one the train stands at; next_by_timetable takes that as `place`. RunPlaces keeps the lines and each train's
last place for one feed.

No Home Assistant imports.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple

# At a stop: within this much of it along the line. A platform and a signalling fix can be a train's length apart.
AT_STOP_M = 400.0
# A fix farther than this from the line says nothing about its stops.
MAX_OFF_LINE_M = 1000.0
# Where the line passes one place twice, passes this much farther off than the nearest still count, and the one
# closest to the train's last place is taken.
SAME_PLACE_M = 100.0
# A fix older than this says nothing about where the train is now.
MAX_FIX_AGE_S = 300.0
# A train not seen for this long is placed afresh.
FORGET_S = 900.0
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
            d = self.along(at[0], at[1], near=after, after=after) if at is not None else None
            if d is not None:
                self.stops.append((seq, d))
                after = d

    @classmethod
    def either_way(cls, line: Sequence[Sequence[float]],
                   stops: Sequence[tuple[int, Sequence[float] | None]]) -> TripLine:
        """The line in the direction that holds more of the stops in order: some feeds give both directions one line."""
        given = cls(line, stops)
        if len(given.stops) == sum(at is not None for _, at in stops):
            return given
        turned = cls(line[::-1], stops)
        return turned if len(turned.stops) > len(given.stops) else given

    def along(self, lat: float, lon: float, near: float | None = None, after: float = 0.0) -> float | None:
        """Metres along the line of the place nearest the point, None when the line is over MAX_OFF_LINE_M away. near:
        the train's last place, which decides between two passes of one spot. after: nothing before this."""
        x, y = lon * self._kx, lat * _M_PER_DEG
        found: list[tuple[int, float, float, float]] = []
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
                found.append((i, t, off, self._cum[i] + t * length))
        if not found:
            return None
        nearest, d = min(f[2:] for f in found)
        if near is None:
            return d
        # One candidate per pass: a segment's end is none where the segment it leads to comes closer.
        off_at = {i: off for i, _, off, _ in found}
        passes = [d for i, t, off, d in found if off <= nearest + SAME_PLACE_M
                  and not (t <= 0.0 and off_at.get(i - 1, math.inf) < off)
                  and not (t >= 1.0 and off_at.get(i + 1, math.inf) < off)]
        return min(passes, key=lambda d: abs(d - near))

    def place(self, d: float, fix_t: float) -> Place:
        """Where a train d metres along the line is among the stops."""
        at = min(((abs(s - d), seq) for seq, s in self.stops if abs(s - d) <= AT_STOP_M), default=(0.0, None))[1]
        ahead = next((seq for seq, s in self.stops if s > d + AT_STOP_M), None)
        return Place(ahead, at, fix_t)


def timetable_along(line: TripLine, rows: Sequence[tuple], delays: Mapping[int, int], now: float) -> float | None:
    """Metres along the line where the timetable plus the feed's delays puts the train now."""
    at = dict(line.stops)
    late = 0
    left: tuple[float, float] | None = None
    for seq, _, arrival, departure in rows:
        late = delays.get(seq, late)
        arrive = arrival if arrival is not None else departure
        leave = departure if departure is not None else arrival
        d = at.get(seq)
        if d is None or arrive is None or leave is None:
            continue
        if now < arrive + late:
            if left is None:
                return d
            t0, d0 = left
            return d0 + (d - d0) * max(0.0, min(1.0, (now - t0) / max(1.0, arrive + late - t0)))
        if now <= leave + late:
            return d
        left = (leave + late, d)
    return left[1] if left is not None else None


class RunPlaces:
    """Where each train of one feed is among its stops, poll after poll."""

    def __init__(self, line_of: Callable[[Any, str], tuple[Sequence, Mapping[str, Sequence[float]]] | None],
                 max_age_s: float = MAX_FIX_AGE_S) -> None:
        """line_of(timetable, trip id): the trip's (lat, lon) points and the positions of its stops by stop id, or None."""
        self._line_of = line_of
        self._max_age_s = max_age_s
        self._timetable: Any = None
        self._lines: dict[str, TripLine | None] = {}
        self._along: dict[str, tuple[float, float]] = {}

    def _line(self, timetable: Any, trip_id: str, rows: Sequence[tuple]) -> TripLine | None:
        if timetable is not self._timetable:
            self._timetable = timetable
            self._lines.clear()
            self._along.clear()
        if trip_id not in self._lines:
            points, stops = self._line_of(timetable, trip_id) or ((), {})
            line = (TripLine.either_way(points, [(row[0], stops.get(row[1])) for row in rows])
                    if len(points) > 1 else None)
            # A line that misses most of the trip's stops is not this trip's way.
            self._lines[trip_id] = line if line is not None and 2 * len(line.stops) >= len(rows) else None
        return self._lines[trip_id]

    def place(self, timetable: Any, key: str, trip_id: str, lat: float, lon: float, fix_t: float | None, now: float,
              rows: Sequence[tuple], delays: Mapping[int, int]) -> Place | None:
        """The train's Place, or None when its fix or its line cannot say. rows and delays: next_by_timetable's, with
        the trip's first stop."""
        if fix_t is None or now - fix_t > self._max_age_s or not rows:
            return None
        line = self._line(timetable, trip_id, rows)
        if line is None:
            return None
        last = self._along.get(key)
        d = None
        if last is not None and now - last[1] <= FORGET_S:
            d = line.along(lat, lon, near=last[0])
            if d is not None and d < last[0] - AT_STOP_M:
                # Trains do not go back along their trip: it was on the line's other pass of this place.
                d = None
        if d is None:
            d = line.along(lat, lon, near=timetable_along(line, rows, delays, now))
        if d is None:
            return None
        if key not in self._along:
            self._along = {k: v for k, v in self._along.items() if now - v[1] <= FORGET_S}
        self._along[key] = (d, now)
        return line.place(d, fix_t)
