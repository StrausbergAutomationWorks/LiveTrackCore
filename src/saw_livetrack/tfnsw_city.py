"""Transport for NSW's city transport for Live Track Transit: metro, light rail, ferries and buses.

Sydney Trains' suburban lines are NOT here: saw_livetrack.tfnsw hands them out (consumer `transit`), because that feed
serves three integrations. These feeds serve one, so this client is separate and saw_livetrack.tfnsw is untouched.
Design and measurements: 30_Integrations/Live_Track_Transit/20_Research/DESIGN_SYDNEY_20261228.md. Data: Transport for
NSW, CC BY 4.0. Each user brings their own key, the one saw_livetrack.tfnsw takes. NO homeassistant imports; needs the
`gtfs` extra.

    client = TfnswCityClient(key, modes={METRO, LIGHT_RAIL, FERRY, BUS}, storage_dir=...)
    vehicles = client.snapshot()          # [CityVehicle]; blocking, so in an executor
    client.failed()                       # {feed id: reason} for the feeds that gave nothing

Only the feeds of the chosen modes are asked for. Positions every POSITIONS_TTL_S, trip updates every UPDATES_TTL_S
(buses BUS_UPDATES_TTL_S: 1.37 MB compressed). One feed failing leaves the others.

MEASURED 2026-12-28/29 (one read of every feed; 20 polls of six), and handled here once:
* A BUS'S vehicle.id IS ITS TRIP'S ("43332_225846166_2503_817" ends in the route): 1,950 ids for about 1,600 buses in ten
  minutes. A bus is its LICENCE PLATE, at most one value shared in a read; the fleet number (label) is reused between
  operators, 72 to 77 numbers a read. No plate (0.7% of rows), or a plate twice in one read: vehicle.id.
* A FIX AT 0.0, 0.0, some buses for minutes on end: anything outside New South Wales is dropped.
* A FROZEN FEED ANSWERS 200: ferries/MFF (Manly Fast Ferry) still served 1 July's boats. A feed whose header is over
  FEED_MAX_AGE_S old has failed. MFF itself is not in FEEDS.
* THE POSITION'S OWN CURRENT STOP IS THE NEXT ONE ONLY FOR FERRIES (moving towards it 61 times of 63). On the metro and
  the trams it is the stop just LEFT (metro: moving away from it 123 times of 130); there the next stop is the first
  whose predicted time is still ahead (moving towards it 128 of 130), as it is for the buses, which send none.
* FERRY UPDATES CARRY time 0 with a delay on 15 of 23 boats: the time is the timetable's plus the delay. NEWCASTLE'S
  TRAMS likewise, on every stop still ahead (104 of 192 rows).
* A route missing from the timetable (34 of 1,591 buses, most of them rail replacement) is still drawn: the line is the
  route id's part after the first "_", equal to route_short_name on 5,847 of 5,847 bus routes.
* THE SOUTH EAST AND TABLELANDS BUSES (Queanbeyan's, into Canberra; measured 2026-12-30) put the operator in front of
  the route id twice, "6015_6015_831" where their timetable has "6015_831". Asked for only by an entry whose circle
  reaches them (`near`).
* AN UNSCHEDULED OR ADDED TRIP'S delay is 0 and means nothing: no delay is given for it.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import math
import os
import re
import threading
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import date

from . import sydney_ferries
from ._keyed import (AuthRefused, Backoff, FeedUnavailable, KeyedError, KeyRefused, KeyRing,  # noqa: F401
                     RateLimited, fetch)
from .tfnsw import ATTRIBUTION, DEFAULT_USER, TERMS_URL, TIME_ZONE, service_day_epoch  # noqa: F401

METRO, LIGHT_RAIL, FERRY, BUS = "metro", "light_rail", "ferry", "bus"
MODES = (METRO, LIGHT_RAIL, FERRY, BUS)

_ROOT = "https://api.transport.nsw.gov.au/"


@dataclass(frozen=True)
class Feed:
    id: str
    mode: str
    positions: str
    updates: str
    schedule: str
    # (south, north, west, east): read only when the client's `near` circle reaches it. None: always.
    area: tuple[float, float, float, float] | None = None


def _feed(fid, mode, path, version="v1", schedule=None, area=None):
    return Feed(fid, mode, "%s%s/gtfs/vehiclepos/%s" % (_ROOT, version, path),
                "%s%s/gtfs/realtime/%s" % (_ROOT, version, path),
                "%s%s/gtfs/schedule/%s" % (_ROOT, schedule or version, path), area)


# Every stop of the South East and Tablelands timetable, 2026-12-30.
SOUTH_EAST = (-37.07, -33.71, 147.82, 150.32)

# The metro's timetable is on v2 (v1 still answers, with a month-old file); the Inner West line's is only on v1.
FEEDS = (
    _feed("metro", METRO, "metro", "v2"),
    _feed("lightrail_cbd", LIGHT_RAIL, "lightrail/cbdandsoutheast"),
    _feed("lightrail_innerwest", LIGHT_RAIL, "lightrail/innerwest", "v2", schedule="v1"),
    _feed("lightrail_parramatta", LIGHT_RAIL, "lightrail/parramatta"),
    _feed("lightrail_newcastle", LIGHT_RAIL, "lightrail/newcastle"),
    _feed("ferries", FERRY, "ferries/sydneyferries"),
    _feed("buses", BUS, "buses"),
    _feed("buses_southeast", BUS, "regionbuses/southeasttablelands2", area=SOUTH_EAST),
)

# The timetable's own colours, also Transport for NSW's published chart
# (https://opendata.transport.nsw.gov.au/developers/resources): used until a timetable is loaded, and for a train line
# named by a rail replacement bus.
COLOURS = {
    "T1": "#F99D1C", "T2": "#0098CD", "T3": "#F37021", "T4": "#005AA3", "T5": "#C4258F", "T6": "#7C3E21",
    "T7": "#6F818E", "T8": "#00954C", "T9": "#D11F2F", "M1": "#168388", "L1": "#BE1622", "L2": "#DD1E25",
    "L3": "#781140", "L4": "#BB2043", "NLR": "#EE343F", "F1": "#00774B", "F2": "#144734", "F3": "#648C3C",
    "F4": "#BFD730", "F5": "#286142", "F6": "#00AB51", "F7": "#00B189", "F8": "#55622B", "F9": "#65B32E",
    "F10": "#469B3B",
}
BUS_COLOUR = "#00B5EF"
# The Intercity lines' colours, by the two letters a replacement bus's route ends in ("61CN", "72SC", "10HU").
_REPLACED = {"CN": "#D11F2F", "SC": "#005AA3", "HU": "#833134", "BM": "#F99D1C", "SH": "#00954C"}
_REPLACEMENT = re.compile(r"^\d{1,3}(T[1-9]|CN|SC|HU|BM|SH)$")
_NAMED_LINES = {"IWLR-191": "L1", "NT_NLR": "NLR"}
_FERRY_LINE = re.compile(r"(?:^|-)(F\d{1,2})(?:-|$)")

POSITIONS_TTL_S = 25.0
UPDATES_TTL_S = 55.0
BUS_UPDATES_TTL_S = 115.0
FEED_MAX_AGE_S = 600.0
FIX_MAX_AGE_S = 600.0
MAX_BODY = 32 * 1024 * 1024
# Kept so long after a failed update poll: a delay older than this says nothing about now.
UPDATES_KEEP_S = 300.0
# Feeds that send time 0 for a stop ahead, its delay beside it: their timetable's calls are kept to add it to.
TIMED_BY_DELAY = frozenset({"ferries", "lightrail_newcastle"})
# Between two requests. Transport for NSW allows 5 a second and answers 403 over it, as it does for a bad key.
PACE_S = 0.3
# New South Wales, with a margin (latitude, longitude).
NSW = (-37.6, -28.1, 140.9, 153.7)
DELAY_MAX_S = 3 * 3600

STATIC_CHECK_S = 24 * 3600.0
BUS_STATIC_CHECK_S = 7 * 24 * 3600.0
STATIC_RETRY_S = 3600.0
STATIC_MAX_BYTES = 192 * 1024 * 1024
_CHUNK = 1024 * 1024
# The bus timetable is 100 MB, of which these are under 2: the rest is never kept.
_BUS_FILES = ("routes.txt", "stops.txt")

SCHEDULE_TYPES_WITH_DELAY = frozenset({0, 5})       # SCHEDULED, REPLACEMENT


@dataclass(frozen=True)
class CityVehicle:
    """One vehicle, cleaned. A field the feed does not give is None, never a stand-in."""
    mode: str
    feed: str
    identity: str
    line: str
    line_name: str | None
    colour: str
    route_id: str
    trip_id: str | None
    start_date: str | None
    latitude: float
    longitude: float
    bearing: float | None
    speed_kmh: float | None
    observed_at: int
    fleet_name: str | None          # a ferry's name, a metro set, a bus's fleet number
    mmsi: str | None
    replacement: bool
    school: bool
    occupancy: str | None
    next_stop_id: str | None
    next_stop: str | None
    next_stop_at: int | None
    delay_s: int | None
    text_colour: str | None = None  # the line's text on its colour, where the timetable says one


def line_of(route_id):
    """The line as Sydney writes it (M1, L2, F3, 333), from the route id alone."""
    rid = str(route_id or "").strip()
    if rid in _NAMED_LINES:
        return _NAMED_LINES[rid]
    m = _FERRY_LINE.search(rid)
    if m:
        return m.group(1)
    return rid.split("_", 1)[1] if "_" in rid else rid


def reaches(area, near):
    """Whether the circle `near` (latitude, longitude, metres) reaches the box `area`."""
    if near is None:
        return False
    lat, lon, radius = near
    dy = max(area[0] - lat, 0.0, lat - area[1]) * 111_000.0
    dx = max(area[2] - lon, 0.0, lon - area[3]) * 111_000.0 * math.cos(math.radians(lat))
    return math.hypot(dx, dy) <= radius


def is_replacement(line):
    """A rail replacement bus: a number and the train line it stands in for ("13T4", "61CN")."""
    return bool(_REPLACEMENT.match(line or ""))


def colour_of(line, mode, timetable_colour=None):
    """A replacement bus takes its train line's colour; else the timetable's; else the published chart's."""
    if mode == BUS and is_replacement(line):
        tail = re.sub(r"^\d+", "", line)
        return COLOURS.get(tail) or _REPLACED[tail]
    c = str(timetable_colour or "").strip().lstrip("#")
    if re.fullmatch(r"[0-9A-Fa-f]{6}", c):
        return "#" + c.upper()
    return COLOURS.get(line, BUS_COLOUR if mode == BUS else "#808080")


