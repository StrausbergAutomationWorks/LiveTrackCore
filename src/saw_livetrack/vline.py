"""V/Line's feed rules, for every consumer of Transport Victoria's V/Line feed. Pure Python: NO homeassistant imports.

Moved here in 0.2.38 (backlog 337; Lee 2026-11-13 01:48 CST: "Build and deploy covers PyPI and moving the feed rules into
the library") from Live Track Intercity Rail's sources/vline.py (cfe19bb), when V/Line's commuter routes went to Live
Track Commuter Rail and the feed got two consumers (saw_livetrack.transport_vic, COMMUTER). The rules and every measured
constant are that module's, unchanged; only the timetable is now asked through a small interface (Timetable, below), so
each integration keeps its own copy in its own shape. Every rule MEASURED on capture round 1, 2026-10-18 to 10-21, or
DECIDED by Lee 2026-11-01 and 11-02 (30_Integrations/Live_Track_Intercity_Rail/20_Research/_shared/australia/
AU_CAPTURE1_ANALYSIS_20261101.md, section 13; Intercity SSOT 8.5):

THE POSITION FEED RUNS ON THE TIMETABLE, NOT THE TRAIN. A trip leaves it about a minute after its scheduled arrival
wherever the train is: 45.5% of 1,137 trips were last seen over 1 km short of the terminal, every run forecast 10
minutes or more late among them. Fixes freeze at about 23:58 and running trips leave at 00:15, the same nine trains
losing up to 130 minutes each night. Their trip updates go on.

SO A MISSING ROW IS A VERY STALE FIX (decision 1). A run keeps its last accepted fix and goes on being reported with it,
at that fix's time (Report.held), so a consumer treats the freeze, the 00:15 cut and the timetable's exit alike. What a
consumer then draws is its own: Intercity Rail moves a stale row on at its last speed until the fix is TIMED_AFTER_S old
(decision 2), then times it to its next stop, and a run with no row once its fix is ROW_GONE_TIMED_S old. Scored on 223
to 252 late runs with their rows hidden (bin\\ltir_vl_holdout_variants.txt), metres from the fixes hidden, 5 to 10
minutes on, p50 / p90: timed from 120 s 987 / 4,491, from 600 s 2,469 / 8,282. A run ends when the terminal's forecast
has passed, when the trip is cancelled, or when good answers have not carried it for UPDATES_GONE_S; a failed answer
never counts. Nothing can report on the train once its row has ended, only on these hidden stretches (INFERRED that it
is running, strongly: section 4). The state is in memory: after a restart these trains are gone until their next run.

A FROZEN FEED COUNTS AS NO ROW (Lee 2026-11-02 14:03). The first midnight on the box: a frozen row stood at its next
stop, then raced at 10 minutes (8817, 176 km/h for five minutes). Timing every stale row sooner is wrong: at 300 s a
real stale fix, 300-600 s old, went from p50 1,324 m to 2,406 (bin\\ltir_vl_t_show.txt). A freeze can be told without a
clock, every train stopping at once: when the newest fix in the WHOLE feed is over FROZEN_FEED_S old with
FROZEN_FEED_ROWS or more rows. In 67.6 hours, both midnights and two single polls by day (bin\\ltir_vl_t_feedwide.txt);
every other spell had one row, a lone train or the frozen last Geelong run. Since 0.2.38 each consumer is handed only
its own routes, so the rule reads the whole feed's newest fix from the client (TransportVicClient.feed_newest, the
`whole` argument): a long-distance subset at midnight may hold one train, which the rule would not count.

IDENTITY "<service number>-<day of start date>": 1,151 runs, no collisions; the trip id repeats across dates (377). NOT
the vehicle: 46 trips had two, 50 an empty one, and 3 sat on two trips at once. The service number is the last four
digits of trip_id on 6,988 of 6,988, even toward Melbourne.

NO AGE REFUSAL (decision 3): 89% of fixes reaching 300 s came back. A fix over 300 s old at FIRST sight gets no report. A
train is finished, and gets none, once its terminal's forecast has passed and its fix is over 300 s old: the last
Geelong run stands frozen in the feed until 04:22.

FLIPS (decision 5): a fix over 70 m/s from the last accepted one is refused, and the train goes on from that one: 14
pairs on 4 trips of 1,151, out and back 33 to 254 km with no change of vehicle id, INFERRED to be two units reporting
under one id; the longest such stretch ran 19 minutes (bin\\ltir_vl_flips.txt). Refused fixes that agree with each
other for CONFIRM_S are the truth, or a wrong first fix would hold the right ones off for as long as 70 m/s takes to
cover the distance.

A FIX CAN COME OLDER THAN ONE ALREADY READ (bin\\ltir_vl_older.txt): 1,192 of 111,262, on 633 of 1,151 runs, nearly
always one fix alone, p50 23 s behind, p90 514, max 1,703, with the next fix current again. It says nothing new:
refused, no vote.

NEXT STOP (D5): the timetable plus the update's delay, first stop still ahead, since the updates name no stop ahead on
20.8% of cases. The origin is never next; its delay still counts for the stop after it (next_stop).

A LIVE TRIP ID MAY NOT BE IN THE TIMETABLE (Lee 2026-11-05 21:34, "Build the V/Line fallback"). Found 2026-11-05 with no
new publication since 11-02 (same ETag): the realtime feed named Friday's trips `01-GEL--1-T0-8751` on six lines where
the timetable has `01-GEL--5-T0-8751`; 20 of 33 running trains had no stops, no delay and no estimate
(bin\\ltir_vl_tripids.txt). Such a trip takes the ONE timetable trip with the same line prefix (`01-GEL`) and service
number whose service runs on its start date: 34 of 34 had exactly one, 33 of 34 matching every stop its update names by
stop_id and sequence (bin\\ltir_vl_unknown_trips.txt), and across the publication's first 63 days every line and number
running on a date ran ONE trip (21,835 of 21,835, bin\\ltir_vl_fb_census.txt). None or several: nothing, as before. The
trip update is still matched by the live id; only the stops and the line come from the timetable trip (Run.table_id).
On 2026-11-13 at 07:4xZ, 43 of 43 live trip ids were NOT in the box's 2026-11-07 copy: every train went through it
(Commuter Rail's research note AU_VLINE_COMMUTER_20261113.md section 6).

WHAT A CONSUMER GIVES: its own copy of the timetable behind four names (Timetable, below): whether it holds a trip, the
trips to look a twin up among, whether a trip's service runs on a date, and a trip's stop rows in seconds from its
service day's origin. WHAT IT GETS: VLineRuns.update() -> (reports, skipped): one Report per run to draw, in the order
the rules met them, each with the run's state (its last accepted fix, its timetable trip and rows, its last delays) and
whether its row is gone (held). Left to each consumer: the look, the label, lateness, `stalled`, how a stale fix is drawn.

WHEN THE FEED DIES (0.2.57, backlog 418): TimetableFallback, at the end of this module, says so and gives the consumer its
trains from the timetable until the feed is back.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Protocol

from .gtfs.fleet import metres
from .gtfs.place import Place
from .gtfs.realtime import position_of, vehicle_time
from .gtfs.schedule import next_by_timetable, update_delays
from .timetable import call_times, place
from .transport_vic import (COMMUTER, INTERCITY, TIME_ZONE, route_code, trip_code,  # noqa: F401  (route_code
                            vline_consumer_of)  # re-exported)
from .transport_vic import newest_fix as feed_newest

MAX_FIRST_AGE_S = 300.0
FINISHED_AGE_S = 300.0
# Fix age at which the last speed gives way to the timed rule (Lee 2026-11-01, decision 2): on 25 gaps of 10-30 minutes
# that came back, p50 2,033 m timed against 9,285 m at the last speed. A consumer's to apply.
TIMED_AFTER_S = 600.0
MAX_FIX_MS = 70.0
CONFIRM_S = 1800.0
# Replay: 341 times an answer missed a running trip and it was back within 2 minutes; never longer. The answers in the
# capture are about 60 s apart.
UPDATES_GONE_S = 180.0
# A run with no row is timed once its fix is this old (decision 1). A consumer's to apply.
ROW_GONE_TIMED_S = 120.0
FROZEN_FEED_S = 180.0
FROZEN_FEED_ROWS = 2
CANCELED = 3


def service_number(trip_id: str) -> str | None:
    """'01-ABY--10-T0-8605' -> '8605'; None when the id does not end in a number."""
    tail = trip_id.rsplit("-", 1)[-1] if trip_id else ""
    return tail if tail.isdigit() else None


def line_prefix(trip_id: str) -> str | None:
    """'01-GEL--1-T0-8751' -> '01-GEL'; None without the '--'."""
    head, sep, _ = (trip_id or "").partition("--")
    return head if sep and head else None


def identity(number: str, start_date: str | None) -> str:
    """'8605', '20261020' -> '8605-20'; the bare number with no usable start date."""
    sd = (start_date or "").strip()
    if len(sd) == 8 and sd.isdigit():
        return f"{number}-{int(sd[6:8])}"
    return number


class Origins:
    """The GTFS service day's origin as an epoch: local noon less 12 hours, the only reading that holds across a
    daylight-saving change. Callable: start_date ('YYYYMMDD') -> epoch, or None for a date that does not parse."""

    def __init__(self, time_zone: str = TIME_ZONE) -> None:
        self.time_zone = time_zone
        self._zone = None
        self._cache: dict[str, float | None] = {}

    def __call__(self, start_date: str) -> float | None:
        if start_date not in self._cache:
            if len(self._cache) > 32:
                self._cache.clear()
            if self._zone is None:
                from zoneinfo import ZoneInfo
                self._zone = ZoneInfo(self.time_zone)
            try:
                day = dt.datetime.strptime(start_date, "%Y%m%d")
                noon = dt.datetime(day.year, day.month, day.day, 12, tzinfo=self._zone)
                self._cache[start_date] = noon.timestamp() - 43200.0
            except ValueError:
                self._cache[start_date] = None
        return self._cache[start_date]


def terminal_forecast(rows: list, delays: Mapping[int, int]) -> float | None:
    """When the last stop's forecast falls: its scheduled arrival plus the last delay known. None without a timetable."""
    if not rows:
        return None
    last = 0
    for seq, *_ in rows:
        if seq in delays:
            last = delays[seq]
    seq, stop, arrival, departure = rows[-1]
    when = arrival if arrival is not None else departure
    return None if when is None else when + last


