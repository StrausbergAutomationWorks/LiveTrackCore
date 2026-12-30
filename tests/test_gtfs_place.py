"""Tests for saw_livetrack.gtfs.place and next_by_timetable's `place` (backlog 419): which stop is ahead comes from where
the train is. Run from the repo root: python -m unittest tests.test_gtfs_place"""

import math
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from saw_livetrack import gtfs  # noqa: E402
from saw_livetrack.gtfs.place import (AT_STOP_M, FORGET_S, MAX_FIX_AGE_S, MAX_OFF_LINE_M, Place,  # noqa: E402
                                      RunPlaces, TripLine, timetable_along)
from saw_livetrack.gtfs.schedule import next_by_timetable  # noqa: E402
from saw_livetrack.vline import next_stop as vline_next_stop  # noqa: E402

M = 1 / 111194.93  # a metre of latitude, degrees
# A straight line north, stops at 0, 10, 20 and 30 km.
LINE = [(-35.0, 149.0), (-35.0 + 30000 * M, 149.0)]
STOPS = [(n + 1, (-35.0 + n * 10000 * M, 149.0)) for n in range(4)]
# (sequence, stop, arrival, departure): the train is due out at 1000, then a stop every 1000 s, 60 s at each.
ROWS = [(1, "A", 1000, 1000), (2, "B", 2000, 2060), (3, "C", 3000, 3060), (4, "D", 4000, 4000)]
AFTER = ROWS[1:]


def at(metres):
    return -35.0 + metres * M, 149.0


class Line(unittest.TestCase):
    def setUp(self):
        self.line = TripLine(LINE, STOPS)

    def test_stops_and_a_fix_along_it(self):
        self.assertEqual([(s, round(d)) for s, d in self.line.stops], [(1, 0), (2, 10000), (3, 20000), (4, 30000)])
        self.assertAlmostEqual(self.line.along(*at(12345)), 12345, delta=1)

    def test_place_between_stops_and_at_one(self):
        self.assertEqual(self.line.place(0, 5), Place(2, 1, 5))
        self.assertEqual(self.line.place(5000, 5), Place(2, None, 5))
        self.assertEqual(self.line.place(10000 - AT_STOP_M, 5), Place(3, 2, 5))
        self.assertEqual(self.line.place(10000 - AT_STOP_M - 1, 5), Place(2, None, 5))
        self.assertEqual(self.line.place(30000, 5), Place(None, 4, 5))

    def test_off_the_line_says_nothing(self):
        east = (MAX_OFF_LINE_M + 50) * M / math.cos(math.radians(35))
        self.assertIsNone(self.line.along(-34.9, 149.0 + east))

    def test_a_stop_off_the_line_or_without_a_position_is_left_out(self):
        line = TripLine(LINE, [STOPS[0], (2, None), (3, (-34.9, 149.5)), STOPS[3]])
        self.assertEqual([s for s, _ in line.stops], [1, 4])

    def test_out_and_back_takes_the_pass_nearest_the_last_place(self):
        there = [(-35.0, 149.0), (-35.0 + 10000 * M, 149.0), (-35.0, 149.0)]
        line = TripLine(there, [(1, there[0]), (2, there[1]), (3, there[2])])
        self.assertEqual([round(d) for _, d in line.stops], [0, 10000, 20000])
        self.assertAlmostEqual(line.along(*at(8000), near=7000), 8000, delta=1)
        self.assertAlmostEqual(line.along(*at(8000), near=11000), 12000, delta=1)

    def test_a_line_stored_the_other_way_round(self):
        line = TripLine.either_way(LINE[::-1], STOPS)
        self.assertEqual([(s, round(d)) for s, d in line.stops], [(1, 0), (2, 10000), (3, 20000), (4, 30000)])
        self.assertAlmostEqual(line.along(*at(12345)), 12345, delta=1)

    def test_one_place_passed_twice_is_two_stops_on_the_line(self):
        """Sydney's City Circle: in and out through the same stations."""
        turn = [at(0), at(10000), (at(10000)[0], 149.05), at(10000), at(0)]
        line = TripLine(turn, [(1, at(0)), (2, at(8000)), (3, (at(10000)[0], 149.05)), (4, at(8000)), (5, at(0))])
        d = [round(x) for _, x in line.stops]
        self.assertEqual((d[0], d[1]), (0, 8000))
        self.assertAlmostEqual(d[3] - d[2], d[2] - d[1], delta=2)
        self.assertEqual(d[4], round(line._cum[-1]))

    def test_a_line_needs_two_points(self):
        with self.assertRaises(ValueError):
            TripLine(LINE[:1], STOPS)


