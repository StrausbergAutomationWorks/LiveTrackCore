"""Tests for saw_livetrack.vline's timetable fallback and dead-feed rule (0.2.57, backlog 418). The thresholds are measured
on capture round 1 (bin\\vlfb_measure.txt); DeadAnswers is the outage of 30 December 2026 itself.
Run: python -m unittest tests.test_vline_fallback
"""

import datetime as dt
import os
import sys
import unittest
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from google.transit import gtfs_realtime_pb2 as pb  # noqa: E402

from saw_livetrack import vline as V  # noqa: E402
from saw_livetrack.gtfs import Fleet, Obs  # noqa: E402
from saw_livetrack.transport_vic import COMMUTER, INTERCITY, newest_fix  # noqa: E402

MEL = ZoneInfo("Australia/Melbourne")
DAY = "20261230"
ORIGIN = dt.datetime(2026, 12, 30, 12, tzinfo=MEL).timestamp() - 43200.0
T = lambda h, m=0, s=0: ORIGIN + h * 3600 + m * 60 + s  # noqa: E731


def trip_rows(hour, minute=0):
    """Four stops, an hour and a half: leaves h:mm, +30 (stands 2), +60, +90."""
    t = hour * 3600 + minute * 60
    return [(1, "A", t, t), (2, "B", t + 1800, t + 1920), (3, "C", t + 3600, t + 3600), (4, "D", t + 5400, t + 5400)]


class TT:
    def __init__(self, tables, days=(DAY,)):
        self.tables, self.days, self.token, self.reads = dict(tables), set(days), object(), 0

    def __contains__(self, trip):
        return trip in self.tables

    def twin_candidates(self):
        self.reads += 1
        return list(self.tables)

    def runs_on(self, trip, start):
        return start in self.days

    def stop_rows(self, trip):
        return self.tables.get(trip, [])


# Four commuter trains and one long-distance train out at 13:00.
GEL = {"01-GEL--5-T0-88%02d" % (10 + i): trip_rows(12, 10 * i) for i in range(4)}
ABY = {"01-ABY--5-T0-8605": trip_rows(12)}
BOTH = TT({**GEL, **ABY})


def feed(*rows, kind="vehicle"):
    f = pb.FeedMessage()
    f.header.gtfs_realtime_version = "2.0"
    for i, r in enumerate(rows):
        e = f.entity.add()
        e.id = str(i)
        if kind == "vehicle":
            trip, lat, when = r
            e.vehicle.trip.trip_id, e.vehicle.trip.start_date = trip, DAY
            e.vehicle.trip.route_id = "aus:vic:vic-01-GEL:"
            e.vehicle.position.latitude, e.vehicle.position.longitude = lat, 144.5
            e.vehicle.timestamp = int(when)
        else:
            trip, stops, rel = r
            e.trip_update.trip.trip_id, e.trip_update.trip.start_date = trip, DAY
            if rel is not None:
                e.trip_update.trip.schedule_relationship = rel
            for seq, delay, how in stops:
                s = e.trip_update.stop_time_update.add()
                s.stop_sequence = seq
                if how:
                    s.schedule_relationship = how
                else:
                    s.arrival.delay = delay
    return f


def tu(*rows):
    return feed(*rows, kind="update")


class Harness:
    """A consumer's poll: the live rules, then the fallback."""

    def __init__(self, consumer=COMMUTER, table=BOTH):
        self.live, self.fall, self.table = V.VLineRuns(), V.TimetableFallback(consumer), table

    def poll(self, now, positions=None, updates=None):
        if positions is None:
            return self.fall.step(None, None, None, now, self.table)
        reports, _ = self.live.update(positions, updates, now, self.table, newest_fix(positions))
        return self.fall.step(reports, updates, newest_fix(positions)[0], now, self.table)

    def die(self, now, updates=None):
        """An old fix in the feed and nothing else: dead on this poll."""
        return self.poll(now, feed(("01-GEL--4-T0-8821", -38.2, now - 38000)), updates if updates is not None else tu())


