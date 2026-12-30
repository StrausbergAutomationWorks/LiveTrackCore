"""Transport Canberra's buses and light rail for Live Track Transit.

Design and measurements: 30_Integrations/Live_Track_Transit/20_Research/DESIGN_CANBERRA_20261230.md. Data: Transport
Canberra, CC BY. Each user brings their own key, a client id and a client secret, given here as "id:secret". NO
homeassistant imports; needs the `gtfs` extra.

    client = CanberraClient("id:secret", modes={LIGHT_RAIL, BUS}, storage_dir=...)
    vehicles = client.snapshot()          # [tfnsw_city.CityVehicle]; blocking, so in an executor

One request gives both modes' positions, every POSITIONS_TTL_S, and one their trip updates, every UPDATES_TTL_S: about 3
a minute of the 30 the portal allows an application.

MEASURED 2026-12-30 (23 reads over six minutes; the timetable of that day), and handled here once:
* A TRAM'S BEARING IS BACKWARDS: against how they moved, 26 of 30 were over 150 degrees off. None is given; its trip's
  shape says which way it faces. The buses' are right (9 degrees off at the median).
* vehicle.id IS A VIN on some buses and the fleet number on the rest: a vehicle is its LABEL.
* vehicle-positions-mywayplus.pb, which the public registers list, is a copy remade about every 100 s. The file read
  here is made when it is asked for.
* EMPTY is what 181 of 182 vehicles say of their occupancy: not passed on.
* A ROUTE'S LONG NAME is one variant's ("S - Alfred Deakin HS to Lanyon"): a vehicle is named by its trip's headsign.
* THE TIMETABLE (43 MB, 305 MB unpacked) carries neither ETag nor Last-Modified. It is fetched weekly, or when most of
  the feed's trips are not in it, then at most daily. Of stop_times.txt (282 MB) only the trams' rows are kept, read a
  line at a time: the updates name every vehicle's next stop.
* The next stop is the first whose predicted time is still ahead: 87 of 88 moving vehicles were getting nearer to it.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import os
import re
import threading
import time
import zipfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ._keyed import AuthRefused, Backoff, FeedUnavailable, KeyedError, KeyRefused, KeyRing, RateLimited, fetch
from .tfnsw_city import BUS, DEFAULT_USER, LIGHT_RAIL, CityVehicle, _decode, download, next_call

MODES = (LIGHT_RAIL, BUS)
# CityVehicle.feed
FEEDS = {LIGHT_RAIL: "lightrail", BUS: "buses"}

_ROOT = "https://transport.api.act.gov.au/gtfs/data/gtfs/v2/"
POSITIONS_URL = _ROOT + "vehicle-positions.pb"
UPDATES_URL = _ROOT + "trip-updates.pb"
# A few hundred bytes: what a new key is tried on.
ALERTS_URL = _ROOT + "service-alerts.pb"
# google_transit.zip beside it lacks the 125 school routes, and nothing else.
STATIC_URL = _ROOT + "gtfs.zip"

ATTRIBUTION = "Data: Transport Canberra, CC BY"
TERMS_URL = "https://www.transport.act.gov.au/contact-us/information-for-developers"
KEY_URL = "https://anypoint.mulesoft.com/exchange/portals/act-government-9/"
TIME_ZONE = "Australia/Sydney"

COLOURS = {LIGHT_RAIL: "#BD0021", BUS: "#0042AC"}

POSITIONS_TTL_S = 25.0
UPDATES_TTL_S = 55.0
UPDATES_KEEP_S = 300.0
FEED_MAX_AGE_S = 600.0
FIX_MAX_AGE_S = 600.0
MAX_BODY = 16 * 1024 * 1024
# The Australian Capital Territory and Queanbeyan, with a margin (latitude, longitude).
ACT = (-35.95, -35.05, 148.75, 149.45)

STATIC_CHECK_S = 7 * 24 * 3600.0
STATIC_EARLY_S = 24 * 3600.0
STATIC_RETRY_S = 3600.0
STATIC_MAX_BYTES = 192 * 1024 * 1024
# Headsigns are kept for the trips of these days from yesterday: a week's use, and room for a late download.
HEADSIGN_DAYS = 12
# Under half of at least so many trips known: this is not the timetable the feed runs on.
KNOWN_MIN_TRIPS = 5
KNOWN_MIN_SHARE = 0.5
_TABLE_VERSION = 1
_WHOLE = ("agency.txt", "feed_info.txt", "calendar.txt", "calendar_dates.txt", "stops.txt")


def in_act(lat, lon):
    return ACT[0] < lat < ACT[1] and ACT[2] < lon < ACT[3]


def headers(key, user=DEFAULT_USER):
    """`key` is "client id:client secret"."""
    return {"User-Agent": user, "Authorization": "Basic " + base64.b64encode(str(key).strip().encode()).decode("ascii")}


def _rows(z, name):
    if name not in z.namelist():
        return
    with z.open(name) as fh:
        for r in csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8-sig", newline="")):
            yield {k: (v or "").strip() for k, v in r.items() if k}


def cut_timetable(src, trams, today):
    """Read the whole timetable at `src` once; write its light rail to `trams`, a small GTFS zip.
    Returns what the vehicles need: routes, stop names, and each trip's headsign for the days from yesterday on."""
    from .gtfs.filter import services_on
    with zipfile.ZipFile(src) as z, zipfile.ZipFile(trams, "w", zipfile.ZIP_DEFLATED) as out:
        routes = {r["route_id"]: [r.get("route_short_name", ""), r.get("route_color", ""), r.get("route_type", "")]
                  for r in _rows(z, "routes.txt")}
        rail = {rid for rid, r in routes.items() if r[2] == "0"}
        days = [today + timedelta(days=n) for n in range(-1, HEADSIGN_DAYS)]
        running = services_on(z, days)
        heads, trips, shapes, tram_trips = {}, {}, set(), set()

        def copy(name, keep):
            with z.open(name) as fh, out.open(name, "w") as raw:
                text = io.TextIOWrapper(fh, encoding="utf-8-sig", newline="")
                to = io.TextIOWrapper(raw, encoding="utf-8", newline="")
                rd = csv.DictReader(text)
                wr = csv.DictWriter(to, rd.fieldnames)
                wr.writeheader()
                for r in rd:
                    if keep(r):
                        wr.writerow(r)
                to.flush()
                to.detach()

        def trip(r):
            tram = r["route_id"].strip() in rail
            if tram:
                shapes.add(r["shape_id"])
                tram_trips.add(r["trip_id"].strip().encode())
            if running is None or r["service_id"].strip() in running:
                sign = (r.get("trip_headsign") or "").strip()
                trips[r["trip_id"].strip()] = heads.setdefault(sign, len(heads))
            return tram

        for name in _WHOLE:
            if name in z.namelist():
                out.writestr(name, z.read(name))
        copy("routes.txt", lambda r: r["route_id"].strip() in rail)
        copy("trips.txt", trip)
        copy("shapes.txt", lambda r: r["shape_id"] in shapes)
        # Through a buffer: 7.6 s for the whole cut, not 11.7 (MEASURED on a laptop).
        with io.BufferedReader(z.open("stop_times.txt"), 1024 * 1024) as fh, out.open("stop_times.txt", "w") as to:
            head = fh.readline()
            to.write(head)
            n = [c.strip(b' "\r\n') for c in head.removeprefix(b"\xef\xbb\xbf").split(b",")].index(b"trip_id")
            for row in fh:
                if row.split(b",", n + 1)[n].strip(b' "\r\n') in tram_trips:
                    to.write(row)
        stops = {r["stop_id"]: r.get("stop_name", "") for r in _rows(z, "stops.txt")}
    if not trips or not shapes:
        raise ValueError("a timetable with no trips in the coming days, or no light rail")
    return {"v": _TABLE_VERSION, "routes": routes, "stops": stops, "headsigns": list(heads), "trips": trips}


