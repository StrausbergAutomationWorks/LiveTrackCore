"""Which boats another Live Track integration already draws, so one boat is one marker (06_MAP_CONTRACT.md D1).

The rule Live Track SALT and Live Track Aircraft follow for aircraft (saw_livetrack.adsb_poll's claims), for a boat that
reaches Home Assistant from two sources that share no client: a ferry in a city's transport feed (Live Track Transit) and
the same ferry on AIS (Live Track Ships). The transport feed's marker is kept: it knows the route, the next stop and the
delay (Lee 2026-12-28).

Each integration claims the MMSIs it draws, every time it publishes; the other leaves them out. A CLAIM LAPSES after
CLAIM_TTL_S without being made again, so an integration that has stopped updating does not keep a boat off the map.

One register per Home Assistant: shared(hass.data). Pure Python: NO homeassistant imports.
"""

from __future__ import annotations

import threading
import time

SHARED_KEY = "saw_vessel_claims_v1"
CLAIM_TTL_S = 180.0


def _norm(mmsis):
    """Nine digits, as a string; anything else claims nothing."""
    out = set()
    for m in mmsis or ():
        s = str(m).strip()
        if len(s) == 9 and s.isascii() and s.isdigit():
            out.add(s)
    return frozenset(out)


class VesselClaims:
    """Who draws which MMSI."""

    def __init__(self, clock=None):
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._claims = {}       # consumer -> (MMSIs, when claimed)

    def claim(self, consumer, mmsis):
        """What `consumer` draws now, replacing what it claimed before. An empty set claims nothing."""
        mine = _norm(mmsis)
        with self._lock:
            if mine:
                self._claims[consumer] = (mine, self._clock())
            else:
                self._claims.pop(consumer, None)

    def release(self, consumer):
        """A consumer unloading: its claims go."""
        with self._lock:
            self._claims.pop(consumer, None)

    def claimed_by_others(self, consumer):
        """Every MMSI claimed by anyone but `consumer`, lapsed claims left out."""
        now = self._clock()
        out = set()
        with self._lock:
            for who, (mine, at) in self._claims.items():
                if who != consumer and now - at <= CLAIM_TTL_S:
                    out |= mine
        return frozenset(out)


def shared(store):
    """The one register of this Home Assistant; `store` is hass.data (any dict). Call it on the event loop."""
    return store.setdefault(SHARED_KEY, VesselClaims())