def next_stop(rows: list, delays: Mapping[int, int], skipped: Iterable[int], now: float, place: Place | None = None):
    """(stop_sequence, stop_id, delay, estimated arrival epoch) of the run's next stop, or None (D5): the timetable plus
    the update's delay, the origin never next, the origin's delay still counting for the stop after it.
    place: where the run is among its stops (gtfs.RunPlaces); None, the clock alone."""
    if not rows:
        return None
    ahead = rows[1:] if len(rows) > 1 else rows
    known = dict(delays)
    if rows[0][0] in known and ahead[0][0] not in known:
        known[ahead[0][0]] = known[rows[0][0]]
    return next_by_timetable(ahead, known, skipped, now, place, origin=rows[0])


def feed_frozen(positions: Any, now: float, whole: tuple[float | None, int] | None = None) -> bool:
    """Every dated fix in the feed old at once, with at least FROZEN_FEED_ROWS of them. `whole` is the WHOLE feed's
    (newest, count) where the positions are one consumer's share (TransportVicClient.feed_newest); without it, these
    positions are read."""
    newest, count = whole if whole is not None else feed_newest(positions)
    return newest is not None and count >= FROZEN_FEED_ROWS and now - newest > FROZEN_FEED_S


class Timetable(Protocol):
    """What VLineRuns asks of a consumer's timetable. Duck-typed: any object with these will do."""

    # Changes (is another object) whenever the timetable does: the twin index is rebuilt then.
    token: Any

    def __contains__(self, trip_id: object) -> bool: ...

    def twin_candidates(self) -> Iterable[str]: ...       # the trips a twin is looked up among

    def runs_on(self, trip_id: str, start_date: str) -> bool: ...

    def stop_rows(self, trip_id: str) -> list: ...        # [(seq, stop_id, arrival s or None, departure s or None)]


