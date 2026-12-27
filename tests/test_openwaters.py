"""Tests for saw_livetrack.openwaters, the shared Open Waters AIS client (backlog 371). Offline: a fake session,
websocket and clock. The event and welcome shapes are copied from the live probe of 2026-12-06 and from the
service's own server source (openwatersio/aiscast server/stream.go).

Run: python -m unittest tests.test_openwaters
"""
import asyncio
import enum
import base64
import json
import time
import logging
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from saw_livetrack import openwaters as W  # noqa: E402

TOKEN = "ak1." + "t" * 60 + ".sig"
OTHER = "ak1." + "o" * 60 + ".sig"
CHICAGO = [[[44.0, -89.0], [41.0, -86.0]]]          # corners unordered on purpose
FLORIDA = [[[27.5, -87.0], [21.5, -76.5]]]
AISHUB = "Open Waters AIS (https://openwaters.io/ais/). AISHub (https://www.aishub.net)"


class WSMsgType(enum.Enum):
    TEXT = 1
    BINARY = 2
    CLOSING = 256
    CLOSED = 257
    ERROR = 258


FAKE_AIOHTTP = types.SimpleNamespace(WSMsgType=WSMsgType)


class Msg:
    def __init__(self, type_, data=None):
        self.type, self.data = type_, data


def frame(obj):
    return Msg(WSMsgType.TEXT, json.dumps(obj))


def event(mmsi, msg_type, message, lat=None, lon=None, time_="2026-12-07T02:59:04.070862398Z",
          source="aishub", attribution=AISHUB):
    ev = {"type": "event", "id": "x", "time": time_, "source": source, "license": "aishub-terms",
          "attribution": attribution, "station": source, "channel": "", "mmsi": int(mmsi), "msg_type": msg_type,
          "message": message, "synthesized": False}
    if lat is not None:
        ev["lat"], ev["lon"] = lat, lon
    return frame(ev)


def position(mmsi, lat, lon, **kw):
    return event(mmsi, "PositionReport",
                 {"MessageID": 1, "UserID": int(mmsi), "Valid": True, "NavigationalStatus": 0, "RateOfTurn": -128,
                  "Sog": 5.0, "Longitude": lon, "Latitude": lat, "Cog": 90.0, "TrueHeading": 511}, lat, lon, **kw)


def static5(mmsi, typ=55, name="CG TEST"):
    return event(mmsi, "ShipStaticData",
                 {"MessageID": 5, "UserID": int(mmsi), "Valid": True, "ImoNumber": 1117105, "CallSign": "NABC",
                  "Name": name, "Type": typ, "Dimension": {"A": 30, "B": 17, "C": 5, "D": 6},
                  "MaximumStaticDraught": 0, "Destination": ""}, 41.9, -87.6)


def welcome(role="personal", area=400, mmsis=50, rate=50):
    return frame({"type": "welcome", "sub": "ed25519:x", "role": role, "terms": "https://example/terms",
                  "limits": {"conns": 2, "rate": rate, "area": area, "mmsis": mmsis, "publish": True,
                             "connects_per_min": 20}})


class FakeWS:
    def __init__(self):
        self.sent = []
        self.q = asyncio.Queue()
        self.close_code = None
        self.closed = False

    async def send_str(self, s):
        if self.closed:
            raise ConnectionError("closed")
        self.sent.append(json.loads(s))

    def __aiter__(self):
        return self

    async def __anext__(self):
        m = await self.q.get()
        if m is None:
            raise StopAsyncIteration
        return m

    def exception(self):
        return None


class _Ctx:
    def __init__(self, ws):
        self.ws = ws

    async def __aenter__(self):
        return self.ws

    async def __aexit__(self, *a):
        self.ws.closed = True
        return False


class FakeSession:
    def __init__(self):
        self.sockets = []
        self.calls = []

    def ws_connect(self, url, **kw):
        self.calls.append((url, kw))
        ws = FakeWS()
        self.sockets.append(ws)
        return _Ctx(ws)


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.slept = []

    def __call__(self):
        return self.t

    async def sleep(self, s):
        self.slept.append(s)
        self.t += s
        await asyncio.sleep(0)


