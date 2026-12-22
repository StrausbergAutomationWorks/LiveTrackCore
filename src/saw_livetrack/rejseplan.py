"""Denmark's trains: Rejseplanen's open timetable on disk, and its SIRI-ET live times. No Home Assistant imports; stdlib
only.

Decided 2026-12-21: "Every Danish train will be placed from the timetable along its route and corrected by the live times,
and replacement buses will be drawn the same way." Two consumers from the start (Live Track Intercity Rail: DSB, DSB
Vores Tog, Nordjyske Jernbaner, Midtjyske Jernbaner and Oresundstag's Danish stretch; Live Track Commuter Rail: S-tog and
Lokaltog), so it lives here. How the live times ARRIVE is saw_livetrack.dataudveksleren; this module only reads them.

THE TIMETABLE (GTFS_URL, no key, CC BY 4.0). 50 MB zipped, stop_times.txt 206 MB and shapes.txt 107 MB, most of it buses.
Each install fetches it, keeps only the trains and their replacement buses in a small SQLite file (CACHE_NAME, a
SAW-neutral name: whichever integration needs it first builds it, the others find it) and deletes the download (decided:
"Each install should fetch it and keep only rail and replacement buses, not ship it or keep it whole"). Checked daily with
a HEAD, downloaded again only when Last-Modified changes (the terms ask for local copies; Rejseplanen publishes about
every 14 days).

WHO RUNS WHAT (FEEDS): the agency's name and the GTFS route types, one SIRI-ET dataset each. DSB and Vores Tog list their
replacement buses as their own bus trips (route_type 3), with shapes and train numbers; Movia reuses those numbers, so
everything here is scoped to one feed.

ONE TRAIN IS ONE TRAIN (chain). Vores Tog's timetable splits some trains in two trips with one number: 5607 is Aarhus-
Herning, then Herning-Struer (about 50 pairs on a weekday, MEASURED 2026-12-21 on the timetable of 2026-12-14). Trips of
one number on one date, where the second starts at the stop the first ended at within CHAIN_GAP_S, are one run with one
line and one identity.

THE LIVE TIMES (parse_et, LiveTimes). SIRI-ET 2.0. MEASURED on 5,071 messages (2026-12-21): no positions, no Actual time
ever; a passed stop (RecordedCall) carries its realised time as Expected; updates are PARTIAL (only the calls that
changed), so they are merged per call, the newest message winning whatever order they arrive in. LiveTimes can be saved
and loaded: a call already received is not sent again after a restart.

THE JOIN (match). A journey is matched to a run by train number (trip_short_name) AND a call at the same stop at the same
aimed time, which also settles the date and which of a number's variants it is; stop references are GTFS stop ids without
their leading zeros. Lokaltog's numbers do not match (its feed was renumbered 2026-12-14), so a feed may be joined by stop
and aimed time alone, by the majority of the calls that have a candidate (138 of 139, MEASURED); an unknown platform code
stands for its station, its first 7 digits.

ACROSS A RESTART (LiveFeed). A message is gone from the subscription once read, so what one entry has received is kept in
LIVE_FILE, one per dataset: every SAVE_S while it changes, and when the consumer says so (unload, shutdown). Moved from
Live Track Intercity Rail in 0.2.49, its second user being Live Track Commuter Rail.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections import deque
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

from . import timetable as _tt

CONTRACT_VERSION = 1
SHARED_KEY = "saw_rejseplan_v%d" % CONTRACT_VERSION

GTFS_URL = "https://www.rejseplanen.info/labs/GTFS.zip"
TERMS_URL = "https://labs.rejseplan.dk/hc/da/articles/21553298043165"
ATTRIBUTION = "Data: Rejseplanen (rejseplanen.dk), CC BY 4.0"
DEFAULT_USER = "saw-livetrack"
TZ_NAME = "Europe/Copenhagen"

INTERCITY = "intercity"
COMMUTER = "commuter"

TRAIN = "train"
BUS = "bus"

# feed -> (GTFS agency_name, train route_types, whether its route_type 3 trips are its replacement buses,
#          SIRI-ET dataset, who draws it). Names, not agency ids: what a reader can check.
FEEDS: dict[str, tuple[str, frozenset, bool, str, str]] = {
    "dsb": ("DSB", frozenset({"2"}), True, "785", INTERCITY),
    "vores_tog": ("DSB Vores Tog", frozenset({"2"}), True, "789", INTERCITY),
    "nordjyske": ("NT", frozenset({"2"}), False, "787", INTERCITY),
    "midtjyske": ("Midttrafik", frozenset({"2"}), False, "783", INTERCITY),
    "oresundstag": ("Skånetrafiken", frozenset({"2"}), False, "800", INTERCITY),
    "s_tog": ("DSB S-tog", frozenset({"109"}), False, "801", COMMUTER),
    "lokaltog": ("Lokaltog A/S", frozenset({"2"}), False, "799", COMMUTER),
}
# Feeds whose train numbers are not the timetable's (module docstring, THE JOIN).
JOIN_BY_TIME = frozenset({"lokaltog"})

CACHE_NAME = "saw_rejseplan_rail.sqlite"
CACHE_VERSION = 1
REQUIRED = frozenset({"agency.txt", "routes.txt", "trips.txt", "stop_times.txt", "stops.txt", "shapes.txt"})
STATIC_TTL_S = 24 * 3600.0
STATIC_RETRY_S = 3600.0
STATIC_MAX_BYTES = 160 * 1024 * 1024
_CHUNK = 1024 * 1024

PRE_DEPARTURE_S = 300.0
FINISHED_S = 300.0
# Two trips of one number are one train when the second leaves the stop the first ended at within this. MEASURED: 1 to 16
# minutes at Herning and Varde, 4 for a replacement bus handing over to the next.
CHAIN_GAP_S = 30 * 60
# A run with live times is looked at this long after its timetable ends: a train may be hours late.
LATE_WINDOW_S = 6 * 3600.0
# Live times of a journey not heard of for this long are dropped.
FORGET_S = 12 * 3600.0
# One entry's live times on disk, by dataset number, written again at most this often while they change.
LIVE_FILE = "saw_rejseplan_live_%s.json"
SAVE_S = 300.0
# Messages waiting for a poll. A 30-minute backlog of NT's feed is about 1,100 (MEASURED: 0.6 a second).
INBOX_MAX = 20000
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class RejseplanError(Exception):
    """Base error for this client."""


class FeedUnavailable(RejseplanError):
    """Transport, HTTP or file failure. Distinct from an empty timetable."""


def _tz() -> dt.tzinfo:
    # At first use, not at import: reading the zone file is disk work.
    return ZoneInfo(TZ_NAME)


def local_day(now: float) -> dt.date:
    """The Danish date at epoch `now`."""
    return dt.datetime.fromtimestamp(now, _tz()).date()


def service_base(day: dt.date) -> float:
    return _tt.service_base(day, _tz())


def norm(ref: Any) -> str:
    """A stop reference or train number without its leading zeros ('000008600626' -> '8600626')."""
    return str(ref or "").strip().lstrip("0")


def station_name(name: Any) -> str:
    """'Odense St. (togbus)' -> 'Odense': the station a stop belongs to, as a rider says it."""
    s = str(name or "").strip()
    if s.lower().endswith("(togbus)"):
        s = s[: -len("(togbus)")].strip()
    for tail in (" St.", " Station", " station"):
        if s.endswith(tail):
            return s[: -len(tail)].strip()
    return s.replace(" St. (", " (")


# --------------------------------------------------------------------------
# The timetable: the whole zip once, the trains kept
# --------------------------------------------------------------------------

def _rows(z: zipfile.ZipFile, name: str) -> Iterable[dict[str, str]]:
    if name not in z.namelist():
        return
    with z.open(name) as fh:
        yield from csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8-sig", newline=""))


def _rows_where(z: zipfile.ZipFile, name: str, col: str, wanted: Mapping[str, Any]) -> Iterable[dict[str, str]]:
    """The rows of `name` whose `col` is in `wanted`. When `col` is the first column its value is read off the raw line,
    and only the rows kept are parsed: stop_times.txt has 3,764,947 rows (2026-12-14), few of them a train's."""
    with z.open(name) as fh:
        head = next(csv.reader([fh.readline().decode("utf-8-sig").rstrip("\r\n")]))
        if head and head[0] == col:
            keys = {k.encode("utf-8") for k in wanted}
            for line in fh:
                if line.split(b",", 1)[0].strip(b'" ') in keys:
                    yield dict(zip(head, next(csv.reader([line.decode("utf-8").rstrip("\r\n")]))))
            return
        for row in csv.reader(io.TextIOWrapper(fh, encoding="utf-8", newline="")):
            r = dict(zip(head, row))
            if r.get(col) in wanted:
                yield r