class Constants(unittest.TestCase):
    def test_measured_values(self):
        self.assertEqual((V.DEAD_FEED_S, V.DEAD_FEED_TRAINS, V.EXPECTED_AFTER_S, V.EXPECTED_BEFORE_S, V.LIVE_AGAIN_POLLS,
                          V.AFTER_FEED_S), (1200.0, 3, 600.0, 300.0, 2, 600.0))
        self.assertEqual((V.THIN_SHARE, V.THIN_OVER_SHARE, V.THIN_FEED_S, V.THIN_FIX_S), (1 / 3, 0.5, 600.0, 300.0))


class Watch(unittest.TestCase):
    def test_not_before_twenty_minutes(self):
        w = V.FeedWatch()
        self.assertIsNone(w.step(0.0, 9, 1200.0))
        self.assertEqual(w.step(0.0, 9, 1201.0), "dead")
        self.assertIsNone(w.step(0.0, 9, 1230.0))      # said once
        self.assertTrue(w.dead)

    def test_not_with_two_trains(self):
        w = V.FeedWatch()
        self.assertIsNone(w.step(0.0, 2, 9000.0))
        self.assertEqual(w.step(0.0, 3, 9030.0), "dead")

    def test_an_empty_feed_after_a_restart_waits_twenty_minutes(self):
        w = V.FeedWatch()
        self.assertIsNone(w.step(None, 9, 5000.0))
        self.assertIsNone(w.step(None, 9, 6200.0))
        self.assertEqual(w.step(None, 9, 6201.0), "dead")

    def test_a_failed_read_runs_on_the_last_fix(self):
        w = V.FeedWatch()
        w.step(1000.0, 9, 1010.0)
        self.assertIsNone(w.step(None, 9, 2200.0))
        self.assertEqual(w.step(None, 9, 2201.0), "dead")

    def test_back_needs_two_polls_running(self):
        w = V.FeedWatch()
        w.step(0.0, 9, 1201.0)
        self.assertIsNone(w.step(1990.0, 9, 2000.0))
        self.assertIsNone(w.step(None, 9, 2030.0))     # a miss starts it again
        self.assertIsNone(w.step(2050.0, 9, 2060.0))
        self.assertEqual(w.step(2080.0, 9, 2090.0), "back")
        self.assertFalse(w.dead)

    def test_an_old_fix_is_not_back(self):
        w = V.FeedWatch()
        w.step(0.0, 9, 1201.0)
        for now in (2000.0, 2030.0, 2060.0):
            self.assertIsNone(w.step(now - 181.0, 9, now))
        self.assertTrue(w.dead)

    def test_dead_stays_dead_when_the_last_trains_get_in(self):
        w = V.FeedWatch()
        w.step(0.0, 3, 1201.0)
        self.assertIsNone(w.step(0.0, 0, 50000.0))
        self.assertTrue(w.dead)


class Placing(unittest.TestCase):
    def test_every_commuter_train_and_no_long_one(self):
        d = Harness().die(T(13))
        self.assertEqual((d.event, d.dead, d.reports), ("dead", True, []))
        self.assertEqual(sorted(s.key for s in d.scheduled), ["8810-30", "8811-30", "8812-30", "8813-30"])
        self.assertEqual({s.code for s in d.scheduled}, {"GEL"})

    def test_the_long_consumer_never_draws_geelong(self):
        long = TT({**GEL, **{"01-ABY--5-T0-86%02d" % i: trip_rows(12, i) for i in range(3)}})
        d = Harness(INTERCITY, long).die(T(13))
        self.assertEqual({s.code for s in d.scheduled}, {"ABY"})

    def test_between_and_at_stops(self):
        by = {s.key: s for s in Harness().die(T(12, 31)).scheduled}
        self.assertEqual((by["8810-30"].state, by["8810-30"].index), ("standing", 1))      # at B 12:30 to 12:32
        self.assertEqual((by["8811-30"].state, by["8811-30"].index), ("running", 0))       # 12:10 to 12:40
        self.assertEqual((by["8813-30"].state, by["8813-30"].index), ("running", 0))
        self.assertEqual([t[1] for t in by["8811-30"].times][:2], [T(12, 10), T(12, 40)])

    def test_the_window(self):
        table = TT({**GEL, "01-GEL--5-T0-8899": trip_rows(13, 6)})
        h = Harness(table=table)
        self.assertNotIn("8899-30", {s.key for s in h.die(T(13)).scheduled})
        self.assertIn("8899-30", {s.key for s in h.die(T(13, 1)).scheduled})               # five minutes before
        self.assertIn("8810-30", {s.key for s in h.die(T(13, 32)).scheduled})              # two minutes after 13:30
        self.assertNotIn("8810-30", {s.key for s in h.die(T(13, 32, 1)).scheduled})

    def test_a_trip_past_midnight_keeps_its_own_day(self):
        table = TT({"01-GEL--5-T0-88%02d" % i: trip_rows(24, i) for i in range(4)})
        d = Harness(table=table).die(T(24, 45))
        self.assertEqual(sorted(s.key for s in d.scheduled)[0], "8800-30")

    def test_the_day_is_read_once(self):
        table = TT(GEL)
        h = Harness(table=table)
        for m in range(5):
            h.die(T(13, m))
        self.assertEqual(table.reads, 2)               # yesterday's and today's

    def test_no_timetable_is_never_dead(self):
        d = Harness(table=TT({})).die(T(13))
        self.assertEqual((d.event, d.dead, d.scheduled), (None, False, []))


