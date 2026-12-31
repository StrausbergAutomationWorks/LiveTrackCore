# saw-livetrack

Shared code for the **Live Track** Home Assistant integrations.

Separate submodules, deliberately.

## `saw_livetrack.track` — source-agnostic

Holds the last two **distinct** fixes per object and emits the `previous_*`
segment fields, so a consumer can animate between two **observed** positions
rather than extrapolating toward a projection.

The bug it prevents is not specific to any feed. **Any** integration whose poll
interval sits near its source's publish interval receives duplicate fixes, and
storing a duplicate as the previous fix collapses the segment to zero length —
which renders as a stutter on the map. Every individual update looks correct in
isolation; only the sequence is wrong.

The timestamp extractor is injected, because only the source knows what its own
timestamp means.

```python
from saw_livetrack.track import FixTracker

t = FixTracker()                      # or FixTracker(observed_at=my_extractor)
t.update("vehicle-1", record)
attrs = t.segment_fields("vehicle-1") # previous_latitude, course_deg, ...
```

Keys that cannot be supplied honestly are **omitted**, never set to `None` or a
sentinel. A stationary object has no course, and that absence is correct.

## `saw_livetrack.amtraker` — the Amtraker API client

For Live Track Amtrak, Live Track VIA Rail and Live Track Brightline. One
cached fetch serves all three providers, since the endpoint takes no parameters
and returns every train of every provider.

What it refuses to do, and why — each refusal came from a measurement:

| Behaviour | Reason |
|---|---|
| `course_deg()` always returns `None` | the feed's direction is an eight-value octant string; converting it invents precision the feed never carried. A real course comes from two observed positions instead |
| `speed_kmh()` returns `None` for Brightline even when non-zero | measured 0.0 on every instance while trains covered 76–133 km at 44–77 mph. The field is unpopulated, not stationary |
| `observed_at()` returns `None` for Brightline | its timestamp advances every 30 s while the position changes every 60 s — a feed job clock, not an observation time |
| `observed_at()` returns `None` for `Predeparture` trains | that field then carries a scheduled *future* departure |
| a finished train is handled by type | the API returns a bare `[]`, not the documented keyed object |
| HTTP 429 raises `RateLimited` | a non-200 must never be recorded as "no data" |
| an empty `User-Agent` raises at construction | the server blocks such requests |

Since 0.2.41 every request asks for gzip and the client decompresses the answer
itself (`urllib` does not). Measured 2026-11-18: one read of `/v3/trains` is
about 1.19 MB plain and 113 KB gzipped, so a 30-second poll comes to about
0.3 GB a day instead of 3.4 GB.

`amtraker` imports from `track`. Never the reverse.

## `saw_livetrack.gtfs` — GTFS and GTFS-Realtime

Moved here from Live Track Commuter Rail when Live Track Intercity Rail became
its second consumer. No Home Assistant code: storage, coordinators, entities and
config flows stay in each integration.

| Module | Holds |
|---|---|
| `realtime` | `Obs`, one vehicle in one poll; `vehicle_time` and `position_of`, the readers every adapter shares; `decode` |
| `schedule` | a GTFS static zip distilled to stations, their coordinates, line names, scheduled times for the trips running yesterday, today and tomorrow, and (where the realtime feed names stops only by sequence) stop times; the next station, its estimated arrival, and the delay there (`stop_delays`: the feed's own delay, else predicted minus scheduled) from TripUpdates; the dataset's `feed_version` from `feed_info.txt` when present; and `trip_coverage`, how many of a TripUpdates feed's trips the cached timetable knows (a low share means it is out of date: Metra's 2026 GTFS static change renames every trip id) |
| `fleet` | one feed's vehicles across polls: motion, the hold for equipment not in service, held course at rest, grace for a vehicle missing from the feed, and each published record, with `delay_min` (whole minutes toward zero) and `stalled` (in service and standing: for `REST_S` when farther than `STALL_M` from every stop, for `PLATFORM_HOLD_S` when at a stop); with an `on_rail` check, a train in service whose fix is not on rail is held at its last fix on rail for at most `REFUSED_HOLD_S`, then hidden |

What a given feed actually carries is **not** here. Each integration keeps one
small adapter per railroad that turns that feed into `Obs` records and states
only what the feed really populates.

```
pip install "saw-livetrack[gtfs]"
```

The `gtfs` extra brings the protobuf bindings, which only `decode` needs, and
`tzdata`, without which `schedule` cannot read a timetable's times on a system
with no timezone database and publishes no next station.
`import saw_livetrack` does not import this module, so the Amtraker consumers
neither load it nor need the extra.

## `saw_livetrack.rail` — is this position on a railway?

`RailIndex(lines)` indexes rail lines, each a sequence of (lat, lon), on a 0.01 degree
grid; `distance_m(lat, lon, within_m)` and `near(lat, lon, within_m)` answer from it.
No dependencies. The lines are the caller's: an integration ships them as data
(Live Track Commuter Rail builds one file per railroad from the FRA North American
Rail Network, public domain). `Fleet(on_rail=...)` takes such a check.

## `saw_livetrack.zones` — the time zone at any coordinate

