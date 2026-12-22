"""Tests for saw_livetrack.rejseplan and its shared registration (Denmark, backlog 395).

fixtures/rejseplan_cut_20261214.zip: 14 trips of Rejseplanen's timetable of 2026-12-14, whole rows, shapes thinned to every
5th point. fixtures/siri_et_20261221.json.gz: messages of the evening peak of 2026-12-21, cut to those trips. Both
Rejseplanen, CC BY 4.0. Offline.
Run:  python tests/test_rejseplan.py
"""
import datetime as dt
import gzip
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "reference"))

import saw_livetrack.rejseplan as r  # noqa: E402
import shared_rejseplan as shared  # noqa: E402

FIX = os.path.join(ROOT, "tests", "fixtures")
ZIP = os.path.join(FIX, "rejseplan_cut_20261214.zip")
with gzip.open(os.path.join(FIX, "siri_et_20261221.json.gz"), "rt", encoding="utf-8") as _fh:
    MSGS = json.load(_fh)
MONDAY = dt.date(2026, 12, 21)
DIR = tempfile.mkdtemp()
CACHE = os.path.join(DIR, r.CACHE_NAME)
KEPT = r.build_cache(ZIP, CACHE, "Mon, 14 Dec 2026 13:32:00 GMT")


def tearDownModule():
    shutil.rmtree(DIR, ignore_errors=True)


def at(h, m, s=0, day=MONDAY):
    return r.service_base(day) + h * 3600 + m * 60 + s


def table(feed, day=MONDAY):
    return r.load_table(CACHE, feed, day)


def live(key, until=float("inf")):
    lt = r.LiveTimes()
    for t, body in MSGS[key]:
        if t <= until:
            lt.apply(r.parse_et(body.encode()), t)
    return lt


class Cache(unittest.TestCase):
    def test_only_trains_and_their_buses(self):
        # Not kept: Movia's bus of the same number as DSB's 10128, a tram, a city bus of NT's.
        self.assertEqual(KEPT, {"dsb": 2, "vores_tog": 4, "nordjyske": 1, "midtjyske": 1, "oresundstag": 2, "lokaltog": 1})
        dsb = table("dsb")["runs"].values()
        self.assertEqual({(x["number"], x["kind"]) for x in dsb}, {("859", r.TRAIN), ("10128", r.BUS)})

    def test_nothing_of_the_zip_is_left(self):
        self.assertEqual(os.listdir(DIR), [r.CACHE_NAME])

    def test_a_zip_with_no_danish_train_is_refused(self):
        p = os.path.join(DIR, "x.zip")
        with zipfile.ZipFile(p, "w") as z:
            for n in r.REQUIRED:
                z.writestr(n, "agency_id,agency_name\n1,X\n" if n == "agency.txt" else "route_id\n")
        try:
            with self.assertRaises(ValueError):
                r.build_cache(p, os.path.join(DIR, "y.sqlite"))
        finally:
            os.remove(p)
        self.assertFalse(os.path.exists(os.path.join(DIR, "y.sqlite")))

    def test_key_column_not_first(self):
        with zipfile.ZipFile(ZIP) as z, tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "z.zip")
            with zipfile.ZipFile(p, "w") as o:
                for n in z.namelist():
                    text = z.read(n).decode("utf-8-sig")
                    if n == "stop_times.txt":
                        text = "\r\n".join(",".join(x.split(",")[1:] + x.split(",")[:1]) for x in text.splitlines())
                    o.writestr(n, text)
            self.assertEqual(r.build_cache(p, os.path.join(d, "c.sqlite")), KEPT)

    def test_points_survive(self):
        self.assertEqual(r._decode(r._encode([(55.1, 9.5), (55.1, 9.5), (55.10002, 9.49999)])),
                         [[55.1, 9.5], [55.10002, 9.49999]])

    def test_station_names(self):
        for name, want in (("Odense St. (togbus)", "Odense"), ("København H", "København H"), ("Alken St.", "Alken"),
                           ("Victoria Street Station", "Victoria Street"), ("Svenstrup St. (Jylland)", "Svenstrup (Jylland)")):
            self.assertEqual(r.station_name(name), want)