async def settle(n=30):
    for _ in range(n):
        await asyncio.sleep(0)


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = Clock()
        self.c = W.Client(clock=self.clock, sleep=self.clock.sleep)
        self.c._aiohttp = FAKE_AIOHTTP
        self.s = FakeSession()
        self.got = {}

    async def asyncTearDown(self):
        for name in list(self.c._consumers):
            await self.c.remove(name)

    def sink(self, name):
        self.got[name] = []
        return self.got[name].append

    def area(self, name, boxes, token=TOKEN, domain="live_track_ships"):
        self.c.add_area(name, self.s, token, boxes, self.sink(name), domain)

    def vessels(self, name, mmsis, token=TOKEN, domain="live_track_salt", boxes=None):
        self.c.add_vessels(name, self.s, token, mmsis, self.sink(name), domain, boxes=boxes)


class TestWire(Base):
    async def test_two_connections_per_token_and_their_frames(self):
        self.area("ships_a", CHICAGO)
        self.area("ships_b", FLORIDA)
        self.vessels("salt", ["367297000", "338926432"])
        await settle()
        self.assertEqual(len(self.s.sockets), 2)
        for url, kw in self.s.calls:
            self.assertEqual(url, W.URL)
            self.assertEqual(kw["headers"], {"User-Agent": W.USER_AGENT, "Authorization": f"Bearer {TOKEN}"})
            self.assertEqual(kw["heartbeat"], 30.0)
            self.assertEqual(kw["compress"], 15)
            self.assertEqual(kw["max_msg_size"], 0)
        subs = [ws.sent[-1] for ws in self.s.sockets]
        area = [s for s in subs if "bbox" in s]
        vess = [s for s in subs if "mmsi" in s]
        self.assertEqual((len(area), len(vess)), (1, 1))
        for s in subs:
            self.assertEqual(s["type"], "subscribe")
            self.assertIs(s["snapshot"], True)
        # ORDERED corners, [minLat, minLon, maxLat, maxLon]: an unordered box matches nothing on the server
        self.assertIn([41.0, -89.0, 44.0, -86.0], area[0]["bbox"])
        self.assertIn([21.5, -87.0, 27.5, -76.5], area[0]["bbox"])
        self.assertNotIn("mmsi", area[0])
        # a list goes as integers and WITHOUT a bbox: bbox and mmsi are ORed on the service
        self.assertEqual(vess[0]["mmsi"], [338926432, 367297000])
        self.assertNotIn("bbox", vess[0])

    async def test_anonymous_sends_no_authorization(self):
        self.area("a", CHICAGO, token=None)
        await settle()
        self.assertEqual(self.s.calls[0][1]["headers"], {"User-Agent": W.USER_AGENT})

    async def test_another_token_gets_its_own(self):
        self.area("a", CHICAGO)
        self.area("b", FLORIDA, token=OTHER)
        await settle()
        self.assertEqual(len(self.s.sockets), 2)
        self.assertEqual({kw["headers"]["Authorization"] for _, kw in self.s.calls},
                         {f"Bearer {TOKEN}", f"Bearer {OTHER}"})

    async def test_replaced_on_same_socket_paced(self):
        self.area("a", CHICAGO)
        await settle()
        ws = self.s.sockets[0]
        t0 = self.clock.t
        self.area("b", FLORIDA)
        await settle()
        self.assertEqual(len(ws.sent), 2)
        self.assertEqual(len(ws.sent[1]["bbox"]), 2)
        self.assertGreaterEqual(self.clock.t - t0, 1.0)

    async def test_same_box_sent_once(self):
        self.area("a", CHICAGO)
        self.area("b", CHICAGO)
        await settle()
        self.assertEqual(self.s.sockets[0].sent[-1]["bbox"], [[41.0, -89.0, 44.0, -86.0]])

    async def test_remove_replaces_then_closes(self):
        self.area("a", CHICAGO)
        self.area("b", FLORIDA)
        await settle()
        ws = self.s.sockets[0]
        await self.c.remove("b")
        await settle()
        self.assertEqual(ws.sent[-1]["bbox"], [[41.0, -89.0, 44.0, -86.0]])
        await self.c.remove("a")
        await settle()
        self.assertTrue(ws.closed)
        self.assertEqual(self.c.status()["connections"], [])

    async def test_welcome_records_the_tier(self):
        self.area("a", CHICAGO)
        await settle()
        await self.s.sockets[0].q.put(welcome())
        await settle()
        conn = self.c._conns[(TOKEN, W.AREA)]
        self.assertEqual(conn.role, "personal")
        self.assertEqual(conn.limits["area"], 400)
        self.assertEqual(conn.status, "subscribed")
        st = self.c.status()["connections"][0]
        self.assertEqual((st["role"], st["limits"]["mmsis"]), ("personal", 50))

    async def test_refusal_logged_with_token_masked_and_kept_alive(self):
        self.area("a", CHICAGO)
        await settle()
        ws = self.s.sockets[0]
        with self.assertLogs("saw_livetrack.openwaters", level="WARNING") as cm:
            await ws.q.put(frame({"type": "error", "error": f"bbox not allowed for this key {TOKEN}"}))
            await settle()
        self.assertTrue(any("refused" in l and "<token>" in l and TOKEN not in l for l in cm.output))
        conn = self.c._conns[(TOKEN, W.AREA)]
        self.assertEqual((conn.status, conn.refusals), ("refused", 1))
        self.assertEqual(len(self.s.sockets), 1)          # the socket stays; the old subscription stands
        await ws.q.put(position("367000001", 42.0, -87.5))
        await settle()
        self.assertEqual(len(self.got["a"]), 1)

    async def test_policy_close_is_a_warning_and_reconnects(self):
        self.area("a", FLORIDA)
        await settle()
        ws = self.s.sockets[0]
        ws.close_code = 1008
        with self.assertLogs("saw_livetrack.openwaters", level="WARNING") as cm:
            await ws.q.put(Msg(WSMsgType.CLOSED))
            await settle()
        self.assertTrue(any("1008" in l for l in cm.output))
        self.assertEqual(len(self.s.sockets), 2)
        self.assertEqual(self.s.sockets[1].sent[0]["type"], "subscribe")
        wait = self.clock.slept[-1]
        self.assertTrue(W.BACKOFF_START_S * 0.5 <= wait <= W.BACKOFF_START_S * 1.5, wait)

    async def test_missed_pong_reconnects(self):
        self.area("a", FLORIDA)
        await settle()
        logging.disable(logging.CRITICAL)
        try:
            await self.s.sockets[0].q.put(Msg(WSMsgType.ERROR, "missed pong"))
            await settle()
        finally:
            logging.disable(logging.NOTSET)
        self.assertEqual(len(self.s.sockets), 2)

    async def test_status_never_holds_the_token(self):
        self.area("a", FLORIDA)
        self.vessels("v", ["367297000"])
        await settle()
        self.assertNotIn(TOKEN, json.dumps(self.c.status()))
        self.assertNotIn("ak1.", json.dumps(self.c.status()))

    def test_shared_is_one_per_store(self):
        store = {}
        self.assertIs(W.shared(store), W.shared(store))
        self.assertIn(W.STORE_KEY, store)