class Lag(unittest.TestCase):
    TRIP = "01-GEL--5-T0-8810"

    def late(self):
        h = Harness()
        h.poll(T(12, 20), feed((self.TRIP, -38.0, T(12, 20))), tu((self.TRIP, [(2, 600, 0)], None)))
        return h

    def test_the_last_known_lag_places_it_and_is_not_said(self):
        by = {s.key: s for s in self.late().die(T(12, 50)).scheduled}
        s = by["8810-30"]
        self.assertEqual([t[1] for t in s.times], [T(12, 10), T(12, 40), T(13, 10), T(13, 40)])
        self.assertIsNone(s.delay)
        self.assertEqual(by["8811-30"].times[0][1], T(12, 10))       # a train never seen: its aimed times

    def test_it_is_drawn_until_its_late_arrival(self):
        h = self.late()
        h.die(T(12, 50))
        self.assertIn("8810-30", {s.key for s in h.die(T(13, 41)).scheduled})
        self.assertNotIn("8810-30", {s.key for s in h.die(T(13, 43)).scheduled})

    def test_live_updates_give_the_delay(self):
        u = tu((self.TRIP, [(3, 300, 0), (4, 240, 0)], None))
        s = {x.key: x for x in Harness().die(T(12, 50), u).scheduled}["8810-30"]
        self.assertEqual(s.delay, 300)
        self.assertEqual([t[1] for t in s.times], [T(12, 5), T(12, 35), T(13, 5), T(13, 34)])

    def test_a_cancelled_train_is_not_drawn(self):
        h = Harness()
        d = h.die(T(13), tu((self.TRIP, [], V.CANCELED)))
        self.assertNotIn("8810-30", {s.key for s in d.scheduled})
        self.assertEqual(h.fall.skipped, {"cancelled": 1})

    def test_a_skipped_stop_is_not_a_call(self):
        d = Harness().die(T(12, 50), tu((self.TRIP, [(3, None, 1), (4, 0, 0)], None)))
        s = {x.key: x for x in d.scheduled}["8810-30"]
        self.assertEqual([t[0]["stop"] for t in s.times], ["A", "B", "D"])

    def test_times_never_run_backwards(self):
        rows = [(1, "A", 0.0, 0.0), (2, "B", 600.0, 600.0), (3, "C", 900.0, 900.0)]
        times = V.lagged_times(rows, V.stop_lags(rows, {2: 600, 3: 0}))
        self.assertEqual([t[1] for t in times], [600.0, 1200.0, 1200.0])