@dataclass
class Run:
    trip_id: str
    start: str
    number: str
    route_id: str
    lat: float | None = None        # the last accepted fix
    lon: float | None = None
    when: float | None = None
    observed: Any = None
    rows: list = field(default_factory=list)
    delays: dict = field(default_factory=dict)
    skipped: set = field(default_factory=set)
    gone_since: float | None = None  # since when good answers have not carried it
    cand: list = field(default_factory=list)  # [(lat, lon, time)] refused in a row
    table_id: str | None = None      # the timetable's trip: trip_id, or its twin (VLineRuns.table_id)


@dataclass(frozen=True)
class Report:
    """One run to draw this poll: its key (identity), its state, and whether its row is gone or the feed frozen."""

    key: str
    run: Run
    held: bool


_UNSET = object()


class VLineRuns:
    """Per consumer and config entry: each running trip's last accepted fix, its timetable rows and its last delays.

    `origin`: start_date -> the service day's origin epoch (Origins() in Melbourne when None)."""

    def __init__(self, origin: Callable[[str], float | None] | None = None) -> None:
        self.runs: dict[str, Run] = {}
        self._origin = origin if origin is not None else Origins()
        self._twin_src: Any = _UNSET
        self._twin_idx: dict[tuple[str, str], list[str]] = {}

    def twins(self, timetable: Timetable) -> dict[tuple[str, str], list[str]]:
        """(line prefix, service number) -> the timetable's trip ids, built once per copy."""
        token = timetable.token
        if token is not self._twin_src:
            idx: dict[tuple[str, str], list[str]] = {}
            for trip in timetable.twin_candidates():
                prefix, number = line_prefix(trip), service_number(trip)
                if prefix and number:
                    idx.setdefault((prefix, number), []).append(trip)
            self._twin_src, self._twin_idx = token, idx
        return self._twin_idx

    def table_id(self, trip_id: str, start_date: str, timetable: Timetable) -> str | None:
        """The timetable trip for a live trip: itself when the timetable has it, else the ONE trip with its line prefix
        and service number whose service runs on start_date (the module docstring); None when there is none or more
        than one."""
        if trip_id in timetable:
            return trip_id
        prefix, number = line_prefix(trip_id), service_number(trip_id)
        if not prefix or not number:
            return None
        hits = [t for t in self.twins(timetable).get((prefix, number), ())
                if t in timetable and timetable.runs_on(t, start_date)]
        return hits[0] if len(hits) == 1 else None

    def rows(self, trip_id: str, start_date: str, timetable: Timetable) -> list:
        """[(sequence, stop_id, arrival epoch, departure epoch)] for the timetable trip on this start date."""
        table = timetable.stop_rows(trip_id)
        if not table:
            return []
        origin = self._origin(start_date)
        if origin is None:
            return []
        return [(seq, stop, None if a is None else origin + a, None if d is None else origin + d)
                for seq, stop, a, d in table]

    def run_rows(self, run: Run, timetable: Timetable) -> None:
        """Fill a run's timetable rows (and its timetable trip) while it has none."""
        if run.rows:
            return
        run.table_id = self.table_id(run.trip_id, run.start, timetable)
        run.rows = self.rows(run.table_id, run.start, timetable) if run.table_id else []

    @staticmethod
    def note_update(run: Run, update: Any, answered: bool, now: float) -> None:
        if update is not None:
            run.gone_since = None
            delays, skipped = update_delays(update)
            # An update with no stops says nothing about the delay.
            if delays or skipped:
                run.delays, run.skipped = delays, skipped
        elif answered and run.gone_since is None:
            run.gone_since = now

    @staticmethod
    def accept(run: Run, lat: float, lon: float, stamp: float | None, observed: Any) -> bool:
        """Decision 5. True when the run's fix is now this one or stands unchanged by choice: False only when this row
        was refused."""
        if run.lat is None or run.when is None or stamp is None:
            run.lat, run.lon, run.when, run.observed, run.cand = lat, lon, stamp, observed, []
            return True
        if (lat, lon) == (run.lat, run.lon):
            if stamp > run.when:
                run.when, run.observed = stamp, observed
            run.cand = []
            return True
        gap = stamp - run.when
        if gap <= 0:
            return False
        if metres(run.lat, run.lon, lat, lon) / gap <= MAX_FIX_MS:
            run.lat, run.lon, run.when, run.observed, run.cand = lat, lon, stamp, observed, []
            return True
        cand = run.cand
        if not cand or stamp > cand[-1][2]:
            last = cand[-1] if cand else None
            if last is not None and metres(last[0], last[1], lat, lon) / (stamp - last[2]) <= MAX_FIX_MS:
                cand.append((lat, lon, stamp))
            else:
                run.cand = cand = [(lat, lon, stamp)]
            if stamp - cand[0][2] >= CONFIRM_S:
                run.lat, run.lon, run.when, run.observed, run.cand = lat, lon, stamp, observed, []
                return True
        return False

    @staticmethod
    def ended(run: Run, update: Any, now: float) -> bool:
        """A run with no row: whether it stops being reported."""
        if run.when is None:
            return True
        if run.gone_since is not None and now - run.gone_since >= UPDATES_GONE_S:
            return True
        if update is not None and update.trip.schedule_relationship == CANCELED:
            return True
        forecast = terminal_forecast(run.rows, run.delays)
        return forecast is None or forecast < now

    def update(self, positions: Any, updates: Any, now: float, timetable: Timetable,
               whole: tuple[float | None, int] | None = None) -> tuple[list[Report], dict[str, int]]:
        """One poll: the consumer's two FeedMessages -> (reports, skipped counts by reason). `positions` must not be
        None (a consumer checks that the positions arrived; an EMPTY feed is not an outage: the runs are reported on).
        `updates` is None when that file failed: each run keeps its last delays. `whole`: feed_frozen. Blocking on the
        first run of a date (the zone file): run in the executor."""
        answered = updates is not None
        reports: list[Report] = []
        skipped: dict[str, int] = {}

        def skip(reason: str) -> None:
            skipped[reason] = skipped.get(reason, 0) + 1

        by_run: dict[tuple[str, str], Any] = {}
        for ent in getattr(updates, "entity", ()) or ():
            if ent.HasField("trip_update"):
                trip = ent.trip_update.trip
                by_run.setdefault((trip.trip_id.strip(), trip.start_date.strip()), ent.trip_update)

        frozen = feed_frozen(positions, now, whole)
        if frozen:
            skip("feed_frozen")
        seen: set[str] = set()
        for ent in positions.entity:
            if not ent.HasField("vehicle"):
                continue
            v = ent.vehicle
            trip_id = v.trip.trip_id.strip()
            start = v.trip.start_date.strip()
            number = service_number(trip_id)
            if not number:
                skip("no_number")
                continue
            key = identity(number, start)
            if key in seen:
                skip("duplicate")
                continue
            pos = position_of(v)
            if pos is None:
                # Not `seen`: a run already known goes on below.
                skip("no_position")
                continue
            when = vehicle_time(v)
            stamp = when.timestamp() if when is not None else None
            age = None if stamp is None else now - stamp
            run = self.runs.get(key)
            if run is None and age is not None and age > MAX_FIRST_AGE_S:
                skip("stale_first_sight")
                continue
            if run is None:
                run = Run(trip_id, start, number, v.trip.route_id.strip())
            self.run_rows(run, timetable)
            self.note_update(run, by_run.get((trip_id, start)), answered, now)
            forecast = terminal_forecast(run.rows, run.delays)
            if forecast is not None and forecast < now and age is not None and age > FINISHED_AGE_S:
                self.runs.pop(key, None)
                skip("finished")
                continue
            if not self.accept(run, pos[0], pos[1], stamp, when):
                skip("fix_refused")
            self.runs[key] = run
            seen.add(key)
            reports.append(Report(key, run, frozen))

        for key, run in list(self.runs.items()):
            if key in seen:
                continue
            update = by_run.get((run.trip_id, run.start))
            self.note_update(run, update, answered, now)
            self.run_rows(run, timetable)
            if self.ended(run, update, now):
                del self.runs[key]
                skip("ended")
                continue
            skip("held")
            reports.append(Report(key, run, True))
        return reports, skipped


