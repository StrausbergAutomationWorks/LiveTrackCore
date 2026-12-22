"""Shared Rejseplanen timetable client registration (Denmark). ONE COPY PER INTEGRATION.

Reference implementation, same pattern as shared_transperth.py: copy it byte-exact into each Live Track integration that
draws a Danish train (Live Track Intercity Rail, Live Track Commuter Rail). It lives outside the package because it needs
`hass`.

WHAT IT SOLVES. One 50 MB timetable, several entries and integrations, one public IP (05_SHARED_LESSONS.md B16: budget the
IP). The first to load creates the client; the others find it; the last to unload removes it. Keyless. The live times are
NOT shared: each subscription is one entry's own (saw_livetrack.dataudveksleren).

THE CACHE lives at .storage/saw_rejseplan_rail.sqlite, a SAW-neutral name: whichever integration needs it first builds it,
with every Danish railroad's trains in it, and the others find it.

ON THE EVENT LOOP ONLY (hass.data is not locked). Nothing here waits for a download.

THE FAILURE MODE IT GUARDS (B8.1a). The integrations release independently. One that does not understand the contract
version or entry shape it finds builds a PRIVATE client - two copies is correct, misreading a foreign object is not - and
never overwrites the entry another integration is using.
"""

from __future__ import annotations

import logging

from saw_livetrack.rejseplan import CONTRACT_VERSION, DEFAULT_USER, SHARED_KEY, RejseplanClient

_LOGGER = logging.getLogger(__name__)

# 1: the entry counts its users.
_ENTRY_SHAPE = 1


def _usable(entry):
    return (isinstance(entry, dict) and entry.get("contract_version") == CONTRACT_VERSION
            and entry.get("entry_shape") == _ENTRY_SHAPE and isinstance(entry.get("client"), RejseplanClient))


def get_shared_rejseplan_client(hass, user=DEFAULT_USER):
    """The process-wide Rejseplanen client. Each call is one claim, to be released once."""
    storage = hass.config.path(".storage")
    existing = hass.data.get(SHARED_KEY)
    if existing is not None and _usable(existing):
        existing["refcount"] = existing.get("refcount", 0) + 1
        return existing["client"]
    if existing is not None:
        details = existing if isinstance(existing, dict) else {}
        _LOGGER.warning(
            "Found a Rejseplanen client at %s that this integration does not understand (contract=%s, shape=%s, type=%s). "
            "Using a private client: expect one extra timetable check a day. Updating all Live Track integrations "
            "resolves it.",
            SHARED_KEY, details.get("contract_version"), details.get("entry_shape"), type(existing).__name__)
        return RejseplanClient(storage, user=user)
    client = RejseplanClient(storage, user=user)
    hass.data[SHARED_KEY] = {"contract_version": CONTRACT_VERSION, "entry_shape": _ENTRY_SHAPE, "client": client,
                             "refcount": 1}
    return client


def release_shared_rejseplan_client(hass, client):
    """Drop one claim. A private client is not the shared one, and its release touches nothing."""
    entry = hass.data.get(SHARED_KEY)
    if not _usable(entry) or entry["client"] is not client:
        return
    entry["refcount"] = entry.get("refcount", 1) - 1
    if entry["refcount"] <= 0:
        hass.data.pop(SHARED_KEY, None)