def download(url, headers, path, timeout, opener=None, max_bytes=None):
    """A large body straight to `path`. Raises FeedUnavailable, never with the headers in the message. Here, not in _keyed:
    on the first start after an update another integration may have _keyed's old copy loaded already."""
    req = urllib.request.Request(url, headers=dict(headers))
    total = 0
    try:
        with (opener or urllib.request.urlopen)(req, timeout=timeout) as resp, open(path, "wb") as out:
            while chunk := resp.read(_CHUNK):
                total += len(chunk)
                if max_bytes is not None and total > max_bytes:
                    raise FeedUnavailable("more than %d bytes from %s" % (max_bytes, url))
                out.write(chunk)
    except KeyedError:
        raise
    except Exception as err:  # noqa: BLE001 - transport of any kind
        raise FeedUnavailable("%s from %s" % (type(err).__name__, url)) from None


def in_nsw(lat, lon):
    return NSW[0] < lat < NSW[1] and NSW[2] < lon < NSW[3]


def _seconds(text):
    """GTFS "HH:MM:SS" (past 24 allowed) to seconds, or None."""
    try:
        h, m, s = (int(x) for x in str(text).strip().split(":"))
    except ValueError:
        return None
    return h * 3600 + m * 60 + s


class Timetable:
    """What this client needs of one feed's timetable: route names and colours, stop names and, for the ferries, the
    scheduled calls."""

    def __init__(self, routes=None, stops=None, calls=None):
        self.routes = routes or {}      # route_id -> (long name, colour, route_type)
        self.stops = stops or {}        # stop_id -> name
        self.calls = calls or {}        # trip_id -> {stop_sequence: (arrival s, departure s)}

    @classmethod
    def read(cls, path, calls=False):
        with zipfile.ZipFile(path) as z:
            def rows(name):
                with z.open(name) as fh:
                    yield from csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8-sig", newline=""))
            routes = {r["route_id"]: ((r.get("route_long_name") or "").strip(), (r.get("route_color") or "").strip(),
                                      (r.get("route_type") or "").strip()) for r in rows("routes.txt")}
            stops = {r["stop_id"]: (r.get("stop_name") or "").strip() for r in rows("stops.txt")}
            kept = {}
            if calls:
                for r in rows("stop_times.txt"):
                    try:
                        seq = int(r["stop_sequence"])
                    except (KeyError, ValueError):
                        continue
                    kept.setdefault(r["trip_id"], {})[seq] = (_seconds(r.get("arrival_time")),
                                                              _seconds(r.get("departure_time")))
        return cls(routes, stops, kept)


