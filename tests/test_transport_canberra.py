"""Tests for saw_livetrack.transport_canberra. Each case is a MEASURED finding of 2026-12-30 (the module's docstring) or a
rule of the client. The network and the clock are fakes.
Run:  python -m unittest tests.test_transport_canberra
"""
import ast
import base64
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from google.transit import gtfs_realtime_pb2 as pb  # noqa: E402

from saw_livetrack import transport_canberra as cb  # noqa: E402
from saw_livetrack import transport_canberra  # noqa: E402

NOW = 1798610065            # 2026-12-30 16:54:25 in Canberra
DAY = "20261230"
KEY = "an-id:a-secret"
LAT, LON = -35.28, 149.13


def message(entities, stamp=NOW):
    m = pb.FeedMessage()
    m.header.gtfs_realtime_version = "2.0"
    m.header.timestamp = int(stamp)
    for i, fill in enumerate(entities):
        e = m.entity.add()
        e.id = str(i)
        fill(e)
    return m.SerializeToString()


def vehicle(label, route, trip, vid=None, lat=LAT, lon=LON, at=NOW - 10):
    def fill(e):
        v = e.vehicle
        v.vehicle.id, v.vehicle.label = vid or label, label
        v.trip.route_id, v.trip.trip_id, v.trip.start_date = route, trip, DAY
        v.position.latitude, v.position.longitude, v.position.speed, v.position.bearing = lat, lon, 10.0, 187.0
        v.timestamp, v.occupancy_status = int(at), 0
    return fill


def update(trip, *stops):
    """stops: (sequence, stop id, time, delay)."""
    def fill(e):
        u = e.trip_update
        u.trip.trip_id, u.trip.start_date = trip, DAY
        for seq, sid, at, delay in stops:
            s = u.stop_time_update.add()
            s.stop_sequence, s.stop_id, s.arrival.time, s.arrival.delay = seq, sid, at, delay
    return fill


def timetable(**changed):
    files = {
        "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\nTC,Transport Canberra,https://x,Australia/Sydney\n",
        "routes.txt": "route_id,route_short_name,route_long_name,route_type,route_color\n"
                      "1,1,Alinga Street - Gungahlin Place,0,BD0021\n5,5,S - Alfred Deakin HS to Lanyon,3,0042AC\n"
                      "2001,2001,School,712,0042AC\n",
        "trips.txt": "route_id,service_id,trip_id,trip_headsign,shape_id\n"
                     "1,now,5_1,Gungahlin Pl,t\n1,later,5_2,Alinga St,t\n5,now,b1,Lanyon,b\n5,later,b2,City,b\n2001,now,s1,Woden,b\n",
        "shapes.txt": "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence\nt,-35.28,149.13,1\nt,-35.18,149.13,2\n"
                      "b,-35.28,149.13,1\nb,-35.4,149.1,2\n",
        "stops.txt": 'stop_id,stop_name,stop_lat,stop_lon\n8100,"Alinga Street Platform 2",-35.28,149.13\n4063,Lanyon,-35.4,149.1\n',
        "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                        "now,1,1,1,1,1,1,1,20261201,20270131\nlater,1,1,1,1,1,1,1,20270601,20270630\n",
        "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                          "b1,16:00:00,16:00:00,4063,1\n5_1,16:50:00,16:50:00,8100,1\n\n",
        **changed,
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return out.getvalue()


class Net:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, req, timeout=None):
        self.calls.append((req.full_url, dict(req.header_items())))
        got = self.answers.get(req.full_url, 404)
        if isinstance(got, int):
            raise urllib.error.HTTPError(req.full_url, got, "no", {}, None)
        body = io.BytesIO(got)
        body.headers = {}
        return body

    def count(self, url):
        return sum(u == url for u, _ in self.calls)