class OneTrain(unittest.TestCase):
    """Vores Tog's 5607 is two trips in the timetable, Aarhus-Herning and Herning-Struer."""

    def test_split_train_is_one_run(self):
        t = table("vores_tog")
        runs = [t["runs"][i] for i in t["dates"]["2026-12-21"] if t["runs"][i]["number"] == "5607"]
        self.assertEqual(len(runs), 1)
        names = [r.station_name(t["names"][c[0]]) for c in runs[0]["calls"]]
        self.assertEqual((names[0], names[-1], names.count("Herning"), len(runs[0]["shapes"])), ("Aarhus H", "Struer", 1, 2))
        herning = runs[0]["calls"][names.index("Herning")]
        self.assertEqual(herning[1:], [8 * 3600 + 24 * 60, 8 * 3600 + 27 * 60])

    def test_one_marker_at_herning(self):
        ix = r.Index(table("vores_tog"))
        for m in (22, 24, 25, 26, 27, 29):
            out = [x.key for x in r.runs_now(ix, r.LiveTimes(), at(8, m))[0]]
            self.assertEqual(out.count("5607-21"), 1, m)

    def test_not_the_same_train(self):
        a, b = [["1", 0, 0], ["2", 600, 600]], [["2", 700, 700], ["3", 900, 900]]
        self.assertEqual(len(r.chain([("a", a), ("b", b)])), 1)
        self.assertEqual(len(r.chain([("a", a), ("b", [["9", 700, 700], ["3", 900, 900]])])), 2)
        late = [["2", 600 + r.CHAIN_GAP_S + 1, 600 + r.CHAIN_GAP_S + 1], ["3", 9000, 9000]]
        self.assertEqual(len(r.chain([("a", a), ("b", late)])), 2)


class Siri(unittest.TestCase):
    def test_reads_a_real_message(self):
        j = r.parse_et(MSGS["785"][0][1].encode())[0]
        self.assertEqual(j["date"], "2026-12-21")
        self.assertTrue(j["number"] and j["ref"] and j["t"] and j["calls"])
        self.assertFalse(any(k.startswith("actual") for _, b in MSGS["785"] for x in r.parse_et(b.encode())
                             for c in x["calls"] for k in c))

    def test_a_cancelled_call_is_said(self):
        j = next(x for x in r.parse_et(MSGS["785_cancelled"][0][1].encode()) if any(c.get("cancelled") for c in x["calls"]))
        self.assertEqual([c.get("cancelled") for c in j["calls"]].count(True), 6)

    def test_refuses_what_is_not_siri(self):
        for raw in (b"not xml", b"", b'<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>'):
            with self.assertRaises(ValueError):
                r.parse_et(raw)

    def test_newest_wins_in_any_order(self):
        def msg(t, dep):
            return [{"ref": "1", "date": "d", "t": t, "number": "9", "line": None, "cancelled": None,
                     "calls": [{"stop": "5", "aimed_departure": 100.0, "expected_departure": dep}]}]
        for order in ((1, 2), (2, 1)):
            lt = r.LiveTimes()
            for t in order:
                lt.apply(msg(t, 100.0 + t), 0)
            self.assertEqual(lt.journeys["d|1"]["calls"]["5|100"]["expected_departure"], 102.0)

    def test_a_partial_update_keeps_the_rest(self):
        lt = r.LiveTimes()
        for t, stop in ((1, "5"), (2, "6")):
            lt.apply([{"ref": "1", "date": "d", "t": t, "number": "9", "line": None, "cancelled": None,
                       "calls": [{"stop": stop, "aimed_departure": 100.0, "expected_departure": 160.0}]}], 0)
        self.assertEqual(len(lt.journeys["d|1"]["calls"]), 2)

    def test_survives_a_restart(self):
        lt = live("789")
        now = max(j["t"] for j in lt.journeys.values())
        back = r.LiveTimes()
        self.assertEqual(back.load(json.loads(json.dumps(lt.dump())), now), len(lt.journeys))
        self.assertEqual(back.journeys, lt.journeys)
        self.assertEqual(r.LiveTimes().load(lt.dump(), now + r.FORGET_S + 1), 0)
        self.assertEqual(r.LiveTimes().load({"v": 99, "journeys": lt.journeys}, now), 0)
        self.assertEqual(r.LiveTimes().load("junk", now), 0)


