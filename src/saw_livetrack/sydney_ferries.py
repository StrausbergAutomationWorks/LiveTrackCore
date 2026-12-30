"""Sydney Ferries' boats: the name Transport for NSW's feed gives each one, its MMSI on AIS, and its length.

Why a table: the feed names a boat and gives no MMSI, and the NAME IS NOT SAFE. Sydney has two boats called Charlotte on
AIS, the ferry and a 24 m yacht. Used by Live Track Transit (to claim the boats it draws, saw_livetrack.vessel_claims) and
Live Track Ships (to draw them as ferries: they send AIS type 60, "passenger", or none).

MEASURED 2026-12-28 (Open Waters AIS against the ferry feed at one moment: 0 to 0.3 km apart): the 33 names in the feed
that day. The last four were not in it; name, length and Sydney match the fleet on AIS. Isobel Bennett was added on
2026-12-29: feed and AIS within 10 m at one moment; Norman Selfe the same day, from its class's list and AIS. Lengths are what each boat
broadcasts, whole metres; None where it broadcasts none.

A boat missing here is drawn twice, by both integrations, until it is added.
"""

from __future__ import annotations

FERRIES = {
    "503344900": ("Alexander", 25),
    "503106790": ("Balmoral", 35),
    "503058420": ("Bungaree", 35),
    "503345200": ("Charlotte", 25),
    "503106690": ("Cheryl Salisbury", 24),
    "503106810": ("Clontarf", 35),
    "503100460": ("Esme Timbery", 24),
    "503106710": ("Ethel Turner", 25),
    "503106820": ("Fairlight", 35),
    "503161930": ("Frances Bodkin", 24),
    "503053140": ("Fred Hollows", 35),
    "503345400": ("Friendship", 25),
    "503345500": ("Golden Grove", 25),
    "503167290": ("Isobel Bennett", 24),
    "503178230": ("Jack Mundey", 24),
    "503164160": ("John Nutt", 24),
    "503106720": ("Kurt Fearnley", 25),
    "503106730": ("Lauren Jackson", None),
    "503106740": ("Liz Ellis", 25),
    "503100470": ("Margaret Olley", 24),
    "503174880": ("Martin Green", 24),
    "503059930": ("May Gibbs", 35),
    "503090160": ("Me-mel", None),
    "503604000": ("Narrabeen", 70),
    "503178220": ("Norman Selfe", 24),
    "503100450": ("Olive Cotton", 24),
    "503057290": ("Pemulwuy", 35),
    "503605000": ("Queenscliff", 70),
    "503100480": ("Ruby Langford", 24),
    "503178210": ("Ruby Payne-Scott", 24),
    "503106750": ("Ruth Park", 25),
    "503345600": ("Scarborough", None),
    "503345700": ("Sirius", 25),
    "503344800": ("Supply", 26),
    "503055050": ("Victor Chang", 35),
    "503345100": ("Borrowdale", 25),
    "503046120": ("Catherine Hamlin", 35),
    "503345300": ("Fishburn", 25),
    "503603000": ("Freshwater", 70),
}
# The length a boat that broadcasts none is DRAWN at: the fleet's smallest and commonest size. Never published.
DRAWN_LENGTH_M = 24


def _key(name):
    """Letters and digits only, lower case: the feed writes "Ruby Payne-scott", AIS "RUBY PAYNE-SCOTT"."""
    return "".join(c for c in str(name or "").lower() if c.isalnum())


_BY_NAME = {_key(name): mmsi for mmsi, (name, _length) in FERRIES.items()}


def mmsi_of(name):
    """The MMSI of the ferry the feed calls `name`, or None. Never call it with an AIS name (module docstring)."""
    return _BY_NAME.get(_key(name))


def is_ferry(mmsi):
    return str(mmsi or "").strip() in FERRIES


def drawn_length(mmsi):
    """The length to draw a ferry at, metres; None for a boat that is not one."""
    row = FERRIES.get(str(mmsi or "").strip())
    return None if row is None else row[1] or DRAWN_LENGTH_M