def _seconds(text: Any) -> int | None:
    """'25:10:00' -> 90600; None when empty or not a time."""
    try:
        h, m, s = str(text or "").strip().split(":")
        return int(h) * 3600 + int(m) * 60 + int(s)
    except ValueError:
        return None


def _encode(points: list[tuple[float, float]]) -> str:
    """1e-5 degree integers, the first absolute, the rest differences."""
    out, la0, lo0 = [], 0, 0
    for la, lo in points:
        a, b = round(la * 1e5), round(lo * 1e5)
        if out and a == la0 and b == lo0:
            continue
        out += (a - la0, b - lo0)
        la0, lo0 = a, b
    return json.dumps(out, separators=(",", ":"))


def _decode(text: str) -> list[list[float]]:
    flat, out, la, lo = json.loads(text), [], 0, 0
    for i in range(0, len(flat) - 1, 2):
        la += flat[i]
        lo += flat[i + 1]
        out.append([la / 1e5, lo / 1e5])
    return out


def build_cache(zip_path: str, out_path: str, source_version: str | None = None) -> dict[str, int]:
    """Rejseplanen's zip -> the SQLite cache of its trains and their replacement buses, for every feed in FEEDS. Written
    beside `out_path` and moved over it whole, so a reader never sees half a file. Returns the trips kept per feed.
    Raises ValueError when the zip holds none of the trains. Blocking."""
    with zipfile.ZipFile(zip_path) as z:
        if not REQUIRED <= set(z.namelist()):
            raise ValueError("timetable zip lacks a required file")
        agencies = {r["agency_id"]: (r.get("agency_name") or "").strip() for r in _rows(z, "agency.txt")}
        route_of: dict[str, tuple[str, str, str]] = {}
        for r in _rows(z, "routes.txt"):
            name, kind = agencies.get(r.get("agency_id", ""), ""), (r.get("route_type") or "").strip()
            for feed, (agency, types, buses, _, _) in FEEDS.items():
                if name == agency and (kind in types or (buses and kind == "3")):
                    route_of[r["route_id"]] = (feed, BUS if kind == "3" else TRAIN,
                                               (r.get("route_short_name") or "").strip())
        trips = {r["trip_id"]: r for r in _rows(z, "trips.txt")
                 if r.get("route_id") in route_of and r.get("trip_id") and r.get("shape_id")}
        if not trips:
            raise ValueError("no Danish train in the timetable")
        calls: dict[str, list] = {}
        for r in _rows_where(z, "stop_times.txt", "trip_id", trips):
            if (r.get("pickup_type") or "").strip() == "1" and (r.get("drop_off_type") or "").strip() == "1":
                continue    # no rider stops there
            calls.setdefault(r["trip_id"], []).append(
                (int(r["stop_sequence"]), norm(r.get("stop_id")), _seconds(r.get("arrival_time")),
                 _seconds(r.get("departure_time"))))
        used_stops = {c[1] for cs in calls.values() for c in cs}
        shapes_wanted = {trips[t]["shape_id"] for t in calls}
        points: dict[str, list] = {}
        for r in _rows_where(z, "shapes.txt", "shape_id", dict.fromkeys(shapes_wanted)):
            points.setdefault(r["shape_id"], []).append(
                (int(r["shape_pt_sequence"]), float(r["shape_pt_lat"]), float(r["shape_pt_lon"])))
        stops = [(norm(r["stop_id"]), (r.get("stop_name") or "").strip(), round(float(r["stop_lat"]), 6),
                  round(float(r["stop_lon"]), 6)) for r in _rows(z, "stops.txt")
                 if norm(r.get("stop_id")) in used_stops and r.get("stop_lat") and r.get("stop_lon")]
        services: dict[str, list] = {}
        wanted_services = {trips[t].get("service_id", "") for t in calls}
        for r in _rows(z, "calendar.txt"):
            if r.get("service_id") in wanted_services:
                services[r["service_id"]] = ["".join("1" if r.get(w) == "1" else "0" for w in _WEEKDAYS),
                                             r.get("start_date", ""), r.get("end_date", ""), [], []]
        for r in _rows(z, "calendar_dates.txt"):
            if r.get("service_id") in wanted_services and r.get("exception_type") in ("1", "2"):
                entry = services.setdefault(r["service_id"], ["0000000", "", "", [], []])
                entry[3 if r["exception_type"] == "1" else 4].append(r.get("date", ""))
    tmp = out_path + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    kept: dict[str, int] = {}
    db = sqlite3.connect(tmp)
    try:
        db.executescript(
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
            "CREATE TABLE stops (id TEXT PRIMARY KEY, name TEXT, lat REAL, lon REAL);"
            "CREATE TABLE services (id TEXT PRIMARY KEY, days TEXT);"
            "CREATE TABLE shapes (id TEXT PRIMARY KEY, points TEXT);"
            "CREATE TABLE trips (id TEXT PRIMARY KEY, feed TEXT, kind TEXT, product TEXT, number TEXT, service TEXT,"
            " shape TEXT, headsign TEXT, calls TEXT);"
            "CREATE INDEX trips_feed ON trips (feed);")
        db.executemany("INSERT OR REPLACE INTO stops VALUES (?,?,?,?)", stops)
        db.executemany("INSERT INTO services VALUES (?,?)", [(k, json.dumps(v)) for k, v in services.items()])
        db.executemany("INSERT INTO shapes VALUES (?,?)",
                       [(k, _encode([(a, b) for _, a, b in sorted(v)])) for k, v in points.items() if len(v) >= 2])
        for tid, cs in calls.items():
            cs.sort()
            r = trips[tid]
            if len(cs) < 2 or len(points.get(r["shape_id"], ())) < 2:
                continue
            feed, kind, product = route_of[r["route_id"]]
            db.execute("INSERT INTO trips VALUES (?,?,?,?,?,?,?,?,?)",
                       (tid, feed, kind, product, norm(r.get("trip_short_name")), r.get("service_id", ""), r["shape_id"],
                        (r.get("trip_headsign") or "").strip(),
                        json.dumps([[s, a, d] for _, s, a, d in cs], separators=(",", ":"))))
            kept[feed] = kept.get(feed, 0) + 1
        db.executemany("INSERT INTO meta VALUES (?,?)",
                       [("v", str(CACHE_VERSION)), ("source_version", source_version or ""),
                        ("attribution", ATTRIBUTION), ("source", GTFS_URL)])
        db.commit()
    finally:
        db.close()
    os.replace(tmp, out_path)
    return kept


