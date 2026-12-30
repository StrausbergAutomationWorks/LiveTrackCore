"""Tests for saw_livetrack.tfnsw_city, sydney_ferries, vessel_claims and ferry_icon. Each case is a MEASURED finding of the
2026-12-28 capture (the modules' docstrings) or a rule of the claims. The network and the clock are fakes.
Run:  python -m unittest tests.test_tfnsw_city
"""
import io
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from google.transit import gtfs_realtime_pb2 as pb  # noqa: E402

from saw_livetrack import ferry_icon, sydney_ferries, vessel_claims  # noqa: E402
from saw_livetrack import tfnsw_city as tc  # noqa: E402

NOW = 1798507000            # 2026-12-29 12:16:40 Sydney
DAY = "20261229"
KEY = "key-AAAA-1234"
LAT, LON = -33.86, 151.21
FEED = {f.id: f for f in tc.FEEDS}


def message(entities, stamp=NOW):
    m = pb.FeedMessage()
    m.header.gtfs_realtime_version = "2.0"
    m.header.timestamp = stamp
    for i, fill in enumerate(entities):
        e = m.entity.add()
        e.id = str(i)
        fill(e)
    return m.SerializeToString()


def vehicle(vid, route, trip="t1", plate="", label="", lat=LAT, lon=LON, at=NOW - 10, seq=None, status=None):
    def fill(e):
        v = e.vehicle
        v.vehicle.id, v.vehicle.license_plate, v.vehicle.label = vid, plate, label
        v.trip.route_id, v.trip.trip_id, v.trip.start_date = route, trip, DAY
        v.position.latitude, v.position.longitude, v.position.speed, v.position.bearing = lat, lon, 10.0, 359.99
        v.timestamp = at
        if seq is not None:
            v.current_stop_sequence = seq
        if status is not None:
            v.current_status = status
    return fill


def update(trip, stops, relationship=0):
    """stops: (sequence, stop_id, time or None, delay or None)."""
    def fill(e):
        u = e.trip_update
        u.trip.trip_id, u.trip.start_date, u.trip.schedule_relationship = trip, DAY, relationship
        for seq, sid, at, delay in stops:
            s = u.stop_time_update.add()
            s.stop_sequence, s.stop_id = seq, sid
            if at is not None:
                s.arrival.time = at
            if delay is not None:
                s.arrival.delay = delay
    return fill


def timetable(routes="", stops="", times=""):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("routes.txt", "route_id,route_short_name,route_long_name,route_color,route_type\n" + routes)
        z.writestr("stops.txt", "stop_id,stop_name\n" + stops)
        z.writestr("stop_times.txt", "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n" + times)
        z.writestr("shapes.txt", "x\n" * 1000)
    return out.getvalue()


