"""Tests for saw_livetrack.transport_vic_city. Each case is a MEASURED finding of 2026-12-31 (the module's docstring) or a
rule of the client. The network and the clock are fakes.
Run:  python -m unittest tests.test_transport_vic_city
"""
import ast
import datetime as dt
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

from saw_livetrack import transport_vic_city as vc  # noqa: E402
from saw_livetrack.tfnsw_city import BUS, LIGHT_RAIL  # noqa: E402

ZERO = 1798635600           # midnight at the start of 31 December 2026 in Melbourne
DAY = "20261231"
NOW = ZERO + 14 * 3600 + 20 * 60        # 14:20
KEY = "a-secret-key"
TRAM, BUSES = vc.positions_url(LIGHT_RAIL), vc.positions_url(BUS)
ZIP_URL = "https://opendata.transport.vic.gov.au/dataset/x/resource/changes/download/gtfs.zip"
# Stops every 0.005 degrees north, 556 m, two minutes apart.
LAT, LON, STEP = -37.80, 145.00, 0.005


def hms(s):
    return "%02d:%02d:%02d" % (s // 3600, s % 3600 // 60, s % 60)


def message(entities, stamp=NOW):
    m = pb.FeedMessage()
    m.header.gtfs_realtime_version = "2.0"
    m.header.timestamp = int(stamp)
    for i, fill in enumerate(entities):
        e = m.entity.add()
        e.id = str(i)
        fill(e)
    return m.SerializeToString()


def vehicle(vid, trip, route="", start="14:10:00", lat=LAT, lon=LON, at=NOW - 10, label="", bearing=None, day=DAY):
    def fill(e):
        v = e.vehicle
        v.vehicle.id, v.vehicle.label = vid, label
        v.trip.trip_id, v.trip.route_id, v.trip.start_time, v.trip.start_date = trip, route, start, day
        v.position.latitude, v.position.longitude, v.timestamp = lat, lon, int(at)
        if bearing is not None:
            v.position.bearing = bearing
    return fill


def update(trip, *stops):
    """stops: (sequence, stop id, time, delay, skipped)."""
    def fill(e):
        u = e.trip_update
        u.trip.trip_id, u.trip.start_date = trip, DAY
        for seq, sid, at, delay, skipped in stops:
            s = u.stop_time_update.add()
            s.stop_sequence, s.stop_id, s.arrival.time, s.arrival.delay = seq, sid, at, delay
            s.schedule_relationship = int(skipped)
    return fill


def folder(routes, trips, lon=LON, stops=6):
    """trips: (route, service, trip, sign, first departure, +1 north or -1 south)."""
    calls = ["trip_id,arrival_time,departure_time,stop_id,stop_sequence,stop_headsign"]
    for _, _, trip, _, first, way in trips:
        for n in range(stops):
            t = hms(first + 120 * n)
            calls.append('"%s","%s","%s","%d","%d","To the city, fast"' % (trip, t, t, n if way > 0 else stops - 1 - n, n + 1))
    files = {
        "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\n1,Transport Victoria,https://x,Australia/Melbourne\n",
        "routes.txt": "route_id,route_short_name,route_long_name,route_type,route_color,route_text_color\n" + "\n".join(routes) + "\n",
        "trips.txt": "route_id,service_id,trip_id,shape_id,trip_headsign\n" + "".join(
            '%s,%s,%s,%s,"%s"\n' % (r, s, t, "n" if w > 0 else "s", sign) for r, s, t, sign, _, w in trips),
        "shapes.txt": "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence\nn,-37.8,%s,1\nn,-37.7,%s,2\ns,-37.7,%s,1\ns,-37.8,%s,2\n"
                      "unused,-37.8,1,1\n" % (lon, lon, lon, lon),
        "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\n" + "".join(
            "%d,Stop %d,%s,%s\n" % (n, n, LAT + STEP * n, lon) for n in range(stops)) + "99,Nobody stops here,-37,145\n",
        "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                        "now,1,1,1,1,1,1,1,20261224,20270328\nfriday,0,0,0,0,1,0,0,20261224,20270328\n"
                        "later,1,1,1,1,1,1,1,20270601,20270630\n",
        "stop_times.txt": "\n".join(calls) + "\n\n",
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, "\ufeff" + text)
    return out.getvalue()


AT = 14 * 3600 + 10 * 60
TRAMS = folder(["aus:vic:vic-03-86:,86,Bundoora - Docklands,0,FFB500,000000"],
               [("aus:vic:vic-03-86:", "now", "03-86--17-T5-1", "Bundoora RMIT", AT, 1),
                ("aus:vic:vic-03-86:", "now", "03-86--17-T5-2", "Bundoora RMIT", AT + 600, 1),
                ("aus:vic:vic-03-86:", "friday", "03-86--18-T5-3", "Bundoora RMIT", AT, 1),
                ("aus:vic:vic-03-86:", "later", "03-86--99-T5-9", "Bundoora RMIT", AT, 1)])
BUS_TRIPS = folder(
    ["53-402-aus-1,402,Footscray - East Melbourne,3,FF8200,FFFFFF", "36-402-aus-1,402,Another operator's,3,FF8200,FFFFFF",
     "80-W12-aus-1,,Wallan,701,FF8200,FFFFFF"],
    [("53-402-aus-1", "now", "53-402--1-MF4-1", "Footscray", AT, 1), ("53-402-aus-1", "now", "53-402--1-MF4-2", "City", AT, -1),
     ("53-402-aus-1", "now", "53-402--1-MF4-3", "Footscray", AT + 600, 1), ("36-402-aus-1", "now", "36-402--1-MF1-1", "Wrong", AT + 600, 1),
     ("53-402-aus-1", "friday", "53-402--1-Fri-3", "Friday", AT + 600, 1), ("80-W12-aus-1", "now", "80-W12--1-MF-1", "Wallan", AT, 1)])


def outer(**folders):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n, body in {"3": TRAMS, "4": BUS_TRIPS, **folders}.items():
            z.writestr(n + "/google_transit.zip", body)
        z.writestr("1/google_transit.zip", b"V/Line's: not asked for")
    return out.getvalue()


class Reply(io.BytesIO):
    def __init__(self, body, status=200, **headers):
        super().__init__(body)
        self.status, self.headers = status, headers


class Net:
    def __init__(self, answers, timetable=None, etag="e1"):
        self.answers, self.timetable, self.etag, self.calls = answers, timetable, etag, []

    def __call__(self, req, timeout=None):
        url, head = req.full_url, dict(req.header_items())
        self.calls.append((req.get_method(), url, head))
        if self.timetable is not None and url == vc.CKAN_URL:
            return Reply(json.dumps({"result": {"resources": [{"format": "ZIP", "url": ZIP_URL}]}}).encode())
        if self.timetable is not None and url == ZIP_URL:
            if req.get_method() == "HEAD":
                return Reply(b"", ETag=self.etag, **{"Content-Length": str(len(self.timetable))})
            a, b = head["Range"].removeprefix("bytes=").split("-")
            return Reply(self.timetable[int(a):int(b) + 1], 206, ETag=self.etag)
        got = self.answers.get(url, 404)
        if isinstance(got, int):
            raise urllib.error.HTTPError(url, got, "no", {}, None)
        return Reply(got)

    def count(self, url, method="GET"):
        return sum(u == url and m == method for m, u, _ in self.calls)

    def ranges(self):
        return sum("Range" in h for _, _, h in self.calls)


class Victoria(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def client(self, trams=(), buses=(), updates=(), timetable=True, modes=vc.MODES, **answers):
        self.net = Net({TRAM: message(trams), BUSES: message(buses), vc.UPDATES_URL: message(updates), **answers},
                       outer() if timetable is True else timetable)
        return self.again(modes, bool(timetable))

    def again(self, modes=vc.MODES, storage=True):
        return vc.VictoriaClient(KEY, modes=modes, storage_dir=self.tmp if storage else None, opener=self.net,
                                 clock=lambda: self.now, background=False)

    def see(self, c, mode, *vehicles):
        """What the feed says next."""
        self.now += 30
        self.net.answers[vc.positions_url(mode)] = message(vehicles, self.now)
        return c.snapshot(mode)

    # --- which row is the bus

    def test_a_bus_is_its_newest_row_and_on_a_tie_the_trip_that_started_last(self):
        old = vehicle("6995AO", "a", "402", "14:12:00", lat=-37.70, at=NOW - 400)
        new = vehicle("6995AO", "b", "402", "13:50:00", lat=-37.80)
        later = vehicle("6995AO", "c", "402", "14:15:00", lat=-37.80)
        for rows, want in (((old, new), "b"), ((new, old), "b"), ((new, later, old), "c"), ((later, new), "c")):
            got = self.client(buses=rows, timetable=None).snapshot(BUS)
            self.assertEqual([(v.identity, v.trip_id) for v in got], [("6995AO", want)])

    def test_yesterdays_last_trip_is_not_later_than_todays_first(self):
        self.now = ZERO + 1200
        rows = [vehicle("1", "night", "402", "24:05:00", at=self.now - 5, day="20261230"),
                vehicle("1", "first", "402", "00:15:00", at=self.now - 5)]
        c = self.client(timetable=None)
        self.net.answers[BUSES] = message(rows, self.now)
        self.assertEqual(c.snapshot(BUS)[0].trip_id, "first")

    # --- which trip of the timetable

    def test_a_trip_written_another_way_is_found(self):
        cases = {
            "as the timetable has it": ("53-402--1-MF4-3", "402", "53-402--1-MF4-3"),
            "inside a longer id, no route": ("vic:53402:_:H:aus._402_53-402--1-MF4-3_20261231", "", "53-402--1-MF4-3"),
            "another service's number": ("53-402--1-MF14-10000342", "402", "53-402--1-MF4-3"),
            "both": ("vic:53402:_:R:aus._402_53-402--1-MF14-77_20261231", "", "53-402--1-MF4-3"),
        }
        for what, (tid, route, want) in cases.items():
            with self.subTest(what):
                c = self.client()
                self.see(c, BUS, vehicle("1", tid, route, "14:20:00"))
                (bus,) = self.see(c, BUS, vehicle("1", tid, route, "14:20:00"))
                # Not the other operator's at the same minute, nor Friday's.
                self.assertEqual((bus.trip_id, bus.line, bus.line_name), (want, "402", "Route 402 to Footscray"))

    def test_two_that_start_together_are_told_apart_by_where_the_bus_is_or_not_at_all(self):
        c = self.client()
        self.see(c, BUS)
        # The two directions run over the same stops: which one it is cannot be seen, so it is not said.
        (bus,) = self.see(c, BUS, vehicle("1", "53-402--1-MF14-5", "402", lat=LAT + STEP))
        self.assertEqual((bus.line, bus.line_name, bus.next_stop, bus.delay_s), ("402", None, None, None))

    def test_a_branch_is_told_by_the_way_the_bus_is_on(self):
        calls = [(n + 1, str(n), "s", LAT + STEP * n, LON, 120 * n, 120 * n) for n in range(4)]
        other = [(n + 1, str(n), "s", LAT, LON + STEP * n, 120 * n, 120 * n) for n in range(4)]

        class Two:
            def trip(self, tid): return None

            def twins(self, *a): return [vc.Trip("n", "r", "402", "", "", "", calls), vc.Trip("e", "r", "402", "", "", "", other)]

        m = pb.FeedMessage.FromString(message([vehicle("1", "53-402--1-X-1", "402", lat=LAT + 2 * STEP),
                                               vehicle("2", "53-402--1-X-1", "402", lon=LON + 2 * STEP)]))
        self.assertEqual([vc.VictoriaClient._find(Two(), e.vehicle).id for e in m.entity], ["n", "e"])

    def test_a_line_without_a_short_name_is_its_code(self):
        c = self.client()
        self.see(c, BUS)
        (bus,) = self.see(c, BUS, vehicle("1", "80-W12--1-MF-1", "", lat=LAT + STEP))
        self.assertEqual((bus.line, bus.line_name), ("W12", "Route W12 to Wallan"))
        self.assertEqual([vc.route_name(r) for r in ("aus:vic:vic-03-86:", "80-W12-aus-1", "402", "")], ["86", "W12", "402", ""])

    # --- the next stop and lateness

    def test_the_next_stop_is_by_where_the_vehicle_is_not_by_the_update(self):
        """The update names the terminus with no delay; the tram is between stops 2 and 3, three minutes late."""
        # Halfway from stop 2 to stop 3 is due at 14:15.
        self.now = ZERO + AT + 5 * 60 + 180
        c = self.client(updates=[update("03-86--17-T5-1", (2, "1", NOW - 60, 180, 0), (6, "5", NOW + 600, 0, 0))])
        (tram,) = self.see(c, LIGHT_RAIL, vehicle("6056", "03-86--17-T5-1", "aus:vic:vic-03-86:", lat=LAT + 2.5 * STEP,
                                                  at=self.now, label="E"))
        self.assertEqual((tram.next_stop, tram.next_stop_id, tram.delay_s), ("Stop 3", "3", 180))
        self.assertEqual(tram.next_stop_at, ZERO + AT + 6 * 60 + 180)

    def test_an_old_fix_is_run_on_by_the_timetable(self):
        """A tram's fix is 105 s old: it has passed the stop that was next then."""
        calls = [(n + 1, str(n), "Stop %d" % n, LAT + STEP * n, LON, 120 * n, 120 * n) for n in range(6)]
        ahead, late = vc.progress(calls, 0, LAT + 2.5 * STEP, LON, 300)
        self.assertEqual((ahead, round(late, 6)), (3, 0))
        for now, want in ((310, 3), (359, 3), (361, 4), (500, 5)):
            self.assertEqual(vc.next_stop(calls, 0, ahead, late, now)[0][1], str(want))
        # Past its last time it is still on its way there; at the end there is none.
        self.assertEqual(vc.next_stop(calls, 0, ahead, late, 900), (calls[5], 900))
        self.assertIsNone(vc.next_stop(calls, 0, *vc.progress(calls, 0, LAT + 5 * STEP, LON, 620), 640))

    def test_waiting_at_a_stop(self):
        calls = [(1, "0", "a", LAT, LON, 0, 0), (2, "1", "b", LAT + STEP, LON, 120, 420), (3, "2", "c", LAT + 2 * STEP, LON, 540, 540)]
        at = lambda n, t: vc.progress(calls, 0, LAT + n * STEP, LON, t)  # noqa: E731
        # Before it leaves its first stop it is not early, and after that it is late.
        self.assertEqual([at(0, -600), at(0, 90)], [(1, 0.0), (1, 90.0)])
        # A stop it is due to wait at.
        self.assertEqual([at(1, t) for t in (60, 120, 400, 480)], [(2, -60.0), (2, 0.0), (2, 0.0), (2, 60.0)])

    def test_a_way_that_passes_one_place_twice(self):
        """Out and back over the same stops: its lateness last time says which leg it is on."""
        places = [0, 1, 2, 3, 2, 1, 0]
        calls = [(n + 1, str(n), "s%d" % n, LAT + STEP * p, LON, 120 * n, 120 * n) for n, p in enumerate(places)]
        self.assertEqual(vc.progress(calls, 0, LAT + 1.5 * STEP, LON, 180), (2, 0.0))
        self.assertEqual(vc.progress(calls, 0, LAT + 1.5 * STEP, LON, 540), (5, 0.0))
        self.assertEqual(vc.progress(calls, 0, LAT + 1.5 * STEP, LON, 540, prior=350.0), (2, 360.0))

    def test_off_its_way_or_an_hour_out_nothing_is_said(self):
        c = self.client()
        self.see(c, BUS)
        off, hours = self.see(c, BUS, vehicle("1", "53-402--1-MF4-1", "402", lon=LON + 0.02),
                              vehicle("2", "53-402--1-MF4-1", "402", start="09:00:00", at=self.now, lat=LAT + STEP))
        self.assertEqual((off.line_name, off.next_stop, off.delay_s), ("Route 402 to Footscray", None, None))
        self.assertIsNotNone(hours.next_stop)
        self.now += 2 * 3600
        (late,) = self.see(c, BUS, vehicle("2", "53-402--1-MF4-1", "402", at=self.now, lat=LAT + STEP))
        self.assertEqual((late.next_stop, late.delay_s), (None, None))

    def test_a_stop_the_tram_skips_is_never_next(self):
        self.now = ZERO + AT + 5 * 60
        c = self.client(updates=[update("03-86--17-T5-1", (4, "3", 0, 0, 1))])
        (tram,) = self.see(c, LIGHT_RAIL, vehicle("6056", "03-86--17-T5-1", lat=LAT + 2.5 * STEP, at=self.now))
        self.assertEqual(tram.next_stop, "Stop 4")

    # --- how they look

    def test_names_and_colours(self):
        c = self.client([vehicle("6056", "03-86--17-T5-1", "aus:vic:vic-03-86:", label="E", bearing=90)],
                        [vehicle("9160AO", "53-402--1-MF4-1", "402", bearing=189)])
        c._ensure_static = lambda now: None
        (tram,) = c.snapshot(LIGHT_RAIL)
        # Before the timetable: the line, and a stand-in colour.
        self.assertEqual((tram.line, tram.colour, tram.text_colour), ("86", vc.COLOURS[LIGHT_RAIL], None))
        del c._ensure_static
        (tram,), (bus,) = c.snapshot(LIGHT_RAIL), c.snapshot(BUS)
        self.assertEqual((tram.line_name, tram.colour, tram.text_colour), ("Route 86 to Bundoora RMIT", "#FFB500", "#000000"))
        self.assertEqual((tram.fleet_name, tram.bearing, tram.feed), ("6056 (E class)", None, "tram"))
        self.assertEqual((bus.colour, bus.text_colour, bus.bearing, bus.fleet_name), ("#FF8200", "#FFFFFF", 189.0, "9160AO"))

    # --- the timetable

    def test_only_the_coming_days_are_kept(self):
        c = self.client()
        c.snapshot(LIGHT_RAIL)
        self.assertEqual(sorted(os.listdir(self.tmp)), ["saw_transport_vic_bus.sqlite", "saw_transport_vic_city.json",
                                                        "saw_transport_vic_tram.sqlite", "saw_transport_vic_tram_gtfs.zip"])
        with c._tables[LIGHT_RAIL] as table:
            self.assertIsNone(table.trip("03-86--99-T5-9"))
            self.assertEqual(len(table.trip("03-86--17-T5-1").calls), 6)
        with zipfile.ZipFile(c.static_path()) as z:
            calls, trips, shapes = (z.read(n + ".txt").decode() for n in ("stop_times", "trips", "shapes"))
        self.assertTrue("T5-1" in trips and "T5-9" not in calls + trips and "unused" not in shapes)
        # Every trip, but all its stops only for one of each way and set of days.
        self.assertEqual([calls.count(t) for t in ("T5-1", "T5-2", "T5-3")], [6, 1, 6])

    def test_a_trip_knows_its_days(self):
        c = self.client()
        c.snapshot(BUS)
        with c._tables[BUS] as table:
            on = lambda *d: sorted(t.id for t in table.twins("53", "402", AT + 600, dt.date(*d)))  # noqa: E731
            self.assertEqual(on(2026, 12, 31), ["53-402--1-MF4-3"])
            self.assertEqual(on(2027, 1, 1), ["53-402--1-Fri-3", "53-402--1-MF4-3"])
            self.assertEqual((on(2026, 12, 29), on(2027, 3, 1)), ([], []))

    def test_only_the_folders_wanted_are_fetched_and_by_range(self):
        c = self.client(modes={BUS})
        c.snapshot(BUS)
        self.assertEqual(self.net.ranges(), 3)              # the directory, a member's header, the member
        self.assertIsNone(c.static_version())
        self.assertEqual(self.net.count(ZIP_URL), 3)        # never the whole file

    def test_the_timetable_is_asked_about_daily_and_fetched_when_it_changed(self):
        c = self.client()
        c.snapshot(BUS)
        first, ranges = c.static_version(), self.net.ranges()

        def later(hours):
            self.now += hours * 3600
            c._ensure_static(self.now)
            return self.net.count(vc.CKAN_URL), self.net.ranges() - ranges

        self.assertEqual([later(12), later(13)], [(1, 0), (2, 0)])
        self.assertEqual(c.static_version(), first)
        self.net.etag = "e2"
        self.assertEqual(later(25), (3, 5))                 # both folders, one directory
        self.assertNotEqual(c.static_version(), first)
        # The same edition is cut again before its days run out.
        self.assertEqual([later(24 * 5)[1], later(25)[1]], [5, 10])

    def test_a_restart_has_it_at_once(self):
        c = self.client()
        c.snapshot(BUS)
        again, asked = self.again(), len(self.net.calls)
        (bus,) = self.see(again, BUS, vehicle("1", "53-402--1-MF4-1", "402", lat=LAT + STEP))
        self.assertEqual((bus.line_name, len(self.net.calls) - asked), ("Route 402 to Footscray", 1))
        self.assertEqual(again.static_version(), c.static_version())

    def test_a_download_that_fails_waits_an_hour_and_keeps_the_copy(self):
        c = self.client()
        c.snapshot(BUS)
        self.net.etag = "e2"
        for bad in (outer(**{"3": b"not a zip"}), b"nothing", outer(**{"3": folder([], [])})):
            self.net.timetable = bad
            self.now += 26 * 3600
            n = self.net.count(vc.CKAN_URL)
            c._ensure_static(self.now)
            c._ensure_static(self.now + 60)
            self.assertEqual(self.net.count(vc.CKAN_URL), n + 1)
            with c._tables[LIGHT_RAIL] as table:
                self.assertIsNotNone(table.trip("03-86--17-T5-1"))
            self.assertEqual(len(os.listdir(self.tmp)), 4)

    def test_a_timetable_the_feed_does_not_run_on_is_asked_about_sooner(self):
        strangers = [vehicle(str(n), "x%d" % n, "402", "03:33:00") for n in range(6)]
        c = self.client(buses=strangers)
        c.snapshot(BUS)
        c.snapshot(BUS)
        self.assertEqual(c.stats()["timetable_strange"], {BUS: True})
        self.now += 7 * 3600
        c._ensure_static(self.now)
        self.assertEqual(self.net.count(vc.CKAN_URL), 2)

    # --- the feeds

    def test_one_feed_dead_leaves_the_other(self):
        c = self.client([vehicle("1", "t", "aus:vic:vic-03-1:")], timetable=None, **{BUSES: message([], NOW - 5000)})
        self.assertEqual([v.line for v in c.snapshot(LIGHT_RAIL)], ["1"])
        self.assertRaises(vc.FeedUnavailable, c.snapshot, BUS)
        self.assertEqual(list(c.stats()["error"]), [BUS])

    def test_how_often_it_asks_and_that_the_buses_updates_are_never_read(self):
        c = self.client(timetable=None)
        for _ in range(5):                      # 0, 30, 60, 90, 120 s
            c.snapshot(LIGHT_RAIL)
            c.snapshot(BUS)
            self.now += 30
        self.assertEqual([self.net.count(u) for u in (TRAM, BUSES, vc.UPDATES_URL)], [5, 5, 3])
        self.assertFalse([u for _, u, _ in self.net.calls if "bus/trip-updates" in u or "vline" in u or "metro" in u])

    def test_the_last_positions_go_after_ten_minutes(self):
        c = self.client([vehicle("1", "t", "aus:vic:vic-03-1:")], timetable=None)
        self.assertEqual(len(c.snapshot(LIGHT_RAIL)), 1)
        self.net.answers[TRAM] = 503
        self.now += 60
        self.assertEqual(len(c.snapshot(LIGHT_RAIL)), 1)
        self.now += 700
        self.assertRaises(vc.FeedUnavailable, c.snapshot, LIGHT_RAIL)

    def test_a_fix_outside_victoria_or_an_old_one_or_nobodys_is_dropped(self):
        c = self.client(buses=[vehicle("1", "a", "402", lat=0.0, lon=0.0), vehicle("2", "a", "402", at=NOW - 700),
                               vehicle("", "a", "402"), vehicle("4", "a", "402")], timetable=None)
        self.assertEqual([v.identity for v in c.snapshot(BUS)], ["4"])
        self.assertEqual(c.dropped, {"other_rows": 0, "outside_victoria": 1, "old_fix": 1, "no_identity": 1})

    def test_a_429_backs_off(self):
        c = self.client(timetable=None, **{BUSES: 429})
        for _ in range(2):
            self.assertRaises(vc.FeedUnavailable, c.snapshot, BUS)
            self.now += 60
        self.assertEqual(self.net.count(BUSES), 1)

    def test_a_key_refused_for_ten_minutes_is_given_up_on(self):
        c = self.client(timetable=None, **{TRAM: 401, BUSES: 401})
        self.assertRaises(vc.FeedUnavailable, c.snapshot, BUS)
        self.now += 601
        self.assertRaises(vc.AuthRefused, c.snapshot, BUS)

    def test_modes(self):
        for bad in ((), {"ferry"}, {"train"}):
            self.assertRaises(ValueError, vc.VictoriaClient, KEY, modes=bad)
        self.assertRaises(ValueError, self.client(modes={BUS}).snapshot, LIGHT_RAIL)

    def test_the_key_goes_to_the_feeds_only(self):
        c = self.client(**{BUSES: 500})
        c.snapshot(LIGHT_RAIL)
        with self.assertRaises(vc.FeedUnavailable) as err:
            c.snapshot(BUS)
        with_key = {u for _, u, h in self.net.calls if KEY in h.values()}
        self.assertEqual(with_key, {TRAM, BUSES, vc.UPDATES_URL})
        self.assertGreater(self.net.count(ZIP_URL), 0)
        self.assertNotIn(KEY, str(err.exception) + str(c.stats()) + "".join(u for _, u, _ in self.net.calls))
        self.assertTrue(all(h.get("User-agent") == vc.DEFAULT_USER for _, _, h in self.net.calls))

    def test_no_file_stays_open(self):
        c = self.client(buses=[vehicle("1", "53-402--1-MF4-1", "402")])
        c.snapshot(BUS)
        self.assertEqual(c.snapshot(BUS)[0].line_name, "Route 402 to Footscray")
        self.assertIsNone(c._tables[BUS]._con)

    def test_it_loads_beside_the_last_releases_shared_modules(self):
        """On the first start after an update these may be the last release's (0.2.59), loaded by another integration: what
        this module takes from them, their private names too, must have been in it."""
        old = {
            "_keyed": {"AuthRefused", "Backoff", "FeedUnavailable", "KeyedError", "KeyRefused", "KeyRing", "RateLimited", "fetch"},
            "timetable": {"service_base"},
            "transport_vic": {"ATTRIBUTION", "CKAN_URL", "DEFAULT_USER", "REALTIME_BASE", "TERMS_URL", "TIME_ZONE",
                              "TransportVicClient", "parse_central_directory", "parse_package"},
            "gtfs.filter": {"services_on"},
        }
        with open(vc.__file__, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        taken = {n.module: {a.name for a in n.names} for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level}
        self.assertEqual(set(taken), {*old, "tfnsw_city"})      # tfnsw_city: Live Track Transit alone loads it
        for module, names in old.items():
            self.assertLessEqual(taken[module], names)
        used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "files"}
        self.assertEqual(used, {"_get", "_range_bytes", "_fetch_folder", "_folder_paths"})
        self.assertTrue(all(callable(getattr(vc.TransportVicClient, n)) for n in used))


if __name__ == "__main__":
    unittest.main()
