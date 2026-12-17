"""Routes from adsbdb, one call sign at a time, for every Live Track aircraft integration (0.2.47).

Moved from Live Track Aircraft's adsbdb.py (backlog 292) when Live Track SALT became its second consumer (2026-12-17).

! ONE PER HOME ASSISTANT: shared(hass.data) keeps one AdsbdbRoutes under STORE_KEY, a SAW-neutral key. adsbdb counts
requests per ADDRESS, so two clients in one house would each think they had the whole limit. One cache, one queue, one
budget, one pause; a call sign both integrations see is asked once.

! ONLY A ROUTE THAT FITS is given out (choose): the answer is tested against where the aircraft is, and one that cannot
be true, or cannot be checked, is dropped. Measured accuracy of what adsbdb answers (the study adsb-route-accuracy):
27% correct in the US, 79% elsewhere, 87% in the Nordics. So a consumer with a better source asks this one last.

! THE TERMS. adsbdb's README: the flight route data is the work of David Taylor, Edinburgh and Jim Mason, Glasgow, and
may not be copied, published, or incorporated into other databases without David Taylor's permission. So: each install
looks up for itself, the answers live in MEMORY ONLY (2026-10-19), never in a file, never in anything published,
and an aircraft showing an adsbdb route carries ATTRIBUTION. A restart forgets them and costs one request per call sign
in view.

! MEASURED 2026-10-19:
  * /v0/callsign/<cs> is the API: 200 with response.flightroute, or 404 with {"response": "unknown callsign"}.
    ~0.7 s, ~640 bytes.
  * /v1/ is NOT: it answers 200 with the website's HTML for any callsign, known or not. So anything that is not JSON in
    the expected shape is a FAILURE here, never a miss and never a route. Do not "upgrade" API_URL to v1.
  * No rate-limit headers. The README: 512+ requests -> blocked 60 s; 1024+ -> blocked 300 s, reset on EACH request
    made during the block. The window is not documented. HOURLY_BUDGET keeps this client under 512 for any window up to
    an hour. A 429 stops every request for PAUSE_429_S, longer than the longest block, because retrying inside a block
    extends it.

How often: one request per NEW call sign, never per poll. route() answers from the cache and queues anything it has not
seen; async_drain() works the queue one request at a time, MIN_GAP_S apart, in the background. A hit is kept 30 days, a
miss 24 hours, a failed request 15 minutes.

By default only airline-shaped call signs are asked (three letters, a digit, up to three more), to keep the hourly budget
for them. any_shape=True asks any call sign of 4 to 8 letters and digits; Live Track SALT passes it for the few aircraft
it is about. Measured 2026-12-17: of 18 call signs of listed, government and ICE Air aircraft seen then, adsbdb knew four, two
of them registrations (Texas DPS); an unknown one answers 404 like any other.

No Home Assistant import; aiohttp only when it asks.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from typing import Any

from . import __version__

_LOGGER = logging.getLogger(__name__)

# ! SAW-NEUTRAL: the one client of the Home Assistant instance, in hass.data under this key.
STORE_KEY = "saw_adsbdb"
ROUTE_SOURCE = "adsbdb"                 # the entities' `route_source` (06_MAP_CONTRACT.md D4b)
API_URL = "https://api.adsbdb.com/v0/callsign/"
USER_AGENT = (f"saw-livetrack/{__version__} Live Track route lookups "
              "(+https://github.com/StrausbergAutomationWorks/LiveTrackCore)")
TIMEOUT_S = 25
MAX_BODY = 64 * 1024                  # an answer is ~640 bytes; a cap, not a size

HIT_TTL_S = 30 * 86400                # 2026-10-19
MISS_TTL_S = 86400                    # 2026-10-19
ERROR_TTL_S = 15 * 60                 # a failed request is not asked again for this long
MAX_NAME = 120
MAX_CACHE = 5000
MAX_QUEUE = 200

MIN_GAP_S = 1.0
HOURLY_BUDGET = 200
PAUSE_429_S = 15 * 60                 # longer than the 300 s block, which a request resets
ERRORS_BEFORE_PAUSE = 3
PAUSE_ERRORS_S = 10 * 60

HIT, MISS, LIMITED, ERROR = "hit", "miss", "limited", "error"

ATTRIBUTION = ("Route from adsbdb.com (https://www.adsbdb.com); route data by "
               "David Taylor, Edinburgh and Jim Mason, Glasgow")

_CALLSIGN = re.compile(r"^[A-Z]{3}[0-9][A-Z0-9]{0,3}$")
_ANY_CALLSIGN = re.compile(r"^[A-Z0-9]{4,8}$")
_AIRPORT = re.compile(r"^[A-Z0-9]{4}$")


# ---------------------------------------------------------------- pure parts

def lookup_key(callsign: str | None, any_shape: bool = False) -> str | None:
    """The callsign as asked, or None when it is not airline-shaped (with any_shape: not 4 to 8 letters and digits)."""
    if not callsign:
        return None
    cs = str(callsign).strip().upper()
    return cs if (_ANY_CALLSIGN if any_shape else _CALLSIGN).match(cs) else None


def _coord(value, limit: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if -limit <= value <= limit else None


def _airport(end) -> tuple[str, float | None, float | None, str | None] | None:
    if not isinstance(end, dict):
        return None
    code = end.get("icao_code")
    if not isinstance(code, str) or not _AIRPORT.match(code.strip().upper()):
        return None
    lat, lon = _coord(end.get("latitude"), 90.0), _coord(end.get("longitude"), 180.0)
    if lat is None or lon is None:
        lat = lon = None
    name = end.get("name")
    name = name.strip()[:MAX_NAME] if isinstance(name, str) else ""
    return code.strip().upper(), lat, lon, name or None


def parse(status: int, content_type: str | None, body: bytes) -> tuple[str, Any]:
    """(HIT, route) | (MISS, None) | (LIMITED, None) | (ERROR, reason).

    route: origin_icao, destination_icao, and the coordinates and airport name adsbdb gives
    for each end (None when absent; coordinates also when out of range).
    """
    if status == 429:
        return LIMITED, None
    if "json" not in (content_type or "").lower():
        return ERROR, "HTTP %d, not JSON (%s)" % (status, (content_type or "no content-type")[:40])
    try:
        payload = json.loads(body)
    except ValueError:
        return ERROR, "HTTP %d, unreadable JSON" % status
    response = payload.get("response") if isinstance(payload, dict) else None
    if status in (200, 404) and response == "unknown callsign":
        return MISS, None
    if status != 200:
        return ERROR, "HTTP %d" % status
    route = response.get("flightroute") if isinstance(response, dict) else None
    if not isinstance(route, dict):
        return ERROR, "no flightroute"
    origin, destination = _airport(route.get("origin")), _airport(route.get("destination"))
    if origin is None or destination is None:
        return ERROR, "no ICAO code for an end"
    return HIT, {
        "origin_icao": origin[0], "origin_lat": origin[1], "origin_lon": origin[2],
        "origin_name": origin[3],
        "destination_icao": destination[0],
        "destination_lat": destination[1], "destination_lon": destination[2],
        "destination_name": destination[3],
    }


class Cache:
    """Answers by callsign, in memory only, each with its own expiry."""

    TTL = {HIT: HIT_TTL_S, MISS: MISS_TTL_S, ERROR: ERROR_TTL_S}

    def __init__(self, cap: int = MAX_CACHE) -> None:
        self._cap = cap
        self._d: OrderedDict[str, tuple[str, Any, float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._d)

    def get(self, key: str, now: float) -> tuple[str, Any] | None:
        got = self._d.get(key)
        if got is None:
            return None
        if now >= got[2]:
            del self._d[key]
            return None
        return got[0], got[1]

    def put(self, key: str, state: str, route: Any, now: float) -> None:
        self._d.pop(key, None)
        self._d[key] = (state, route if state == HIT else None, now + self.TTL[state])
        while len(self._d) > self._cap:
            self._d.popitem(last=False)


class Budget:
    """At most `limit` requests in any rolling hour."""

    def __init__(self, limit: int = HOURLY_BUDGET) -> None:
        self._limit = limit
        self._sent: deque[float] = deque()

    def _trim(self, now: float) -> None:
        while self._sent and now - self._sent[0] >= 3600:
            self._sent.popleft()

    def allow(self, now: float) -> bool:
        self._trim(now)
        return len(self._sent) < self._limit

    def free_at(self, now: float) -> float:
        self._trim(now)
        return now if len(self._sent) < self._limit else self._sent[0] + 3600

    def record(self, now: float) -> None:
        self._sent.append(now)


# ---------------------------------------------------------------- does the route fit?
#
# adsbdb maps a call sign to a route from a schedule snapshot that is not kept current: airlines reassign flight
# numbers between seasons, so an answer is often a route that number once flew (measured near ORD 2026-08-25: 16 of 34).
# The rules are Live Track Aircraft's strict "schedule" ones, unchanged, calibrated on that sample; its tests hold the
# two copies together. Spherical throughout, so they hold across the antimeridian, near the poles and in the south.

PLAUSIBLE = "plausible"
MIN_CROSS_TRACK_KM = 150.0            # the widest correct answer was 189 km off on ~4,000 km, the tightest wrong 216 on ~600
CROSS_TRACK_FRACTION = 0.06
TERMINAL_ALT_FT = 10000               # below this an aircraft is near one end of its route
TERMINAL_RANGE_KM = 150.0
PAST_END_FACTOR = 1.25
FT_PER_M = 3.28084
_EARTH_KM = 6371.0


def _hav_km(lat1, lon1, lat2, lon2):
    p1, l1, p2, l2 = map(math.radians, (lat1, lon1, lat2, lon2))
    dp, dl = p2 - p1, l2 - l1
    return 2 * _EARTH_KM * math.asin(math.sqrt(
        math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2))


def _bearing(lat1, lon1, lat2, lon2):
    p1, l1, p2, l2 = map(math.radians, (lat1, lon1, lat2, lon2))
    dl = l2 - l1
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def _cross_track_km(o_lat, o_lon, d_lat, d_lon, lat, lon):
    """Perpendicular distance from the aircraft to the great circle."""
    d13 = _hav_km(o_lat, o_lon, lat, lon) / _EARTH_KM
    t13 = math.radians(_bearing(o_lat, o_lon, lat, lon))
    t12 = math.radians(_bearing(o_lat, o_lon, d_lat, d_lon))
    return abs(math.asin(math.sin(d13) * math.sin(t13 - t12)) * _EARTH_KM)


def fits(o_lat, o_lon, d_lat, d_lon, lat, lon, altitude_ft=None) -> tuple[bool, str]:
    """(whether an aircraft here can be flying this route, the rule that decided)."""
    leg_km = _hav_km(o_lat, o_lon, d_lat, d_lon)
    if leg_km < 1.0:                              # origin == destination; nothing to test
        return True, "same_airport"
    to_origin, to_dest = _hav_km(lat, lon, o_lat, o_lon), _hav_km(lat, lon, d_lat, d_lon)
    if min(to_origin, to_dest) <= TERMINAL_RANGE_KM:
        return True, "near_an_end"
    if _cross_track_km(o_lat, o_lon, d_lat, d_lon, lat, lon) > max(MIN_CROSS_TRACK_KM, leg_km * CROSS_TRACK_FRACTION):
        return False, "off_great_circle"
    if to_origin > leg_km * PAST_END_FACTOR or to_dest > leg_km * PAST_END_FACTOR:
        return False, "past_end"
    if altitude_ft is not None and altitude_ft < TERMINAL_ALT_FT:
        return False, "low_far_from_ends"
    return True, "on_route"


def choose(route: dict | None, lookup: Callable | None, lat, lon, altitude_ft=None) -> tuple[dict | None, str | None, int]:
    """The route to publish, or (None, None, 0). ! ONLY A ROUTE THAT FITS: one that cannot be checked is not published.

    lookup: the consumer's own airport table, code -> {"lat", "lon", "tz", ...} or None; its coordinates are used first.
    An end it does not know, or no table at all (None), uses the coordinates adsbdb sent.
    The route carries both ends' codes, coordinates, adsbdb's names, the table's zones, and `route_check_rule`.
    """
    if not route or lat is None or lon is None:
        return None, None, 0
    leg: dict[str, Any] = {"route_observations": None, "route_time_check": "no_times"}
    for end in ("origin", "destination"):
        code = leg[end + "_icao"] = route[end + "_icao"]
        leg[end + "_name"] = route.get(end + "_name")
        got = lookup(code) if lookup is not None else None
        if got:
            leg[end + "_lat"], leg[end + "_lon"], leg[end + "_tz"] = got["lat"], got["lon"], got.get("tz")
        elif route.get(end + "_lat") is not None:
            leg[end + "_lat"], leg[end + "_lon"], leg[end + "_tz"] = route[end + "_lat"], route[end + "_lon"], None
        else:
            return None, None, 0
    ok, leg["route_check_rule"] = fits(leg["origin_lat"], leg["origin_lon"], leg["destination_lat"],
                                       leg["destination_lon"], lat, lon, altitude_ft)
    return (leg, PLAUSIBLE, 1) if ok else (None, None, 0)


# ------------------------------------------------------- the lookup client

class AdsbdbRoutes:
    """One per Home Assistant instance (shared()): every integration and entry shares the cache, the queue and the
    budget, because adsbdb counts requests per address."""

    def __init__(self, clock=time.time, sleep=asyncio.sleep, fetch=None) -> None:
        # clock, sleep and fetch are replaced only by the offline tests.
        self._clock, self._sleep = clock, sleep
        self._fetch_fn = fetch or self._fetch
        self.cache = Cache()
        self.budget = Budget()
        self._queue: OrderedDict[str, None] = OrderedDict()
        self._draining = False
        self._errors = 0
        self.paused_until = 0.0
        self.status = "idle"

    @property
    def pending(self) -> bool:
        return bool(self._queue)

    def route(self, callsign: str | None, now: float | None = None, any_shape: bool = False) -> dict | None:
        """The cached route for this callsign; queues it when not yet asked."""
        key = lookup_key(callsign, any_shape)
        if key is None:
            return None
        now = self._clock() if now is None else now
        got = self.cache.get(key, now)
        if got is None:
            if key not in self._queue and len(self._queue) < MAX_QUEUE:
                self._queue[key] = None
            return None
        return got[1] if got[0] == HIT else None

    def peek(self, callsign: str | None, now: float | None = None) -> dict | None:
        """The cached route for this callsign, or None. CHANGES NOTHING: no
        queueing, no expiry. Live Track Aircraft reads it before a poll's executor
        job, to resolve the airports of the routes route() will return."""
        key = lookup_key(callsign)
        if key is None:
            return None
        now = self._clock() if now is None else now
        got = self.cache._d.get(key)
        if got is None or now >= got[2] or got[0] != HIT:
            return None
        return got[1]

    def _set(self, status: str) -> None:
        if status != self.status:
            self.status = status
            _LOGGER.debug("adsbdb: %s", status)

    async def _fetch(self, session, key: str) -> tuple[int, str | None, bytes]:
        import aiohttp  # noqa: PLC0415 - HA's own dependency; kept out of the pure part

        async with session.get(API_URL + key, timeout=aiohttp.ClientTimeout(total=TIMEOUT_S),
                               headers={"User-Agent": USER_AGENT, "Accept": "application/json"}) as resp:
            body = bytearray()
            async for chunk in resp.content.iter_chunked(1 << 14):
                body += chunk
                if len(body) > MAX_BODY:
                    return resp.status, "too large", b""
            return resp.status, resp.headers.get("Content-Type"), bytes(body)

    async def async_drain(self, session) -> None:
        """Work the queue, one request at a time. Returns when it is empty,
        paused, or the hourly budget is spent; the next poll starts it again."""
        if self._draining:
            return
        self._draining = True
        try:
            first = True
            while self._queue:
                now = self._clock()
                if now < self.paused_until:
                    return
                if not self.budget.allow(now):
                    self._set("hourly budget of %d spent until %s" % (
                        HOURLY_BUDGET, _utc(self.budget.free_at(now))))
                    return
                if not first:
                    await self._sleep(MIN_GAP_S)
                first = False
                key = next(iter(self._queue))
                now = self._clock()
                self.budget.record(now)
                try:
                    status, ctype, body = await self._fetch_fn(session, key)
                    state, value = parse(status, ctype, body)
                except Exception as err:  # noqa: BLE001 - network, timeouts
                    state, value = ERROR, err.__class__.__name__
                now = self._clock()
                if state == LIMITED:
                    # The callsign stays queued; nothing is sent during the pause.
                    self.paused_until = now + PAUSE_429_S
                    self._set("paused after HTTP 429 until %s" % _utc(self.paused_until))
                    _LOGGER.warning("adsbdb answered 429; no requests until %s", _utc(self.paused_until))
                    return
                del self._queue[key]
                self.cache.put(key, state, value, now)
                if state == ERROR:
                    self._errors += 1
                    if self._errors >= ERRORS_BEFORE_PAUSE:
                        self.paused_until = now + PAUSE_ERRORS_S
                        self._set("paused after %d failures (%s) until %s" % (
                            self._errors, value, _utc(self.paused_until)))
                        self._errors = 0
                        return
                    self._set("failed: %s" % value)
                else:
                    self._errors = 0
                    self._set("ok")
        finally:
            self._draining = False


def _utc(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(epoch))


def shared(store: dict) -> AdsbdbRoutes:
    """The instance's one client, made on first use. store is the consumer's hass.data."""
    client = store.get(STORE_KEY)
    if client is None:
        client = store[STORE_KEY] = AdsbdbRoutes()
    return client
