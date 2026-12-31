"""Transport Victoria's trams and buses for Live Track Transit: Melbourne's, and the buses of Victoria's towns.

Design and measurements: 30_Integrations/Live_Track_Transit/20_Research/DESIGN_MELBOURNE_20261230.md. Data: Transport
Victoria, CC BY 4.0. Each user brings their own key, the one V/Line's users have. NO homeassistant imports; needs the
`gtfs` extra.

    client = VictoriaClient(key, modes={LIGHT_RAIL, BUS}, storage_dir=...)
    trams = client.snapshot(LIGHT_RAIL)     # [tfnsw_city.CityVehicle]; blocking, so in an executor

NOTHING HERE IS SHARED WITH saw_livetrack.transport_vic's CLIENT but the way to fetch one folder of the timetable: V/Line's
feeds and folder are other feeds and another folder, so there is no request two integrations would both make. The metro is
not read yet: its feed was down when the others were measured.

MEASURED 2026-12-31 (24 reads over 12 minutes; the timetable of 25 December), and handled here once:
* ONE BUS IS ON SEVERAL ROWS: a finished trip's row stays, frozen, for up to 13 minutes after the bus has begun its next.
  The bus is the newest fix; on a tie, the trip that started last (876 of 887 ties, 3,989 of 3,992 others).
* A BUS'S TRIP ID IS SOMETIMES NOT THE TIMETABLE'S: 178 trips were written another way. The timetable's id may be inside a
  longer one, which then has no route; else the trip with the same operator, route and start running that day is the one
  (161 of 161 that could be checked against the stops the feed names).
* AN UPDATE LISTS ONLY THE STOPS WHERE THE DELAY CHANGES, often the terminus alone: "the first predicted time ahead" named
  the next stop of a tram in 4% of answers. So a vehicle's lateness is its own: where it was at its fix, against when the
  timetable has it there. The next stop is the first ahead of it that this lateness has not brought it to yet.
  The buses' updates (0.6 MB compressed) are not read at all; the trams' say which stops a tram will skip.
* A TRAM HAS NO BEARING, and its fix is 105 s old when read.
* THE TIMETABLE is 505 and 864 MB of stop_times unpacked. It is cut once per edition to the trips of the coming days, a
  line at a time, into an SQLite file: trips share their stops and their running times.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import math
import os
import pathlib
import re
import shutil
import sqlite3
import threading
import time
import zipfile
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from ._keyed import AuthRefused, Backoff, FeedUnavailable, KeyedError, KeyRefused, KeyRing, RateLimited, fetch
from .tfnsw_city import BUS, LIGHT_RAIL, CityVehicle, _decode
from .timetable import service_base
from .transport_vic import (ATTRIBUTION, CKAN_URL, DEFAULT_USER, REALTIME_BASE, TERMS_URL, TIME_ZONE,  # noqa: F401
                            TransportVicClient, parse_central_directory, parse_package)

MODES = (LIGHT_RAIL, BUS)
# CityVehicle.feed, the timetable's folder, and the path of the realtime feeds.
FEEDS = {LIGHT_RAIL: "tram", BUS: "bus"}
FOLDERS = {LIGHT_RAIL: "3", BUS: "4"}
KEY_URL = "https://opendata.transport.vic.gov.au/"


def positions_url(mode):
    return REALTIME_BASE + FEEDS[mode] + "/vehicle-positions"


# The trams' only (module docstring).
UPDATES_URL = REALTIME_BASE + "tram/trip-updates"

# Until the timetable is here: the timetable's own orange for every bus, and a stand-in for the trams, each of whose
# routes has its own colour.
COLOURS = {BUS: "#FF8200", LIGHT_RAIL: "#5B6770"}

POSITIONS_TTL_S = 25.0
UPDATES_TTL_S = 55.0
UPDATES_KEEP_S = 300.0
FEED_MAX_AGE_S = 600.0
FIX_MAX_AGE_S = 600.0
MAX_BODY = 32 * 1024 * 1024
# Farther from its time than this a vehicle is more likely on another trip than on this one (INFERRED: 34 of 24,315
# answers, one bus two hours "late"): no next stop and no lateness.
LATE_MAX_S = 3600
# Victoria, with a margin (latitude, longitude).
VICTORIA = (-39.3, -33.9, 140.8, 150.2)

# The portal says weekly: asked daily, fetched when the edition changed or the days kept are running out.
STATIC_CHECK_S = 24 * 3600.0
STATIC_EARLY_S = 6 * 3600.0
STATIC_RETRY_S = 3600.0
RECUT_S = 6 * 24 * 3600.0
# Yesterday (its trips run past midnight) and the days ahead.
KEEP_DAYS = 10
KNOWN_MIN_TRIPS = 5
KNOWN_MIN_SHARE = 0.5
_TABLE_VERSION = 1
_TAIL = 65536
_WHOLE = ("agency.txt", "feed_info.txt", "calendar.txt", "calendar_dates.txt", "stops.txt")

# Where a vehicle's way passes one place twice, the pass this much farther off still counts.
SAME_PLACE_M = 100.0
# Farther from the straight way between its stops than this, or than half the way to the next, it is not on its trip.
OFF_WAY_M = 400.0
AT_STOP_M = 25.0
_M_PER_DEG = 111194.93

_LONG_ID = re.compile(r"^vic:.+?:_:[A-Z]:aus\._(?P<route>[^_]+)_(?P<trip>.+)_\d{8}$")


def in_victoria(lat, lon):
    return VICTORIA[0] < lat < VICTORIA[1] and VICTORIA[2] < lon < VICTORIA[3]


def headers(key, user=DEFAULT_USER):
    return {"User-Agent": user, "KeyId": str(key).strip(), "Accept-Encoding": "gzip"}


def _seconds(text):
    """GTFS "HH:MM:SS" (past 24 allowed) to seconds, or None."""
    try:
        h, m, s = (int(x) for x in str(text).strip().split(":"))
    except ValueError:
        return None
    return h * 3600 + m * 60 + s


def _day(text):
    try:
        return datetime.strptime(str(text), "%Y%m%d").date()
    except ValueError:
        return None


def route_name(route_id, short=""):
    """What the line is called: its short name, else the code in its id ("80-W12-aus-1" -> "W12",
    "aus:vic:vic-03-86:" -> "86")."""
    if short:
        return short
    rid = str(route_id or "").strip().rstrip(":")
    if rid.startswith("aus:"):
        return rid.rsplit("-", 1)[-1]
    parts = rid.split("-")
    return parts[1] if len(parts) > 2 else rid


# --- the timetable, cut to what is needed -------------------------------------------------------------------------------

def _rows(z, name):
    if name not in z.namelist():
        return
    with z.open(name) as fh:
        for r in csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8-sig", newline="")):
            yield {k: (v or "").strip() for k, v in r.items() if k}


def cut_folder(src, db, today, gtfs=None):
    """Read the folder's zip at `src` once; write its trips of the coming days to `db`, a new SQLite file, and with `gtfs`
    the same trips as a small GTFS zip there, shapes included. Returns how many trips.

    That zip is for a reader that draws the lines: it has every stop, and at least one row of `stop_times` for every trip,
    but all of them only for one trip of each way and set of days. Whole, reading it took 433 MB of memory (MEASURED)."""
    from .gtfs.filter import services_on
    days = [today + timedelta(days=n) for n in range(-1, KEEP_DAYS - 1)]
    con = sqlite3.connect(db)
    out = zipfile.ZipFile(gtfs, "w", zipfile.ZIP_DEFLATED) if gtfs else None
    try:
        with zipfile.ZipFile(src) as z:
            con.executescript(
                "PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;"
                "CREATE TABLE meta (first_day TEXT);"
                "CREATE TABLE routes (n INTEGER PRIMARY KEY, id TEXT, short TEXT, colour TEXT, text TEXT);"
                "CREATE TABLE stops (id TEXT PRIMARY KEY, name TEXT, lat REAL, lon REAL) WITHOUT ROWID;"
                "CREATE TABLE signs (n INTEGER PRIMARY KEY, sign TEXT);"
                "CREATE TABLE ways (n INTEGER PRIMARY KEY, stops TEXT);"
                "CREATE TABLE times (n INTEGER PRIMARY KEY, times TEXT);"
                "CREATE TABLE trips (id TEXT PRIMARY KEY, route INTEGER, sign INTEGER, days INTEGER, start INTEGER,"
                " way INTEGER, time INTEGER) WITHOUT ROWID;")
            con.execute("INSERT INTO meta VALUES (?)", (days[0].isoformat(),))
            routes = {}
            for n, r in enumerate(_rows(z, "routes.txt")):
                routes[r["route_id"]] = n
                con.execute("INSERT INTO routes VALUES (?,?,?,?,?)", (n, r["route_id"], r.get("route_short_name", ""),
                                                                      r.get("route_color", ""), r.get("route_text_color", "")))
            on = [services_on(z, [d]) for d in days]
            masks = {}
            if on[0] is not None:
                for bit, services in enumerate(on):
                    for s in services:
                        masks[s] = masks.get(s, 0) | 1 << bit
            every = (1 << len(days)) - 1
            trips, signs, shapes = {}, {}, set()

            def trip(r):
                mask = every if on[0] is None else masks.get(r["service_id"].strip(), 0)
                route = routes.get(r["route_id"].strip())
                if not mask or route is None:
                    return False
                trips[r["trip_id"].strip().encode()] = (
                    route, signs.setdefault((r.get("trip_headsign") or "").strip(), len(signs)), mask)
                shapes.add(r.get("shape_id"))
                return True

            if out is not None:
                for name in _WHOLE:
                    if name in z.namelist():
                        out.writestr(name, z.read(name))
                out.writestr("routes.txt", z.read("routes.txt"))
                _copy(z, out, "trips.txt", trip)
                _copy(z, out, "shapes.txt", lambda r: r["shape_id"] in shapes)
            else:
                with z.open("trips.txt") as fh:
                    for r in csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8-sig", newline="")):
                        trip(r)
            stops, n = _cut_calls(z, con, trips, out)
            con.executemany("INSERT INTO signs VALUES (?,?)", ((n, s) for s, n in signs.items()))
            for r in _rows(z, "stops.txt"):
                if r["stop_id"] in stops:
                    con.execute("INSERT OR REPLACE INTO stops VALUES (?,?,?,?)",
                                (r["stop_id"], r.get("stop_name", ""), float(r["stop_lat"]), float(r["stop_lon"])))
            con.execute("CREATE INDEX twins ON trips (start, route)")
            con.commit()
    finally:
        con.close()
        if out is not None:
            out.close()
    if not n:
        raise ValueError("a timetable with no trips in the coming days")
    return n


def _copy(z, out, name, keep):
    with z.open(name) as fh, out.open(name, "w") as raw:
        to = io.TextIOWrapper(raw, encoding="utf-8", newline="")
        rd = csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8-sig", newline=""))
        wr = csv.DictWriter(to, rd.fieldnames)
        wr.writeheader()
        for r in rd:
            if keep(r):
                wr.writerow(r)
        to.flush()
        to.detach()


def _cut_calls(z, con, trips, out):
    """stop_times.txt a line at a time: each kept trip's stops and times. ({stop id}, trips written)."""
    ways, times, used, n = {}, {}, set(), 0
    done, shown = set(), set()
    to = out.open("stop_times.txt", "w", force_zip64=True) if out is not None else None
    try:
        with io.BufferedReader(z.open("stop_times.txt"), 1024 * 1024) as fh:
            head = fh.readline()
            if to is not None:
                to.write(head)
            names = [c.strip(b' "\r\n').decode() for c in head.removeprefix(b"\xef\xbb\xbf").split(b",")]
            at = [names.index(c) for c in ("trip_id", "stop_sequence", "stop_id", "arrival_time", "departure_time")]
            most = max(at)
            if "stop_headsign" in names[:most]:
                raise ValueError("a free text column before the ones read here")
            current, calls, lines, batch = None, [], [], []

            def finish():
                if not calls:
                    return
                calls.sort()
                first = next((t for c in calls for t in (c[3], c[2]) if t is not None), None)
                if first is None:
                    return
                way = ways.setdefault(json.dumps([[c[0], c[1]] for c in calls], separators=(",", ":")), len(ways))
                run = times.setdefault(json.dumps([[None if t is None else t - first for t in c[2:]] for c in calls],
                                                  separators=(",", ":")), len(times))
                used.update(c[1] for c in calls)
                batch.append((current.decode(), *trips[current], first, way, run))
                if to is not None:
                    kind = (way, trips[current][2])
                    to.writelines(lines[:1] if kind in shown else lines)
                    shown.add(kind)

            for line in fh:
                # The trip first: most of the file is other days', and this is a loop of millions.
                tid = line.split(b",", at[0] + 1)[at[0]].strip(b' "\r\n') if line.count(b",") >= most else b""
                if tid == current and tid not in trips:
                    continue
                if tid != current:
                    finish()
                    n += current in trips and bool(calls)
                    done.add(current) if current in trips else None
                    current, calls, lines = tid, [], []
                    if len(batch) >= 5000:
                        con.executemany("INSERT INTO trips VALUES (?,?,?,?,?,?,?)", batch)
                        batch.clear()
                if tid not in trips or tid in done:     # a trip's rows are together (MEASURED); a stray one is left out
                    continue
                cells = line.split(b",", most + 1)
                _, seq, sid, arr, dep = (cells[i].strip(b' "\r\n').decode() for i in at)
                calls.append((int(seq), sid, _seconds(arr), _seconds(dep)))
                if to is not None:
                    lines.append(line)
            finish()
            n += current in trips and bool(calls)
            con.executemany("INSERT INTO trips VALUES (?,?,?,?,?,?,?)", batch)
    finally:
        if to is not None:
            to.close()
    con.executemany("INSERT INTO ways VALUES (?,?)", ((n, w) for w, n in ways.items()))
    con.executemany("INSERT INTO times VALUES (?,?)", ((n, t) for t, n in times.items()))
    return used, n