# --------------------------------------------------------------------------------------------------------------------
# THE FEED DEAD: THE TIMETABLE INSTEAD (backlog 418).
#
# On 30 December 2026 the feed stopped at 02:37 Melbourne time and went on answering HTTP 200: one frozen row, and trip
# updates with nothing in them. Both consumers drew no train and said nothing. Design and measurements:
# 35_Dependencies/ours/saw-amtraker-client/DESIGN_vline_timetable_fallback_20261229.md (bin\vlfb_measure.txt).
#
# DEAD (FeedWatch): the newest fix in the WHOLE feed over DEAD_FEED_S old while DEAD_FEED_TRAINS or more of the
# consumer's own trains should be out. MEASURED on capture round 1 (67.6 hours, no outage): 10 and 15 minutes fired at
# both midnight freezes, 20 minutes with one or two trains expected fired once at 02:19, 20 minutes with three never.
# On 30 December it would have fired at 04:44 (commuter) and 06:27 (intercity). A failed read runs on the same clock; a
# refused key never comes here (the consumer asks for a new one). BACK: the newest fix under FROZEN_FEED_S old on
# LIVE_AGAIN_POLLS polls running.
#
# THIN (backlog 424): on 1 January 2027 the feed answered all day with a fresh clock and 3 of 33 trains, and three live
# trains are enough for it not to be dead. So also: of the trains of today's service day that should be out, less those the
# trip updates cancel, under THIN_SHARE have a fix under THIN_FIX_S old, for THIN_FEED_S. OVER at THIN_OVER_SHARE on
# LIVE_AGAIN_POLLS polls running. The live trains stay live and only the missing ones are the timetable's. MEASURED on
# capture round 1 (bin\vthin_measure2.txt): that share is never under 0.67, and without leaving the cancelled out it falls
# to a third (long distance, 19 October 22:32). Yesterday's service day is left out because its running trains leave the
# feed at 00:15 every night. The trip updates list every running train whether or not it has a position, with no delay
# for one without: a delay of 0 all along says nothing, and is neither published nor used.
#
# THE TRAINS (TimetableFallback): every trip the timetable has out now, placed by saw_livetrack.timetable. Off by p50
# 2.0 km, p90 8.8 (commuter) and 2.8 and 19.4 (long) on the capture, ahead of the real train on four fixes in five: so a
# train that was out when the feed died keeps its last known lag (p90 9.8 km becomes 5.5, 21.8 becomes 7.8, half an hour
# on). That lag PLACES it and is never published as a delay; only a live trip update's is. Identity is the live train's
# own, "<number>-<day>": 1,205 of them in three days' timetable, none twice.
#
# ! A timetable knows nothing of cancellations, and one consumer's file may hold the other's trips (Intercity Rail
# distills the whole folder): only this consumer's own routes are placed.
DEAD_FEED_S = 1200.0
DEAD_FEED_TRAINS = 3
# A train counts as expected from this long after it left until this long before it arrives.
EXPECTED_AFTER_S = 600.0
EXPECTED_BEFORE_S = 300.0
LIVE_AGAIN_POLLS = 2
THIN_SHARE = 1 / 3
THIN_OVER_SHARE = 0.5
THIN_FEED_S = 600.0
THIN_FIX_S = 300.0
# After the feed is back, a train with no live row stays on its timetable this long.
AFTER_FEED_S = 600.0
# Drawn at its origin from this long before it leaves, at its last stop this long after it arrives.
PRE_DEPARTURE_S = 300.0
ARRIVED_S = 120.0
# A last known lag is kept this long: no V/Line run lasts longer.
LAG_KEEP_S = 12 * 3600.0