class Join(unittest.TestCase):
    def test_every_journey_joins(self):
        for key, feed in (("785", "dsb"), ("789", "vores_tog"), ("787", "nordjyske"), ("799", "lokaltog")):
            ix, lt = r.Index(table(feed)), live(key)
            self.assertTrue(lt.journeys, key)
            self.assertEqual([k for k, j in lt.journeys.items() if ix.match(k, j) is None], [], key)

    def test_lokaltog_joins_by_time_not_number(self):
        ix, lt = r.Index(table("lokaltog")), live("799")
        (key, j), = lt.journeys.items()
        self.assertNotIn(r.norm(j["number"]), ix.numbers)
        self.assertEqual(ix.table["runs"][ix.match(key, j)[1]]["number"], "2269")

    def test_a_number_alone_is_not_a_match(self):
        ix = r.Index(table("dsb"))
        j = {"number": "859", "calls": {"x": {"stop": "8600626", "aimed_departure": at(3, 0)}}}
        self.assertIsNone(ix.match("k", j))

    def test_a_platform_stands_for_its_station(self):
        ix = r.Index(table("dsb"))
        self.assertEqual(ix._stop("860062605"), "8600626")
        self.assertEqual(ix._stop("999999999"), "999999999")

    def test_a_city_bus_is_not_kept(self):
        ix, lt = r.Index(table("nordjyske")), live("787_bus")
        self.assertTrue(lt.journeys)
        _, skipped = r.runs_now(ix, lt, at(17, 0))
        self.assertEqual((lt.journeys, list(skipped)), ({}, ["not_a_train"]))


class Placing(unittest.TestCase):
    def test_on_the_timetable_with_no_live_times(self):
        ix = r.Index(table("midtjyske"))
        run = ix.table["runs"][ix.table["dates"]["2026-12-21"][0]]
        first = run["calls"][0][2]
        now = r.service_base(MONDAY) + first
        self.assertEqual(r.runs_now(ix, r.LiveTimes(), now - r.PRE_DEPARTURE_S - 1)[0], [])
        (x,), _ = r.runs_now(ix, r.LiveTimes(), now - 60)
        self.assertEqual((x.state, x.index, x.live), ("standing", 0, False))
        (x,), _ = r.runs_now(ix, r.LiveTimes(), now + 60)
        self.assertEqual((x.state, x.index), ("running", 0))

    def test_corrected_by_the_live_times(self):
        ix = r.Index(table("vores_tog"))
        now = at(17, 4)
        by = {x.key: x for x in r.runs_now(ix, live("789", now), now)[0]}
        plain = {x.key: x for x in r.runs_now(ix, r.LiveTimes(), now)[0]}
        x = by["5365-21"]
        self.assertTrue(x.live)
        # 34 minutes late: past Viby Jylland, where the timetable has it beyond Silkeborg's approach.
        names = ix.table["names"]
        self.assertEqual(names[x.times[x.index][0]["stop"]], "Viby Jylland St.")
        self.assertGreater(plain["5365-21"].index, x.index + 2)

    def test_a_late_train_outlives_its_timetable(self):
        t = table("dsb")
        ix = r.Index(t)
        rid = next(i for i in t["dates"]["2026-12-21"] if t["runs"][i]["number"] == "859")
        run = t["runs"][rid]
        stop, arr, _ = run["calls"][-1]
        end = r.service_base(MONDAY) + arr
        lt = r.LiveTimes()
        lt.apply([{"ref": "859", "date": "2026-12-21", "t": end, "number": "859", "line": "ICL 859", "cancelled": None,
                   "calls": [{"stop": stop, "aimed_arrival": end, "expected_arrival": end + 3600}]}], end)
        self.assertEqual([x.key for x in r.runs_now(ix, lt, end + 1800)[0]], ["859-21"])
        self.assertEqual(r.runs_now(ix, r.LiveTimes(), end + 1800)[0], [])
        self.assertEqual([x.key for x in r.runs_now(ix, r.LiveTimes(), end + 1800, carried={"859": 3600.0})[0]], ["859-21"])

    def _cancel(self, journey=None, calls=()):
        t = table("dsb")
        ix = r.Index(t)
        run = t["runs"][next(i for i in t["dates"]["2026-12-21"] if t["runs"][i]["number"] == "859")]
        base = r.service_base(MONDAY)
        said = [{"stop": s, "aimed_departure": base + (d if d is not None else a), "aimed_arrival": base + (a if a is not None else d),
                 **({"cancelled": True} if k in calls else {})} for k, (s, a, d) in enumerate(run["calls"])]
        lt = r.LiveTimes()
        lt.apply([{"ref": "859", "date": "2026-12-21", "t": 1.0, "number": "859", "line": None, "cancelled": journey,
                   "calls": said}], 1.0)
        return ix, lt, run, base

    def test_a_cancelled_train_is_not_drawn(self):
        ix, lt, run, base = self._cancel(journey=True)
        out, skipped = r.runs_now(ix, lt, base + run["calls"][2][2] + 30)
        self.assertEqual((out, skipped), ([], {"cancelled": 1}))

    def test_a_train_cut_short_ends_there(self):
        n = 3
        ix, lt, run, base = self._cancel(calls=set(range(n, 99)))
        (x,), _ = r.runs_now(ix, lt, base + run["calls"][n - 1][1] + 30)
        self.assertEqual((x.state, len(x.times)), ("standing", n))

    def test_past_midnight(self):
        # The day in the identity is the day the train leaves, whatever its service date.
        t = table("dsb")
        rid = next(i for i in t["dates"]["2026-12-21"] if t["runs"][i]["number"] == "859")
        run = {**t["runs"][rid], "calls": [[s, a and a + 86400, d and d + 86400] for s, a, d in t["runs"][rid]["calls"]]}
        ix = r.Index({**t, "runs": {rid: run}, "dates": {"2026-12-21": [rid]}})
        out = r.runs_now(ix, r.LiveTimes(), r.service_base(MONDAY) + run["calls"][0][2] + 60)[0]
        self.assertEqual([x.key for x in out], ["859-22"])

    def test_no_timetable(self):
        self.assertEqual(r.runs_now(r.Index({}), r.LiveTimes(), 0)[1], {"no_timetable": 1})