class Trip:
    """One trip of the timetable: `calls` is [(stop_sequence, stop id, name, lat, lon, arrival s, departure s)], the times
    from the service day's zero."""

    __slots__ = ("calls", "colour", "id", "line", "route_id", "sign", "text")

    def __init__(self, tid, route_id, line, colour, text, sign, calls):
        self.id, self.route_id, self.line, self.colour, self.text = tid, route_id, line, colour, text
        self.sign, self.calls = sign, calls


class Table:
    """The cut on disk, asked for one trip at a time. The file is open only inside `with table:`, so there is nothing to let
    go of when an entry is unloaded, which happens where nothing may wait."""

    def __init__(self, path):
        self._path, self._con = path, None
        with self:
            self.first_day = date.fromisoformat(self._ask("SELECT first_day FROM meta")[0][0])
            self._routes = {n: tuple(r) for n, *r in self._ask("SELECT n, id, short, colour, text FROM routes")}
            self._stops = {i: tuple(r) for i, *r in self._ask("SELECT id, name, lat, lon FROM stops")}

    def __enter__(self):
        self._con = sqlite3.connect(pathlib.Path(self._path).absolute().as_uri() + "?mode=ro", uri=True)
        return self

    def __exit__(self, *_):
        con, self._con = self._con, None
        con.close()

    def _ask(self, sql, *args):
        return self._con.execute(sql, args).fetchall()

    def trip(self, tid):
        rows = self._ask(
            "SELECT t.route, s.sign, t.start, w.stops, m.times FROM trips t JOIN signs s ON s.n = t.sign"
            " JOIN ways w ON w.n = t.way JOIN times m ON m.n = t.time WHERE t.id = ?", tid)
        if not rows:
            return None
        route, sign, start, way, times = rows[0]
        rid, short, colour, text = self._routes[route]
        calls = []
        for (seq, sid), (arr, dep) in zip(json.loads(way), json.loads(times)):
            stop = self._stops.get(sid)
            if stop is not None and (arr is not None or dep is not None):
                arr, dep = (dep if arr is None else arr), (arr if dep is None else dep)
                calls.append((seq, sid, *stop, start + arr, start + dep))
        return Trip(tid, rid, route_name(rid, short), colour, text, sign, calls)

    def twins(self, operator, line, start, day):
        """The trips of `line`, run by `operator` (its ids' first part), that start at `start` seconds on `day`."""
        bit = (day - self.first_day).days
        if not 0 <= bit < KEEP_DAYS:
            return []
        routes = [n for n, (rid, short, _, _) in self._routes.items()
                  if route_name(rid, short) == line and rid.split("-", 1)[0] == operator]
        return [self.trip(tid) for n in routes for tid, days in self._ask(
            "SELECT id, days FROM trips WHERE start = ? AND route = ?", start, n) if days >> bit & 1]


