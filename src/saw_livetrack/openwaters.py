"""Open Waters AIS: ONE shared client per Home Assistant instance, for every SAW consumer (backlog 371, 2026-12-06).

aisstream.io stops on 31 December 2026 and takes no new keys (its GitHub profile, read 2026-12-06), so Live Track
Ships and Live Track SALT move here. This module keeps aisstream.Client's API (add_area, add_vessels, update, remove,
claim, claimed_by_others, release, status, shared) so a consumer changes its import and its key, nothing else.

THE SERVICE, read from its own server source (openwatersio/aiscast, server/stream.go, tiers.go, auth.go,
docs/limits.md; 2026-12-06), not inferred:
  * wss://ais.openwaters.io/v1/stream. A token goes in "Authorization: Bearer <token>"; none means anonymous.
  * The first frame is "welcome", with the limits in force for this connection (conns, rate, area, mmsis).
  * {"type": "subscribe", "bbox": [[minLat, minLon, maxLat, maxLon], ...], "mmsi": [...], "snapshot": true}.
    bbox and mmsi are ORed. A new subscribe REPLACES the old. snapshot replays the last known events first.
  * Limits per token: anonymous 2 streams per address, 20 msg/s, 100 sq deg, 10 MMSIs; personal 2 streams,
    50 msg/s, 400 sq deg, 50 MMSIs. Over the rate the stream is THINNED and stays up; over the area or the list an
    {"type": "error"} frame comes back and the old subscription STAYS. Area = the sum of |dLat x dLon| of the boxes.
  * A box is [minLat, minLon, maxLat, maxLon] and matches lat in [minLat, maxLat], lon in [minLon, maxLon]: NO
    antimeridian wrap. A box that crosses 180 must arrive already split; _to_bbox orders each pair's corners.
  * The server pings every 30 s and drops a peer that does not answer within 10 s.
  * Events: {"type": "event", "mmsi", "msg_type", "lat", "lon", "time", "source", "license", "attribution",
    "message": {...}}. msg_type uses aisstream's names and "message" is the same go-ais packet aisstream sent inside
    Message.<type>, so the static and position fields read exactly as before (40 s probe over Lake Michigan,
    2026-12-06: PositionReport, ShipStaticData, StandardClassBPositionReport). There is NO ShipName beside a
    position: the name comes from the static cache, or from the message itself (type 19).
  * "attribution" is the credit line the consumer must display for that record; it is carried on each
    Observation as extra["attribution"].

TWO CONNECTIONS PER TOKEN, as on aisstream: AREA (the union of every area consumer's boxes) and VESSELS (the union
of every list consumer's MMSIs, sent with NO bbox, so the area cap does not apply). Each observation goes to the
consumers whose boxes hold it (and, for a list consumer, whose list names it), re-labelled with that consumer's
domain. A change of consumers REPLACES the subscription on the open socket, paced REPLACE_PACE_S apart.

TOKENS: mint_token() asks POST /v1/keys for a free personal token for an Ed25519 key made here (no account, no
email; tokens never expire; "One token is all a client ever needs", docs/limits.md). Decided 2026-12-06: each
integration mints its own, once.

! No Home Assistant import and no aiohttp import at module level: the session and the task factory come from the
consumer. The parser's static handling and dimensions are COPIED BY SPAN from aisstream.Parser (0.2.45), so this
module stands alone once aisstream.py goes.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as _dt
import json
import logging
import random
import re
import time
from dataclasses import replace
from typing import Any, Callable

from . import __version__
from .ais import KNOTS_TO_KMH, Observation, StaticCache, rot_to_dps

_LOGGER = logging.getLogger(__name__)

STORE_KEY = "saw_openwaters"
AREA = "area"
VESSELS = "vessels"

URL = "wss://ais.openwaters.io/v1/stream"
KEYS_URL = "https://ais.openwaters.io/v1/keys"
TOKEN_PAGE = "https://openwaters.io/ais/token/"
SERVICE_PAGE = "https://openwaters.io/ais/"
ATTRIBUTION = "Open Waters AIS (https://openwaters.io/ais/)"
# ! REQUIRED FROM 2027-02-01 (https://openwaters.io/terms/user-agent/): a request to ais.openwaters.io must name the
# app, its version and a URL or address where its author can be reached, or it is answered with HTTP 403. A host
# application's own default (aiohttp's, Home Assistant's) gives no contact. Keep the name the same across releases.
# An address, not the repository: Open Waters writes to it before a change breaks this client (asked 2026-12-27).
USER_AGENT = f"saw-livetrack/{__version__} (StrausbergAutomationWorks@recordwise.org)"

# Limits per tier (server/tiers.go, 2026-12-06). The welcome frame is authoritative for a live connection; these are
# what a consumer can check BEFORE connecting (a setup dialog, a list size).
ANONYMOUS = {"conns": 2, "rate": 20, "area": 100.0, "mmsis": 10}
PERSONAL = {"conns": 2, "rate": 50, "area": 400.0, "mmsis": 50}

REPLACE_PACE_S = 1.1        # no documented limit; kept from aisstream so a burst of changes is one replace a second
COMPRESS_WBITS = 15         # the server offers permessage-deflate with context takeover
# ! A SOCKET CAN DIE WITHOUT CLOSING (Live Track Ships SSOT item 23, measured on aisstream 2026-10-20). aiohttp pings
# after HEARTBEAT_S with nothing received and drops the socket if no pong comes. Never an idle-data timeout: quiet
# water sends nothing for minutes.
HEARTBEAT_S = 30.0
BACKOFF_START_S = 2.0
BACKOFF_MAX_S = 300.0       # the service allows 20 connects a minute per token or address; backoff stays far below

POSITION_TYPES = frozenset({
    "PositionReport", "StandardClassBPositionReport",
    "ExtendedClassBPositionReport", "LongRangeAisBroadcastMessage",
})
STATIC_TYPES = frozenset({"ShipStaticData", "StaticDataReport"})

# ! AIS encodes "unavailable" IN BAND (05_SHARED_LESSONS.md B3).
COG_UNAVAILABLE = 360.0
HEADING_UNAVAILABLE = 511
SOG_UNAVAILABLE = 102.3
NAV_STATUS_UNDEFINED = 15
SHIP_TYPE_UNAVAILABLE = 0
MAX_PLAUSIBLE_LENGTH_M = 500.0

_FRACTION = re.compile(r"\.(\d+)")


def _clean(value, unavailable):
    if value is None:
        return None
    return None if value == unavailable else value


def _parse_time(raw):
    """RFC 3339 from Go: '2026-12-07T02:59:04.070862398Z' or '2026-12-07T02:57:53Z'. Python accepts at most six
    fractional digits (the aisstream lesson, SSOT item 10): truncate first. None on anything else."""
    if not raw or not isinstance(raw, str):
        return None
    try:
        s = _FRACTION.sub(lambda m: "." + m.group(1)[:6], raw.strip(), count=1)
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        t = _dt.datetime.fromisoformat(s)
        return t if t.tzinfo else t.replace(tzinfo=_dt.timezone.utc)
    except ValueError:
        return None


class Parser:
    """Open Waters /v1 event -> Observation, or None. Static messages go into the shared StaticCache."""

    def __init__(self, statics: StaticCache | None = None, domain: str = "openwaters"):
        self._static: StaticCache = statics if statics is not None else StaticCache()
        self.domain = domain

    # -- copied by span from aisstream.Parser (0.2.45) -------------------------------------------------------------
    def _remember_static(self, mt, body, mmsi):
        """! TWO different static messages, and Class B splits into parts. Class A sends ShipStaticData (Msg 5)
        every ~6 min and it is reliable. Class B sends StaticDataReport (Msg 24) where Part A is the NAME and Part B
        is the TYPE - and units transmit Part A far more reliably. Type-driven features must degrade to unknown."""
        if mt == "ShipStaticData":
            fields = {
                "name": (body.get("Name") or "").strip() or None,
                "type": _clean(body.get("Type"), SHIP_TYPE_UNAVAILABLE),
                "call_sign": (body.get("CallSign") or "").strip() or None,
                "destination": (body.get("Destination") or "").strip() or None,
                "imo": body.get("ImoNumber") or None,
                "draught_m": body.get("MaximumStaticDraught") or None,
            }
            fields.update(self._dimensions(body.get("Dimension") or {}))
            self._static.update(mmsi, fields)
        elif mt == "StaticDataReport":
            ra = body.get("ReportA") or {}
            if ra.get("Valid"):
                self._static.set_name(mmsi, (ra.get("Name") or "").strip())
            rb = body.get("ReportB") or {}
            # ! ReportB.Valid is false with all-zero dimensions on real traffic. PRESENCE OF A MESSAGE IS NOT
            # PRESENCE OF ITS PAYLOAD.
            if rb.get("Valid"):
                fields = {}
                t = _clean(rb.get("ShipType", rb.get("Type")), SHIP_TYPE_UNAVAILABLE)
                if t is not None:
                    fields["type"] = t
                fields.update(self._dimensions(rb.get("Dimension") or {}))
                cs = (rb.get("CallSign") or "").strip()
                if cs:
                    fields["call_sign"] = cs
                self._static.update(mmsi, fields)

    @staticmethod
    def _dimensions(dim):
        a = dim.get("A") or 0
        b = dim.get("B") or 0
        c = dim.get("C") or 0
        d = dim.get("D") or 0
        length = float(a + b) if (a + b) else None
        beam = float(c + d) if (c + d) else None
        # ! A+B is the length of the whole UNIT: an articulated tug-barge broadcasts the pair.
        if length and length > MAX_PLAUSIBLE_LENGTH_M:
            return {}
        return {"length_m": length, "beam_m": beam}

    # -- the /v1 envelope ------------------------------------------------------------------------------------------
    def _to_observation(self, ev):
        mt = ev.get("msg_type")
        mmsi = ev.get("mmsi")
        if mmsi is None:
            return None
        mmsi = str(mmsi)
        body = ev.get("message") or {}
        if not isinstance(body, dict):
            return None

        if mt in STATIC_TYPES:
            self._remember_static(mt, body, mmsi)
            return None
        if mt not in POSITION_TYPES:
            # ! Anything else is IGNORED, never fatal. AtoN and base stations DO arrive here (the docs list them),
            # and a buoy is a fixed object, not a vessel.
            return None

        lat, lon = ev.get("lat"), ev.get("lon")
        if lat is None or lon is None:
            return None
        try:
            lat, lon = float(lat), float(lon)
        except (TypeError, ValueError):
            return None
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            return None

        sog = _clean(body.get("Sog"), SOG_UNAVAILABLE)
        # Type 19 (Extended Class B) carries the name with the position; nothing else does on /v1.
        own = (body.get("Name") or "").strip() or None if isinstance(body.get("Name"), str) else None
        rec = self._static.lookup(mmsi, own)
        static = ({k: getattr(rec, k) for k in rec.__slots__} if rec is not None else {})
        extra = {}
        if ev.get("attribution"):
            extra["attribution"] = str(ev["attribution"])
        if ev.get("source"):
            extra["feed"] = str(ev["source"])

        return Observation(
            identity=mmsi,
            source=self.domain,
            observed_at=_parse_time(ev.get("time")) or _dt.datetime.now(_dt.timezone.utc),
            latitude=lat,
            longitude=lon,
            course_deg=_clean(body.get("Cog"), COG_UNAVAILABLE),
            heading_deg=_clean(body.get("TrueHeading"), HEADING_UNAVAILABLE),
            speed_kmh=None if sog is None else sog * KNOTS_TO_KMH,
            rate_of_turn_dps=rot_to_dps(body.get("RateOfTurn")),
            name=own or static.get("name"),
            ship_type=static.get("type"),
            call_sign=static.get("call_sign"),
            # ! Destination is UNCONSTRAINED FREE TEXT. DO NOT build a resolver.
            destination=static.get("destination"),
            imo=static.get("imo"),
            length_m=static.get("length_m"),
            beam_m=static.get("beam_m"),
            draught_m=static.get("draught_m"),
            nav_status=_clean(body.get("NavigationalStatus"), NAV_STATUS_UNDEFINED),
            position_source="observed",
            # ! max_extrapolation_s IS DELIBERATELY ABSENT. No field, no motion. D3a.
            max_extrapolation_s=None,
            raw_message_type=mt,
            extra=extra,
        )


# --- boxes, lists, areas ------------------------------------------------------------------------------------------

def _norm_boxes(boxes) -> list:
    """Consumers pass [[lat, lon], [lat, lon]] corner pairs, as on aisstream."""
    out = []
    for b in boxes or []:
        (a, c), (d, e) = b
        out.append([[float(a), float(c)], [float(d), float(e)]])
    return out


def _to_bbox(pair) -> list:
    """A corner pair -> [minLat, minLon, maxLat, maxLon], the service's form. ! Corners are ORDERED: an unordered box
    matches nothing on the server (contains() reads minLat <= lat <= maxLat), and the service has no antimeridian
    wrap, so a crossing box must come in as two."""
    (a, b), (c, d) = pair
    return [min(a, c), min(b, d), max(a, c), max(b, d)]


def area_sq_deg(boxes) -> float:
    """What the service charges against its area cap: the sum of |dLat x dLon| over the boxes (auth.go allowsArea).
    Takes corner pairs."""
    total = 0.0
    for pair in _norm_boxes(boxes):
        b = _to_bbox(pair)
        total += abs((b[2] - b[0]) * (b[3] - b[1]))
    return total


def limits_for(token) -> dict:
    """The tier a token is expected to have before the welcome frame says: personal with one, anonymous without."""
    return dict(PERSONAL if token else ANONYMOUS)


def _inside(boxes, lat, lon) -> bool:
    for (a, b), (c, d) in boxes:
        if min(a, c) <= lat <= max(a, c) and min(b, d) <= lon <= max(b, d):
            return True
    return False


def _norm_mmsis(mmsis) -> frozenset:
    out = set()
    for m in mmsis or ():
        s = str(m).strip()
        if len(s) == 9 and s.isdigit():
            out.add(s)
    return frozenset(out)


def _refuse_empty(consumer, mmsis) -> None:
    """! NEVER AN EMPTY LIST. A subscribe with neither bbox nor mmsi means EVERYTHING on the server (stream.go), which
    an anonymous or personal token is refused anyway; a list consumer with nothing to ask for removes itself."""
    if not mmsis:
        raise ValueError(f"openwaters consumer {consumer}: a VESSELS subscription needs at least one MMSI")


def _mask(text: str, token: str | None) -> str:
    text = str(text)[:200]
    return text.replace(token, "<token>") if token else text


class _Consumer:
    def __init__(self, name, kind, token, boxes, mmsis, deliver, domain):
        self.name, self.kind, self.token = name, kind, token
        self.boxes, self.mmsis = boxes, mmsis
        self.deliver, self.domain = deliver, domain
        self.delivered = 0

    def wants(self, obs: Observation) -> bool:
        if obs.latitude is None or obs.longitude is None:
            return False
        if self.kind == VESSELS and obs.identity not in self.mmsis:
            return False
        return _inside(self.boxes, obs.latitude, obs.longitude)


class _Conn:
    """One websocket for one (token, kind). Reconnects with backoff and jitter; replaces its subscription when the
    consumers change."""

    def __init__(self, client: "Client", token: str, kind: str, session):
        self.client, self.token, self.kind, self._session = client, token, kind, session
        self.parser = Parser(client.statics)
        self._closing = False
        self._changed = asyncio.Event()
        self._last_sub: float | None = None
        self.task = None
        self.subscriptions_sent = 0
        self.connects = 0
        self.messages = 0
        self.refusals = 0
        self.limits: dict = {}
        self.role: str | None = None
        self.status = "starting"

    def changed(self) -> None:
        self._changed.set()

    async def _pace(self) -> None:
        if self._last_sub is not None:
            wait = self._last_sub + REPLACE_PACE_S - self.client._clock()
            if wait > 0:
                await self.client._sleep(wait)

    async def _send_subscription(self, ws) -> bool:
        payload = self.client._payload(self.token, self.kind)
        if payload is None:
            return False
        await ws.send_str(json.dumps(payload))
        self._last_sub = self.client._clock()
        self.subscriptions_sent += 1
        return True

    async def _resubscriber(self, ws) -> None:
        try:
            while True:
                await self._changed.wait()
                await self._pace()
                self._changed.clear()
                await self._send_subscription(ws)
        except asyncio.CancelledError:
            raise
        except Exception as exc:                   # noqa: BLE001
            _LOGGER.debug("Open Waters subscription not replaced: %s", exc)

    async def run(self, aiohttp=None) -> None:
        """Run until stopped, reconnecting with backoff and jitter."""
        if aiohttp is None:
            import aiohttp
        backoff = BACKOFF_START_S
        while not self._closing:
            try:
                async for obs in self._one_connection(aiohttp):
                    backoff = BACKOFF_START_S      # reset only on real data
                    self.client._dispatch(self, obs)
            except asyncio.CancelledError:
                raise
            except Exception as exc:               # noqa: BLE001
                _LOGGER.warning("Open Waters connection failed: %s", _mask(exc, self.token))
            if self._closing:
                return
            # ! JITTER. Without it every instance that lost the same upstream returns in lockstep.
            wait = min(BACKOFF_MAX_S, backoff) * (0.5 + random.random())
            self.status = "reconnecting"
            await self.client._sleep(wait)
            backoff = min(BACKOFF_MAX_S, backoff * 2)

    async def _one_connection(self, aiohttp):
        self.connects += 1
        self._changed.clear()
        self._last_sub = None
        headers = {"User-Agent": USER_AGENT}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        async with self._session.ws_connect(
                URL, headers=headers, compress=COMPRESS_WBITS, max_msg_size=0,
                heartbeat=HEARTBEAT_S) as ws:
            if not await self._send_subscription(ws):
                return
            self.status = "connected"
            resub = asyncio.ensure_future(self._resubscriber(ws))
            try:
                async for msg in ws:
                    if msg.type is aiohttp.WSMsgType.TEXT:
                        payload = msg.data
                    elif msg.type is aiohttp.WSMsgType.BINARY:
                        payload = msg.data.decode("utf-8", errors="replace")   # tolerated, never observed
                    elif msg.type is aiohttp.WSMsgType.ERROR:
                        # ! A missed pong arrives HERE. WARNING: a socket that died silently must leave a line.
                        if not self._closing:
                            _LOGGER.warning("Open Waters connection lost (%s); reconnecting",
                                            _mask(ws.exception() or msg.data, self.token))
                        return
                    elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING):
                        # 1008 is a bad or revoked token, too many streams, or a client too slow (stream.go).
                        level = logging.WARNING if ws.close_code == 1008 else logging.INFO
                        _LOGGER.log(level, "Open Waters closed the connection: %s", ws.close_code)
                        return
                    else:
                        continue
                    try:
                        obj = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    kind = obj.get("type")
                    if kind == "event":
                        self.messages += 1
                        obs = self.parser._to_observation(obj)
                        if obs is not None:
                            yield obs
                        continue
                    if kind == "welcome":
                        self.role = obj.get("role")
                        self.limits = {k: v for k, v in (obj.get("limits") or {}).items()
                                       if k in ("conns", "rate", "area", "mmsis", "connects_per_min")}
                        self.status = "subscribed"
                        continue
                    if kind == "error":
                        # ! A refused subscription keeps the OLD one and the socket; silent, it looks like empty water.
                        self.refusals += 1
                        self.status = "refused"
                        _LOGGER.warning("Open Waters refused the %s subscription: %s", self.kind,
                                        _mask(obj.get("error"), self.token))
                        continue
            finally:
                resub.cancel()

    async def stop(self) -> None:
        self._closing = True
        if self.task is not None:
            self.task.cancel()
            try:
                await self.task
            except BaseException:                  # noqa: BLE001
                pass


class Client:
    """The instance's one Open Waters client."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, sleep=asyncio.sleep):
        self._clock = clock
        self._sleep = sleep
        self._aiohttp = None        # the aiohttp module, imported on first connect; tests pass a stand-in
        self.statics = StaticCache()
        self._consumers: dict[str, _Consumer] = {}
        self._conns: dict[tuple, _Conn] = {}
        self._claims: dict[str, frozenset] = {}

    # --- consumers ------------------------------------------------------------
    def add_area(self, consumer: str, session, token, boxes, deliver: Callable[[Observation], Any],
                 domain: str, create_task=None) -> None:
        """Every vessel inside boxes ([[lat, lon], [lat, lon]] pairs)."""
        self._add(_Consumer(consumer, AREA, token or "", _norm_boxes(boxes), frozenset(), deliver, domain),
                  session, create_task)

    def add_vessels(self, consumer: str, session, token, mmsis, deliver: Callable[[Observation], Any],
                    domain: str, boxes=None, create_task=None) -> None:
        """Only these MMSIs, wherever they are (boxes, when given, filter here, not at the service). A list with no
        valid MMSI, or one past the token's cap together with the token's other lists, is refused (ValueError)."""
        world = [[[-90.0, -180.0], [90.0, 180.0]]]
        self._add(_Consumer(consumer, VESSELS, token or "", _norm_boxes(boxes or world), _norm_mmsis(mmsis),
                            deliver, domain), session, create_task)

    def update(self, consumer: str, boxes=None, mmsis=None) -> None:
        c = self._consumers[consumer]
        new_boxes = _norm_boxes(boxes) if boxes is not None else c.boxes
        new_mmsis = _norm_mmsis(mmsis) if mmsis is not None else c.mmsis
        if c.kind == VESSELS:
            _refuse_empty(consumer, new_mmsis)
            self._check_cap(c.token, consumer, new_mmsis)
        c.boxes, c.mmsis = new_boxes, new_mmsis
        conn = self._conns.get((c.token, c.kind))
        if conn is not None:
            conn.changed()

    async def remove(self, consumer: str) -> None:
        """A consumer unloading. The last one on a connection closes it. Its claims go too."""
        self._claims.pop(consumer, None)
        c = self._consumers.pop(consumer, None)
        if c is None:
            return
        conn = self._conns.get((c.token, c.kind))
        if conn is None:
            return
        if any(o.token == c.token and o.kind == c.kind for o in self._consumers.values()):
            conn.changed()
            return
        del self._conns[(c.token, c.kind)]
        await conn.stop()

    # --- claims ---------------------------------------------------------------
    def claim(self, consumer: str, mmsis) -> None:
        self._claims[consumer] = _norm_mmsis(mmsis)

    def claimed_by_others(self, consumer: str) -> frozenset:
        out: set = set()
        for who, m in self._claims.items():
            if who != consumer:
                out |= m
        return frozenset(out)

    def release(self, consumer: str) -> None:
        self._claims.pop(consumer, None)

    # --- limits a consumer can check before the service refuses ---------------
    def _check_cap(self, token, consumer, mmsis) -> None:
        union = set(mmsis)
        for o in self._consumers.values():
            if o.token == (token or "") and o.kind == VESSELS and o.name != consumer:
                union |= o.mmsis
        cap = limits_for(token)["mmsis"]
        if len(union) > cap:
            raise ValueError(f"Open Waters follows at most {cap} MMSIs per subscription on this token; "
                             f"this would make {len(union)}")

    def area_in_use(self, token, except_consumer: str | None = None) -> float:
        """Square degrees the AREA subscription of this token asks for now, without one consumer."""
        boxes: list = []
        for o in self._consumers.values():
            if o.token == (token or "") and o.kind == AREA and o.name != except_consumer:
                for b in o.boxes:
                    if b not in boxes:
                        boxes.append(b)
        return area_sq_deg(boxes)

    def _add(self, c: _Consumer, session, create_task) -> None:
        if c.name in self._consumers:
            raise ValueError(f"consumer {c.name} already added")
        if c.kind == VESSELS:
            _refuse_empty(c.name, c.mmsis)
            self._check_cap(c.token, c.name, c.mmsis)
        self._consumers[c.name] = c
        conn = self._conns.get((c.token, c.kind))
        if conn is not None:
            conn.changed()
            return
        conn = self._conns[(c.token, c.kind)] = _Conn(self, c.token, c.kind, session)
        coro = conn.run(self._aiohttp)
        name = f"saw_openwaters_{c.kind}"
        conn.task = create_task(coro, name) if create_task else asyncio.get_running_loop().create_task(coro, name=name)

    # --- what goes on the wire ------------------------------------------------
    def _payload(self, token: str, kind: str) -> dict | None:
        mine = [c for c in self._consumers.values() if c.token == token and c.kind == kind]
        if not mine:
            return None
        sub: dict = {"type": "subscribe", "snapshot": True}
        if kind == VESSELS:
            # ! NO bbox on a list: bbox and mmsi are ORed, so a box would widen the list to everything inside it.
            sub["mmsi"] = sorted(int(m) for m in set().union(*(c.mmsis for c in mine)))
        else:
            boxes: list = []
            for c in mine:
                for b in c.boxes:
                    bb = _to_bbox(b)
                    if bb not in boxes:
                        boxes.append(bb)
            sub["bbox"] = boxes
        return sub

    def _dispatch(self, conn: _Conn, obs: Observation) -> None:
        for c in list(self._consumers.values()):
            if c.token != conn.token or c.kind != conn.kind or not c.wants(obs):
                continue
            o = obs if obs.source == c.domain else replace(obs, source=c.domain)
            try:
                c.deliver(o)
                c.delivered += 1
            except Exception:                      # noqa: BLE001
                _LOGGER.exception("Open Waters consumer %s failed", c.name)

    def status(self) -> dict:
        """Low-cardinality state for a sensor attribute. Never the token."""
        return {"connections": [{"kind": k[1], "status": c.status, "role": c.role, "connects": c.connects,
                                  "subscriptions_sent": c.subscriptions_sent, "refusals": c.refusals,
                                  "limits": dict(c.limits)} for k, c in self._conns.items()],
                "consumers": sorted(self._consumers), "statics": len(self.statics),
                "claims": {k: len(v) for k, v in sorted(self._claims.items())}}