class Next(unittest.TestCase):
    def go(self, now, place, delays=None, skipped=(), rows=AFTER):
        return next_by_timetable(rows, delays or {}, set(skipped), now, place, origin=ROWS[0])

    def test_held_at_the_origin(self):
        """636 at Canberra: due out 1000, still there at 1600, the feed says nothing."""
        self.assertEqual(self.go(1600, Place(2, 1, 1600)), (2, "B", 600, 2600))

    def test_held_past_the_next_stops_time(self):
        """The clock alone names C; the train has not left A."""
        self.assertEqual(next_by_timetable(AFTER, {}, set(), 2100)[1], "C")
        self.assertEqual(self.go(2100, Place(2, 1, 2100)), (2, "B", 1100, 3100))

    def test_not_yet_due_out(self):
        self.assertEqual(self.go(900, Place(2, 1, 900)), (2, "B", 0, 2000))

    def test_the_feeds_larger_delay_stands(self):
        self.assertEqual(self.go(1100, Place(2, 1, 1100), {2: 900}), (2, "B", 900, 2900))

    def test_running_late_unreported_never_arrives_in_the_past(self):
        self.assertEqual(self.go(2500, Place(2, None, 2500)), (2, "B", 0, 2500))

    def test_running_early_a_stop_behind_is_not_next(self):
        self.assertEqual(next_by_timetable(AFTER, {}, set(), 1900)[1], "B")
        self.assertEqual(self.go(1900, Place(3, None, 1900))[1], "C")

    def test_at_a_stop_until_it_leaves(self):
        self.assertEqual(self.go(2030, Place(3, 2, 2030)), (2, "B", 0, 2000))
        self.assertEqual(self.go(2360, Place(3, 2, 2360)), (3, "C", 300, 3300))

    def test_a_feeds_delay_is_believed_until_the_train_disproves_it(self):
        """Out 600 s late, the feed says 300: its 2300 stands until 2300 has passed with the train still there."""
        self.assertEqual(self.go(1600, Place(2, 1, 1600), {2: 300}), (2, "B", 300, 2300))
        self.assertEqual(self.go(2300, Place(2, 1, 2300), {2: 300}), (2, "B", 1300, 3300))
        """On time, says TfNSW of a train it has not noticed is late."""
        self.assertEqual(self.go(1600, Place(2, 1, 1600), {2: 0}), (2, "B", 600, 2600))

    def test_vlines_next_stop_takes_a_place(self):
        self.assertEqual(vline_next_stop(ROWS, {}, (), 2100)[1], "C")
        self.assertEqual(vline_next_stop(ROWS, {}, (), 2100, Place(2, 1, 2100)), (2, "B", 1100, 3100))

    def test_skipped_stops(self):
        self.assertEqual(self.go(1500, Place(2, 1, 1000), skipped={2})[1], "C")
        self.assertEqual(self.go(2030, Place(3, 2, 2030), skipped={2})[1], "C")

    def test_past_the_last_stop_or_no_place_is_the_clock(self):
        for place in (None, Place(None, 4, 3990)):
            self.assertEqual(self.go(3990, place), next_by_timetable(AFTER, {}, set(), 3990))

    def test_a_place_naming_a_stop_not_in_rows_is_the_clock(self):
        self.assertEqual(self.go(1500, Place(9, None, 1500)), next_by_timetable(AFTER, {}, set(), 1500))

    def test_without_a_place_nothing_changes(self):
        for now in range(0, 4200, 50):
            for delays in ({}, {2: 300}, {3: -60}, {1: 90, 3: 20}):
                self.assertEqual(next_by_timetable(AFTER, delays, set(), now),
                                 next_by_timetable(AFTER, delays, set(), now, None, ROWS[0]))

    def test_exported(self):
        self.assertIs(gtfs.TripLine, TripLine)
        self.assertIs(gtfs.RunPlaces, RunPlaces)