class FeedWatch:
    """Whether the feed is dead or thin, never both. One per consumer and config entry; step() once a poll, good answer
    or not."""

    def __init__(self) -> None:
        self.dead = False
        self.thin = False
        self.newest: float | None = None      # the newest fix ever seen in the feed
        self.back_at: float | None = None     # when it last came back
        self._since: float | None = None      # the first poll: the clock while no fix has been seen
        self._fresh = 0
        self._low_since: float | None = None  # since when too few trains have a fix
        self._enough = 0

    @property
    def silent_since(self) -> float | None:
        """The newest fix ever seen, or the first poll while there has been none."""
        return self.newest if self.newest is not None else self._since

    def _thin(self, out: int, live: int, now: float) -> str | None:
        if self.thin:
            # With too few trains out to judge by, it stays as it is.
            if out >= DEAD_FEED_TRAINS:
                self._enough = self._enough + 1 if live >= THIN_OVER_SHARE * out else 0
            if self._enough < LIVE_AGAIN_POLLS:
                return None
            self.thin, self._low_since, self.back_at = False, None, now
            return "back"
        if out < DEAD_FEED_TRAINS or live >= THIN_SHARE * out:
            self._low_since = None
            return None
        if self._low_since is None:
            self._low_since = now
        if now - self._low_since < THIN_FEED_S:
            return None
        self.thin, self._enough, self.back_at = True, 0, None
        return "thin"

    def step(self, newest: float | None, expected: int, now: float, seen: tuple[int, int] | None = None) -> str | None:
        """`newest`: the whole feed's newest fix this poll, None for a failed read or a feed with no dated row.
        `seen`: (trains that should have a live fix, those that have one), None for a failed read.
        "dead", "thin" or "back" on the poll where that changes, else None."""
        if self._since is None:
            self._since = now
        if newest is not None:
            self.newest = newest if self.newest is None else max(self.newest, newest)
        if self.dead:
            self._fresh = self._fresh + 1 if newest is not None and now - newest <= FROZEN_FEED_S else 0
            if self._fresh < LIVE_AGAIN_POLLS:
                return None
            self.dead, self._fresh, self.back_at, self._low_since = False, 0, now, None
            if seen is not None:
                # Back with a few trains only: the clock starts here, so the rest stay drawn (AFTER_FEED_S).
                self._thin(*seen, now)
            return "back"
        if now - self.silent_since > DEAD_FEED_S and expected >= DEAD_FEED_TRAINS:
            self.dead, self.thin, self._fresh, self.back_at = True, False, 0, None
            return "dead"
        return None if seen is None else self._thin(*seen, now)