class TestLimits(Base):
    async def test_mmsi_cap_personal_50_anonymous_10(self):
        self.vessels("v1", [f"{366000000 + i}" for i in range(40)])
        with self.assertRaises(ValueError):
            self.vessels("v2", [f"{367000000 + i}" for i in range(11)])     # 51 on one token
        self.assertNotIn("v2", self.c._consumers)
        self.vessels("v3", [f"{368000000 + i}" for i in range(10)])         # exactly 50: allowed
        with self.assertRaises(ValueError):
            self.vessels("anon", [f"{369000000 + i}" for i in range(11)], token=None)
        self.vessels("anon2", [f"{369000000 + i}" for i in range(10)], token=None)
        self.vessels("other", [f"{365000000 + i}" for i in range(50)], token=OTHER)  # its own token, its own 50

    async def test_update_own_list_counts_once(self):
        self.vessels("v1", [f"{366000000 + i}" for i in range(40)])
        self.c.update("v1", mmsis=[f"{367000000 + i}" for i in range(40)])
        self.assertEqual(min(self.c._consumers["v1"].mmsis), "367000000")

    async def test_empty_list_refused_and_old_kept(self):
        for mmsis in ([], None, ["12345", "x"]):
            with self.assertRaises(ValueError):
                self.vessels("salt", mmsis)
        self.vessels("salt", ["367269000"])
        with self.assertRaises(ValueError):
            self.c.update("salt", mmsis=[])
        self.assertEqual(self.c._consumers["salt"].mmsis, frozenset({"367269000"}))

    def test_area_as_the_service_counts_it(self):
        self.assertAlmostEqual(W.area_sq_deg(CHICAGO), 3.0 * 3.0)
        self.assertAlmostEqual(W.area_sq_deg(CHICAGO + FLORIDA), 9.0 + 6.0 * 10.5)
        self.assertEqual(W.area_sq_deg([]), 0.0)

    async def test_area_in_use_without_one_consumer(self):
        self.area("a", CHICAGO)
        self.area("b", FLORIDA)
        self.area("c", CHICAGO)                            # the same box counts once, as it is sent once
        self.assertAlmostEqual(self.c.area_in_use(TOKEN), 9.0 + 63.0)
        self.assertAlmostEqual(self.c.area_in_use(TOKEN, except_consumer="b"), 9.0)
        self.assertEqual(self.c.area_in_use(OTHER), 0.0)

    def test_limits_for(self):
        self.assertEqual(W.limits_for(TOKEN)["area"], 400.0)
        self.assertEqual(W.limits_for("")["area"], 100.0)
        self.assertEqual(W.limits_for(None)["mmsis"], 10)

    async def test_duplicate_consumer_refused(self):
        self.area("a", CHICAGO)
        with self.assertRaises(ValueError):
            self.area("a", FLORIDA)