class Net:
    """url -> bytes, or an HTTP status to fail with. Unknown URLs are 404."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, req, timeout=None):
        self.calls.append((req.get_method(), req.full_url, dict(req.header_items())))
        got = self.answers.get(req.full_url, 404)
        if isinstance(got, int):
            raise urllib.error.HTTPError(req.full_url, got, "no", {}, None)
        body = io.BytesIO(b"" if req.get_method() == "HEAD" else got)
        body.headers = {"Last-Modified": "v1"}
        return body

    def count(self, url, method="GET"):
        return sum(1 for m, u, _ in self.calls if (m, u) == (method, url))


class City(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def client(self, answers, modes, storage=False, near=None):
        self.net, self.waits = Net(answers), []
        return tc.TfnswCityClient(KEY, modes=modes, storage_dir=self.tmp if storage else None, opener=self.net,
                                  clock=lambda: self.now, background=False, sleep=self.waits.append, near=near)

    def one(self, fid, positions, updates=(), static=None, twice=False):
        f = FEED[fid]
        answers = {f.positions: message(positions), f.updates: message(updates)}
        if static is not None:
            answers[f.schedule] = static
        c = self.client(answers, {f.mode}, storage=static is not None)
        return list(c.snapshot())

    # --- buses ---

    def test_a_bus_is_its_plate(self):
        got = self.one("buses", [vehicle("1_2_3_817", "2503_817", plate="mo9383", label="1097")])
        self.assertEqual((got[0].identity, got[0].fleet_name, got[0].line), ("MO9383", "1097", "817"))

    def test_no_plate_or_a_plate_twice_is_the_vehicle_id(self):
        got = self.one("buses", [vehicle("a", "x_1"), vehicle("b", "x_1", plate="P1"), vehicle("c", "x_1", plate="P1")])
        self.assertEqual([v.identity for v in got], ["a", "b", "c"])

    def test_a_fix_at_zero_or_an_old_one_is_dropped(self):
        got = self.one("buses", [vehicle("a", "x_1", lat=0.0, lon=0.0), vehicle("b", "x_1", at=NOW - 3600),
                                 vehicle("c", "x_1")])
        self.assertEqual([v.identity for v in got], ["c"])

    def test_a_bus_next_stop_is_the_first_still_ahead(self):
        got = self.one("buses", [vehicle("a", "x_1")],
                       [update("t1", [(1, "A", NOW - 60, 30), (2, "B", NOW + 60, 90), (3, "C", NOW + 200, 95)])])
        self.assertEqual((got[0].next_stop_id, got[0].next_stop_at, got[0].delay_s), ("B", NOW + 60, 90))

    def test_an_unscheduled_or_added_trip_has_no_delay(self):
        for relationship in (1, 2):
            got = self.one("buses", [vehicle("a", "x_1")], [update("t1", [(1, "A", NOW + 60, 0)], relationship)])
            self.assertEqual((got[0].next_stop_id, got[0].delay_s), ("A", None))

    def test_a_bus_not_in_the_timetable_is_drawn(self):
        got = self.one("buses", [vehicle("a", "2503_333", trip="")], static=timetable())
        self.assertEqual((got[0].line, got[0].line_name, got[0].colour, got[0].trip_id), ("333", None, "#00B5EF", None))

    def test_a_replacement_bus_has_its_train_line_colour(self):
        self.assertEqual(tc.colour_of("13T4", "bus", "00B5EF"), "#005AA3")
        self.assertEqual(tc.colour_of("61CN", "bus"), "#D11F2F")
        for line in ("333", "T80", "610X", "B1", "N10", "HU", "T4"):
            self.assertFalse(tc.is_replacement(line), line)

    def test_only_two_files_of_the_bus_timetable_are_kept(self):
        f = FEED["buses"]
        c = self.client({f.positions: message([vehicle("a", "x_1")]), f.updates: message([]),
                         f.schedule: timetable("x_1,1,City,00B5EF,712\n")}, {"bus"}, storage=True)
        c.snapshot()
        with zipfile.ZipFile(c.static_path("buses")) as z:
            self.assertEqual(sorted(z.namelist()), ["routes.txt", "stops.txt"])
        got = c.snapshot()[0]
        self.assertEqual((got.line_name, got.school, got.replacement), ("City", True, False))
        self.now += 6 * 86400
        f_calls = self.net.count(f.schedule, "HEAD")
        c._ensure_static(self.now)
        self.assertEqual(self.net.count(f.schedule, "HEAD"), f_calls)
        self.now += 2 * 86400
        c._ensure_static(self.now)
        self.assertEqual((self.net.count(f.schedule, "HEAD"), self.net.count(f.schedule)), (f_calls + 1, 1))

    def test_queanbeyans_buses_are_read_only_from_near_there(self):
        f, sydney = FEED["buses_southeast"], FEED["buses"]
        answers = {f.positions: message([vehicle("4412", "6015_6015_831", plate="mo4412", lat=-35.35, lon=149.23)]),
                   f.updates: message([]), sydney.positions: message([]), sydney.updates: message([]),
                   f.schedule: timetable("6015_831,831,Karabar to Woden via Queanbeyan,00B5EF,700\n"),
                   sydney.schedule: timetable()}
        for near in (None, (-33.8732, 151.2069, 3000), (-33.8732, 151.2069, 50000)):
            c = self.client(answers, {"bus"}, near=near)
            self.assertEqual(c.snapshot(), [])
            self.assertEqual(self.net.count(f.positions), 0)
        c = self.client(answers, {"bus"}, storage=True, near=(-35.28, 149.13, 3000))
        c.snapshot()
        got = c.snapshot()[0]
        self.assertEqual((got.feed, got.line, got.line_name), ("buses_southeast", "831", "Karabar to Woden via Queanbeyan"))
        self.assertEqual((got.identity, got.school), ("MO4412", False))
        self.assertEqual(self.client(answers, {"metro"}, near=(-35.28, 149.13, 3000)).feeds, (FEED["metro"],))

    def test_a_circle_reaches_a_box(self):
        box = (-37.0, -34.0, 148.0, 150.0)
        self.assertTrue(tc.reaches(box, (-35.0, 149.0, 1)))
        self.assertTrue(tc.reaches(box, (-33.9, 149.0, 12000)))
        self.assertFalse(tc.reaches(box, (-33.9, 149.0, 11000)))
        self.assertFalse(tc.reaches(box, (-33.9, 150.1, 12000)))
        self.assertFalse(tc.reaches(box, None))

    # --- metro, trams, ferries ---

    def test_the_metros_own_current_stop_is_the_one_it_left(self):
        got = self.one("metro", [vehicle("RS028", "SMNW_M1", seq=4, status=2)],
                       [update("t1", [(4, "A", NOW - 100, 0), (5, "B", NOW + 20, 12)])])
        self.assertEqual((got[0].line, got[0].next_stop_id, got[0].delay_s), ("M1", "B", 12))

    def test_a_ferry_time_of_zero_is_the_timetable_plus_the_delay(self):
        static = timetable("9-F3-sj2-1,F3,Parramatta River,648C3C,4\n", "W1,Rose Bay\nW2,Double Bay\n",
                           "t1,12:10:00,12:11:00,W1,3\nt1,12:20:00,12:20:00,W2,4\n")
        f = FEED["ferries"]
        c = self.client({f.positions: message([vehicle("Golden Grove", "9-F3-sj2-1", seq=4, status=2)]),
                         f.updates: message([update("t1", [(3, "W1", 0, 120), (4, "W2", 0, 120)])]),
                         f.schedule: static}, {"ferry"}, storage=True)
        c.snapshot()
        got = c.snapshot()[0]
        # 12:20 Sydney is 200 s after NOW (12:16:40).
        self.assertEqual((got.line, got.next_stop, got.next_stop_at, got.delay_s), ("F3", "Double Bay", NOW + 320, 120))
        self.assertEqual((got.mmsi, got.colour), ("503345500", "#648C3C"))

    def test_newcastles_stops_ahead_have_time_zero_too(self):
        static = timetable("NT_NLR,NLR,Newcastle Light Rail,EE343F,900\n", "A,Honeysuckle\nB,Civic\n",
                           "t1,12:10:00,12:10:00,A,1\nt1,12:18:00,12:18:00,B,2\n")
        f = FEED["lightrail_newcastle"]
        c = self.client({f.positions: message([vehicle("2154", "NT_NLR", seq=1, status=1)]),
                         f.updates: message([update("t1", [(1, "A", NOW - 400, 40), (2, "B", 0, 60)])]),
                         f.schedule: static}, {"light_rail"}, storage=True)
        c.snapshot()
        got = c.snapshot()[0]
        self.assertEqual((got.line, got.next_stop, got.next_stop_at, got.delay_s), ("NLR", "Civic", NOW + 140, 60))

    def test_a_ferry_at_the_wharf_shows_the_next_one(self):
        stops = [(3, "W1", NOW - 5, 0), (4, "W2", NOW + 300, 0)]
        at = self.one("ferries", [vehicle("Sirius", "9-F1-sj2-1", seq=3, status=1)], [update("t1", stops)])
        to = self.one("ferries", [vehicle("Sirius", "9-F1-sj2-1", seq=3, status=2)], [update("t1", stops)])
        self.assertEqual((at[0].next_stop_id, to[0].next_stop_id), ("W2", "W1"))

    def test_lines(self):
        for route, line in (("SMNW_M1", "M1"), ("1001_L2", "L2"), ("IWLR-191", "L1"), ("ISD-17-6720_L4", "L4"),
                            ("NT_NLR", "NLR"), ("9-F10-sj2-1", "F10"), ("2503_817", "817"), ("_776", "776")):
            self.assertEqual(tc.line_of(route), line)

    def test_a_bearing_that_rounds_to_360_is_0(self):
        self.assertEqual(self.one("metro", [vehicle("a", "SMNW_M1")])[0].bearing, 0.0)

    # --- the feeds ---

    def test_only_the_chosen_modes_are_asked_for(self):
        f = FEED["ferries"]
        c = self.client({f.positions: message([]), f.updates: message([])}, {"ferry"})
        self.assertEqual(c.snapshot(), [])
        self.assertEqual({u for _, u, _ in self.net.calls}, {f.positions, f.updates})
        self.assertRaises(ValueError, tc.TfnswCityClient, KEY, modes=())
        self.assertRaises(ValueError, tc.TfnswCityClient, KEY, modes={"monorail"})

    def test_a_frozen_feed_has_failed(self):
        f = FEED["metro"]
        c = self.client({f.positions: message([vehicle("a", "SMNW_M1")], stamp=NOW - 3600)}, {"metro"})
        self.assertRaises(tc.FeedUnavailable, c.snapshot)

    def test_one_feed_down_leaves_the_others(self):
        good = FEED["lightrail_cbd"]
        c = self.client({good.positions: message([vehicle("X1", "1001_L2")])}, {"light_rail"})
        self.assertEqual([v.line for v in c.snapshot()], ["L2"])
        self.assertEqual(sorted(c.failed()), ["lightrail_innerwest", "lightrail_newcastle", "lightrail_parramatta"])

    def test_polling_intervals(self):
        f, b = FEED["metro"], FEED["buses"]
        c = self.client({x: message([], stamp=NOW + 60) for x in (f.positions, f.updates, b.positions, b.updates)},
                        {"metro", "bus"})
        for _ in range(4):                      # 0, 30, 60, 90 s
            c.snapshot()
            self.now += 30
        self.assertEqual([self.net.count(u) for u in (f.positions, f.updates, b.positions, b.updates)], [4, 2, 4, 1])

    def test_never_over_five_requests_a_second(self):
        c = self.client({}, tc.MODES)
        self.assertRaises(tc.FeedUnavailable, c.snapshot)
        starts = [0.0] + self.waits
        self.assertEqual(len(starts), sum(f.area is None for f in tc.FEEDS))
        self.assertGreater(min(b - a for a, b in zip(starts, starts[1:])), 0.2)

    def test_a_429_backs_off_that_address(self):
        f = FEED["metro"]
        c = self.client({f.positions: 429}, {"metro"})
        self.assertRaises(tc.FeedUnavailable, c.snapshot)
        self.now += 60
        self.assertRaises(tc.FeedUnavailable, c.snapshot)
        self.assertEqual(self.net.count(f.positions), 1)

    def test_a_key_refused_for_ten_minutes_is_given_up_on(self):
        f = FEED["metro"]
        c = self.client({f.positions: 401}, {"metro"})
        self.assertRaises(tc.FeedUnavailable, c.snapshot)
        self.now += 601
        self.assertRaises(tc.AuthRefused, c.snapshot)

    def test_the_key_is_only_ever_in_the_header(self):
        f = FEED["metro"]
        c = self.client({f.positions: 500}, {"metro"})
        with self.assertRaises(tc.FeedUnavailable) as err:
            c.snapshot()
        self.assertNotIn(KEY, str(err.exception) + str(c.failed()))
        self.assertTrue(all(h["Authorization"] == "apikey " + KEY and KEY not in u for _, u, h in self.net.calls))


class Ferries(unittest.TestCase):
    def test_names_as_the_feed_writes_them(self):
        self.assertEqual(sydney_ferries.mmsi_of("Ruby Payne-scott"), "503178210")
        self.assertEqual(sydney_ferries.mmsi_of("Me-mel"), "503090160")
        self.assertIsNone(sydney_ferries.mmsi_of("Lady Denman"))
        self.assertIsNone(sydney_ferries.mmsi_of(""))

    # Every boat the feed named on 2026-12-28 and 2026-12-29, as it wrote them.
    IN_THE_FEED = (
        "Alexander", "Balmoral", "Bungaree", "Catherine Hamlin", "Charlotte", "Cheryl Salisbury", "Clontarf",
        "Esme Timbery", "Ethel Turner", "Fairlight", "Frances Bodkin", "Fred Hollows", "Friendship", "Golden Grove",
        "Isobel Bennett", "Jack Mundey", "John Nutt", "Kurt Fearnley", "Lauren Jackson", "Liz Ellis",
        "Margaret Olley", "Martin Green", "May Gibbs", "Me-mel", "Narrabeen", "Olive Cotton", "Pemulwuy",
        "Queenscliff", "Ruby Langford", "Ruby Payne-scott", "Ruth Park", "Scarborough", "Sirius", "Supply",
        "Victor Chang",
    )

    def test_every_boat_the_feed_named_has_its_number(self):
        for name in self.IN_THE_FEED:
            with self.subTest(name):
                self.assertIsNotNone(sydney_ferries.mmsi_of(name))
        self.assertEqual(sydney_ferries.mmsi_of("Isobel Bennett"), "503167290")
        self.assertEqual(sydney_ferries.drawn_length("503167290"), 24)

    def test_the_parramatta_river_class_is_whole(self):
        """The class's own list, 7 boats. Norman Selfe is not yet seen in the feed; its number and length are from AIS."""
        for name, mmsi in (("Frances Bodkin", "503161930"), ("John Nutt", "503164160"), ("Isobel Bennett", "503167290"),
                           ("Martin Green", "503174880"), ("Ruby Payne-Scott", "503178210"),
                           ("Norman Selfe", "503178220"), ("Jack Mundey", "503178230")):
            with self.subTest(name):
                self.assertEqual(sydney_ferries.mmsi_of(name), mmsi)
                self.assertEqual(sydney_ferries.drawn_length(mmsi), 24)

    def test_the_table(self):
        self.assertEqual(len(sydney_ferries._BY_NAME), len(sydney_ferries.FERRIES))
        for mmsi in sydney_ferries.FERRIES:
            self.assertRegex(mmsi, r"^503\d{6}$")
        self.assertEqual((sydney_ferries.drawn_length("503090160"), sydney_ferries.drawn_length(503604000)), (24, 70))
        self.assertIsNone(sydney_ferries.drawn_length("503000000"))