def next_call(update, now, sequence=None, stopped=False, calls=None, day_epoch=None):
    """(stop id, epoch or None, delay s or None) of the next stop, or None.

    `sequence` is the position's own current stop, given for FERRIES only (module docstring): that stop, or the one after
    it when the boat is standing there. Without one it is the first stop whose predicted time is still ahead. `calls` and
    `day_epoch` give the timetable's time to an event the feed sends with time 0."""
    for s in update.stop_time_update:
        if s.schedule_relationship == 1:        # SKIPPED
            continue
        if sequence is not None and s.stop_sequence < sequence + (1 if stopped else 0):
            continue
        event = s.arrival if s.HasField("arrival") else s.departure if s.HasField("departure") else None
        if event is None:
            continue
        delay = int(event.delay) if event.HasField("delay") else None
        at = int(event.time) if event.time else None
        if at is None and delay is not None and calls and day_epoch is not None:
            arr, dep = calls.get(s.stop_sequence, (None, None))
            planned = arr if s.HasField("arrival") else dep
            if planned is not None:
                at = int(day_epoch + planned + delay)
        if sequence is None and (at is None or at < now):
            continue
        if delay is not None and abs(delay) > DELAY_MAX_S:
            delay = None
        if update.trip.schedule_relationship not in SCHEDULE_TYPES_WITH_DELAY:
            delay = None
        return (s.stop_id or None), at, delay
    return None