class TestParse(Base):
    async def test_position_by_box_and_relabelled(self):
        self.area("a", CHICAGO, domain="live_track_ships")
        self.area("b", FLORIDA, domain="other")
        await settle()
        ws = self.s.sockets[0]
        await ws.q.put(position("367000001", 42.0, -87.5))
        await ws.q.put(position("367000002", 25.0, -80.0))
        await ws.q.put(position("367000003", 10.0, 10.0))
        await settle()
        self.assertEqual([o.identity for o in self.got["a"]], ["367000001"])
        self.assertEqual([o.identity for o in self.got["b"]], ["367000002"])
        o = self.got["a"][0]
        self.assertEqual((o.source, self.got["b"][0].source), ("live_track_ships", "other"))
        self.assertIsNone(o.heading_deg)                       # 511 is unavailable
        self.assertIsNone(o.rate_of_turn_dps)                  # -128 is unavailable
        self.assertAlmostEqual(o.speed_kmh, 5.0 * 1.852)
        self.assertEqual(o.course_deg, 90.0)
        self.assertEqual(o.observed_at.microsecond, 70862)     # nine digits truncated to six
        self.assertEqual(o.observed_at.utcoffset().total_seconds(), 0)
        self.assertEqual(o.extra["attribution"], AISHUB)
        self.assertEqual(o.extra["feed"], "aishub")
        self.assertEqual(o.raw_message_type, "PositionReport")

    async def test_static_joins_and_names(self):
        self.area("a", CHICAGO)
        await settle()
        ws = self.s.sockets[0]
        await ws.q.put(static5("367297000"))
        await ws.q.put(position("367297000", 42.0, -87.5))
        await settle()
        self.assertIn("367297000", self.c.statics)
        o = self.got["a"][0]
        self.assertEqual((o.name, o.ship_type, o.length_m, o.beam_m, o.call_sign, o.imo),
                         ("CG TEST", 55, 47.0, 11.0, "NABC", 1117105))

    async def test_nameless_without_static(self):
        self.area("a", CHICAGO)
        await settle()
        await self.s.sockets[0].q.put(position("367000001", 42.0, -87.5))
        await settle()
        self.assertIsNone(self.got["a"][0].name)

    async def test_class_b_report_parts(self):
        p = W.Parser()
        p._to_observation(json.loads(event("338000001", "StaticDataReport",
                                           {"ReportA": {"Valid": True, "Name": "SEA DOG  "},
                                            "ReportB": {"Valid": True, "ShipType": 37, "CallSign": "WXY1",
                                                        "Dimension": {"A": 5, "B": 5, "C": 2, "D": 2}}}).data))
        o = p._to_observation(json.loads(event("338000001", "StandardClassBPositionReport",
                                               {"Sog": 102.3, "Cog": 360, "TrueHeading": 511}, 42.0, -87.5).data))
        self.assertEqual((o.ship_type, o.length_m, o.call_sign), (37, 10.0, "WXY1"))
        self.assertIsNone(o.speed_kmh)                         # 102.3 is unavailable
        self.assertIsNone(o.course_deg)                        # 360 is unavailable

    async def test_extended_class_b_carries_its_own_name(self):
        p = W.Parser()
        o = p._to_observation(json.loads(event("338000002", "ExtendedClassBPositionReport",
                                               {"Name": "NIGHT HAWK   ", "Sog": 3.0}, 42.0, -87.5).data))
        self.assertEqual(o.name, "NIGHT HAWK")

    async def test_ignored_and_refused_events(self):
        p = W.Parser()
        for raw in (event("993660001", "AidsToNavigationReport", {"Name": "BUOY"}, 41.9, -87.6),
                    event("003660001", "BaseStationReport", {}, 41.9, -87.6),
                    event("367000001", "PositionReport", {"Sog": 1.0}),                 # no lat/lon
                    event("367000001", "PositionReport", {"Sog": 1.0}, 91.0, 181.0)):   # out of range
            self.assertIsNone(p._to_observation(json.loads(raw.data)))
        self.assertIsNone(p._to_observation({"type": "event", "msg_type": "PositionReport"}))   # no mmsi

    async def test_time_forms(self):
        self.assertEqual(W._parse_time("2026-12-07T02:57:53Z").second, 53)
        self.assertEqual(W._parse_time("2026-12-07T01:45:56.34110061Z").microsecond, 341100)
        self.assertIsNone(W._parse_time("not a time"))
        self.assertIsNone(W._parse_time(None))

    async def test_vessels_by_list_and_box(self):
        self.vessels("salt", ["367297000"], boxes=FLORIDA)
        await settle()
        ws = self.s.sockets[0]
        await ws.q.put(position("367297000", 25.0, -80.0))      # listed, inside
        await ws.q.put(position("367297000", 30.3, -87.3))      # listed, outside the box
        await ws.q.put(position("367000009", 25.0, -80.0))      # inside, not listed
        await settle()
        self.assertEqual(len(self.got["salt"]), 1)

    async def test_each_connection_feeds_only_its_own_kind_and_token(self):
        self.area("ships", FLORIDA)
        self.vessels("salt", ["367297000"])
        self.area("theirs", FLORIDA, token=OTHER)
        await settle()
        area_ws = next(ws for ws, (_, kw) in zip(self.s.sockets, self.s.calls)
                       if "bbox" in ws.sent[0] and kw["headers"]["Authorization"].endswith(TOKEN))
        await area_ws.q.put(position("367297000", 25.0, -80.0))
        await settle()
        self.assertEqual((len(self.got["ships"]), len(self.got["salt"]), len(self.got["theirs"])), (1, 0, 0))

    async def test_one_consumer_failing_does_not_stop_others(self):
        def boom(_obs):
            raise RuntimeError("consumer bug")
        self.c.add_area("bad", self.s, TOKEN, FLORIDA, boom, "x")
        self.area("good", FLORIDA)
        await settle()
        ws = self.s.sockets[0]
        logging.disable(logging.CRITICAL)
        try:
            await ws.q.put(position("367000002", 25.0, -80.0))
            await ws.q.put(position("367000004", 25.1, -80.1))
            await settle()
        finally:
            logging.disable(logging.NOTSET)
        self.assertEqual(len(self.got["good"]), 2)