def shared(store: dict) -> Client:
    """The instance's one client, made on first use. store is the consumer's hass.data."""
    client = store.get(STORE_KEY)
    if client is None:
        client = store[STORE_KEY] = Client()
    return client


# --- personal tokens ----------------------------------------------------------------------------------------------

def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def new_key_seed() -> str:
    """A fresh Ed25519 private key's 32-byte seed, base64url. Needs `cryptography` (Home Assistant ships it)."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    raw = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    return _b64url(raw)


def public_key(seed: str) -> str:
    """The base64url Ed25519 public key for a seed from new_key_seed()."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    raw = base64.urlsafe_b64decode(seed + "=" * (-len(seed) % 4))
    pub = Ed25519PrivateKey.from_private_bytes(raw).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return _b64url(pub)


def sign_request(seed: str, ts: int) -> str:
    """The signature POST /v1/keys asks for (server/mintkey.go mintSignature): Ed25519 over six lines, no newline at
    the end: aiscast-key, the public key, ts, the bind_ip flag, the name and the vessel name (0 and blank here)."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    raw = base64.urlsafe_b64decode(seed + "=" * (-len(seed) % 4))
    lines = ("aiscast-key", public_key(seed), str(ts), "0", "", "")
    return _b64url(Ed25519PrivateKey.from_private_bytes(raw).sign("\n".join(lines).encode("ascii")))


class MintError(Exception):
    """The service refused or could not be reached. The message is safe to log (it never holds a token)."""


async def mint_token(session, seed: str, timeout_s: float = 20.0) -> str:
    """A free personal token for the key behind seed: POST /v1/keys, signed with that key
    (required since 2026-12-10; unsigned requests answer HTTP 400), no station name, no address bound. The machine's
    clock must be within 5 minutes of the server's. The same key may ask again and gets a token for the same subject. Raises
    MintError. ! The service allows 10 such requests a minute per address: call once and keep the result."""
    ts = int(time.time())
    body = {"pubkey": public_key(seed), "ts": ts, "sig": sign_request(seed, ts)}
    try:
        import aiohttp
        timeout = aiohttp.ClientTimeout(total=timeout_s)
    except ImportError:                            # tests pass a stand-in session
        timeout = timeout_s
    try:
        async with session.post(KEYS_URL, json=body, timeout=timeout,
                                headers={"User-Agent": USER_AGENT}) as resp:
            text = await resp.text()
            if resp.status != 200:
                raise MintError(f"HTTP {resp.status}: {text[:160]}")
            data = json.loads(text)
    except MintError:
        raise
    except Exception as exc:                       # noqa: BLE001
        raise MintError(f"{type(exc).__name__}: {exc}"[:200]) from None
    token = data.get("token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token.startswith("ak1."):
        raise MintError("no token in the answer")
    return token