def _decode(raw, headers, url):
    from .gtfs.realtime import decode
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except (OSError, EOFError):
            raise FeedUnavailable("undecodable body from %s" % url) from None
    feed = decode(raw)
    if feed is None:
        raise FeedUnavailable("undecodable body from %s" % url)
    return feed


class TfnswCityClient:
    """Polls the chosen modes' feeds for one config entry. Thread-safe; snapshot() blocks."""

    def __init__(self, key, modes=MODES, storage_dir=None, user=DEFAULT_USER, timeout=30, static_timeout=600,
                 opener=None, clock=None, background=True, sleep=None, near=None):
        # near: (latitude, longitude, metres), where the user looks at buses. It stays here.
        modes = frozenset(modes)
        if not modes or not modes <= set(MODES):
            raise ValueError("unknown or no modes %r" % (sorted(modes),))
        if not user or not str(user).strip():
            raise ValueError("a non-empty User-Agent is required")
        self.feeds = tuple(f for f in FEEDS if f.mode in modes and (f.area is None or reaches(f.area, near)))
        self.user, self.timeout, self.static_timeout = user, timeout, static_timeout
        self.storage_dir = storage_dir
        self._opener, self._clock, self._background = opener, clock or time.time, background
        self._sleep, self._pace_lock, self._next_at = sleep or time.sleep, threading.Lock(), 0.0
        self._ring = KeyRing(self._clock)
        self._ring.add("transit", key)
        self._lock, self._state = threading.RLock(), threading.Lock()
        self._backoff = {}
        self._pos, self._upd, self._failed = {}, {}, {}
        self._tables, self._meta, self._loading, self._retry = {}, {}, set(), {}
        self.fetch_count = 0
        self.dropped = {"outside_nsw": 0, "old_fix": 0, "no_identity": 0}

    # --- the timetables --------------------------------------------------------------------------------------------

    def _paths(self, feed):
        base = os.path.join(self.storage_dir, "saw_tfnsw_" + feed.id)
        return base + ".zip", base + ".json"

    def static_path(self, feed_id):
        """The feed's timetable zip on disk, or None. The buses' holds routes.txt and stops.txt only."""
        feed = next(f for f in FEEDS if f.id == feed_id)
        if self.storage_dir is None:
            return None
        path = self._paths(feed)[0]
        return path if os.path.exists(path) else None

    def static_version(self, feed_id):
        """Changes when the timetable does (its Last-Modified); None before one is loaded."""
        with self._state:
            return (self._meta.get(feed_id) or {}).get("version")

    def _load(self, feed):
        """Read the copy on disk once."""
        with self._state:
            if feed.id in self._tables:
                return
            self._tables[feed.id] = Timetable()
        zp, mp = self._paths(feed)
        try:
            with open(mp, encoding="utf-8") as fh:
                meta = json.load(fh)
            table = Timetable.read(zp, calls=feed.id in TIMED_BY_DELAY)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            return
        with self._state:
            self._tables[feed.id], self._meta[feed.id] = table, meta

    def _due(self, feed, now):
        every = BUS_STATIC_CHECK_S if feed.mode == BUS else STATIC_CHECK_S
        at = (self._meta.get(feed.id) or {}).get("checked_at")
        return (at is None or now - at >= every) and now >= self._retry.get(feed.id, 0.0)

    def refresh_static(self, feed_id, force=False):
        """Check one timetable, and download it if it changed, on THIS thread. Never raises. True when it changed."""
        feed = next(f for f in FEEDS if f.id == feed_id)
        if self.storage_dir is None:
            return False
        self._load(feed)
        now = self._clock()
        with self._state:
            if feed.id in self._loading or not (force or self._due(feed, now)):
                return False
            self._loading.add(feed.id)
            self._retry[feed.id] = now + STATIC_RETRY_S
        try:
            return self._refresh(feed, now)
        except Exception:  # noqa: BLE001 - keep the last copy; the positions do not need it
            return False
        finally:
            with self._state:
                self._loading.discard(feed.id)

    def _refresh(self, feed, now):
        headers = self._headers()
        self._pace()
        _, got = fetch(feed.schedule, headers, self.timeout, self._opener, method="HEAD")
        version = got.get("Last-Modified") or None
        zp, mp = self._paths(feed)
        with self._state:
            current = (self._meta.get(feed.id) or {}).get("version")
        changed = not (version is not None and version == current and os.path.exists(zp))
        table = None
        if changed:
            self._pace()
            tmp = zp + ".tmp"
            try:
                self._download(feed.schedule, headers, tmp)
                if feed.mode == BUS:
                    self._cut(tmp, tmp + "2")
                    os.replace(tmp + "2", tmp)
                table = Timetable.read(tmp, calls=feed.id in TIMED_BY_DELAY)
                os.replace(tmp, zp)
            finally:
                for p in (tmp, tmp + "2"):
                    if os.path.exists(p):
                        os.remove(p)
        meta = {"version": version, "checked_at": now}
        with open(mp + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(meta, fh)
        os.replace(mp + ".tmp", mp)
        with self._state:
            self._meta[feed.id] = meta
            if table is not None:
                self._tables[feed.id] = table
        return changed

    @staticmethod
    def _cut(src, dst):
        with zipfile.ZipFile(src) as z, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as out:
            for name in _BUS_FILES:
                out.writestr(name, z.read(name))

    def _download(self, url, headers, tmp):
        download(url, headers, tmp, self.static_timeout, self._opener, STATIC_MAX_BYTES)

    def _ensure_static(self, now):
        if self.storage_dir is None:
            return
        for feed in self.feeds:
            self._load(feed)
            with self._state:
                due = self._due(feed, now) and feed.id not in self._loading
            if not due:
                continue
            if self._background:
                threading.Thread(target=self.refresh_static, args=(feed.id,), daemon=True,
                                 name="saw_tfnsw_timetable_" + feed.id).start()
            else:
                self.refresh_static(feed.id)

    # --- the feeds ------------------------------------------------------------------------------------------------

    def _headers(self):
        return {"User-Agent": self.user, "Authorization": "apikey " + self._ring.active()}

    def _pace(self):
        """Before every request: waits its turn, PACE_S after the one before it on any thread."""
        with self._pace_lock:
            now = self._clock()
            wait = min(max(0.0, self._next_at - now), 60.0)
            self._next_at = now + wait + PACE_S
            self.fetch_count += 1
        if wait:
            self._sleep(wait)

    def _get(self, url, now):
        back = self._backoff.setdefault(url, Backoff(self._clock))
        back.check(url)
        headers = self._headers()
        self._pace()
        try:
            raw, got = fetch(url, {**headers, "Accept-Encoding": "gzip"}, self.timeout, self._opener,
                             max_bytes=MAX_BODY)
        except RateLimited as err:
            back.hit(err)
            raise
        feed = _decode(raw, got, url)
        if now - feed.header.timestamp > FEED_MAX_AGE_S:
            raise FeedUnavailable("a feed %d s old from %s" % (now - feed.header.timestamp, url))
        return feed

    def _poll(self, feed, now):
        """Keeps self._pos and self._upd fresh for one feed. Returns True when the positions request was REFUSED."""
        refused = False
        got = self._pos.get(feed.id)
        if got is None or now - got[0] >= POSITIONS_TTL_S:
            try:
                self._pos[feed.id] = (now, self._get(feed.positions, now))
                self._failed.pop(feed.id, None)
                self._ring.ok()
            except AuthRefused:
                raise
            except KeyedError as err:
                refused = isinstance(err, KeyRefused)
                self._failed[feed.id] = str(err)
                if got is not None and now - got[0] > FIX_MAX_AGE_S:
                    self._pos.pop(feed.id, None)
        ttl = BUS_UPDATES_TTL_S if feed.mode == BUS else UPDATES_TTL_S
        got = self._upd.get(feed.id)
        if feed.id in self._pos and (got is None or now - got[1] >= ttl):
            try:
                self._upd[feed.id] = (now, now, self._index(self._get(feed.updates, now)))
            except AuthRefused:
                raise
            except KeyedError:
                old = got[2] if got is not None and now - got[0] <= UPDATES_KEEP_S else {}
                self._upd[feed.id] = (got[0] if got is not None else 0.0, now, old)
        return refused

    @staticmethod
    def _index(feed):
        out = {}
        for e in feed.entity:
            if e.HasField("trip_update") and e.trip_update.trip.trip_id:
                t = e.trip_update.trip
                out[(t.trip_id, t.start_date)] = e.trip_update
        return out

    def snapshot(self):
        """Every vehicle of the chosen modes, now. Raises AuthRefused once the key has been refused on every feed for
        ten minutes, FeedUnavailable when no feed has anything to give."""
        with self._lock:
            now = self._clock()
            refused = [self._poll(f, now) for f in self.feeds]
            if refused and all(refused) and self._ring.refused(self._ring.active()):
                self._ring.active()         # raises AuthRefused: that was the only key
            self._ensure_static(now)
            if not self._pos:
                raise FeedUnavailable("; ".join(sorted(self._failed.values())) or "no feed answered")
            out = []
            for feed in self.feeds:
                if feed.id in self._pos:
                    out.extend(self._vehicles(feed, now))
            return out

    def failed(self):
        with self._lock:
            return dict(self._failed)

    def _vehicles(self, feed, now):
        rows = [e.vehicle for e in self._pos[feed.id][1].entity if e.HasField("vehicle")]
        updates = (self._upd.get(feed.id) or (0, 0, {}))[2]
        with self._state:
            table = self._tables.get(feed.id) or Timetable()
        plates = {}
        if feed.mode == BUS:
            for v in rows:
                p = v.vehicle.license_plate.strip().upper()
                plates[p] = plates.get(p, 0) + 1
        for v in rows:
            if not v.HasField("position"):
                continue
            lat, lon = v.position.latitude, v.position.longitude
            if not in_nsw(lat, lon):
                self.dropped["outside_nsw"] += 1
                continue
            if not v.timestamp or now - v.timestamp > FIX_MAX_AGE_S:
                self.dropped["old_fix"] += 1
                continue
            ident = v.vehicle.id.strip()
            if feed.mode == BUS:
                p = v.vehicle.license_plate.strip().upper()
                if p and plates[p] == 1:
                    ident = p
            if not ident:
                self.dropped["no_identity"] += 1
                continue
            yield self._vehicle(feed, v, ident, lat, lon, updates, table, now)

    def _vehicle(self, feed, v, ident, lat, lon, updates, table, now):
        rid = v.trip.route_id.strip()
        if feed.id == "buses_southeast":
            rid = rid.split("_", 1)[-1]
        line = line_of(rid)
        name, colour, rtype = table.routes.get(rid, ("", "", ""))
        stop = at = delay = None
        u = updates.get((v.trip.trip_id, v.trip.start_date)) if v.trip.trip_id else None
        if u is not None:
            seq = v.current_stop_sequence if feed.mode == FERRY and v.HasField("current_stop_sequence") else None
            got = next_call(u, now, seq, v.HasField("current_status") and v.current_status == 1,
                            table.calls.get(v.trip.trip_id), _day_epoch(v.trip.start_date))
            if got is not None:
                stop, at, delay = got
        fleet = (v.vehicle.id if feed.mode in (FERRY, METRO) else v.vehicle.label).strip() or None
        return CityVehicle(
            mode=feed.mode, feed=feed.id, identity=ident, line=line, line_name=name or None,
            colour=colour_of(line, feed.mode, colour), route_id=rid, trip_id=v.trip.trip_id or None,
            start_date=v.trip.start_date or None, latitude=lat, longitude=lon,
            bearing=round(v.position.bearing, 1) % 360 if v.position.HasField("bearing") else None,
            speed_kmh=round(v.position.speed * 3.6, 1) if v.position.HasField("speed") else None,
            observed_at=int(v.timestamp), fleet_name=fleet,
            mmsi=sydney_ferries.mmsi_of(v.vehicle.id) if feed.mode == FERRY else None,
            replacement=feed.mode == BUS and (is_replacement(line) or rtype == "714"),
            school=rtype == "712",
            occupancy=_occupancy(v), next_stop_id=stop, next_stop=table.stops.get(stop) if stop else None,
            next_stop_at=at, delay_s=delay)


def _day_epoch(start_date):
    try:
        return service_day_epoch(date(int(start_date[:4]), int(start_date[4:6]), int(start_date[6:8])))
    except (TypeError, ValueError):
        return None


def _occupancy(v):
    """GTFS-Realtime's word, lower case; None when unset or NO_DATA_AVAILABLE."""
    if not v.HasField("occupancy_status"):
        return None
    word = type(v).OccupancyStatus.Name(v.occupancy_status).lower()
    return None if word == "no_data_available" else word