class Runs(unittest.TestCase):
    """RunPlaces: a feed's trains, poll after poll."""

    def setUp(self):
        self.asked = []
        self.timetable = {"T": (LINE, {"ABCD"[n]: STOPS[n][1] for n in range(4)})}
        self.runs = RunPlaces(self.line_of)

    def line_of(self, timetable, trip):
        self.asked.append(trip)
        return timetable.get(trip)

    def go(self, metres, now, key="r", trip="T", fix_t=None, rows=ROWS, delays=None, timetable=None):
        return self.runs.place(timetable or self.timetable, key, trip, *at(metres), now if fix_t is None else fix_t, now,
                               rows, delays or {})

    def test_where_it_is_and_one_line_a_trip(self):
        self.assertEqual(self.go(0, 1600), Place(2, 1, 1600))
        self.assertEqual(self.go(12000, 1700, key="other"), Place(3, None, 1700))
        self.assertEqual(self.asked, ["T"])

    def test_nothing_from_an_old_fix_or_none(self):
        self.assertIsNone(self.go(0, 1600, fix_t=1600 - MAX_FIX_AGE_S - 1))
        self.assertIsNone(self.runs.place(self.timetable, "r", "T", *at(0), None, 1600, ROWS, {}))

    def test_nothing_without_a_line_or_with_one_that_is_not_the_trips(self):
        self.assertIsNone(self.go(0, 1600, trip="unknown"))
        far = {"T": (LINE, {"A": at(0), "B": (0.0, 0.0), "C": (0.0, 0.0), "D": (0.0, 0.0)})}
        self.assertIsNone(self.go(0, 1600, timetable=far))
        self.assertIsNone(self.go(0, 1600, rows=[]))

    def test_a_new_timetable_is_read_again(self):
        self.go(0, 1600)
        self.go(0, 1660, timetable=dict(self.timetable))
        self.assertEqual(self.asked, ["T", "T"])

    def test_first_seen_on_a_line_that_passes_twice_the_timetable_decides(self):
        back = {"T": ([at(0), at(10000), at(0)], {"A": at(0), "B": at(10000), "C": at(0)})}
        rows = [(1, "A", 0, 0), (2, "B", 1000, 1000), (3, "C", 2000, 2000)]
        self.assertEqual(self.go(5000, 500, rows=rows, timetable=back).ahead, 2)
        self.assertEqual(self.go(5000, 1350, key="s", rows=rows, timetable=back).ahead, 3)
        # Then where it was last seen, whatever the clock says.
        self.assertEqual(self.go(5500, 1300, rows=rows, timetable=back).ahead, 2)
        # And a train going backwards was on the other pass.
        self.assertEqual(self.go(4000, 1600, rows=rows, timetable=back).ahead, 3)

    def test_a_train_not_seen_for_long_is_forgotten(self):
        self.go(0, 1000)
        self.go(0, 1001 + FORGET_S, key="new")
        self.assertEqual(set(self.runs._along), {"new"})

    def test_the_timetables_own_place(self):
        line = TripLine(LINE, STOPS)
        for now, metres in ((500, 0), (1000, 0), (1500, 5000), (2030, 10000), (9999, 30000)):
            self.assertAlmostEqual(timetable_along(line, ROWS, {}, now), metres, delta=1)
        self.assertAlmostEqual(timetable_along(line, ROWS, {1: 500}, 2000), 5000, delta=1)
        self.assertIsNone(timetable_along(line, [(9, "Z", 1, 1)], {}, 5))


if __name__ == "__main__":
    unittest.main()