class Feed(unittest.TestCase):
    """LiveFeed: from the reader's messages to the poll, and across a restart."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.msgs = [m[1].encode() for m in MSGS["789"]]
        self.now = float(MSGS["789"][-1][0])

    def feed(self):
        return r.LiveFeed("789", self.dir)

    def path(self):
        return os.path.join(self.dir, "saw_rejseplan_live_789.json")

    def test_the_inbox_is_emptied_into_the_times(self):
        f = self.feed()
        f.inbox.extend(self.msgs)
        want = r.LiveTimes()
        for m in self.msgs:
            want.apply(r.parse_et(m), self.now)
        self.assertEqual(f.take(self.now).journeys, want.journeys)
        self.assertEqual((len(f.inbox), f.bad), (0, 0))

    def test_a_bad_message_is_counted_and_the_rest_read(self):
        f = self.feed()
        f.inbox.extend([b"not xml", b"<!DOCTYPE x><Siri/>", self.msgs[0]])
        self.assertTrue(f.take(self.now).journeys)
        self.assertEqual(f.bad, 2)

    def test_what_was_received_survives_a_restart(self):
        f = self.feed()
        f.inbox.extend(self.msgs[:-1])
        f.take(self.now)
        self.assertFalse(os.path.exists(self.path()))       # not at every poll
        f.inbox.append(self.msgs[-1])
        f.save(self.now)                                    # takes what was still waiting
        self.assertEqual(os.listdir(self.dir), ["saw_rejseplan_live_789.json"])
        with open(self.path(), encoding="utf-8") as fh:
            self.assertEqual(sorted(json.load(fh)), ["journeys", "v"])      # Intercity Rail 0.1.9's format
        self.assertEqual(self.feed().take(self.now + 60).journeys, f.times.journeys)

    def test_written_while_it_changes_and_not_otherwise(self):
        f = self.feed()
        f.take(self.now)
        f.inbox.append(self.msgs[0])
        f.take(self.now + r.SAVE_S - 1)
        self.assertFalse(os.path.exists(self.path()))
        f.take(self.now + r.SAVE_S)
        self.assertTrue(os.path.exists(self.path()))
        os.remove(self.path())
        f.take(self.now + 3 * r.SAVE_S)
        f.save(self.now + 3 * r.SAVE_S)
        self.assertFalse(os.path.exists(self.path()))       # nothing new to write

    def test_a_damaged_file_and_a_missing_folder_cost_nothing_else(self):
        with open(self.path(), "w", encoding="utf-8") as fh:
            fh.write("{")
        f = self.feed()
        f.inbox.append(self.msgs[0])
        self.assertTrue(f.take(self.now).journeys)
        for where in (os.path.join(self.dir, "gone"), None):
            f = r.LiveFeed("789", where)
            f.inbox.append(self.msgs[0])
            f.save(self.now)
            self.assertTrue(f.times.journeys)

    def test_a_save_waits_for_the_poll(self):
        f = self.feed()
        f.inbox.extend(self.msgs)
        with f._lock:
            t = threading.Thread(target=f.save, args=(self.now,))
            t.start()
            t.join(0.05)
            self.assertTrue(t.is_alive())
        t.join(5)
        self.assertTrue(os.path.exists(self.path()))


class Client(unittest.TestCase):
    """One cache on disk; the download never kept."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.now, self.stamp, self.asked, self.fail = 1_797_800_000.0, "v1", [], None

    def opener(self, req, timeout):
        self.asked.append(req.get_method())
        if self.fail:
            raise self.fail
        with open(ZIP, "rb") as fh:
            body = io.BytesIO(fh.read())
        body.headers = {"Last-Modified": self.stamp}
        return body

    def client(self):
        return r.RejseplanClient(self.dir, opener=self.opener, clock=lambda: self.now, background=False)

    def test_fetch_check_and_refresh(self):
        c = self.client()
        self.assertIsNone(c.version())
        self.assertTrue(c.path())
        self.assertEqual((self.asked, c.version(), os.listdir(self.dir)), (["HEAD", "GET"], "v1", [r.CACHE_NAME]))
        c.path()
        self.assertEqual(len(self.asked), 2)
        self.now += r.STATIC_TTL_S + 1
        c.path()
        self.assertEqual(self.asked[2:], ["HEAD"])          # nothing new: not downloaded again
        self.now += r.STATIC_TTL_S + 1
        self.stamp = "v2"
        c.path()
        self.assertEqual((self.asked[3:], c.version()), (["HEAD", "GET"], "v2"))

    def test_the_cache_is_found_after_a_restart(self):
        self.client().path()
        os.utime(os.path.join(self.dir, r.CACHE_NAME), (self.now, self.now))
        asked = len(self.asked)
        c = self.client()
        self.assertTrue(c.path())
        self.assertEqual((c.version(), len(self.asked)), ("v1", asked))

    def test_a_failure_keeps_the_last_one_and_waits(self):
        c = self.client()
        c.path()
        self.now += r.STATIC_TTL_S + 1
        self.fail = urllib.error.HTTPError(r.GTFS_URL, 503, "x", {}, None)
        self.assertTrue(c.path())
        self.assertIn("503", c.last_error)
        asked = len(self.asked)
        c.path()
        self.assertEqual(len(self.asked), asked)
        self.now += r.STATIC_RETRY_S + 1
        self.fail = None
        c.path()
        self.assertIsNone(c.last_error)

    def test_one_client_for_everyone(self):
        hass = types.SimpleNamespace(data={}, config=types.SimpleNamespace(path=lambda *a: self.dir))
        a, b = shared.get_shared_rejseplan_client(hass), shared.get_shared_rejseplan_client(hass)
        self.assertIs(a, b)
        shared.release_shared_rejseplan_client(hass, a)
        self.assertIn(r.SHARED_KEY, hass.data)
        shared.release_shared_rejseplan_client(hass, b)
        self.assertNotIn(r.SHARED_KEY, hass.data)

    def test_a_foreign_entry_is_left_alone(self):
        foreign = {"contract_version": 99}
        hass = types.SimpleNamespace(data={r.SHARED_KEY: foreign}, config=types.SimpleNamespace(path=lambda *a: self.dir))
        with self.assertLogs(shared._LOGGER, "WARNING"):
            c = shared.get_shared_rejseplan_client(hass)
        shared.release_shared_rejseplan_client(hass, c)
        self.assertIs(hass.data[r.SHARED_KEY], foreign)


if __name__ == "__main__":
    unittest.main()