# --- where a vehicle is on its trip -------------------------------------------------------------------------------------

def _passes(calls, lat, lon):
    """[(metres off, segment, share of it done)], one for each time the straight way between the stops passes the place."""
    kx = _M_PER_DEG * math.cos(math.radians(lat))
    xy = [((c[4] - lon) * kx, (c[3] - lat) * _M_PER_DEG) for c in calls]
    found = []
    for i, ((ax, ay), (bx, by)) in enumerate(zip(xy, xy[1:])):
        vx, vy = bx - ax, by - ay
        l2 = vx * vx + vy * vy
        k = max(0.0, min(1.0, -(ax * vx + ay * vy) / l2)) if l2 else 0.0
        found.append((math.hypot(ax + k * vx, ay + k * vy), i, k, math.sqrt(l2)))
    if not found:
        return []
    near, _, _, length = min(found)
    if near > max(OFF_WAY_M, length / 2):
        return []
    out, last = [], None
    for f in found:
        if f[0] > near + SAME_PLACE_M:
            last = None
        elif last is None:
            out.append(f)
            last = f
        elif f[0] < last[0]:
            out[-1] = last = f
    return out


def progress(calls, zero, lat, lon, at, prior=0.0):
    """(index of the first stop still ahead, seconds late) of a vehicle on a trip whose stops are `calls`, seen at the
    place at the time `at`, or None when it is not on its way. The index is len(calls) at the last stop. `zero`: the
    service day's. `prior`: how late it was last time, which decides where the way passes the place twice."""
    best = None
    for _, i, k, length in _passes(calls, lat, lon):
        left, done = (1 - k) * length, k * length
        if left <= AT_STOP_M:
            ahead, arr, dep = i + 2, calls[i + 1][5], calls[i + 1][6]
        elif done <= AT_STOP_M:
            ahead, arr, dep = i + 1, calls[i][5], calls[i][6]
        else:
            ahead = i + 1
            arr = dep = calls[i][6] + k * (calls[i + 1][5] - calls[i][6])
        # Waiting at a stop between its times is on time, and so is waiting to begin.
        early = at - zero - arr
        late = max(0.0, at - zero - dep) if early >= 0 or ahead <= 1 else early
        if best is None or abs(late - prior) < abs(best[1] - prior):
            best = (ahead, late)
    return best