class Handover(unittest.TestCase):
    TRIP = "01-GEL--5-T0-8810"

    def fresh(self, h, now, trip=None):
        return h.poll(now, feed((trip or self.TRIP, -38.0, now - 20)), tu())

    def test_a_live_row_takes_over_at_once(self):
        h = Harness()
        h.die(T(13))
        d = self.fresh(h, T(13, 1))
        self.assertTrue(d.dead)
        self.assertEqual([r.key for r in d.reports], ["8810-30"])
        self.assertNotIn("8810-30", {s.key for s in d.scheduled})
        self.assertEqual(d.switched, {"8810-30"})
        d = self.fresh(h, T(13, 1, 30))
        self.assertEqual((d.event, d.dead, d.switched), ("back", False, frozenset()))

    def test_no_train_is_ever_drawn_twice(self):
        h = Harness()
        h.die(T(13))
        for s in range(0, 900, 30):
            d = self.fresh(h, T(13, 1, s))
            keys = [r.key for r in d.reports] + [x.key for x in d.scheduled]
            self.assertEqual(len(keys), len(set(keys)))

    def test_the_rest_stay_ten_minutes(self):
        h = Harness()
        h.die(T(12, 50))
        two = lambda now: h.poll(now, feed(*[("01-GEL--5-T0-88%d" % n, -38.0, now - 20) for n in (10, 12)]), tu())  # noqa: E731
        two(T(12, 51))
        two(T(12, 51, 30))
        self.assertIn("8811-30", {s.key for s in two(T(13, 1, 30)).scheduled})
        self.assertEqual(two(T(13, 1, 31)).scheduled, [])

    def test_back_with_too_few_trains_the_rest_stay(self):
        h = Harness()
        h.die(T(12, 50))
        events = [self.fresh(h, T(12, 51, s)) for s in range(0, 1200, 30)]
        self.assertEqual([d.event for d in events if d.event], ["back", "thin"])
        for d in events:
            self.assertEqual((len(d.reports), len(d.scheduled)), (1, 3))

    def test_a_train_that_was_live_again_is_not_the_timetables_again(self):
        h = Harness()
        h.die(T(12, 50))
        self.fresh(h, T(12, 51))
        self.fresh(h, T(12, 51, 30))
        h.live.runs.clear()                             # its row and its run gone
        d = self.fresh(h, T(12, 52), "01-GEL--5-T0-8811")
        self.assertNotIn("8810-30", {s.key for s in d.scheduled})

    def test_a_second_outage_starts_again(self):
        # Live after the first outage says nothing about the second: 8810 waits on the timetable for its own row.
        h = Harness()
        h.die(T(12, 30))
        self.fresh(h, T(12, 31))
        self.assertEqual(self.fresh(h, T(12, 31, 30)).event, "back")
        h.live.runs.clear()
        self.assertEqual(self.die_again(h, T(12, 52)).event, "dead")
        self.fresh(h, T(12, 53), "01-GEL--5-T0-8811")
        d = self.fresh(h, T(12, 53, 30), "01-GEL--5-T0-8811")
        self.assertEqual(d.event, "back")
        self.assertIn("8810-30", {s.key for s in d.scheduled})

    def die_again(self, h, now):
        return h.poll(now, feed(("01-GEL--4-T0-8821", -38.2, now - 38000)), tu())

    def test_going_dead_switches_a_train_still_on_the_map(self):
        h = Harness()
        # One row only, so the frozen-feed rule is not what holds it.
        h.poll(T(12, 20), feed((self.TRIP, -38.0, T(12, 20))), tu())
        d = h.poll(T(12, 41), feed((self.TRIP, -38.0, T(12, 20))), tu())
        self.assertEqual((d.event, d.reports), ("dead", []))
        self.assertEqual(d.switched, {"8810-30"})

    def test_a_failed_read_before_the_feed_is_dead_draws_nothing_and_forgets_nothing(self):
        h = Harness()
        h.poll(T(12, 40), feed((self.TRIP, -38.0, T(12, 40))), tu())
        d = h.poll(T(12, 50))
        self.assertEqual((d.reports, d.scheduled, d.dead), ([], [], False))
        d = h.poll(T(13, 0, 1))
        self.assertEqual((d.event, len(d.scheduled), d.switched), ("dead", 4, {"8810-30"}))