class Canberra(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def client(self, positions=(), updates=(), static=None, modes=cb.MODES, **answers):
        self.net = Net({cb.POSITIONS_URL: message(positions), cb.UPDATES_URL: message(updates), **answers})
        if static is not None:
            self.net.answers[cb.STATIC_URL] = static
        return self.again(static is not None, modes)

    def again(self, storage=True, modes=cb.MODES):
        return cb.CanberraClient(KEY, modes=modes, storage_dir=self.tmp if storage else None, opener=self.net,
                                 clock=lambda: self.now, background=False)

    def test_a_tram_has_no_bearing_and_a_bus_has(self):
        tram, bus = self.client([vehicle("LRV11", "1", "5_1"), vehicle("671", "5", "b1")]).snapshot()
        self.assertEqual((tram.mode, tram.feed, tram.bearing), ("light_rail", "lightrail", None))
        self.assertEqual((bus.mode, bus.feed, bus.bearing), ("bus", "buses", 187.0))
        self.assertEqual((bus.speed_kmh, bus.occupancy, bus.mmsi), (36.0, None, None))

    def test_a_vehicle_is_its_label(self):
        got = self.client([vehicle("544", "5", "b1", vid="YS2K4X20001888338")]).snapshot()
        self.assertEqual((got[0].identity, got[0].fleet_name), ("544", "544"))

    def test_the_timetable_names_and_colours(self):
        c = self.client([vehicle("LRV11", "1", "5_1"), vehicle("671", "5", "b1"), vehicle("700", "2001", "s1"),
                         vehicle("701", "5", "new")],
                        [update("5_1", (1, "8100", NOW - 5, 0), (2, "8100", NOW + 60, 130)),
                         update("b1", (9, "4063", NOW + 90, -70))], static=timetable())
        before = c.snapshot()
        self.assertEqual([v.colour for v in before[:2]], ["#BD0021", "#0042AC"])
        tram, bus, school, new = c.snapshot()
        self.assertEqual((tram.line, tram.line_name, tram.colour), ("1", "Route 1 to Gungahlin Pl", "#BD0021"))
        self.assertEqual((tram.next_stop, tram.next_stop_at, tram.delay_s), ("Alinga Street Platform 2", NOW + 60, 130))
        # Its own headsign, not the route's long name, which is one variant's.
        self.assertEqual((bus.line_name, bus.next_stop, bus.delay_s), ("Route 5 to Lanyon", "Lanyon", -70))
        self.assertEqual((school.school, school.mode, bus.school), (True, "bus", False))
        self.assertEqual((new.line, new.line_name), ("5", None))

    def test_only_the_light_rail_of_the_timetable_is_kept(self):
        c = self.client(static=timetable())
        c.snapshot()
        with zipfile.ZipFile(c.static_path()) as z:
            self.assertEqual(z.read("stop_times.txt").decode().split("\n")[1:], ["5_1,16:50:00,16:50:00,8100,1", ""])
            trips, shapes = z.read("trips.txt").decode(), z.read("shapes.txt").decode()
            self.assertEqual(z.read("routes.txt").decode().count("\n"), 2)
        self.assertTrue("5_1" in trips and "5_2" in trips and "b1" not in trips)
        self.assertTrue("t,-35.28" in shapes and "b,-35.28" not in shapes)
        with open(os.path.join(self.tmp, "saw_transport_canberra.json"), encoding="utf-8") as fh:
            # Headsigns of the trips that run in the coming days only.
            self.assertEqual(sorted(json.load(fh)["trips"]), ["5_1", "b1", "s1"])
        self.assertEqual(len(os.listdir(self.tmp)), 2)

    def test_the_timetable_is_fetched_weekly(self):
        c = self.client(static=timetable())
        c.snapshot()
        version = c.static_version()
        self.now += 6 * 86400
        c._ensure_static(self.now)
        self.assertEqual(self.net.count(cb.STATIC_URL), 1)
        # A restart has it at once and asks for none.
        self.assertIsNone(self.again().static_version())
        again = self.again()
        again._ensure_static(self.now)
        self.assertEqual((again.static_version(), self.net.count(cb.STATIC_URL)), (version, 1))
        self.now += 2 * 86400
        c._ensure_static(self.now)
        self.assertEqual(self.net.count(cb.STATIC_URL), 2)
        self.assertNotEqual(c.static_version(), version)

    def test_a_timetable_the_feed_does_not_run_on_is_replaced_the_next_day(self):
        strangers = [vehicle(str(n), "5", "x%d" % n) for n in range(6)]
        c = self.client(strangers, static=timetable())
        c.snapshot()
        c.snapshot()
        self.assertTrue(c.stats()["timetable_strange"])
        for hours, fetched in ((1, 1), (22, 1), (2, 2)):
            self.now += hours * 3600
            c._ensure_static(self.now)
            self.assertEqual(self.net.count(cb.STATIC_URL), fetched)

    def test_a_download_that_fails_waits_an_hour_and_keeps_the_copy(self):
        c = self.client(static=timetable())
        c.snapshot()
        for bad in (503, b"not a zip", timetable(**{"trips.txt": "nothing\n"})):
            self.net.answers[cb.STATIC_URL] = bad
            n = self.net.count(cb.STATIC_URL)
            self.now += 8 * 86400
            c._ensure_static(self.now)
            c._ensure_static(self.now + 60)
            self.assertEqual(self.net.count(cb.STATIC_URL), n + 1)
            self.assertIn("b1", c._table["trips"])
            self.assertEqual(len(os.listdir(self.tmp)), 2)

    def test_a_fix_outside_the_act_or_an_old_one_is_dropped(self):
        c = self.client([vehicle("1", "5", "b1", lat=0.0, lon=0.0), vehicle("2", "5", "b1", at=NOW - 700),
                         vehicle("3", "", ""), vehicle("4", "5", "b1")])
        self.assertEqual([v.identity for v in c.snapshot()], ["4"])
        self.assertEqual(c.dropped, {"outside_act": 1, "old_fix": 1, "no_identity": 0})

    def test_modes(self):
        both = [vehicle("LRV11", "1", "5_1"), vehicle("671", "5", "b1")]
        self.assertEqual([v.identity for v in self.client(both, modes={"bus"}).snapshot()], ["671"])
        self.assertEqual([v.identity for v in self.client(both, modes={"light_rail"}).snapshot()], ["LRV11"])
        for bad in ((), {"ferry"}):
            self.assertRaises(ValueError, cb.CanberraClient, KEY, modes=bad)

    def test_how_often_it_asks(self):
        c = self.client()
        for _ in range(5):                      # 0, 30, 60, 90, 120 s
            c.snapshot()
            self.now += 30
        self.assertEqual((self.net.count(cb.POSITIONS_URL), self.net.count(cb.UPDATES_URL)), (5, 3))
        self.assertNotIn("mywayplus", " ".join(u for u, _ in self.net.calls))

    def test_a_frozen_feed_has_failed_and_the_last_positions_go_after_ten_minutes(self):
        c = self.client([vehicle("671", "5", "b1")])
        self.assertEqual(len(c.snapshot()), 1)
        self.now += 700                         # the feed still answers, with the same header
        self.assertRaises(cb.FeedUnavailable, c.snapshot)
        self.assertIn("s old from", c.stats()["error"])

    def test_no_updates_is_no_reason_to_stop(self):
        c = self.client([vehicle("671", "5", "b1")], **{cb.UPDATES_URL: 503})
        self.assertIsNone(c.snapshot()[0].delay_s)

    def test_a_429_backs_off(self):
        c = self.client(**{cb.POSITIONS_URL: 429})
        self.assertRaises(cb.FeedUnavailable, c.snapshot)
        self.now += 60
        self.assertRaises(cb.FeedUnavailable, c.snapshot)
        self.assertEqual(self.net.count(cb.POSITIONS_URL), 1)

    def test_a_key_refused_for_ten_minutes_is_given_up_on(self):
        c = self.client(**{cb.POSITIONS_URL: 401})
        self.assertRaises(cb.FeedUnavailable, c.snapshot)
        self.now += 601
        self.assertRaises(cb.AuthRefused, c.snapshot)

    def test_the_key_is_only_ever_in_the_header(self):
        c = self.client(static=timetable(), **{cb.POSITIONS_URL: 500})
        with self.assertRaises(cb.FeedUnavailable) as err:
            c.snapshot()
        sent = base64.b64encode(KEY.encode()).decode()
        self.assertTrue(self.net.calls)
        self.assertTrue(all(h["Authorization"] == "Basic " + sent for _, h in self.net.calls))
        said = str(err.exception) + str(c.stats()) + "".join(u for u, _ in self.net.calls)
        self.assertFalse("a-secret" in said or sent in said)

    def test_it_loads_beside_the_last_releases_shared_modules(self):
        """On the first start after an update, _keyed may be the last release's, loaded by another integration: what these
        two modules take from it must have been in it."""
        old = {"AuthRefused", "Backoff", "FeedUnavailable", "KeyedError", "KeyRefused", "KeyRing", "RateLimited", "fetch"}
        for name in ("transport_canberra", "tfnsw_city"):
            with open(os.path.join(os.path.dirname(cb.__file__), name + ".py"), encoding="utf-8") as fh:
                for node in ast.walk(ast.parse(fh.read())):
                    if isinstance(node, ast.ImportFrom) and node.module == "_keyed":
                        self.assertLessEqual({a.name for a in node.names}, old)

    def test_where_it_covers(self):
        self.assertTrue(transport_canberra.in_act(-35.35, 149.23))      # Queanbeyan
        self.assertFalse(transport_canberra.in_act(-33.87, 151.21))


if __name__ == "__main__":
    unittest.main()