def next_stop(calls, zero, ahead, late, now, skipped=()):
    """(the call, epoch) of the stop a vehicle that is `late` comes to next, `ahead` being the first it had not reached at
    its fix; None at the end of its trip."""
    last = None
    for c in calls[ahead:]:
        if c[0] in skipped:
            continue
        last = (c, round(max(now, zero + c[5] + late)))
        if zero + c[5] + late > now:
            break
    return last


# --- the client ---------------------------------------------------------------------------------------------------------

class VictoriaClient:
    """Polls Transport Victoria's trams and buses for one config entry. Thread-safe; snapshot() blocks."""

    def __init__(self, key, modes=MODES, storage_dir=None, user=DEFAULT_USER, timeout=30, static_timeout=300,
                 opener=None, clock=None, background=True):
        self.modes = frozenset(modes)
        if not self.modes or not self.modes <= set(MODES):
            raise ValueError("unknown or no modes %r" % (sorted(self.modes),))
        if not user or not str(user).strip():
            raise ValueError("a non-empty User-Agent is required")
        self.user, self.timeout, self.static_timeout = user, timeout, static_timeout
        self.storage_dir = storage_dir
        self._opener, self._clock, self._background = opener, clock or time.time, background
        self._zone = ZoneInfo(TIME_ZONE)
        self._ring = KeyRing(self._clock)
        self._ring.add("transit", key)
        self._lock, self._state = threading.RLock(), threading.Lock()
        self._backoff = {}
        self._pos = {}                  # mode -> (when, feed)
        self._error = {}                # mode -> str
        self._upd = (0.0, 0.0, {})      # (when it answered, when it was asked, {(trip, day): {skipped sequences}})
        self._tables = {}               # mode -> Table
        self._cuts = {}                 # mode -> {"etag", "cut_at"}
        self._checked_at = None
        self._loaded = self._loading = False
        self._retry_at = 0.0
        self._strange = {}              # mode -> most of the feed's trips are not in the timetable
        self._trips = {}                # mode -> {(trip id, route, start, day): Trip or None}
        self._late = {}                 # mode -> {(identity, trip): seconds late when last seen}
        self.fetch_count = 0
        self.dropped = {"other_rows": 0, "outside_victoria": 0, "old_fix": 0, "no_identity": 0}

    # --- the timetable ---------------------------------------------------------------------------------------------

    def _path(self, name):
        return os.path.join(self.storage_dir, "saw_transport_vic_" + name)

    def _files_of(self, mode):
        return self._path(FEEDS[mode] + ".sqlite"), self._path("tram_gtfs.zip") if mode == LIGHT_RAIL else None

    def static_path(self):
        """The trams' timetable of the coming days, a small GTFS zip, or None."""
        path = None if self.storage_dir is None else self._files_of(LIGHT_RAIL)[1]
        return path if path and self.static_version() is not None and os.path.exists(path) else None

    def static_version(self):
        """Changes when the trams' timetable is cut again; None before one is loaded."""
        with self._state:
            return self._cuts[LIGHT_RAIL]["cut_at"] if LIGHT_RAIL in self._cuts else None

    def _load(self):
        """Open the copies on disk once."""
        with self._lock:
            if self._loaded:
                return
            self._loaded = True
            try:
                with open(self._path("city.json"), encoding="utf-8") as fh:
                    meta = json.load(fh)
                if meta["v"] != _TABLE_VERSION:
                    return
                checked = float(meta["checked_at"])
                cuts = {m: {"etag": str(c["etag"]), "cut_at": float(c["cut_at"])}
                        for m, c in meta["cuts"].items() if m in MODES}
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                return
            for mode, cut in cuts.items():
                db, gtfs = self._files_of(mode)
                if os.path.exists(db) and (gtfs is None or os.path.exists(gtfs)) and self._open(mode):
                    with self._state:
                        self._cuts[mode] = cut
            with self._state:
                self._checked_at = checked

    def _open(self, mode):
        try:
            self._tables[mode] = Table(self._files_of(mode)[0])
        except (sqlite3.Error, TypeError, ValueError):
            return False
        return True

    def _due(self, now):
        if now < self._retry_at:
            return False
        if any(m not in self._cuts for m in self.modes) or self._checked_at is None:
            return True
        every = STATIC_EARLY_S if any(self._strange.values()) else STATIC_CHECK_S
        return now - self._checked_at >= every

    def refresh_static(self, force=False):
        """Fetch and cut what is due of the timetable, on THIS thread. Never raises. True when something is new."""
        if self.storage_dir is None:
            return False
        self._load()
        now = self._clock()
        with self._state:
            if self._loading or not (force or self._due(now)):
                return False
            self._loading = True
            self._retry_at = now + STATIC_RETRY_S
        work = self._path("city.tmp")
        try:
            shutil.rmtree(work, ignore_errors=True)
            os.makedirs(work)
            return self._refresh(now, work)
        except Exception:  # noqa: BLE001 - keep the last copy; the positions do not need it
            return False
        finally:
            shutil.rmtree(work, ignore_errors=True)
            with self._state:
                self._loading = False

    def _refresh(self, now, work):
        files = TransportVicClient({}, user=self.user, timeout=self.timeout, opener=self._opener, clock=self._clock,
                                   storage_dir=work, static_timeout=self.static_timeout, background=False)
        self.fetch_count += 2
        url = parse_package(files._get(CKAN_URL, max_bytes=4 * 1024 * 1024)[0])
        head = files._get(url, method="HEAD")[1]
        etag, size = head.get("ETag"), int(head.get("Content-Length") or 0)
        if not etag or not size:
            raise FeedUnavailable("no ETag or size for the timetable")
        with self._state:
            todo = [m for m in MODES if m in self.modes and (
                m not in self._cuts or self._cuts[m]["etag"] != etag or now - self._cuts[m]["cut_at"] >= RECUT_S)]
        members = None
        for mode in todo:
            if members is None:
                start = max(0, size - _TAIL)
                members, where = parse_central_directory(files._range_bytes(url, start, size - 1, etag), start)
                if members is None:
                    tail = files._range_bytes(url, where[0], where[0] + where[1] - 1 + 22, etag)
                    members, _ = parse_central_directory(tail, where[0])
            folder = FOLDERS[mode]
            files._fetch_folder(url, etag, members, folder, now)
            raw = files._folder_paths(folder)[0]
            db, gtfs = self._files_of(mode)
            new_db, new_gtfs = os.path.join(work, "new.sqlite"), os.path.join(work, "new.zip")
            cut_folder(raw, new_db, datetime.fromtimestamp(now, self._zone).date(), new_gtfs if gtfs else None)
            os.remove(raw)
            with self._lock:
                self._tables.pop(mode, None)
                os.replace(new_db, db)
                if gtfs:
                    os.replace(new_gtfs, gtfs)
                self._open(mode)
                self._trips.pop(mode, None)
                with self._state:
                    self._cuts[mode] = {"etag": etag, "cut_at": now}
                self._strange.pop(mode, None)
            # A folder that fails after this one leaves the check still to be made.
            self._write_meta(self._checked_at or 0.0)
        with self._state:
            self._checked_at = now
        self._write_meta(now)
        return bool(todo)

    def _write_meta(self, now):
        path = self._path("city.json")
        with self._state:
            meta = {"v": _TABLE_VERSION, "checked_at": now, "cuts": {m: dict(c) for m, c in self._cuts.items()}}
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(meta, fh)
        os.replace(path + ".tmp", path)

    def _ensure_static(self, now):
        if self.storage_dir is None:
            return
        self._load()
        with self._state:
            due = self._due(now) and not self._loading
        if not due:
            return
        if self._background:
            threading.Thread(target=self.refresh_static, daemon=True, name="saw_transport_vic_city_timetable").start()
        else:
            self.refresh_static()

    # --- the feeds -------------------------------------------------------------------------------------------------

    def _get(self, url, now):
        back = self._backoff.setdefault(url, Backoff(self._clock))
        back.check(url)
        self.fetch_count += 1
        try:
            raw, got = fetch(url, headers(self._ring.active(), self.user), self.timeout, self._opener, max_bytes=MAX_BODY)
        except RateLimited as err:
            back.hit(err)
            raise
        feed = _decode(raw, got, url)
        # A dead feed goes on answering 200 with its last message (the metro's, 30 and 31 December).
        if now - feed.header.timestamp > FEED_MAX_AGE_S:
            raise FeedUnavailable("a feed %d s old from %s" % (now - feed.header.timestamp, url))
        return feed

    def _poll(self, mode, now):
        held = self._pos.get(mode)
        if held is None or now - held[0] >= POSITIONS_TTL_S:
            try:
                self._pos[mode] = (now, self._get(positions_url(mode), now))
                self._error.pop(mode, None)
                self._ring.ok()
            except AuthRefused:
                raise
            except KeyedError as err:
                self._error[mode] = str(err)
                if isinstance(err, KeyRefused) and self._ring.refused(self._ring.active()):
                    self._ring.active()         # raises AuthRefused: that was the only key
                if held is not None and now - held[0] > FIX_MAX_AGE_S:
                    del self._pos[mode]
        answered, asked, old = self._upd
        if mode == LIGHT_RAIL and mode in self._pos and now - asked >= UPDATES_TTL_S:
            try:
                got = {}
                for e in self._get(UPDATES_URL, now).entity:
                    if e.HasField("trip_update"):
                        missed = {s.stop_sequence for s in e.trip_update.stop_time_update if s.schedule_relationship == 1}
                        if missed:
                            got[(e.trip_update.trip.trip_id, e.trip_update.trip.start_date)] = missed
                self._upd = (now, now, got)
            except AuthRefused:
                raise
            except KeyedError:
                self._upd = (answered, now, old if now - answered <= UPDATES_KEEP_S else {})

    def snapshot(self, mode):
        """Every vehicle of one mode, now. Raises AuthRefused once the key has been refused for ten minutes,
        FeedUnavailable when that mode's feed has nothing to give."""
        if mode not in self.modes:
            raise ValueError("%r is not one of this client's modes" % (mode,))
        with self._lock:
            now = self._clock()
            self._poll(mode, now)
            self._ensure_static(now)
            if mode not in self._pos:
                raise FeedUnavailable(self._error.get(mode) or "no answer from %s" % positions_url(mode))
            table = self._tables.get(mode)
            with table or contextlib.nullcontext():
                return self._vehicles(mode, table, self._pos[mode][1], now)

    def stats(self):
        """For diagnostics. Never a key."""
        with self._lock:
            return {"error": dict(self._error), "dropped": dict(self.dropped), "requests": self.fetch_count,
                    "timetable_checked_at": self._checked_at, "timetable_at": {m: c["cut_at"] for m, c in self._cuts.items()},
                    "timetable_strange": dict(self._strange)}

    # --- the vehicles ----------------------------------------------------------------------------------------------

    def _begins(self, trip):
        day, start = _day(trip.start_date), _seconds(trip.start_time)
        return 0.0 if day is None or start is None else service_base(day, self._zone) + start

    def _one_row_each(self, feed, now):
        """{identity: row}: a vehicle's newest fix and, on a tie, the trip that started last."""
        best = {}
        for e in feed.entity:
            if not e.HasField("vehicle") or not e.vehicle.HasField("position"):
                continue
            v = e.vehicle
            identity = v.vehicle.id.strip()
            if not identity:
                self.dropped["no_identity"] += 1
                continue
            rank = (v.timestamp, self._begins(v.trip))
            held = best.get(identity)
            if held is not None:
                self.dropped["other_rows"] += 1
            if held is None or rank > held[0]:
                best[identity] = (rank, v)
        out = {}
        for identity, (_, v) in best.items():
            if not in_victoria(v.position.latitude, v.position.longitude):
                self.dropped["outside_victoria"] += 1
            elif not v.timestamp or now - v.timestamp > FIX_MAX_AGE_S:
                self.dropped["old_fix"] += 1
            else:
                out[identity] = v
        return out

    @staticmethod
    def _find(table, v):
        """The timetable's trip for a vehicle's, or None."""
        tid = v.trip.trip_id.strip()
        got = table.trip(tid)
        if got is not None:
            return got
        m = _LONG_ID.match(tid)
        line = v.trip.route_id.strip()
        if m:
            tid, line = m["trip"], line or m["route"]
            got = table.trip(tid)
            if got is not None:
                return got
        day, start = _day(v.trip.start_date), _seconds(v.trip.start_time)
        if day is None or start is None:
            return None
        found = table.twins(tid.split("-", 1)[0], line, start, day)
        if len(found) > 1:
            # Two at the same minute are the two directions, or a branch: the one whose way it is on.
            off = [(min((p[0] for p in _passes(t.calls, v.position.latitude, v.position.longitude)), default=math.inf), n)
                   for n, t in enumerate(found)]
            off.sort()
            if off[0][0] == math.inf or off[1][0] - off[0][0] < SAME_PLACE_M:
                return None         # not to be told apart yet: asked again next time
            return found[off[0][1]]
        return found[0] if found else None

    def _vehicles(self, mode, table, feed, now):
        known, late = self._trips.get(mode, {}), self._late.get(mode, {})
        trips, lateness, out = {}, {}, []
        rows = self._one_row_each(feed, now)
        for identity, v in rows.items():
            t, tid = v.trip, v.trip.trip_id.strip()
            name = (tid, t.route_id, t.start_time, t.start_date)
            trip = known.get(name)
            if trip is None and table is not None and tid:
                trip = self._find(table, v)
            if trip is not None:
                trips[name] = trip
            m = _LONG_ID.match(tid)
            line = trip.line if trip is not None else route_name(t.route_id) or (m["route"] if m else "")
            if not line:
                self.dropped["no_identity"] += 1
                continue
            stop = at = delay = None
            day = _day(t.start_date)
            lat, lon = v.position.latitude, v.position.longitude
            if trip is not None and day is not None:
                zero = service_base(day, self._zone)
                got = progress(trip.calls, zero, lat, lon, v.timestamp, late.get((identity, tid), 0.0))
                if got is not None and abs(got[1]) <= LATE_MAX_S:
                    lateness[(identity, tid)] = got[1]
                    coming = next_stop(trip.calls, zero, *got, now, self._upd[2].get((tid, t.start_date), ()))
                    if coming is not None:
                        stop, at, delay = coming[0], coming[1], round(got[1])
            tram = mode == LIGHT_RAIL
            bearing = v.position.bearing if not tram and v.position.HasField("bearing") else None
            kind = v.vehicle.label.strip()
            out.append(CityVehicle(
                mode=mode, feed=FEEDS[mode], identity=identity, line=line,
                line_name="Route %s to %s" % (line, trip.sign) if trip is not None and trip.sign else None,
                colour=_colour(trip.colour if trip is not None else "") or COLOURS[mode],
                route_id=trip.route_id if trip is not None else t.route_id, trip_id=trip.id if trip is not None else tid or None,
                start_date=t.start_date or None, latitude=lat, longitude=lon,
                bearing=None if bearing is None else round(bearing, 1) % 360, speed_kmh=None, observed_at=int(v.timestamp),
                fleet_name="%s (%s class)" % (identity, kind) if tram and kind else identity, mmsi=None, replacement=False,
                school=False, occupancy=None, next_stop_id=stop[1] if stop else None, next_stop=stop[2] if stop else None,
                next_stop_at=at, delay_s=delay, text_colour=_colour(trip.text if trip is not None else "")))
        self._trips[mode], self._late[mode] = trips, lateness
        if table is not None:
            self._strange[mode] = len(rows) >= KNOWN_MIN_TRIPS and len(trips) < KNOWN_MIN_SHARE * len(rows)
        return out


def _colour(text):
    return "#" + text.upper() if re.fullmatch(r"[0-9A-Fa-f]{6}", text or "") else None