class ThinWatch(unittest.TestCase):
    def go(self, w, *polls):
        return [w.step(now, 9, now, seen) for now, seen in polls]

    def test_under_a_third_for_ten_minutes(self):
        w = V.FeedWatch()
        self.assertEqual(self.go(w, (0.0, (10, 3)), (599.0, (10, 3)), (600.0, (10, 3)), (630.0, (10, 3))),
                         [None, None, "thin", None])
        self.assertEqual((w.thin, w.dead), (True, False))

    def test_a_third_is_enough(self):
        self.assertEqual(self.go(V.FeedWatch(), (0.0, (9, 3)), (900.0, (9, 3))), [None, None])

    def test_one_good_poll_starts_the_clock_again(self):
        self.assertEqual(self.go(V.FeedWatch(), (0.0, (9, 1)), (590.0, (9, 9)), (620.0, (9, 1)), (1219.0, (9, 1)),
                                 (1220.0, (9, 1))), [None, None, None, None, "thin"])

    def test_not_with_two_trains(self):
        self.assertEqual(self.go(V.FeedWatch(), (0.0, (2, 0)), (900.0, (2, 0))), [None, None])
        self.assertEqual(self.go(V.FeedWatch(), (0.0, (3, 0)), (900.0, (3, 0))), [None, "thin"])

    def test_a_failed_read_says_nothing(self):
        w = V.FeedWatch()
        self.assertEqual(self.go(w, (0.0, (9, 1)), (700.0, None), (730.0, (9, 1))), [None, None, "thin"])
        self.assertEqual(self.go(w, (760.0, None)), [None])
        self.assertTrue(w.thin)

    def test_over_at_half_on_two_polls(self):
        w = V.FeedWatch()
        self.go(w, (0.0, (9, 1)), (600.0, (9, 1)))
        self.assertEqual(self.go(w, (630.0, (10, 4)), (660.0, (10, 5)), (690.0, (10, 4)), (720.0, (10, 5)), (750.0, (10, 5))),
                         [None, None, None, None, "back"])
        self.assertEqual((w.thin, w.back_at), (False, 750.0))

    def test_it_stays_while_too_few_trains_are_out_to_judge(self):
        w = V.FeedWatch()
        self.go(w, (0.0, (9, 1)), (600.0, (9, 1)))
        self.assertEqual(self.go(w, (630.0, (0, 0)), (660.0, (2, 2)), (690.0, (1, 1))), [None] * 3)
        self.assertTrue(w.thin)

    def test_the_clock_starts_as_a_dead_feed_comes_back(self):
        # No poll between the ten minutes the rest stay drawn (AFTER_FEED_S) and the feed being thin.
        w = V.FeedWatch()
        w.step(0.0, 9, 1201.0, (9, 0))
        w.step(1990.0, 9, 2000.0, (9, 1))
        self.assertEqual(w.step(2020.0, 9, 2030.0, (9, 1)), "back")
        self.assertEqual(w.step(2600.0, 9, 2030.0 + V.AFTER_FEED_S, (9, 1)), "thin")

    def test_then_dead(self):
        w = V.FeedWatch()
        self.go(w, (0.0, (9, 1)), (600.0, (9, 1)))
        self.assertEqual(w.step(600.0, 9, 1801.0, (9, 0)), "dead")
        self.assertEqual((w.thin, w.dead), (False, True))