def _runs_on(entry: list | None, day: dt.date) -> bool:
    if not entry:
        return False
    days, start, end, added, removed = entry
    d = day.strftime("%Y%m%d")
    if d in added:
        return True
    if d in removed:
        return False
    return bool(start) and start <= d <= end and days[day.weekday()] == "1"


def _first(calls: list) -> int | None:
    return calls[0][2] if calls[0][2] is not None else calls[0][1]


def _last(calls: list) -> int | None:
    return calls[-1][1] if calls[-1][1] is not None else calls[-1][2]


def chain(trips: list[tuple[str, list]], station: Any = lambda stop: stop) -> list[list[tuple[str, list]]]:
    """Trips of ONE number on ONE date -> the trains they are (module docstring, ONE TRAIN IS ONE TRAIN): each a list of
    (trip id, calls) in running order. `station` names the place a stop is at, so a bus stop outside a station joins it."""
    out: list[list[tuple[str, list]]] = []
    for item in sorted(trips, key=lambda x: (_first(x[1]) or 0, x[0])):
        for train in out:
            end = train[-1][1]
            gap = (_first(item[1]) or 0) - (_last(end) or 0)
            if station(end[-1][0]) == station(item[1][0][0]) and 0 <= gap <= CHAIN_GAP_S:
                train.append(item)
                break
        else:
            out.append([item])
    return out