@dataclass(frozen=True)
class Scheduled:
    """One train placed by its timetable. The names saw_livetrack's other timetable runs have (transperth.Run), so a
    consumer's code for those reads this too: key, code (the route's), trip_id (the timetable's), delay, times
    (timetable.call_times' rows, already moved by the lag), index and state (timetable.place)."""

    key: str
    trip_id: str
    start: str
    number: str
    code: str
    delay: int | None        # seconds, at the next stop, from a LIVE trip update only
    times: list
    index: int
    state: str


@dataclass(frozen=True)
class Drawn:
    """One poll: what to draw. `reports` are the live trains, `scheduled` the timetable's; no key is in both."""

    reports: list[Report]
    scheduled: list[Scheduled]
    event: str | None        # "dead", "thin" or "back" on the poll where the feed changed
    dead: bool
    switched: frozenset      # keys drawn on the last poll too, but from the other source
    thin: bool = False


def stop_lags(rows: list, delays: Mapping[int, int]) -> list[int]:
    """Each row's delay: its own, else the last known before it, else the first known after it; 0 with none."""
    out: list[int | None] = []
    last = None
    for seq, *_ in rows:
        last = delays.get(seq, last)
        out.append(last)
    first = next((d for d in out if d is not None), 0)
    return [first if d is None else d for d in out]


def lagged_times(rows: list, lags: list[int], skipped: Iterable[int] = ()) -> list:
    """timetable.call_times' rows for a trip's own (seq, stop, arrival, departure) epochs, each moved by its lag, a
    skipped stop left out, and no call before the one ahead of it (a train that makes up time between two updates)."""
    skip = set(skipped)
    calls = []
    floor = None
    for (seq, stop, arr, dep), lag in zip(rows, lags):
        if seq in skip or (arr is None and dep is None):
            continue
        a = None if arr is None else arr + lag
        d = None if dep is None else dep + lag
        if floor is not None:
            a = None if a is None else max(a, floor)
            d = None if d is None else max(d, floor)
        floor = d if d is not None else a
        calls.append({"stop": stop, "seq": seq, "aimed_arrival": a, "aimed_departure": d})
    return call_times(calls)


