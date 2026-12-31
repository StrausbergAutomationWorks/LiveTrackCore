"""saw_livetrack.exposed: only a record that says nothing, only for an entity that is not there, and never an error."""

import pathlib
import sys
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "src"))
from saw_livetrack import exposed  # noqa: E402

NO, YES = {"should_expose": False}, {"should_expose": True}
A, B = "geo_location.sydney_train_1", "geo_location.sydney_train_2"


def record(**assistants):
    return SimpleNamespace(assistants=assistants, orphaned_since=None)


def home(records, *there):
    store = SimpleNamespace(entities=records)
    return SimpleNamespace(data={exposed.KEY: store}, states=dict.fromkeys(there, "a state"))


class Forget(unittest.TestCase):
    def test_a_marker_that_went_is_taken_and_no_other(self):
        records = {A: record(conversation=NO), B: record(conversation=NO)}
        self.assertTrue(exposed.forget(home(records), A))
        self.assertEqual(list(records), [B])

    def test_every_assistant_may_say_no(self):
        records = {A: SimpleNamespace(assistants={"conversation": NO, "cloud.google_assistant": NO})}
        self.assertTrue(exposed.forget(home(records), A))

    def test_what_the_user_chose_stays(self):
        for kept in (
            {"conversation": YES},
            {"conversation": NO, "cloud.google_assistant": YES},
            {"cloud.google_assistant": {"should_expose": False, "disable_2fa": True}},
            {"cloud.google_assistant": {"disable_2fa": True}},
        ):
            records = {A: SimpleNamespace(assistants=kept)}
            self.assertFalse(exposed.forget(home(records), A), kept)
            self.assertIn(A, records)

    def test_an_entity_that_is_there_keeps_its_record(self):
        """The same id came back before the old one's removal was done."""
        records = {A: record(conversation=NO)}
        self.assertFalse(exposed.forget(home(records, A), A))
        self.assertIn(A, records)

    def test_no_record_is_no_error(self):
        self.assertFalse(exposed.forget(home({}), A))


class Sweep(unittest.TestCase):
    def test_only_its_own_and_only_what_is_gone(self):
        other = "geo_location.lightning_strike_1"
        chosen = "geo_location.sydney_train_3"
        records = {
            A: record(conversation=NO),
            B: record(conversation=NO),
            chosen: record(conversation=YES),
            other: record(conversation=NO),
            "light.sydney_train_1": record(conversation=NO),
        }
        self.assertEqual(exposed.sweep(home(records, B), ["geo_location.sydney_train_"]), 1)
        self.assertEqual(list(records), [B, chosen, other, "light.sydney_train_1"])

    def test_a_prefix_that_would_take_a_whole_domain_is_refused(self):
        for wide in ("", "geo_location", "geo_location.", "geo_location._"):
            records = {A: record(conversation=NO), "geo_location._": record(conversation=NO)}
            self.assertEqual(exposed.sweep(home(records), [wide]), 0, wide)
            self.assertEqual(len(records), 2)

    def test_a_long_list_does_not_hold_home_assistant_up(self):
        records = {f"geo_location.ns_unit_{i}": record(conversation=NO) for i in range(300_000)}
        start = time.perf_counter()
        self.assertEqual(exposed.sweep(home(records), ["geo_location.sydney_train_"]), 0)
        self.assertLess(time.perf_counter() - start, 1.0)


class NotAsExpected(unittest.TestCase):
    """Home Assistant changed: nothing is taken, nothing is raised."""

    def test_every_shape(self):
        class Raises:
            @property
            def entities(self):
                raise RuntimeError("moved")

        for data in (
            {},
            {exposed.KEY: None},
            {exposed.KEY: SimpleNamespace()},
            {exposed.KEY: SimpleNamespace(entities=[A])},
            {exposed.KEY: SimpleNamespace(entities={A: None})},
            {exposed.KEY: SimpleNamespace(entities={A: SimpleNamespace(assistants=[NO])})},
            {exposed.KEY: SimpleNamespace(entities={A: SimpleNamespace(assistants={})})},
            {exposed.KEY: Raises()},
        ):
            hass = SimpleNamespace(data=data, states={})
            self.assertFalse(exposed.forget(hass, A))
            self.assertEqual(exposed.sweep(hass, ["geo_location.sydney_"]), 0)
        self.assertFalse(exposed.forget(SimpleNamespace(), A))
        self.assertEqual(exposed.sweep(SimpleNamespace(), ["geo_location.sydney_"]), 0)


if __name__ == "__main__":
    unittest.main()