def load_table(path: str, feed: str, today: dt.date, days: int = 4) -> dict[str, Any]:
    """The cache -> one feed's trains from yesterday for `days` dates, JSON-ready:

        stops   stop -> [lat, lon]          names   stop -> the timetable's name
        runs    run id -> {"trips": [...], "number", "product", "kind", "headsign", "shapes": [...],
                           "calls": [[stop, arrival s, departure s], ...]}
        dates   ISO date -> [run id, ...]   shapes  shape id -> [[lat, lon], ...]

    A run id is its trip ids joined with "+". Blocking."""
    if feed not in FEEDS:
        raise ValueError("unknown feed %r" % (feed,))
    db = sqlite3.connect("file:%s?mode=ro" % urllib.request.pathname2url(path), uri=True)
    try:
        meta = dict(db.execute("SELECT key, value FROM meta"))
        if meta.get("v") != str(CACHE_VERSION):
            raise ValueError("timetable cache of version %r, not %d" % (meta.get("v"), CACHE_VERSION))
        services = {k: json.loads(v) for k, v in db.execute("SELECT id, days FROM services")}
        rows = {r[0]: r for r in db.execute(
            "SELECT id, kind, product, number, service, shape, headsign, calls FROM trips WHERE feed = ?", (feed,))}
        stop_rows = {r[0]: r for r in db.execute("SELECT id, name, lat, lon FROM stops")}
        window = [today + dt.timedelta(days=i) for i in range(-1, days - 1)]
        station = lambda s: station_name(stop_rows[s][1]) if s in stop_rows else s  # noqa: E731
        runs: dict[str, dict[str, Any]] = {}
        dates: dict[str, list[str]] = {}
        for day in window:
            groups: dict[tuple[str, str], list] = {}
            for tid, r in rows.items():
                if _runs_on(services.get(r[4]), day):
                    groups.setdefault((r[1], r[3] or tid), []).append((tid, json.loads(r[7])))
            ids = []
            for trips in groups.values():
                for train in chain(trips, station):
                    rid = "+".join(t for t, _ in train)
                    ids.append(rid)
                    if rid in runs:
                        continue
                    calls: list = []
                    for _, cs in train:
                        if calls:
                            # The stop where one trip hands over to the next: arrive on the first, leave on the second.
                            calls[-1] = [calls[-1][0], calls[-1][1], cs[0][2]]
                            cs = cs[1:]
                        calls += [list(c) for c in cs]
                    first, final = rows[train[0][0]], rows[train[-1][0]]
                    runs[rid] = {"trips": [t for t, _ in train], "number": first[3], "product": first[2],
                                 "kind": first[1], "headsign": final[6], "shapes": [rows[t][5] for t, _ in train],
                                 "calls": calls}
            dates[day.isoformat()] = sorted(ids)
        used = {s for r in runs.values() for s in r["shapes"]}
        shapes = {k: _decode(v) for k, v in db.execute("SELECT id, points FROM shapes") if k in used}
    finally:
        db.close()
    called = {c[0] for r in runs.values() for c in r["calls"]}
    return {"v": CACHE_VERSION, "feed": feed, "source_version": meta.get("source_version") or None,
            "stops": {s: [stop_rows[s][2], stop_rows[s][3]] for s in called if s in stop_rows},
            "names": {s: stop_rows[s][1] for s in called if s in stop_rows},
            "runs": runs, "dates": dates, "shapes": shapes}


def all_trips(path: str, feed: str) -> list[tuple[str, str, str, list[str]]]:
    """(kind, product, number, [station names in order]) of every trip of a feed, whatever its dates: what a line is
    learnt from. Blocking."""
    db = sqlite3.connect("file:%s?mode=ro" % urllib.request.pathname2url(path), uri=True)
    try:
        names = {k: station_name(n) for k, n in db.execute("SELECT id, name FROM stops")}
        return [(kind, product, number, [names.get(c[0], c[0]) for c in json.loads(calls)])
                for kind, product, number, calls in db.execute(
                    "SELECT kind, product, number, calls FROM trips WHERE feed = ? ORDER BY id", (feed,))]
    finally:
        db.close()


