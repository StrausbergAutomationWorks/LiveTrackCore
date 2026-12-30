"""saw_livetrack.gtfs - shared GTFS and GTFS-Realtime code (backlog 274).

  realtime   Obs (one vehicle in one poll), vehicle_time, position_of, decode
  schedule   static GTFS distilled; next station, estimated arrival, delay;
               trip_coverage (is the cached timetable the realtime feed's)
  fleet      one feed's vehicles across polls: what to publish, each record
  place      which of its stops a train has reached, from its fix and its trip's line
  filter     cut a static zip to some route_types or to today's trips (not imported here)

No Home Assistant imports. Only realtime.decode() needs the protobuf
bindings, which come with the extra: pip install "saw-livetrack[gtfs]".
Nothing here is imported by `import saw_livetrack`.
"""

from .realtime import SKIPPED, Obs, decode, drop_skipped, position_of, vehicle_time  # noqa: F401
from .schedule import (  # noqa: F401
    AHEAD_S,
    PAST_S,
    STATIC_VERSION,
    distill,
    iso_utc,
    line_name,
    next_by_timetable,
    next_stops,
    stop_delays,
    trip_coverage,
    update_delays,
)
from .place import Place, RunPlaces, TripLine  # noqa: F401
from .fleet import (  # noqa: F401
    GRACE_S,
    HOLD_S,
    JITTER_M,
    MAX_SEGMENT_S,
    PLATFORM_HOLD_S,
    REFUSED_HOLD_S,
    REST_S,
    STALL_M,
    Fleet,
    metres,
)