class TimetableFallback:
    """Per consumer and config entry. step() once a poll, after VLineRuns.update, or in its place when the read failed.

    `consumer`: transport_vic.COMMUTER or INTERCITY, whose routes alone are placed."""

    def __init__(self, consumer: str, origin: Callable[[str], float | None] | None = None) -> None:
        if consumer not in (COMMUTER, INTERCITY):
            raise ValueError("not a V/Line consumer: %r" % (consumer,))
        self.consumer = consumer
        self.watch = FeedWatch()
        self.expected = 0                     # this consumer's trains the timetable has under way
        self.seen = (0, 0)                    # (today's, less the cancelled; those with a live fix)
        self.skipped: dict[str, int] = {}
        self._origin = origin if origin is not None else Origins()
        self._token: Any = _UNSET
        self._days: dict[str, list[tuple[float, float, str]]] = {}
        self._lags: dict[str, tuple[int, float]] = {}
        # Live since the feed came back: never the timetable's again; and while it is thin, not drawn again once in.
        self._seen_live: set[str] = set()
        self._last: dict[str, bool] = {}      # key -> whether the last poll drew it from the timetable

    def _day(self, timetable: Timetable, start: str) -> list[tuple[float, float, str]]:
        """[(first departure, last arrival, trip)] of this consumer's trips on a service day, read once per copy."""
        if timetable.token is not self._token:
            self._token = timetable.token
            self._days.clear()
        got = self._days.get(start)
        if got is None:
            origin = self._origin(start)
            got = []
            for trip in (timetable.twin_candidates() if origin is not None else ()):
                if (service_number(trip) is None or vline_consumer_of(None, trip) != self.consumer
                        or not timetable.runs_on(trip, start)):
                    continue
                times = [t for _, _, a, d in timetable.stop_rows(trip) for t in (a, d) if t is not None]
                if len(times) >= 2:
                    got.append((origin + min(times), origin + max(times), trip))
            if len(self._days) > 4:
                self._days.clear()
            self._days[start] = got
        return got

    @staticmethod
    def _service_days(now: float) -> list[str]:
        """Yesterday's service day (its trips run past midnight) and today's, in Melbourne."""
        from zoneinfo import ZoneInfo
        today = dt.datetime.fromtimestamp(now, ZoneInfo(TIME_ZONE)).date()
        return [(today - dt.timedelta(days=1)).strftime("%Y%m%d"), today.strftime("%Y%m%d")]

    def _expected(self, timetable: Timetable, now: float) -> int:
        return sum(1 for day in self._service_days(now) for first, last, _ in self._day(timetable, day)
                   if first + EXPECTED_AFTER_S <= now <= last - EXPECTED_BEFORE_S)

    @staticmethod
    def _updates(updates: Any) -> dict[str, Any]:
        """identity -> its trip update."""
        out: dict[str, Any] = {}
        for ent in getattr(updates, "entity", ()) or ():
            if ent.HasField("trip_update"):
                trip = ent.trip_update.trip
                number = service_number(trip.trip_id.strip())
                if number:
                    out.setdefault(identity(number, trip.start_date), ent.trip_update)
        return out

    def _seen(self, timetable: Timetable, reports: list[Report], live: Mapping[str, Any], now: float) -> tuple[int, int]:
        """(today's trains that should have a fix, those with one): FeedWatch's `seen`."""
        today = self._service_days(now)[1]
        out = {identity(service_number(trip) or "", today) for first, last, trip in self._day(timetable, today)
               if first + EXPECTED_AFTER_S <= now <= last - EXPECTED_BEFORE_S}
        out = {k for k in out if k not in live or live[k].trip.schedule_relationship != CANCELED}
        return len(out), sum(1 for r in reports if r.key in out and self._fresh(r, now, THIN_FIX_S))

    @staticmethod
    def _fresh(report: Report, now: float, age: float) -> bool:
        return report.run.when is not None and now - report.run.when <= age

    def _remember(self, reports: list[Report], now: float) -> None:
        """Each live train's lag at its next stop, for when the feed dies."""
        for rep in reports:
            run = rep.run
            if run.delays and run.when is not None:
                nxt = next_stop(run.rows, run.delays, run.skipped, run.when)
                if nxt is not None:
                    self._lags[rep.key] = (int(nxt[2]), run.when)
        for key in [k for k, (_, t) in self._lags.items() if now - t > LAG_KEEP_S]:
            del self._lags[key]

    def _place(self, timetable: Timetable, live: Mapping[str, Any], now: float, taken: set[str],
               arrived: Iterable[str] = ()) -> list[Scheduled]:
        """`live`: _updates. `taken`: keys not to draw. `arrived`: keys not to draw at their last stop."""
        out: list[Scheduled] = []

        def skip(reason: str) -> None:
            self.skipped[reason] = self.skipped.get(reason, 0) + 1

        # The furthest a known lag moves a trip past its scheduled end.
        slack = max([0] + [lag for lag, _ in self._lags.values()])
        for day in self._service_days(now):
            origin = self._origin(day)
            for first, last, trip in self._day(timetable, day):
                number = service_number(trip)
                key = identity(number, day)
                update = live.get(key)
                if key in taken or (update is None
                                    and not first - PRE_DEPARTURE_S <= now <= last + ARRIVED_S + slack):
                    continue
                if update is not None and update.trip.schedule_relationship == CANCELED:
                    skip("cancelled")
                    continue
                rows = [(seq, stop, None if a is None else origin + a, None if d is None else origin + d)
                        for seq, stop, a, d in timetable.stop_rows(trip)]
                delays, missed = update_delays(update) if update is not None else ({}, set())
                if not any(delays.values()):
                    delays = {}
                lags = stop_lags(rows, delays) if delays else [self._lags.get(key, (0, 0.0))[0]] * len(rows)
                times = lagged_times(rows, lags, missed)
                where = place(times, now, PRE_DEPARTURE_S, ARRIVED_S) if len(times) >= 2 else None
                if where is None:
                    continue
                state, i = where
                if i == len(times) - 1 and key in arrived:
                    continue
                delay = None
                if delays:
                    at = {row[0]: lag for row, lag in zip(rows, lags)}
                    delay = int(at[times[min(i + 1, len(times) - 1)][0]["seq"]])
                taken.add(key)
                out.append(Scheduled(key, trip, day, number, trip_code(trip) or "", delay, times, i, state))
        return out

    def step(self, reports: list[Report] | None, updates: Any, newest: float | None, now: float,
             timetable: Timetable) -> Drawn:
        """`reports`: VLineRuns.update's this poll, None when the read failed. `updates`: this consumer's trip updates or
        None. `newest`: the WHOLE feed's newest fix (TransportVicClient.feed_newest), None when the read failed. Blocking
        on the first poll of a service day: run it in the executor."""
        self.skipped = {}
        failed = reports is None
        reports = list(reports or ())
        live = self._updates(updates)
        self.expected = self._expected(timetable, now)
        if not failed:
            self.seen = self._seen(timetable, reports, live, now)
        event = self.watch.step(newest, self.expected, now, None if failed else self.seen)
        dead, thin = self.watch.dead, self.watch.thin
        if failed and not dead:
            # The consumer rides it out on its last answer: nothing was drawn, so nothing has switched.
            return Drawn([], [], event, False, frozenset(), thin)
        if event == "back":
            self._seen_live.clear()
        if dead or thin:
            # Only a row with a fresh fix is a live train now.
            reports = [r for r in reports if self._fresh(r, now, FROZEN_FEED_S if dead else THIN_FIX_S)]
        self._remember(reports, now)
        keys = {r.key for r in reports}
        back = self.watch.back_at
        after = not dead and back is not None and now - back <= AFTER_FEED_S
        if after or thin:
            self._seen_live |= keys
        scheduled = self._place(timetable, live, now, keys | (self._seen_live if after else set()),
                                self._seen_live if thin else ()) if dead or thin or after else []
        drawn = {**dict.fromkeys(keys, False), **{s.key: True for s in scheduled}}
        switched = frozenset(k for k, t in drawn.items() if self._last.get(k, t) != t)
        self._last = drawn
        return Drawn(reports, scheduled, event, dead, switched, thin)

    def stats(self) -> dict[str, Any]:
        """For a diagnostic."""
        return {"feed_dead": self.watch.dead, "feed_thin": self.watch.thin, "newest_fix": self.watch.newest,
                "expected": self.expected, "seen": list(self.seen),
                "from_timetable": sum(self._last.values()), "lags_known": len(self._lags),
                "skipped": dict(self.skipped)}