`zone_at(lat, lon)` gives the IANA zone name (`"America/Chicago"`), anywhere on
Earth; open sea gives a nautical zone (`"Etc/GMT+5"`). `local_time(when, lat, lon)`
and `utc_offset_min(when, lat, lon)` give the local clock there for an aware
datetime. Install the `zones` extra (`pip install saw-livetrack[zones]`): it brings
[tzfpy](https://github.com/ringsaturn/tzfpy) and tzdata. Without tzfpy, `zone_at`
raises `ImportError`. A feed's own stated zone is not trusted: Amtrak's GTFS puts
Arizona on Denver time and the Mississippi Gulf Coast on New York time; the
coordinate puts them right.

## `saw_livetrack.digitraffic_rail` — Finland's trains (Fintraffic Digitraffic)

One poller for every Live Track integration that draws Finnish trains. It joins
`train-locations/latest` (every train with a fix, passenger or not) to the train
list (`trains/<date>`, then `trains?version=` for only what changed), and routes
each train to ONE consumer by `trainCategory`: `Long-distance` to `intercity`,
`Commuter` to `commuter`, every other category (cargo, locomotives, shunting,
track machines, test runs) to `freight`. One train TYPE overrides its category:
`MV`, empty passenger stock, which Digitraffic files under `Long-distance`,
goes to `freight` (it carries no passengers), and so does `V`, a depot or yard
train (varikkojuna). `next_stop(train)` gives the next
station, its ETA and the delay in whole minutes, looking only after the last
row with an actual time: Digitraffic can leave a stop the train made without
one (0.2.25). Sends the `Accept-Encoding: gzip`
Digitraffic requires and a `Digitraffic-User` header. No extra dependencies.
Share one client per Home Assistant with `reference/shared_digitraffic_rail.py`:
each integration registers the consumer it draws, and the client keeps
timetables only for registered consumers, so an integration installed alone
costs only its own trains (0.2.7). Every fetch and table change is under one
lock; `register()` and `unregister()` never wait on it. Each joined record
carries its `train`.

## `saw_livetrack.renfe` - Spain's commuter trains (Renfe)

One poller for every Live Track integration that draws Renfe's vehicles. Renfe
publishes ONE GTFS-Realtime feed of positions and one of trip updates for all its
Cercanías networks and Rodalies de Catalunya, keyless, about every 20 s, and the
feed carries more than commuter trains: rail-replacement and feeder buses
(`route_type` 3 in Renfe's own timetable) and Catalonia's regional lines (R11-R17).
Each vehicle goes to ONE consumer: `bus` for a bus, `intercity` for a regional
line, `commuter` for every other train. `for_consumer(name)` returns that
consumer's positions and trip updates as two GTFS-Realtime feeds, cleaned once for
everyone: the trip id is the identity (Renfe's entity ids repeat across networks),
a trip appearing twice is kept once, `0,0` is dropped, and a position that jumps
straight back to where the train was two fixes earlier is held. The timetable
(16 MB, for telling the buses from the trains) loads on its own thread and then
daily; until the first load ends every feed is empty, so a bus is never drawn as
a train, and `static_zip()` hands the same bytes to a consumer that distills them.
`parse_trip_id()` reads the network, train number and line out of a trip id. Needs
the `gtfs` extra. Share one client per Home Assistant with
`reference/shared_renfe.py`; each integration registers the consumer it draws
(0.2.9). Renfe leaves a whole network out of about one batch in four; such a
network is served from the batch it was last in for up to a minute, positions
and trip updates both (0.2.10).

## `saw_livetrack.tfnsw` - Transport for NSW's `nswtrains` and Sydney Trains feeds

One poller for every Live Track integration that draws TfNSW's regional vehicles,
each user with their own key (`Authorization: apikey <key>`; each config entry
passes its own, and the client polls with the oldest). Each vehicle goes to ONE
consumer: `intercity` for route type 106, `commuter` for 100 (`4T.T.BMT`, `HUN`,
`SCO`, `SHL`), `bus` for 204 and 205 (`4T.C.`), by the `route_id` prefix until a
timetable is on disk and by its `route_type` then. `for_consumer(name)` returns that
consumer's positions and trip updates as two GTFS-Realtime feeds, cleaned once for
everyone: a trip with a position keeps only that run's update, since one trip id
runs on consecutive dates and its updates overlap; the position's `stop_id`,
`current_stop_sequence`, `current_status` and `speed` are cleared, since they mislead.
The timetable (about 40 MB, no Range, no ETag) goes to
`.storage/saw_tfnsw_nswtrains.zip` on its own thread, checked by HEAD at most daily;
`static_version()` and `static_path()` let each consumer distill its own cut. A key is
given up on after 10 minutes of HTTP 401 or 403 from both feeds with no success between,
then `AuthRefused` when none is left: one or two 401s are normal here. Share one
client per Home Assistant with `reference/shared_tfnsw.py` (0.2.23). Needs the `gtfs` extra.

Sydney Trains (0.2.37; contract and shared key unchanged): a consumer that asks, with
`client.set_sydney_trains(consumer, True)` after `get_shared_tfnsw_client()` (the reference copy is
unchanged), also gets Sydney Trains' v2 positions and trip updates, and the new `transit` consumer
always does. `commuter` gets the Intercity lines (CCN, BMT, SCO, SHL, HUN) and `intercity`
the CTY trains, each merged with nswtrains' into ONE entity per run and service day: the fresher fix
(nswtrains' within 30 s), never older than the last one handed out, and nswtrains' trip and updates
whenever nswtrains has that run. `transit` gets the suburban lines as they are. Sydney Trains' runs
carry `trip.start_date`, set from the trip id's calendar service; their signalling-location `stop_id`
and bearing are cleared; a run not yet departed (by the time opening `vehicle.label`) is handed out
only on a fix at most 300 s old. A consumer that does not ask gets the nswtrains-only feed exactly as
before. The Sydney Trains timetable (about 11 MB) goes to `.storage/saw_tfnsw_sydneytrains.zip`:
`static_version("sydneytrains")`, `static_path("sydneytrains")`; `timetable_of(trip_id)` names the
timetable a trip id belongs to. `gtfs.realtime.sequence_by_stop(trip_update, rows)` fills Sydney
Trains' zero stop sequences from a consumer's own timetable rows.

## `saw_livetrack.tfnsw_city` - Sydney's metro, light rail, ferries and buses (0.2.54)

`TfnswCityClient(key, modes={"metro", "light_rail", "ferry", "bus"}, storage_dir=...)`; `snapshot()` (blocking)
returns one `CityVehicle` per vehicle: a lasting identity, line, line colour, position, next stop, its expected time
and the delay. Only the chosen modes' feeds are asked for: positions every 25 s, trip updates every 55 s, the buses'
every 115 s, never over 5 requests a second. A bus is its licence plate, since its feed's vehicle id changes with every
trip. A feed that still answers with old data counts as failed. Timetables go to `.storage/saw_tfnsw_<feed>.zip`,
checked daily; the buses' (100 MB) weekly, only its routes and stops kept. Sydney Trains is in `saw_livetrack.tfnsw`.
`near=(latitude, longitude, metres)`, the circle the user looks at buses in, adds the South East and Tablelands buses
(Queanbeyan's, into Canberra) when it reaches them (0.2.58).

## `saw_livetrack.transport_canberra` - Canberra's buses and light rail (0.2.58)

`CanberraClient("client id:client secret", modes={"light_rail", "bus"}, storage_dir=...)`; `snapshot()` (blocking) returns
`tfnsw_city.CityVehicle`s. One request for both modes' positions every 25 s and one for their trip updates every 55 s. A
tram is given no bearing, since the feed's is backwards; a vehicle is its label, since its id is sometimes a VIN. The
timetable is fetched weekly: the light rail's part goes to `.storage/saw_transport_canberra_lightrail.zip`, and the
route colours, stop names and headsigns to `.storage/saw_transport_canberra.json`.

## `saw_livetrack.transport_vic_city` - Melbourne's trams and Victoria's city buses (0.2.60)

`VictoriaClient(key, modes={"light_rail", "bus"}, storage_dir=...)`; `snapshot(mode)` (blocking) returns that mode's
`tfnsw_city.CityVehicle`s, so one feed can fail without the other. Positions every 25 s, and the trams' trip updates every
55 s for the stops they skip. A bus listed under several trips is its newest fix; a trip id written another way is matched
to the timetable's own. The next stop and the lateness come from where the vehicle was at its fix and the timetable, since
the feed's updates list only the stops where the delay changes. The timetable is asked about daily and its two folders are
fetched by Range when it changed; the trips of the coming days go to `.storage/saw_transport_vic_tram.sqlite` and
`_bus.sqlite`, and the trams' lines to `_tram_gtfs.zip`. It shares no request with `transport_vic`, which reads V/Line.

## `saw_livetrack.vessel_claims`, `sydney_ferries`, `ferry_icon` - one boat, one marker (0.2.54)

`vessel_claims.shared(hass.data)` is one register per Home Assistant of the MMSIs each integration draws, so a ferry
in a city's transport feed and on AIS is drawn once. A claim not renewed for 180 s lapses. `sydney_ferries` maps the
names Transport for NSW gives its ferries to their MMSIs; `ferry_icon.render(length_m)` is the picture both draw.

## `saw_livetrack.entur` - Norway's trains (Entur)

One poller for every Live Track integration that draws Norwegian trains, keyless (Entur asks
each consumer for an `ET-Client-Name`, sent as one fixed name). Polled per CODESPACE, the
railroad (`VYG` Vy, `GOA` Go-Ahead Norge, `FLT` Flytoget; SJ Nord publishes no positions),
and only the codespaces some consumer registered: `register(consumer, codespace)`. Every
train is route type 100, so each vehicle goes to ONE consumer by its line's letter:
`intercity` for F, RE, RX and R lines, `commuter` for L lines and all of Flytoget, `bus`
for rail-replacement buses (trip ids `BUS-<n>` and `B<n>`, which ride on rail lines). The
line is the route's short name from the timetable, or a route id that carries it
(`VYG:Line:R13`); anything else goes to nobody until the timetable is on disk.
`for_consumer(consumer, codespace)` returns that consumer's positions and trip updates,
cleaned once for everyone: `start_date` rewritten to `YYYYMMDD` (the trip updates often
send `YYYY-MM-DD`), and a trip with a position keeps only that run's updates. Each
codespace's timetable (Vy's is 66 MB) goes to `.storage/saw_entur_<codespace>.zip` on its
own thread, checked by HEAD at most daily; `static_version(codespace)`,
`static_path(codespace)` and `routes(codespace)` let each consumer distill its own cut.
Share one client per Home Assistant with `reference/shared_entur.py` (0.2.27). Needs the
`gtfs` extra.

## `saw_livetrack.trafikverket` - Sweden's trains (Trafikverket)

One poller for every Live Track integration that draws Swedish trains, with each user's own free key
(`register(consumer, brand, key)`; the oldest key is used, a refused one given up on after 10 minutes, as the
other keyed clients). Each poll reads the positions as `changeid` deltas, the announcements of each run newly
seen whole (a positioned train's run is its advertised number and run date), and the rows of the claimed runs
modified since the last answer: a day's announcements (about 69,000 rows) are never read whole. Each run goes to
ONE consumer and brand by its traffic type and product: `Tåg` to `intercity` under its brand (`sj`,
`oresundstag`, ...), `Pendeltåg` and Arlanda Express to `commuter`, `Buss` to `transit`; Vy's own trains to
nobody (Norway's). `for_consumer(consumer, brand)` returns that brand's positioned runs with the calls of the trip
each train is on; `stations()` the stations, read daily to `.storage/saw_trafikverket_stations.json`. Share one
client per Home Assistant with `reference/shared_trafikverket.py` (0.2.31). No extra needed.

## `saw_livetrack.irish_rail` - Ireland's trains (Irish Rail)

Irish Rail's keyless realtime API (`getHaconTrainsXML`, undocumented; the documented `getCurrentTrainsXML` when it
fails), read once a minute for every consumer and split by the train code's prefix: A and B to `intercity`, P and D to
`commuter`, E (DART) and `BUS` to `transit`. Positions of 0,0 are no position; times are Irish local time. Also the
stations (weekly, `.storage/saw_irish_rail_stations.json`) and the National Transport Authority's Irish Rail GTFS
(daily HEAD, `.storage/saw_nta_gtfs_irish_rail.zip`), each kept on disk. Share one client per Home Assistant with
`reference/shared_irish_rail.py` (0.2.32). No extra needed (`gtfs` brings tzdata where the OS has none; without it
Ireland's own summer-time rule is used).

Since 0.2.34 the timetable carries every train and Irish Rail's reports correct it (its positions are signalling
points, minutes apart, and some lines are not tracked at all): `read_timetable(zip, consumer, today)` gives a
consumer's trips, calls and service dates from the NTA's zip; `join_stations` matches the API's stations to the
timetable's stops; `RunTracker().step(trains, now, table, stations)` returns each run drawn this poll, keyed
`<code>-<day>`, with its last reported delay and where it is (standing at, or running from, a call). A report counts
only when it is that run's (origin time, not a ghost, not an hour early); its last location is a floor. Direction,
look and what is published stay with each consumer.

## `saw_livetrack.timetable` - where a train is by its timetable

For a railroad whose positions are scarce or absent (0.2.34). `call_times(calls)` gives each call one arrival and one
departure: its actual, else expected, else aimed time plus the delay last known before it, refusing an arrival
faster than 0.3 of the scheduled stretch; `place(times, now)` says whether the train is standing at a call or
running from it toward the next, or not out; `service_base(day, tz)` is the GTFS service day's zero. No
dependencies.

## `saw_livetrack.ns` - the Netherlands (NS, with OVapi)

NS's Virtual Train positions (`/virtual-train-api/vehicle`, each user's own key from apiportal.ns.nl, header
`Ocp-Apim-Subscription-Key`), read once for every consumer and routed by the feed's `type`: IC and the regional ARR
trains to `intercity`, SPR to `commuter`. The feed has no fix time: `observed_at` is the poll that first saw a
CHANGED position, flagged `observed_at_source: "first_seen"`, never re-stamped while it stands. The track is NS's
SpoorKaart (station-to-station lines, daily, `.storage/saw_ns_spoorkaart.json`); the timetable OVapi's
`gtfs-nl.zip` (weekly, conditional, cut to rail as it is read, `.storage/saw_ovapi_nl_rail.json.gz`), which names
each train's trip by its number; delays OVapi's `trainUpdates.pb` every five minutes, conditional, backing off on
429 (one server for both). A regional train's company (`arriva`, `keolis`) is NS's DVS `vervoerder`, else its
brand's route. `for_consumer(name, operator)` gives each train with its trip, calls (expected times from the
updates) and `path` (SpoorKaart stations); `pair_lines()` the encoded lines; `next_call(calls, now)` the next stop
and delay. Share one client per Home Assistant with `reference/shared_ns.py` (0.2.35). The updates need the `gtfs`
extra.

Since 0.2.44, `train_look(train)` gives a consumer each train's marker: from 13 December 2026 OVapi names NS's line
numbers (`IC19`, `S41`), and the label is the line, filled in the line's colour on NS's Spoorkaart, keyed on owner AND
line (NS's IC23 and Blauwnet's IC23 are two lines), with a ring by shade (black outside white, grey or black), the
night lines in two versions, a pill (`marker_shape: "pill"`) for IC, ICD and RE and a disc for S, RS and RB. A train
the table does not name keeps NS's yellow and blue and its number; a regional one the card's own look. A station is
named from the stop a train calls at, not from a bus stop in the same stop area.

Since 0.2.45 the look switches itself: every train carries `lines_live`, true from 13 December 2026 on the Dutch
calendar, and before that `train_look` gives NS's yellow disc and the train number, the look until then. Each NS
train also carries `line_note` for the hover: before the switch the line that will run its service ("IC31 from 13
Dec"), after it, through the 2027 timetable, the 2026 series whose service its line runs ("was series 3500").
The series-to-line table (`SERIES_2026_TO_LINE`) is matched by service, end stations first, because NS renumbered
whole services for 2027: series 3500 (Dordrecht-Venlo) becomes IC31, not IC35.

## `saw_livetrack.transport_vic` - Transport Victoria

The GTFS Schedule is one zip of numbered folders, and a consumer takes only its own
(`intercity` and `commuter` folder 1, `bus` folder 5) by HTTP Range. The address is read from the
portal's CKAN API each time, because it changes. Checked daily, fetched when the ETag
changes, the ETag held on every response and the CRC at the end; a 200 to a Range
request is abandoned unread. `static_path(consumer)` is the folder as a zip at
`.storage/saw_transport_vic_<folder>.zip`; no key needed. Realtime, V/Line's only so far,
with the user's own key (`KeyId`): fetched once for both its consumers, each handed only its
own routes (0.2.38): `for_consumer("commuter")` GEL, BAT, TRN, BGO and SER (V/Line's own
commuter class), `for_consumer("intercity")` every other route. `feed_newest(consumer)` is the
whole feed's newest fix, for the frozen-feed rule. Share one client per Home Assistant with
`reference/shared_transport_vic.py` (0.2.23, unchanged). Realtime needs the `gtfs` extra.

## `saw_livetrack.vline` - V/Line's feed rules

Moved from Live Track Intercity Rail in 0.2.38, for every consumer of the feed. V/Line's
positions run on the timetable, not the train: a trip leaves the feed about a minute after its
scheduled arrival wherever the train is, and every fix freezes at about 23:58. `VLineRuns`
keeps each run on its last accepted fix when its row goes (`Report.held`), reads a frozen feed
from the whole feed's newest fix, refuses flips over 70 m/s (confirmed after 30 minutes) and
older fixes, finds the one timetable trip for a live trip id the timetable lacks, and ends a
run when its terminal's forecast passes, it is cancelled, or good answers stop carrying it.
`next_stop` is the timetable plus the update's delay, never the origin. A consumer hands it
its own timetable behind four names (`Timetable`); the look, lateness and how a stale fix is
drawn stay with the consumer. Needs the `gtfs` extra.

`TimetableFallback` (0.2.57) is for the day the feed dies. On 30 December 2026 it answered HTTP 200 for hours with one
parked train and empty trip updates. When the newest fix in the whole feed is over 20 minutes old and three or more of
a consumer's trains should be out, `step()` says `dead` and returns every one of them placed by the timetable
(`Scheduled`), under the identity its live train has, with its last known lag; a live row takes its train back at once,
and two fresh polls end it (`back`). No train is in both lists. A timetable knows nothing of cancellations, so
`mark_timetable` marks each one: the word "Timetable", half strength, and why in the hover.

## `saw_livetrack.adelaide_metro` - Adelaide Metro (South Australia)

New in 0.2.39. One poller for every Live Track integration that draws Adelaide Metro's vehicles: one keyless
GTFS-Realtime feed carries trains, trams, metro and school buses, regional coaches and a ferry, and each vehicle goes
to one consumer by its route's `route_type` in the timetable: `commuter` rail (2), `transit` tram (0), metro bus (3),
school bus (712) and ferry (4), `bus` regional coach (701). Until the first timetable attempt ends every consumer gets
an empty feed, so a bus is never drawn as a train. The timetable zip is kept (`static_zip()`) and downloaded again
only when `version.txt` changes (`static_version()`, read at most hourly). 0,0, rows without a trip or a route, and a
vehicle's older copy in one body are dropped. Shared registration: `reference/shared_adelaide_metro.py`. Credit, as
South Australia asks: "Adelaide Metro - Department for Infrastructure and Transport, South Australia" (CC BY 4.0).
Needs the `gtfs` extra.

## `saw_livetrack.transperth` - Western Australia, from the timetable

New in 0.2.40. Perth publishes no realtime, so every vehicle is drawn from the Public Transport Authority's static GTFS
(one zip for Transperth's trains, buses and ferry, Transwa and the regional town buses). One copy of the 27 MB zip on
disk per Home Assistant (`.storage/saw_transperth_gtfs.zip`), checked daily with a HEAD and downloaded again only when
its Last-Modified changes (`static_path()`, `static_version()`). `consumer_of(agency_id, agency_name, route_type)`:
`commuter` Transperth's trains, `intercity` Transwa's trains, `transit` Transperth's buses and ferry, `bus` the rest.
`cut(raw, consumer)` keeps one consumer's routes with every header and cell stripped (the PTA's `stops.txt` header has
a space after each comma); `read_timetable()` gives the stops, routes, trips, calls and service dates;
`scheduled_runs(table, now)` places every run by its aimed times (`saw_livetrack.timetable`), Western Australian time
(UTC+8, no daylight saving). Shared registration: `reference/shared_transperth.py`. The licence asks whoever passes the
data on to state that it is "available free of charge from www.transperth.wa.gov.au" (`ATTRIBUTION`); no PTA trademark
is used with the data. Stdlib only.

## `saw_livetrack.map_card` - one map card, many integrations

Every Live Track integration ships the released
[Live Track Map Card](https://github.com/StrausbergAutomationWorks/LiveTrackMapCard),
serves it and offers it; the instance loads the highest version, from exactly
one dashboard resource row. This module decides: it reads the version stamped
on the bundle's first line, orders versions by SemVer precedence (build
metadata ignored, ties keep what is registered), builds and parses the
resource URL (`?v=` percent-encoded), and plans the change to the row. It never
touches a row under `/hacsfiles/`, and it updates rows in place rather than
adding them. No dependencies, no Home Assistant import. Each integration
copies `reference/shared_map_card.py` verbatim for the Home Assistant calls
(0.2.8).

## `saw_livetrack.exposed` - a marker that goes leaves no record

Home Assistant keeps a record, for the voice assistants, of every entity without
a unique ID it has seen, for 30 days after the entity went, and writes them all
again when one is added. Map markers come and go by the thousand.
`forget(hass, entity_id)`, after a marker is removed, takes its record;
`sweep(hass, prefixes)`, at setup, those of the markers that were there when Home
Assistant last stopped. Only a record that says "not exposed" and nothing else is
taken, and only while no entity has that ID. It reads Home Assistant's internals:
where they are not as expected, it does nothing and raises nothing. No
dependencies, no Home Assistant import (0.2.61).

## `saw_livetrack.aircraft_icons` - aircraft marker icons

The marker icons of the Live Track aircraft integrations, so each draws an
aircraft the same way: the ICAO type designator to icon table, the SVG
artwork, `render()` (fill by owner class, a dark edge, gentle shading,
police lights, a size ramp by ADS-B emitter category), and `ART_REV`, the
picture revision a consumer puts in its URLs. Each integration serves the
pictures from its own view; `picture_query()` gives the query string. No
dependencies, no Home Assistant import (0.2.11). Since 0.2.12 the lights take
a mode: `True` pairs them with the fill (the blue wig-wag on the police white,
the red/blue glow on any other), `"glow"` and `"wigwag"` say which, and the
query carries it as `l=g` or `l=w`; `lights_from_query()` reads it back, the
old `l=1` included. Since 0.2.16 `"charter"` (`LIGHTS_CHARTER`, `l=c`) draws a
steady glow, blue inside and red outside, for an ICE Air charter airframe.

## `saw_livetrack.enforcement_list` - the EnforcementAircraft list

Reads the public [EnforcementAircraft](https://github.com/StrausbergAutomationWorks/EnforcementAircraft)
list (release `data`) once per Home Assistant instance: `shared(hass.data,
cache_path)` gives the one reader, `refresh(session)` checks `SHA256SUMS`
first and fetches the list only when it changed, installing it only when its
bytes match. A failure keeps the cached copy (`.storage/saw_enforcementaircraft.json`),
which never expires. Lookups by Mode S hex: `status()`, `is_sourced()`,
`hexes(*statuses)`. Statuses: `SOURCED`, `DETECTED`, `CHARTER` (`ice_air_charter`,
0.2.16: an airliner that flies ICE Air charters and other work too) and
`CLEARED`; `WATCHED` is every one but cleared, and `CHARTER_LABEL` ("ICE Air Charter?") is the
label every consumer prints for a charter. `ice_air_callsign(callsign, hex)` (0.2.18) says
whether THIS flight broadcasts ICE Air's call sign: `"VELUX"`, `"GXAUX"` or `"UX"` (each + 2 digits, the last two 0.2.22), `"TYSON"`
(TYSON + 2 digits), `"TYS"` (TYS + 1-4 digits) or `"NASH"` (NASH + 2 digits, 0.2.47; in use since November 2026), on a US Mode S address only (A00000-AFFFFF) and
never for AA3410, else `None`; a carrier's own designator (GXA, BBQ) says nothing either way. While
it does, a consumer prints `CHARTER_FLIGHT_LABEL` ("ICE Air Charter"), without the question
mark. Per flight only: it says nothing about the airframe's next flight. A status the reader does not
know is installed as given, so a newer list never breaks an older reader. The consumer passes its own aiohttp session, made with
`SESSION_KWARGS` (GitHub's release redirect carries a header over aiohttp's
default 8,190-byte limit). No Home Assistant import, no aiohttp import (0.2.12).

Most of the icons are by **[ADS-B Radar](https://adsb-radar.com)**, from its
[SVG aircraft icon set](https://adsb-radar.com/help/icons.html), used under
the author's terms, which ask for a backlink to ADS-B Radar. They are not
covered by this package's MIT licence, which covers the code; the icons drawn
for this project were donated to ADS-B Radar and are under the same terms.
Which is which, and what was changed:
[`src/saw_livetrack/aircraft_icons/ATTRIBUTION.md`](src/saw_livetrack/aircraft_icons/ATTRIBUTION.md).

## `saw_livetrack.adsb_poll` - one ADS-B poll per instance

The aircraft integrations ask adsb.fi through one poller per Home Assistant
instance (`shared(hass.data)`), because a free feed's rate limit is counted per
IP address, not per integration. Each consumer names the Mode S hexes it wants
(`set_hexes`) and one request a minute asks for all of them (`hex_round`); a
circle (`circle`) asked again within a few seconds by anyone is answered from
the same request; a consumer's circle lying wholly inside another consumer's
recent answer is answered from that answer, filtered by distance, with no
request at all (0.2.14); every request to one source is spaced a second apart; and
one HTTP 429 backoff covers every consumer. Each consumer says which aircraft
it draws (`claim`) so another can leave them alone (`claimed_by_others`). The
circle's sources are the caller's choice; the hex request goes to adsb.fi, and
to adsb.lol only while adsb.fi is failing (0.2.24). A source that keeps failing
in any other way (a timeout, a broken connection, another status) gets a skip
window like a 429's, so one hung feed does not stall every consumer, and the log
carries one WARNING when a source starts failing and one when it has answered
again. No Home Assistant import, no aiohttp import (0.2.13).

adsb.lol takes an API key in the `x-api-key` header; without one it allows 500
requests a day per IP address. A consumer passes its user's own key with
`set_key(consumer, key)` and it is sent on every adsb.lol request, never to adsb.fi;
`key_status()` says `none`, `set` or `refused`. A key adsb.lol refuses (HTTP 401, a
wrong or expired key) is not a failing feed: the request is asked again at once
without it, one WARNING is logged, and that key is not sent again until a different
one is set (0.2.36).

## `saw_livetrack.adsbdb` - one route lookup per instance

A route for an airline call sign from [adsbdb](https://www.adsbdb.com), through one client per Home Assistant instance
(`shared(hass.data)`), because adsbdb counts requests per address, not per integration. `route(callsign)` answers from
memory and queues an airline call sign not seen before (`any_shape=True`: any call sign of 4 to 8 letters and digits); `async_drain(session)` works the queue in the background, one request at
a time, a second apart, at most 200 an hour, and pauses 15 minutes after an HTTP 429. `choose(...)` gives the route out
only when it fits where the aircraft is. Publish `ATTRIBUTION` with it. Beside it: `aircraft_types` (a type
designator's name), `airport_display` (the code and name to show) and `arrival` (an estimated arrival). No Home
Assistant import; aiohttp only when it asks (0.2.47).

## `saw_livetrack.rejseplan` and `saw_livetrack.dataudveksleren` - Denmark's trains

Denmark publishes no train positions. It publishes one national timetable (Rejseplanen's GTFS, with every train's line)
and live times (SIRI-ET, one dataset per railroad).

`rejseplan.RejseplanClient(cache_dir)` fetches the timetable once per Home Assistant instance, keeps only the railroads
in `FEEDS` and their replacement buses in `saw_rejseplan_rail.sqlite` (15 MB of a 52 MB download, which is deleted) and
asks once a day whether there is a newer one. `load_table(path, feed, today)` gives one railroad's trains, `LiveTimes`
holds what the messages said (each message carries only what changed, so it is saved and loaded across restarts:
`LiveFeed(dataset, storage_dir)` does both, with an `inbox` for the reader below and `take(now)` for the poll, 0.2.49),
`Index` joins a message's train to the timetable's, and `runs_now(...)` gives the trains on the way with their times
corrected. Publish `ATTRIBUTION` with it.

`dataudveksleren.FeedReader(session, tenant, client, secret, dataset, subscription, on_message)` empties one subscription into
`on_message(body)` over HTTPS, with the user's own service account from [Dataudveksleren](https://du-portal-ui.dataudveksler.app.vd.dk);
`check(...)` says before setup whether the four values work. A message is gone from the subscription once read, so each
Home Assistant needs a subscription of its own (0.2.48).

## `saw_livetrack.ais`, `saw_livetrack.openwaters` and `saw_livetrack.aisstream` - AIS, once per instance

`saw_livetrack.ais` is the shape every AIS source yields (`Observation`, units in the field names, None
for anything a transmitter left unavailable), the rate-of-turn decode (`rot_to_dps`), what a transmitter
is (`object_kind`: vessel, net buoy, aid to navigation, base station, SAR aircraft, distress beacon) and the
MMSI join table for static data (`StaticCache`). Moved from Live Track Ships in 0.2.19.

`saw_livetrack.openwaters` reads [Open Waters AIS](https://openwaters.io/ais/) through one client per Home
Assistant instance (`shared(hass.data)`), with the same API the aisstream client had: an AREA connection, the
union of every area consumer's boxes (`add_area`), and a VESSELS connection, the union of every list
consumer's MMSIs, sent without a box (`add_vessels`), at most two per token. Observations go to the consumers
whose boxes hold them (and whose list names them), labelled with that consumer's domain; each carries the
service's credit line for its record in `extra["attribution"]`. Boxes go out as `[minLat, minLon, maxLat,
maxLon]`, corners ordered; the service does not wrap the antimeridian, so a crossing box must come in split.
A subscription replays the last known positions first (`snapshot`). `mint_token(session, seed)` asks the
service for a free personal token for an Ed25519 key made on the instance (`new_key_seed()`): no account, no
email, no expiry. Without a token a connection is anonymous: 100 square degrees and 10 MMSIs; with a personal
token, 400 and 50 (`limits_for`, `area_sq_deg`, `Client.area_in_use`). No Home Assistant import; aiohttp only
when it connects, `cryptography` only when a key is made (0.2.46).

`saw_livetrack.aisstream` (ending: aisstream.io closed to new keys and stops on 31 December 2026; kept for one
release so nothing pinned to it breaks) reads [aisstream.io](https://aisstream.io) through one client per Home
Assistant instance (`shared(hass.data)`). aisstream gives each connection one subscription, and an MMSI
filter applies to every box in it, so the client holds at most two connections per API key: an AREA
subscription, the union of every area consumer's boxes (`add_area`), and a VESSELS subscription, the
union of every list consumer's MMSIs, at most 200 (`add_vessels`). Each observation goes to the consumers
whose boxes hold it (and whose list names it), labelled with that consumer's domain. A change of
consumers replaces the subscription on the open connection, at most once a second; the last consumer of
a connection closes it. Static messages feed one `StaticCache` (`client.statics`). Each user brings their
own aisstream API key. No Home Assistant import; aiohttp only when it connects (0.2.19).

Each consumer says which vessels it draws (`claim`) so another can leave them alone (`claimed_by_others`;
`release`, and `remove` drops a consumer's claims), as on `adsb_poll`. A VESSELS consumer with no valid MMSI
is refused, since aisstream would read an empty MMSI filter as none at all (0.2.20). The Open Waters client
keeps both rules.

## `saw_livetrack.enforcement_vessels` - the EnforcementVessels list

Reads the public [EnforcementVessels](https://github.com/StrausbergAutomationWorks/EnforcementVessels)
list (release `data`) once per Home Assistant instance: `shared_list(hass.data, cache_path)` gives the one
reader, `refresh(session)` checks `SHA256SUMS` first and fetches the list only when it changed, installing
it only when its bytes match. A failure keeps the cached copy (`.storage/saw_enforcementvessels.json`),
which never expires. Lookups by MMSI: `vessel()` (status, name, agency, the entry's short form, hull) and
`watched()` (every MMSI not cleared: what a VESSELS subscription asks for); `theatre(lat, lon)` gives the
box where the list says the work happens, if any. A status the reader does not know is installed as given.
No Home Assistant import, no aiohttp import (0.2.20; moved from Live Track SALT).

The look of a listed vessel, the same for every integration that draws one (0.2.21; moved from Live Track
Ships): `listed(reader, mmsi)` (the row, unless cleared), `label(v)` (the entry's short form, else the agency,
else "Listed vessel", at most 22 characters), `name(v, ais_name)` and `operator_short(v)` for the hover's first
line, `attributes(v, ais_name)` (unknown values omitted), `lights(v)` (the glow on a sourced row), `LIST_TONE`
(`"mil"`, the Coast Guard's army green in `saw_livetrack.aircraft_icons`) and `attribution(base)`, the
source's credit followed by the list's ODbL line (`LIST_ATTRIBUTION`). The picture stays the integration's.

## `saw_livetrack.faa_registry` - the FAA registry, once per instance

The FAA's [Releasable Aircraft Database](https://registry.faa.gov/database/ReleasableAircraft.zip),
read once per Home Assistant instance for the aircraft integrations (0.2.15): `shared(hass.data,
storage_dir)` gives the one registry, `load()` reads the caches (`.storage/saw_faa_gov_aircraft.json`,
`saw_faa_owners.sqlite`), and `refresh(session)` downloads the archive when the cache is a week old or
of an older rule, under one lock, so two integrations never download it twice. A failure keeps the
tables in use; the owner table never breaks the government one. `lookup_government(hex)` gives a
government registrant's registration, owner, owner class (`categorise`: federal law enforcement,
law enforcement, Coast Guard, military, fire and EMS, ...) and, for law enforcement, a short name
(`operator_short`: DHS, CBP, ICE, FBI, USMS, DEA, ATF, USSS, USCG, DOJ, or a state or local force
shortened to 22 characters). `lookup_owner(hex)` gives any registration's title holder.
`from_feed_flags()` reads the feed's military and PIA flags. The data comes from the FAA, which
withholds what 49 U.S.C. 44114 requires before it publishes; nothing is shipped. No Home Assistant
import, no aiohttp import.

## `saw_livetrack.airlines` - the airline behind a callsign

`lookup_operator(callsign)` gives `(designator, operator name)` for an airline callsign (`UAL308` -> `("UAL", "United Airlines")`), `(None, "Private")` for a US registration. `airline_short(callsign)` gives the name a person reads on the map's hover, "United" in "United 1678", for a known designator followed by a flight number (7 characters at most): a single-brand regional by its brand (`ENY` -> American Eagle), a multi-brand one by its operator (SkyWest, Republic). `None` for a special callsign (TROY329, VELUX55) or a registration. A hand-kept table of about 160 designators; moved here from Live Track Aircraft in 0.2.17 so Live Track SALT reads the same one.

## Data attribution

Train data is provided by **[Amtraker](https://amtraker.com)** and is licensed
under the [Open Data Commons Attribution License (ODC-By) v1.0](https://opendatacommons.org/licenses/by/1-0/).

Time-zone boundaries (`saw_livetrack.zones`) are from
**[Timezone Boundary Builder](https://github.com/evansiroky/timezone-boundary-builder)**,
embedded in tzfpy, and are licensed under the
[Open Database License (ODbL) v1.0](https://opendatacommons.org/licenses/odbl/1-0/).
`zones.DATA_VERSION()` names the release.

Finnish rail data (`saw_livetrack.digitraffic_rail`) is from **Fintraffic /
[digitraffic.fi](https://www.digitraffic.fi/en/railway-traffic/)**, licensed under
[Creative Commons Attribution 4.0](https://creativecommons.org/licenses/by/4.0/).

Spanish rail data (`saw_livetrack.renfe`) is from **[Renfe](https://data.renfe.com/)**,
licensed under
[Creative Commons Attribution 4.0](https://creativecommons.org/licenses/by/4.0/).

Transport for NSW data (`saw_livetrack.tfnsw`, `saw_livetrack.tfnsw_city`) is from **[Transport for NSW](https://opendata.transport.nsw.gov.au/)**,
and Victorian data (`saw_livetrack.transport_vic`, `transport_vic_city`) from **[Transport Victoria](https://opendata.transport.vic.gov.au/)**,
both licensed under
[Creative Commons Attribution 4.0](https://creativecommons.org/licenses/by/4.0/). Each user brings their own key;
nothing here redistributes the data.

Canberra data (`saw_livetrack.transport_canberra`) is from
**[Transport Canberra](https://www.transport.act.gov.au/contact-us/information-for-developers)**, released under a
Creative Commons BY licence. Each user brings their own key; nothing here redistributes the data.

Norwegian rail data (`saw_livetrack.entur`): contains data under the
[Norwegian licence for Open Government data (NLOD)](https://data.norge.no/nlod/en/2.0)
distributed by **[Entur](https://developer.entur.org)**. Nothing here redistributes the data.

Swedish rail data (`saw_livetrack.trafikverket`) is from **[Trafikverket](https://data.trafikverket.se)**,
released under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/). Each user brings their own key;
nothing here redistributes the data.

The enforcement-aircraft list (`saw_livetrack.enforcement_list`) contains
information from **[EnforcementAircraft](https://github.com/StrausbergAutomationWorks/EnforcementAircraft)**,
which is made available under the
[Open Database License (ODbL) v1.0](https://opendatacommons.org/licenses/odbl/1-0/).

The enforcement-vessels list (`saw_livetrack.enforcement_vessels`) contains
information from **[EnforcementVessels](https://github.com/StrausbergAutomationWorks/EnforcementVessels)**,
which is made available under the
[Open Database License (ODbL) v1.0](https://opendatacommons.org/licenses/odbl/1-0/).

Aircraft positions (`saw_livetrack.adsb_poll`) are from **[adsb.fi](https://adsb.fi)**,
and from **[adsb.lol](https://adsb.lol)** (ODbL v1.0) where a consumer asks it and for the hex
request while adsb.fi is failing; each consumer credits the feeds it uses.

Flight routes (`saw_livetrack.adsbdb`) are from **[adsbdb](https://www.adsbdb.com)**; its route data is the work of
David Taylor (Edinburgh) and Jim Mason (Glasgow) and may not be copied or republished without David Taylor's
permission. Nothing of it is in this package: each install asks for itself, keeps the answers in memory only, and
credits them (`ATTRIBUTION`) on every aircraft that shows a route.

Vessel positions (`saw_livetrack.openwaters`) are from **[Open Waters AIS](https://openwaters.io/ais/)**,
which aggregates AISHub, volunteer receivers, BarentsWatch (NLOD), Fintraffic Digitraffic (CC BY 4.0) and
others; each record carries the credit line its consumer displays. Personal use is free under the
service's tiers; each data source keeps its own licence and attribution
([openwaters.io/ais](https://openwaters.io/ais/#license)). Until 31 December 2026, `saw_livetrack.aisstream`
reads **[aisstream.io](https://aisstream.io)**, which publishes no terms of use.

Irish rail data (`saw_livetrack.irish_rail`) is from **Irish Rail** (irishrail.ie), which publishes its
realtime API "as is" with no licence stated, and the timetable from the **[National Transport Authority](https://www.transportforireland.ie/transitData/PT_Data.html)**, CC BY 4.0, provided as is.

Dutch train positions and track (`saw_livetrack.ns`) are from **NS** ([apiportal.ns.nl](https://apiportal.ns.nl/)),
read with each user's own key; the timetable and delays from **[OVapi](https://gtfs.ovapi.nl/)**, CC0.

## Disclaimer

Independent project. Not affiliated with, endorsed by or connected to Amtrak,
VIA Rail Canada, Brightline, VR, Fintraffic, Renfe, Transport for NSW,
Transport Victoria, Entur, Trafikverket, Irish Rail (Iarnród Éireann), the
National Transport Authority, NS, Arriva, Keolis or OVapi.

## Tests

```
python tests/test_track.py
python tests/test_amtraker.py
python tests/test_shared_coordinator.py
python tests/test_digitraffic_rail.py
python tests/test_map_card.py
python tests/test_shared_map_card.py
python tests/test_renfe.py
python tests/test_tfnsw.py
python tests/test_tfnsw_sydneytrains.py
python tests/test_transport_vic.py
python -m unittest tests.test_vline
python tests/test_aircraft_icons.py
python -m unittest discover -s tests -p "test_gtfs_*.py"
python -m unittest discover -s tests -p "test_enforcement_list.py"
python -m unittest tests.test_adsb_poll
python -m unittest tests.test_adsbdb
python -m unittest tests.test_aisstream
python -m unittest tests.test_openwaters
python -m unittest tests.test_enforcement_vessels
python -m unittest tests.test_zones
python -m unittest tests.test_entur tests.test_shared_entur
python -m unittest tests.test_trafikverket tests.test_shared_trafikverket
python -m unittest tests.test_irish_rail tests.test_shared_irish_rail tests.test_irish_rail_runs
python -m unittest tests.test_timetable
python -m unittest tests.test_tfnsw_city
python -m unittest tests.test_transport_canberra
python -m unittest tests.test_transport_vic_city
python -m unittest tests.test_exposed
python tests/test_ns.py
```

The first four, `test_tfnsw_sydneytrains.py`, `test_aircraft_icons.py` and `test_ns.py` are scripts that exit non-zero on a failed check; run them
directly, not through `unittest discover`.

## Licence

MIT, except the ADS-B Radar aircraft icons, which are under their author's
terms: see `src/saw_livetrack/aircraft_icons/ATTRIBUTION.md`.