class TestClaims(Base):
    async def test_claims(self):
        self.c.claim("ships", ["367269000", 338926432, "12345"])
        self.c.claim("salt", ["367269000"])
        self.assertEqual(self.c.claimed_by_others("salt"), frozenset({"367269000", "338926432"}))
        self.c.claim("ships", [])
        self.assertEqual(self.c.claimed_by_others("salt"), frozenset())
        self.c.claim("ships", ["367269000"])
        self.area("ships", FLORIDA)
        await self.c.remove("ships")
        self.assertEqual(self.c.claimed_by_others("salt"), frozenset())
        self.c.claim("x", ["366000001"])
        self.c.release("x")
        self.assertEqual(self.c.status()["claims"], {"salt": 1})


class FakeResp:
    def __init__(self, status, text):
        self.status, self._text = status, text

    async def text(self):
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class FakePostSession:
    def __init__(self, resp=None, exc=None):
        self.resp, self.exc, self.posts = resp, exc, []

    def post(self, url, json=None, timeout=None, headers=None):
        self.posts.append((url, json))
        self.headers = headers
        if self.exc:
            raise self.exc
        return self.resp


try:
    import cryptography  # noqa: F401  (Home Assistant ships it; a bare venv may not)
    HAVE_CRYPTO = True
except ImportError:
    HAVE_CRYPTO = False