# --------------------------------------------------------------------------
# SIRI-ET
# --------------------------------------------------------------------------

def _loc(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _epoch(text: Any) -> float | None:
    """'2026-12-21T17:13:00+01:00' -> epoch; None when it is not a time with an offset."""
    s = str(text or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        t = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return t.timestamp() if t.tzinfo is not None else None


_CALL_TIMES = {"AimedArrivalTime": "aimed_arrival", "AimedDepartureTime": "aimed_departure",
               "ExpectedArrivalTime": "expected_arrival", "ExpectedDepartureTime": "expected_departure",
               "ActualArrivalTime": "actual_arrival", "ActualDepartureTime": "actual_departure"}


def parse_et(raw: bytes) -> list[dict[str, Any]]:
    """One SIRI-ET message -> its journeys: {"ref", "date", "t" (when it was recorded), "line", "number", "cancelled"
    (True, False or None when not said), "calls": [{"stop", the times said, "cancelled"}]}. Raises ValueError for a
    message that is not XML or declares a DTD (none of Rejseplanen's does; entities are refused, not expanded)."""
    if b"<!DOCTYPE" in raw[:4096] or b"<!ENTITY" in raw:
        raise ValueError("a DTD in a SIRI message")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as err:
        raise ValueError("not XML: %s" % err) from None
    out = []
    for ej in root.iter():
        if _loc(ej.tag) != "EstimatedVehicleJourney":
            continue
        j: dict[str, Any] = {"ref": None, "date": None, "t": None, "line": None, "number": None, "cancelled": None,
                             "calls": []}
        for c in ej:
            tag, text = _loc(c.tag), (c.text or "").strip()
            if tag == "RecordedAtTime":
                j["t"] = _epoch(text)
            elif tag == "PublishedLineName":
                j["line"] = text or None
            elif tag == "Cancellation":
                j["cancelled"] = text.lower() == "true"
            elif tag in ("FramedVehicleJourneyRef", "TrainNumbers"):
                for x in c:
                    key = {"DataFrameRef": "date", "DatedVehicleJourneyRef": "ref", "TrainNumberRef": "number"}.get(
                        _loc(x.tag))
                    if key and (x.text or "").strip() and j[key] is None:
                        j[key] = x.text.strip()
            elif tag in ("EstimatedCalls", "RecordedCalls"):
                for call in c:
                    d: dict[str, Any] = {}
                    for x in call:
                        name = _loc(x.tag)
                        if name == "StopPointRef":
                            d["stop"] = norm(x.text)
                        elif name == "Cancellation":
                            d["cancelled"] = (x.text or "").strip().lower() == "true"
                        elif name in _CALL_TIMES:
                            when = _epoch(x.text)
                            if when is not None:
                                d[_CALL_TIMES[name]] = when
                    if d.get("stop"):
                        j["calls"].append(d)
        if j["ref"]:
            out.append(j)
    return out


class LiveTimes:
    """The live times of one feed, merged call by call. Not thread-safe across apply() and match(): a consumer applies
    and reads under one lock (or one thread)."""

    def __init__(self) -> None:
        self.journeys: dict[str, dict[str, Any]] = {}
        self.applied = 0
        self.changed = False

    def apply(self, journeys: Iterable[Mapping[str, Any]], received: float) -> None:
        for j in journeys:
            t = j.get("t") or received
            key = "%s|%s" % (j.get("date") or "", j["ref"])
            have = self.journeys.get(key)
            if have is None:
                have = self.journeys[key] = {"date": j.get("date"), "number": None, "line": None, "cancelled": False,
                                             "cancelled_t": 0.0, "t": 0.0, "calls": {}}
            for name in ("number", "line"):
                if j.get(name):
                    have[name] = j[name]
            if j.get("cancelled") is not None and t >= have["cancelled_t"]:
                have["cancelled"], have["cancelled_t"] = j["cancelled"], t
            for c in j.get("calls") or ():
                aimed = c.get("aimed_departure", c.get("aimed_arrival"))
                ck = "%s|%s" % (c["stop"], "" if aimed is None else int(aimed))
                old = have["calls"].get(ck)
                if old is None or t >= old["t"]:
                    have["calls"][ck] = {**(old or {}), **c, "t": t}
            have["t"] = max(have["t"], t)
            self.applied += 1
            self.changed = True

    def forget(self, now: float) -> None:
        for k in [k for k, j in self.journeys.items() if now - j["t"] > FORGET_S]:
            del self.journeys[k]
            self.changed = True

    def dump(self) -> dict[str, Any]:
        return {"v": CONTRACT_VERSION, "journeys": self.journeys}

    def load(self, data: Any, now: float) -> int:
        """Take up saved live times (a restart); newer ones already here win. The number of journeys taken up."""
        if not isinstance(data, dict) or data.get("v") != CONTRACT_VERSION:
            return 0
        n = 0
        for k, j in (data.get("journeys") or {}).items():
            if k not in self.journeys and isinstance(j, dict) and now - float(j.get("t") or 0) <= FORGET_S:
                self.journeys[k] = j
                n += 1
        return n


class LiveFeed:
    """The live times of one subscription, between its reader (`inbox`, appended to on the event loop) and the poll
    (`take`, in an executor thread). One per config entry: two feeds of one dataset would write one file.

        feed = LiveFeed("801", storage_dir)
        reader = FeedReader(session, ..., on_message=feed.inbox.append)
        runs, skipped = runs_now(index, feed.take(now), now)

    take() and save() hold one lock, so a save at shutdown waits for a poll still reading. The times take() returns are
    the feed's own, not a copy: use them before the next take()."""

    def __init__(self, dataset: str, storage_dir: str | None) -> None:
        self.dataset = str(dataset)
        self.inbox: deque[bytes] = deque(maxlen=INBOX_MAX)
        self.times = LiveTimes()
        self.bad = 0
        self._path = os.path.join(storage_dir, LIVE_FILE % self.dataset) if storage_dir else None
        self._loaded = False
        self._saved_at = 0.0
        self._lock = threading.Lock()

    def take(self, now: float) -> LiveTimes:
        """Everything received so far, merged. Blocking (the first call reads the file, some write it)."""
        with self._lock:
            self._take(now)
            if self.times.changed and now - self._saved_at >= SAVE_S:
                self._save(now)
            return self.times

    def save(self, now: float) -> None:
        """Take what is waiting and write the live times down. Blocking; a failure costs only what a restart would have
        kept."""
        with self._lock:
            self._take(now)
            if self.times.changed:
                self._save(now)

    def _take(self, now: float) -> None:
        self._load(now)
        while self.inbox:
            try:
                self.times.apply(parse_et(self.inbox.popleft()), now)
            except ValueError:
                self.bad += 1
        self.times.forget(now)

    def _load(self, now: float) -> None:
        if self._loaded:
            return
        self._loaded, self._saved_at = True, now
        if self._path is None:
            return
        try:
            with open(self._path, encoding="utf-8") as fh:
                self.times.load(json.load(fh), now)
        except (OSError, ValueError):
            pass

    def _save(self, now: float) -> None:
        self._saved_at = now
        if self._path is None:
            return
        tmp = self._path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.times.dump(), fh, separators=(",", ":"))
            os.replace(tmp, self._path)
            self.times.changed = False
        except OSError:
            pass


class Index:
    """One table's runs by train number and by stop and time, and the journeys already matched to them."""

    def __init__(self, table: Mapping[str, Any]) -> None:
        self.table = table
        self.by_time = table.get("feed") in JOIN_BY_TIME
        self.base = {iso: service_base(dt.date.fromisoformat(iso)) for iso in table.get("dates") or {}}
        self.numbers: dict[str, list[tuple[str, str]]] = {}
        self.at: dict[tuple[str, int], list[tuple[str, str]]] = {}
        self.matched: dict[str, tuple[str, str]] = {}
        runs = table.get("runs") or {}
        for iso, ids in (table.get("dates") or {}).items():
            for rid in ids:
                run = runs[rid]
                self.numbers.setdefault(run["number"], []).append((iso, rid))
                for stop, a, d in run["calls"]:
                    for s in {a, d} - {None}:
                        self.at.setdefault((stop, int(self.base[iso] + s)), []).append((iso, rid))

    def _stop(self, ref: str) -> str:
        """The timetable's stop: the reference itself, else its station, its first 7 digits (a platform)."""
        stops = self.table.get("stops") or {}
        return ref if ref in stops or ref[:7] not in stops else ref[:7]

    def _votes(self, j: Mapping[str, Any]) -> tuple[dict[tuple[str, str], int], int]:
        votes: dict[tuple[str, str], int] = {}
        asked = 0
        for c in j["calls"].values():
            hit = {x for f in ("aimed_arrival", "aimed_departure") if c.get(f) is not None
                   for x in self.at.get((self._stop(c["stop"]), int(c[f])), ())}
            if hit:
                asked += 1
                for x in hit:
                    votes[x] = votes.get(x, 0) + 1
        return votes, asked

    def match(self, key: str, j: Mapping[str, Any]) -> tuple[str, str] | None:
        """(date, run id) of a journey, or None (module docstring, THE JOIN). A match is kept; a miss is tried again when
        the journey says more."""
        if key in self.matched:
            return self.matched[key]
        votes, asked = self._votes(j)
        best = None
        if self.by_time:
            ranked = sorted(votes.items(), key=lambda x: -x[1])
            if ranked and ranked[0][1] * 2 > asked and (len(ranked) == 1 or ranked[1][1] < ranked[0][1]):
                best = ranked[0][0]
        else:
            mine = self.numbers.get(norm(j.get("number")), ())
            scored = sorted(((votes.get(x, 0), x) for x in mine), reverse=True)
            if scored and scored[0][0] > 0:
                best = scored[0][1]
        if best is not None:
            self.matched[key] = best
        return best


class Run:
    """One train (or replacement bus) out now: `key` "<number>-<day of month it leaves>", its `run` (load_table), service
    date `iso`, `times` (saw_livetrack.timetable.call_times), where it is (`state` "standing" or "running" at `index`),
    and whether live times were heard for it."""

    __slots__ = ("key", "rid", "run", "iso", "times", "state", "index", "live")

    def __init__(self, key: str, rid: str, run: Mapping[str, Any], iso: str, times: list, state: str, index: int,
                 live: bool) -> None:
        self.key, self.rid, self.run, self.iso = key, rid, run, iso
        self.times, self.state, self.index, self.live = times, state, index, live

    def __repr__(self) -> str:
        return "Run(%s %s@%d%s)" % (self.key, self.state, self.index, " live" if self.live else "")


def _merge(run: Mapping[str, Any], base: float, live: list[Mapping[str, Any]], index: Index) -> list[dict[str, Any]]:
    """A run's calls with the live times laid over them: each live call goes to the call at its stop nearest its aimed
    time; the newest message wins."""
    calls = [{"stop": s, "aimed_arrival": None if a is None else base + a,
              "aimed_departure": None if d is None else base + d} for s, a, d in run["calls"]]
    where: dict[str, list[int]] = {}
    for i, c in enumerate(calls):
        where.setdefault(c["stop"], []).append(i)
    said = sorted((c for j in live for c in j["calls"].values()), key=lambda c: c["t"])
    for c in said:
        spots = where.get(index._stop(c["stop"]))
        if not spots:
            continue
        aimed = c.get("aimed_departure", c.get("aimed_arrival"))

        def off(i: int) -> float:
            mine = [calls[i][f] for f in ("aimed_departure", "aimed_arrival") if calls[i][f] is not None]
            return 0.0 if aimed is None or not mine else min(abs(m - aimed) for m in mine)

        target = calls[min(spots, key=off)]
        for f in ("expected_arrival", "expected_departure", "actual_arrival", "actual_departure", "cancelled"):
            if f in c:
                target[f] = c[f]
    return calls


def runs_now(index: Index, live: LiveTimes, now: float, pre_departure_s: float = PRE_DEPARTURE_S,
             finished_s: float = FINISHED_S, carried: Mapping[str, float] | None = None) -> tuple[list[Run], dict[str, int]]:
    """(the runs out at epoch `now`, what was left out and why). A run with no live times runs on the timetable, or, when
    `carried` has its train number, that many seconds behind it: how late another source last said it was (Oresundstag,
    from Sweden)."""
    skipped: dict[str, int] = {}

    def skip(why: str) -> None:
        skipped[why] = skipped.get(why, 0) + 1

    table = index.table
    runs = table.get("runs") or {}
    if not runs:
        return [], {"no_timetable": 1}
    heard: dict[tuple[str, str], list] = {}
    stops = table.get("stops") or {}
    for key, j in list(live.journeys.items()):
        hit = index.match(key, j)
        if hit is not None:
            heard.setdefault(hit, []).append(j)
        elif not any(index._stop(c["stop"]) in stops for c in j["calls"].values()):
            # A bus: NT's feed is nine tenths buses, 577 of 612 journeys (MEASURED). Not kept.
            del live.journeys[key]
            skip("not_a_train")
        else:
            skip("journey_not_in_timetable")
    out: list[Run] = []
    keys: set[str] = set()
    for iso, ids in (table.get("dates") or {}).items():
        base = index.base[iso]
        for rid in ids:
            run = runs[rid]
            js = heard.get((iso, rid), [])
            first, last = _first(run["calls"]), _last(run["calls"])
            late = 0.0 if js else (carried or {}).get(run["number"], 0.0)
            if late and first is not None and last is not None:
                if not base + first - pre_departure_s <= now - late <= base + last + finished_s:
                    continue
            elif first is None or last is None or now < base + first - pre_departure_s - (3600 if js else 0) \
                    or now > base + last + finished_s + (LATE_WINDOW_S if js else 0):
                continue
            if any(j["cancelled"] for j in js) and all(j["cancelled"] for j in js):
                skip("cancelled")
                continue
            times = _tt.call_times(_merge(run, base, js, index))
            if len(times) < 2:
                skip("cancelled" if js else "no_times")
                continue
            if late:
                times = [(c, a + late, d + late, known) for c, a, d, known in times]
            place = _tt.place(times, now, pre_departure_s, finished_s)
            if place is None:
                continue
            # "leaves": a run cut to a part of its way keeps the day the train itself leaves (Oresundstag).
            left = dt.datetime.fromtimestamp(base + run.get("leaves", first), _tz()).day
            key = "%s-%d" % (run["number"] or rid, left)
            if key in keys:
                key = "%s-%s" % (key, run["trips"][0])
            keys.add(key)
            out.append(Run(key, rid, run, iso, times, place[0], place[1], bool(js)))
    return out, skipped


# --------------------------------------------------------------------------
# The client: the cache on disk, one per Home Assistant
# --------------------------------------------------------------------------

def default_opener(req: Any, timeout: float) -> Any:
    """With certifi's roots where there are any (Home Assistant ships them): the site's root, DigiCert TLS RSA4096 Root G5,
    is missing from some systems' own store (MEASURED 2026-12-21, a Windows 11)."""
    try:
        import certifi  # noqa: PLC0415 - optional
        context = ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001 - no certifi: the system's store
        context = ssl.create_default_context()
    return urllib.request.urlopen(req, timeout=timeout, context=context)


class RejseplanClient:
    """Keeps ONE cache of Denmark's trains on disk for every consumer. path() starts a check when one is due, on its own
    thread, and never waits; version() changes when the timetable does."""

    def __init__(self, storage_dir: str | None, user: str = DEFAULT_USER, opener: Any = None, clock: Any = None,
                 background: bool = True, timeout: float = 30, static_timeout: float = 300) -> None:
        if not user or not str(user).strip():
            raise ValueError("a non-empty User-Agent is required")
        self.storage_dir, self.user = storage_dir, user
        self._opener, self._clock = opener or default_opener, clock or time.time
        self._background, self.timeout, self.static_timeout = background, timeout, static_timeout
        self._state = threading.Lock()
        self._version: str | None = None
        self._checked: float | None = None
        self._retry = 0.0
        self._loaded = self._loading = False
        self.downloads = 0
        self.last_error: str | None = None
        self.kept: dict[str, int] = {}

    def _cache(self) -> str:
        return os.path.join(self.storage_dir or "", CACHE_NAME)

    def _load_meta(self) -> None:
        with self._state:
            if self._loaded or self.storage_dir is None:
                return
            self._loaded = True
        path = self._cache()
        if not os.path.exists(path):
            return
        try:
            db = sqlite3.connect("file:%s?mode=ro" % urllib.request.pathname2url(path), uri=True)
            try:
                meta = dict(db.execute("SELECT key, value FROM meta"))
            finally:
                db.close()
        except sqlite3.Error as err:
            self.last_error = type(err).__name__
            return
        if meta.get("v") == str(CACHE_VERSION) and meta.get("source_version"):
            with self._state:
                self._version = meta["source_version"]
                # The file's own date: it is touched at every check that found nothing new.
                self._checked = os.path.getmtime(path)

    def version(self) -> str | None:
        self._load_meta()
        with self._state:
            return self._version

    def path(self) -> str | None:
        """The cache, or None before one exists. Starts a check when one is due."""
        if self.storage_dir is None:
            return None
        self._load_meta()
        with self._state:
            now = self._clock()
            due = not self._loading and now >= self._retry and (
                self._version is None or self._checked is None or now - self._checked >= STATIC_TTL_S)
            have = self._version is not None
        if due:
            if self._background:
                threading.Thread(target=self.refresh, name="saw_rejseplan_timetable", daemon=True).start()
            else:
                self.refresh()
                with self._state:
                    have = self._version is not None
        return self._cache() if have and os.path.exists(self._cache()) else None

    def refresh(self) -> bool:
        """Check and, if there is a new timetable, fetch it, cut it and delete it, on THIS thread. Never raises; True when
        the cache changed. A failure keeps the last cache and waits STATIC_RETRY_S."""
        if self.storage_dir is None:
            return False
        self._load_meta()
        with self._state:
            if self._loading:
                return False
            self._loading = True
            self._retry = self._clock() + STATIC_RETRY_S
        try:
            changed = self._refresh()
            self.last_error = None
            return changed
        except Exception as err:  # noqa: BLE001 - the last cache stands
            self.last_error = "%s: %s" % (type(err).__name__, str(err)[:120])
            return False
        finally:
            with self._state:
                self._loading = False

    def _request(self, method: str) -> Any:
        req = urllib.request.Request(GTFS_URL, headers={"User-Agent": self.user}, method=method)
        try:
            return self._opener(req, self.timeout if method == "HEAD" else self.static_timeout)
        except urllib.error.HTTPError as err:
            raise FeedUnavailable("HTTP %s" % err.code) from None
        except OSError as err:
            raise FeedUnavailable(type(err).__name__) from None

    def _refresh(self) -> bool:
        with self._request("HEAD") as resp:
            newest = resp.headers.get("Last-Modified") or None
        cache, now = self._cache(), self._clock()
        if newest is not None and newest == self._version and os.path.exists(cache):
            os.utime(cache, (now, now))
            with self._state:
                self._checked = now
            return False
        tmp = os.path.join(self.storage_dir or "", CACHE_NAME + ".download")
        try:
            total = 0
            with self._request("GET") as resp, open(tmp, "wb") as out:
                newest = resp.headers.get("Last-Modified") or newest or "downloaded %d" % int(now)
                while chunk := resp.read(_CHUNK):
                    total += len(chunk)
                    if total > STATIC_MAX_BYTES:
                        raise FeedUnavailable("more than %d bytes" % STATIC_MAX_BYTES)
                    out.write(chunk)
            self.kept = build_cache(tmp, cache, newest)
            self.downloads += 1
        finally:
            for leftover in (tmp, cache + ".tmp"):
                if os.path.exists(leftover):
                    os.remove(leftover)
        with self._state:
            self._version, self._checked = newest, now
        return True