class Claims(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.c = vessel_claims.VesselClaims(clock=lambda: self.now)

    def test_others_not_mine(self):
        self.c.claim("transit", ["503345500", 503345700, "junk", None])
        self.assertEqual(self.c.claimed_by_others("ships"), {"503345500", "503345700"})
        self.assertEqual(self.c.claimed_by_others("transit"), frozenset())

    def test_replaced_emptied_released(self):
        self.c.claim("transit", ["503345500"])
        self.c.claim("transit", ["503345700"])
        self.assertEqual(self.c.claimed_by_others("ships"), {"503345700"})
        self.c.claim("transit", [])
        self.assertEqual(self.c.claimed_by_others("ships"), frozenset())
        self.c.claim("transit", ["503345700"])
        self.c.release("transit")
        self.assertEqual(self.c.claimed_by_others("ships"), frozenset())

    def test_a_claim_lapses(self):
        self.c.claim("transit", ["503345500"])
        self.now = vessel_claims.CLAIM_TTL_S
        self.assertTrue(self.c.claimed_by_others("ships"))
        self.now += 1
        self.assertFalse(self.c.claimed_by_others("ships"))

    def test_one_register(self):
        store = {}
        self.assertIs(vessel_claims.shared(store), vessel_claims.shared(store))


class Icon(unittest.TestCase):
    def test_it_is_svg_and_grows_with_the_boat(self):
        self.assertTrue(ET.fromstring(ferry_icon.render(24)).tag.endswith("svg"))
        self.assertEqual([ferry_icon.weight(m) for m in (1, 24, 35, 70, 300, 900)], [0.45, 0.62, 0.67, 0.78, 1.0, 1.0])


if __name__ == "__main__":
    unittest.main()