class Thin(unittest.TestCase):
    """1 January 2027: a fresh feed with a few trains, and trip updates that list them all without a delay."""

    ONE = "01-GEL--5-T0-8810"
    ALL = tuple(sorted(GEL))

    def poll(self, h, now, live=(ONE,), cancelled=(), delays=None):
        rows = [(t, [(3, (delays or {}).get(t, 0), 0)], V.CANCELED if t in cancelled else None) for t in self.ALL]
        return h.poll(now, feed(*[(t, -38.0, now - 60) for t in live]), tu(*rows))

    def thin(self, **kw):
        h = Harness()
        for s in range(0, 601, 30):
            d = self.poll(h, T(12, 45, s), **kw)
        return h, d

    def test_only_the_missing_ones_are_the_timetables(self):
        h, d = self.thin()
        self.assertEqual((d.event, d.thin, d.dead), ("thin", True, False))
        self.assertEqual([r.key for r in d.reports], ["8810-30"])
        self.assertEqual(sorted(s.key for s in d.scheduled), ["8811-30", "8812-30", "8813-30"])
        self.assertEqual(h.fall.seen, (4, 1))
        self.assertEqual(h.fall.stats()["feed_thin"], True)

    def test_an_update_without_a_delay_says_none(self):
        _, d = self.thin()
        self.assertEqual({s.delay for s in d.scheduled}, {None})

    def test_an_update_with_one_says_it(self):
        _, d = self.thin(delays={self.ALL[1]: 420})
        self.assertEqual({s.key: s.delay for s in d.scheduled}, {"8811-30": 420, "8812-30": None, "8813-30": None})

    def test_cancelled_trains_are_not_missing(self):
        # One of the two that run is live: half.
        h, d = self.thin(cancelled=self.ALL[2:])
        self.assertEqual((d.event, d.thin, d.scheduled, h.fall.seen), (None, False, [], (2, 1)))

    def test_a_cancelled_train_is_not_drawn(self):
        _, d = self.thin(cancelled=self.ALL[3:], live=())
        self.assertEqual(sorted(s.key for s in d.scheduled), ["8810-30", "8811-30", "8812-30"])

    def test_yesterdays_trains_do_not_count(self):
        # After 00:15 the trains still running from the day before have left the feed, every night.
        table = TT({"01-GEL--5-T0-88%d" % (10 + i): trip_rows(24, i) for i in range(6)})
        h = Harness(table=table)
        for s in range(0, 1200, 30):
            d = h.poll(T(24, 30, s), feed(("01-GEL--5-T0-8999", -38.0, T(24, 30, s) - 30)), tu())
        self.assertEqual((h.fall.seen, d.thin, d.scheduled), ((0, 0), False, []))

    def test_a_fix_up_to_five_minutes_old_is_live(self):
        h, _ = self.thin()
        d = h.poll(T(12, 59), feed((self.ONE, -38.0, T(12, 59) - 299)), tu())
        self.assertEqual(([r.key for r in d.reports], h.fall.seen), (["8810-30"], (4, 1)))
        h, _ = self.thin()
        d = h.poll(T(13, 0), feed((self.ONE, -38.0, T(13, 0) - 301)), tu())
        self.assertEqual(([r.key for r in d.reports], len(d.scheduled), h.fall.seen), ([], 4, (4, 0)))

    def test_a_train_that_gets_its_place_back_and_loses_it(self):
        h, _ = self.thin()
        d = self.poll(h, T(12, 56), live=())                  # its run is held: its fix is two minutes old
        self.assertEqual([r.key for r in d.reports], ["8810-30"])
        d = self.poll(h, T(13, 1), live=())
        self.assertEqual((d.reports, d.switched, len(d.scheduled)), ([], {"8810-30"}, 4))
        d = self.poll(h, T(13, 1, 30))
        self.assertEqual(([r.key for r in d.reports], d.switched), (["8810-30"], {"8810-30"}))

    def test_a_train_that_was_live_is_not_drawn_again_once_in(self):
        h, _ = self.thin()                                    # 8810 is at D at 13:30
        for m in range(56, 91):
            d = self.poll(h, T(12, m))
        h.live.runs.clear()
        d = self.poll(h, T(13, 31), live=())
        self.assertNotIn("8810-30", [s.key for s in d.scheduled])
        d = self.poll(h, T(13, 41), live=())                  # 8811 was never live: it stands at D for two minutes
        self.assertIn("8811-30", [s.key for s in d.scheduled])

    def test_back(self):
        h, _ = self.thin()
        self.poll(h, T(12, 56), live=self.ALL[:3])
        d = self.poll(h, T(12, 56, 30), live=self.ALL[:3])
        self.assertEqual((d.event, d.thin, [s.key for s in d.scheduled]), ("back", False, ["8813-30"]))
        self.assertEqual(self.poll(h, T(13, 6, 31), live=self.ALL[:3]).scheduled, [])

    def test_a_failed_read_draws_nothing_and_changes_nothing(self):
        h, _ = self.thin()
        d = h.poll(T(12, 56))
        self.assertEqual((d.reports, d.scheduled, d.dead, d.thin, d.event), ([], [], False, True, None))
        self.assertEqual(self.poll(h, T(12, 56, 30)).switched, frozenset())

    def test_it_is_never_thin_on_a_failed_read(self):
        h = Harness()
        for s in range(0, 600, 30):
            self.poll(h, T(12, 45, s))
        self.assertEqual(h.poll(T(12, 55, 5)).event, None)
        self.assertEqual(self.poll(h, T(12, 55, 30)).event, "thin")


