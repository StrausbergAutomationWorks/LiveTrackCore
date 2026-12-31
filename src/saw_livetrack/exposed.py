"""Take a marker's record out of Home Assistant's list of exposed entities when the marker has gone.

Home Assistant keeps, for every entity without a unique_id that it has ever seen, a record of whether voice assistants may
use it (.storage/homeassistant.exposed_entities), and writes the whole file again whenever one is added. A marker on the
map has no unique_id and lasts a trip, so the records pile up: Home Assistant drops one 30 days after its entity went
(since 2026.12), earlier versions never. MEASURED 2026-12-31 on one install with many railroads: 931,589 records, 99.9% of
them markers, 287 MB, written nine times in six minutes.

* forget(hass, entity_id): after the entity has been removed.
* sweep(hass, prefixes): at setup, for the records of markers that were on the map when Home Assistant last stopped.

Only a record that says "not exposed" and nothing else is taken, and only while no entity has that id: Home Assistant makes
the same record again if it needs it, so nothing the user chose is lost.

! This reads Home Assistant's INTERNALS (homeassistant/components/homeassistant/exposed_entities.py: hass.data's
"homeassistant.exposed_entities", its `entities` and each record's `assistants`), checked in 2026.12.4. Anything not as
expected there does nothing: the file grows as it did, and the caller carries on. Call from the event loop. NO homeassistant
import.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, MutableMapping
from typing import Any

_LOGGER = logging.getLogger(__name__)
KEY = "homeassistant.exposed_entities"
_DEFAULT = {"should_expose": False}


def _records(hass: Any) -> MutableMapping[str, Any] | None:
    return getattr(hass.data.get(KEY), "entities", None)


def _says_nothing(record: Any) -> bool:
    assistants = getattr(record, "assistants", None)
    return isinstance(assistants, Mapping) and bool(assistants) and all(a == _DEFAULT for a in assistants.values())


def _take(hass: Any, records: MutableMapping[str, Any], ids: Iterable[str]) -> int:
    taken = 0
    for entity_id in ids:
        if entity_id in records and _says_nothing(records[entity_id]) and hass.states.get(entity_id) is None:
            del records[entity_id]
            taken += 1
    return taken


def forget(hass: Any, entity_id: str) -> bool:
    """The entity has been removed: take its record. True if there was one to take. Never raises."""
    try:
        records = _records(hass)
        return records is not None and _take(hass, records, (entity_id,)) == 1
    except Exception:  # noqa: BLE001 - not ours: whatever it has become, the marker's removal goes on
        _LOGGER.debug("Home Assistant's exposed entities are not as expected", exc_info=True)
        return False


def sweep(hass: Any, prefixes: Iterable[str]) -> int:
    """Take the records of entities whose id starts with one of `prefixes` and that are not there. How many. Never raises.

    Each prefix is a whole one, domain first: "geo_location.sydney_train_". One without a domain and a name is refused.
    """
    try:
        starts = tuple(p for p in prefixes if len(p.partition(".")[2]) > 1)
        records = _records(hass)
        if records is None or not starts:
            return 0
        return _take(hass, records, [i for i in records if i.startswith(starts)])
    except Exception:  # noqa: BLE001 - as above
        _LOGGER.debug("Home Assistant's exposed entities are not as expected", exc_info=True)
        return 0