@unittest.skipUnless(HAVE_CRYPTO, "cryptography is not installed (Home Assistant ships it)")
class TestMint(unittest.IsolatedAsyncioTestCase):
    def test_user_agent_is_what_the_service_asks_for(self):
        """name/version (address): https://openwaters.io/terms/user-agent/, required from 2027-02-01."""
        self.assertRegex(W.USER_AGENT, r"^saw-livetrack/\d+\.\d+\.\d+ \(StrausbergAutomationWorks@recordwise\.org\)$")

    def test_keys(self):
        seed = W.new_key_seed()
        pub = W.public_key(seed)
        self.assertEqual(len(pub), 43)                   # 32 bytes, base64url without padding
        self.assertEqual(W.public_key(seed), pub)        # deterministic per seed
        self.assertNotEqual(W.public_key(W.new_key_seed()), pub)
        self.assertNotIn("=", seed + pub)

    async def test_mint_ok(self):
        seed = W.new_key_seed()
        s = FakePostSession(FakeResp(200, json.dumps({"token": "ak1.abc.def", "claims": {"role": "personal"}})))
        self.assertEqual(await W.mint_token(s, seed), "ak1.abc.def")
        [(url, body)] = s.posts
        self.assertEqual((url, sorted(body)), (W.KEYS_URL, ["pubkey", "sig", "ts"]))
        self.assertEqual(body["pubkey"], W.public_key(seed))
        self.assertEqual(s.headers, {"User-Agent": W.USER_AGENT})
        self.assertLess(abs(body["ts"] - time.time()), 5)
        # the server's own check: Ed25519 over the six lines of mintSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        raw = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
        Ed25519PublicKey.from_public_bytes(raw(body["pubkey"])).verify(
            raw(body["sig"]), f"aiscast-key\n{body['pubkey']}\n{body['ts']}\n0\n\n".encode())

    async def test_mint_refusals(self):
        seed = W.new_key_seed()
        for s in (FakePostSession(FakeResp(429, "rate limited")),
                  FakePostSession(FakeResp(200, json.dumps({"claims": {}}))),
                  FakePostSession(FakeResp(200, json.dumps({"token": "not-a-token"}))),
                  FakePostSession(FakeResp(200, "not json")),
                  FakePostSession(exc=OSError("no network"))):
            with self.assertRaises(W.MintError):
                await W.mint_token(s, seed)


if __name__ == "__main__":
    unittest.main()