class FleetRestart(unittest.TestCase):
    """gtfs.Fleet.restart: a train that changes source starts a new track and keeps its marker."""

    def obs(self, lat, when):
        return Obs(vehicle_id="8810-30", lat=lat, lon=144.5, observed_at=dt.datetime.fromtimestamp(when, dt.timezone.utc),
                   in_service=True, train="8810", line=None, reported_course=None, trip_id=None)

    def test_no_previous_across_the_switch(self):
        f = Fleet()
        f.update([self.obs(-38.0, 1000)], 1000)
        f.restart("8810-30")
        rec = f.update([self.obs(-37.99, 1060)], 1060)["vehicles"]["8810-30"]
        self.assertNotIn("previous_latitude", rec)
        self.assertNotIn("course_deg", rec)

    def test_a_marker_whose_train_is_refused_next_still_leaves(self):
        f = Fleet()
        f.update([self.obs(-38.0, 1000)], 1000)
        f.restart("8810-30")
        f.on_rail = lambda lat, lon: False
        self.assertEqual(f.update([self.obs(-37.0, 1060)], 1060)["departed"], ["8810-30"])

    def test_an_unknown_vehicle(self):
        f = Fleet()
        f.restart("x")
        self.assertEqual(f.stats()["known"], 0)


class DeadAnswers(unittest.TestCase):
    """The positions Transport Victoria sent all of 30 December 2026, byte for byte: HTTP 200, one parked train."""

    POSITIONS = bytes.fromhex(
        "0a0d0a03322e30100018c4a7cfd90612730a1130312d47454c2d2d342d54302d38383231225e0a3c0a1130312d47454c2d2d"
        "342d54302d38383231120832353a31353a30301a0832303236313232392a136175733a7669633a7669632d30312d47454c3a"
        "120f0d08dd18c2157c4e10431d858b81432891a7cfd90642070a055631323536")

    def test_the_outage_itself(self):
        f = pb.FeedMessage()
        f.ParseFromString(self.POSITIONS)
        self.assertEqual((len(f.entity), f.entity[0].vehicle.trip.trip_id), (1, "01-GEL--4-T0-8821"))
        d = Harness().poll(T(13, 25), f, tu())
        self.assertEqual((d.event, d.reports, len(d.scheduled)), ("dead", [], 4))


class Mark(unittest.TestCase):
    def test_look_a(self):
        rec = {"line_name": "Train 8810 · Geelong - Melbourne"}
        V.mark_timetable(rec)
        self.assertEqual(rec["marker_status"], "Timetable")
        self.assertLessEqual(len(rec["marker_status"]), 10)             # the card draws no longer one (D4c-status)
        self.assertEqual(rec["marker_fade"]["min"], 0.5)
        self.assertEqual(rec["marker_fade"]["from"], rec["marker_fade"]["until"])
        self.assertEqual(rec["line_name"], "Train 8810 · Geelong - Melbourne · timetable only, live feed down")

    def test_one_train_missing_from_a_feed_that_lives(self):
        rec = {"line_name": "X"}
        V.mark_timetable(rec, dead=False)
        self.assertEqual((rec["line_name"], rec["marker_status"]), ("X · timetable only, no live position", "Timetable"))
        rec = {}
        V.mark_timetable(rec, dead=False)
        self.assertEqual(rec["line_name"], "Timetable only, no live position")

    def test_a_live_delay_is_not_covered(self):
        rec = {"delay_min": 7}
        V.mark_timetable(rec)
        self.assertNotIn("marker_status", rec)
        self.assertEqual(rec["line_name"], "Timetable only, live feed down")

    def test_melbourne_time(self):
        self.assertEqual(V.melbourne_time(1798558609), "2026-12-30 02:36")

    def test_silent_since(self):
        w = V.FeedWatch()
        w.step(None, 0, 500.0)
        self.assertEqual(w.silent_since, 500.0)         # nothing seen: since the first poll
        w.step(450.0, 0, 530.0)
        self.assertEqual(w.silent_since, 450.0)


if __name__ == "__main__":
    unittest.main()
