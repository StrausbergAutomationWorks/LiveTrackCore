"""Estimated arrival at a route's destination (0.2.47). No Home Assistant import.

Moved verbatim from Live Track Aircraft's eta.py when Live Track SALT began to show routes. The remaining
great-circle distance over a speed: the live ground speed when it looks like cruise (>= CRUISE_FLOOR_KMH), else a
typical cruise speed for the ADS-B emitter category, so an aircraft climbing out does not read hours late.

! An estimate, not a schedule: a straight line, no holding, no approach, no taxi. The caller publishes the INSTANT
(`arrival_estimated_at`); the map card writes the words.
"""

from __future__ import annotations

import math

# Flights Above's CRUISE_KMH, by the emitter category each class falls in.
CRUISE_KMH = {
    "A1": 240,   # light (< 15,500 lb): Flights Above "piston"
    "A2": 700,   # small (15,500-75,000 lb): "regional" - CRJ, Q400, bizjets
    "A3": 830,   # large (75,000-300,000 lb): "narrowbody"
    "A4": 830,   # high-vortex large (B757): "narrowbody"
    "A5": 900,   # heavy (> 300,000 lb): "widebody"
    "A6": 900,   # high performance (> 5 g, > 400 kt)
    "A7": 220,   # rotorcraft; Flights Above has no class for it
}
CRUISE_UNKNOWN_KMH = 820     # Flights Above "unknown"
CRUISE_FLOOR_KMH = 500       # live ground speed trusted from here up

_EARTH_KM = 6371.0088


def _hav_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * _EARTH_KM * math.asin(math.sqrt(min(1.0, h)))


def cruise_kmh(emitter_category: str | None) -> int:
    """The class's typical cruise speed; the unknown one for anything else."""
    return CRUISE_KMH.get((emitter_category or "").strip().upper(), CRUISE_UNKNOWN_KMH)


def estimated_arrival(leg: dict | None, lat: float | None, lon: float | None,
                      speed_kmh: float | None, emitter_category: str | None,
                      fix_epoch: float | None) -> float | None:
    """Epoch seconds the aircraft should reach the leg's destination, or None.

    From the FIX's time, not the poll's: the distance left is measured from
    where the aircraft was at fix_epoch. None when the destination has no
    coordinates, the position or its time is missing, or any value is not
    finite.
    """
    if not leg or lat is None or lon is None or fix_epoch is None:
        return None
    d_lat, d_lon = leg.get("destination_lat"), leg.get("destination_lon")
    if d_lat is None or d_lon is None:
        return None
    try:
        remaining = _hav_km(float(lat), float(lon), float(d_lat), float(d_lon))
        speed = float(speed_kmh) if speed_kmh is not None else 0.0
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(remaining) and math.isfinite(speed)):
        return None
    effective = speed if speed >= CRUISE_FLOOR_KMH else cruise_kmh(emitter_category)
    return float(fix_epoch) + remaining / effective * 3600.0