def melbourne_time(epoch: float) -> str:
    """'2026-12-30 02:36', for a notice: the same in every language."""
    from zoneinfo import ZoneInfo
    return dt.datetime.fromtimestamp(epoch, ZoneInfo(TIME_ZONE)).strftime("%Y-%m-%d %H:%M")


# How a consumer marks a train drawn from the timetable (look A): a word in the delay badge's
# place (06_MAP_CONTRACT.md D4c-status), half strength (D4k, a fade already at its end), and the hover saying why.
TIMETABLE_STATUS = "Timetable"
TIMETABLE_FADE = {"from": "2026-01-01T00:00:00+00:00", "until": "2026-01-01T00:00:00+00:00", "min": 0.5}
TIMETABLE_HOVER = "timetable only, live feed down"
MISSING_HOVER = "timetable only, no live position"


def mark_timetable(rec: dict[str, Any], dead: bool = True) -> None:
    """Put look A on a published record, in place. A train with a live delay shows that instead of the word. `dead`: the
    whole feed is (Drawn.dead), not this train's place in it."""
    hover = TIMETABLE_HOVER if dead else MISSING_HOVER
    if "delay_min" not in rec:
        rec["marker_status"] = TIMETABLE_STATUS
    rec["marker_fade"] = dict(TIMETABLE_FADE)
    name = rec.get("line_name")
    rec["line_name"] = "%s · %s" % (name, hover) if name else hover[0].upper() + hover[1:]