class CanberraClient:
    """Polls Transport Canberra for one config entry. Thread-safe; snapshot() blocks."""

    def __init__(self, key, modes=MODES, storage_dir=None, user=DEFAULT_USER, timeout=30, static_timeout=600,
                 opener=None, clock=None, background=True):
        self.modes = frozenset(modes)
        if not self.modes or not self.modes <= set(MODES):
            raise ValueError("unknown or no modes %r" % (sorted(self.modes),))
        if not user or not str(user).strip():
            raise ValueError("a non-empty User-Agent is required")
        self.user, self.timeout, self.static_timeout = user, timeout, static_timeout
        self.storage_dir = storage_dir
        self._opener, self._clock, self._background = opener, clock or time.time, background
        self._ring = KeyRing(self._clock)
        self._ring.add("transit", key)
        self._lock, self._state = threading.RLock(), threading.Lock()
        self._backoff = {}
        self._pos = None                # (when, feed)
        self._upd = (0.0, 0.0, {})      # (when it answered, when it was asked, {(trip, day): TripUpdate})
        self._error = None
        self._table, self._checked_at = None, None
        self._loaded = self._loading = False
        self._retry_at = 0.0
        self._strange = False           # most of the feed's trips are not in the timetable
        self.fetch_count = 0
        self.dropped = {"outside_act": 0, "old_fix": 0, "no_identity": 0}

    # --- the timetable ---------------------------------------------------------------------------------------------

    def _paths(self):
        base = os.path.join(self.storage_dir, "saw_transport_canberra")
        return base + "_lightrail.zip", base + ".json"

    def static_path(self):
        """The light rail's timetable zip on disk, or None."""
        if self.storage_dir is None:
            return None
        path = self._paths()[0]
        return path if os.path.exists(path) else None

    def static_version(self):
        """Changes when the timetable is fetched again; None before one is loaded."""
        with self._state:
            return self._checked_at if self._table is not None else None

    def _load(self):
        """Read the copy on disk once."""
        with self._state:
            if self._loaded:
                return
            self._loaded = True
        zp, mp = self._paths()
        try:
            with open(mp, encoding="utf-8") as fh:
                table = json.load(fh)
            if table["v"] != _TABLE_VERSION or not os.path.exists(zp):
                return
            at = float(table["checked_at"])
        except (OSError, ValueError, KeyError, TypeError):
            return
        with self._state:
            self._table, self._checked_at = table, at

    def _due(self, now):
        every = STATIC_EARLY_S if self._strange else STATIC_CHECK_S
        return (self._checked_at is None or now - self._checked_at >= every) and now >= self._retry_at

    def refresh_static(self, force=False):
        """Fetch and cut the timetable if it is due, on THIS thread. Never raises. True when there is a new one."""
        if self.storage_dir is None:
            return False
        self._load()
        now = self._clock()
        with self._state:
            if self._loading or not (force or self._due(now)):
                return False
            self._loading = True
            self._retry_at = now + STATIC_RETRY_S
        zp, mp = self._paths()
        raw, cut = zp + ".download", zp + ".tmp"
        try:
            self.fetch_count += 1
            download(STATIC_URL, headers(self._ring.active(), self.user), raw, self.static_timeout, self._opener,
                     STATIC_MAX_BYTES)
            table = cut_timetable(raw, cut, datetime.fromtimestamp(now, ZoneInfo(TIME_ZONE)).date())
            table["checked_at"] = now
            with open(mp + ".tmp", "w", encoding="utf-8") as fh:
                json.dump(table, fh, ensure_ascii=False, separators=(",", ":"))
            os.replace(cut, zp)
            os.replace(mp + ".tmp", mp)
            with self._state:
                self._table, self._checked_at, self._strange = table, now, False
            return True
        except Exception:  # noqa: BLE001 - keep the last copy; the positions do not need it
            return False
        finally:
            for p in (raw, cut, mp + ".tmp"):
                if os.path.exists(p):
                    os.remove(p)
            with self._state:
                self._loading = False

    def _ensure_static(self, now):
        if self.storage_dir is None:
            return
        self._load()
        with self._state:
            due = self._due(now) and not self._loading
        if not due:
            return
        if self._background:
            threading.Thread(target=self.refresh_static, daemon=True, name="saw_transport_canberra_timetable").start()
        else:
            self.refresh_static()

    # --- the feed --------------------------------------------------------------------------------------------------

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
        if now - feed.header.timestamp > FEED_MAX_AGE_S:
            raise FeedUnavailable("a feed %d s old from %s" % (now - feed.header.timestamp, url))
        return feed

    def _poll(self, now):
        if self._pos is None or now - self._pos[0] >= POSITIONS_TTL_S:
            try:
                self._pos, self._error = (now, self._get(POSITIONS_URL, now)), None
                self._ring.ok()
            except AuthRefused:
                raise
            except KeyedError as err:
                self._error = str(err)
                if isinstance(err, KeyRefused) and self._ring.refused(self._ring.active()):
                    self._ring.active()         # raises AuthRefused: that was the only key
                if self._pos is not None and now - self._pos[0] > FIX_MAX_AGE_S:
                    self._pos = None
        answered, asked, old = self._upd
        if self._pos is not None and now - asked >= UPDATES_TTL_S:
            try:
                feed = self._get(UPDATES_URL, now)
                got = {(e.trip_update.trip.trip_id, e.trip_update.trip.start_date): e.trip_update
                       for e in feed.entity if e.HasField("trip_update")}
                self._upd = (now, now, got)
            except AuthRefused:
                raise
            except KeyedError:
                self._upd = (answered, now, old if now - answered <= UPDATES_KEEP_S else {})

    def snapshot(self):
        """Every vehicle of the chosen modes, now. Raises AuthRefused once the key has been refused for ten minutes,
        FeedUnavailable when there is nothing to give."""
        with self._lock:
            now = self._clock()
            self._poll(now)
            self._ensure_static(now)
            if self._pos is None:
                raise FeedUnavailable(self._error or "no answer from %s" % POSITIONS_URL)
            with self._state:
                table = self._table or {"routes": {}, "stops": {}, "headsigns": [], "trips": {}}
            rows = [e.vehicle for e in self._pos[1].entity if e.HasField("vehicle")]
            if self._table is not None:
                asked = {v.trip.trip_id for v in rows if v.trip.trip_id}
                known = sum(t in table["trips"] for t in asked)
                self._strange = len(asked) >= KNOWN_MIN_TRIPS and known < KNOWN_MIN_SHARE * len(asked)
            return list(self._vehicles(rows, table, now))

    def stats(self):
        """For diagnostics. Never a key."""
        with self._lock:
            return {"error": self._error, "dropped": dict(self.dropped), "requests": self.fetch_count,
                    "timetable_at": self._checked_at, "timetable_strange": self._strange}

    def _vehicles(self, rows, table, now):
        for v in rows:
            rid, tid = v.trip.route_id.strip(), v.trip.trip_id.strip()
            if not rid or not v.HasField("position"):
                continue
            label = v.vehicle.label.strip() or v.vehicle.id.strip()
            short, colour, rtype = table["routes"].get(rid) or ("", "", "")
            # Before the timetable is here, a tram is known by its name.
            mode = LIGHT_RAIL if rtype == "0" or (not rtype and label.startswith("LRV")) else BUS
            if mode not in self.modes:
                continue
            lat, lon = v.position.latitude, v.position.longitude
            if not in_act(lat, lon):
                self.dropped["outside_act"] += 1
                continue
            if not v.timestamp or now - v.timestamp > FIX_MAX_AGE_S:
                self.dropped["old_fix"] += 1
                continue
            if not label:
                self.dropped["no_identity"] += 1
                continue
            line = short or rid
            sign = table["trips"].get(tid)
            head = table["headsigns"][sign] if sign is not None else ""
            stop = at = delay = None
            u = self._upd[2].get((tid, v.trip.start_date))
            got = next_call(u, now) if u is not None else None
            if got is not None:
                stop, at, delay = got
            bearing = v.position.bearing if mode == BUS and v.position.HasField("bearing") else None
            yield CityVehicle(
                mode=mode, feed=FEEDS[mode], identity=label, line=line,
                line_name="Route %s to %s" % (line, head) if head else None,
                colour="#" + colour.upper() if re.fullmatch(r"[0-9A-Fa-f]{6}", colour) else COLOURS[mode],
                route_id=rid, trip_id=tid or None, start_date=v.trip.start_date or None, latitude=lat, longitude=lon,
                bearing=None if bearing is None else round(bearing, 1) % 360,
                speed_kmh=round(v.position.speed * 3.6, 1) if v.position.HasField("speed") else None,
                observed_at=int(v.timestamp), fleet_name=label, mmsi=None, replacement=False, school=rtype == "712",
                occupancy=None, next_stop_id=stop, next_stop=(table["stops"].get(stop) or None) if stop else None,
                next_stop_at=at, delay_s=delay)
