# Snowkite layer: data contract

Owner request (2026-11-28): a map layer showing snowkite zones and events, with a zone report for each zone. Then
mark every outstandingly ideal snowkite zone in the United States from snow and ice conditions, wind, terrain and
access, and build on that to suggest multiday snowkite expeditions across the US and Alaska.

The project rules in `CLAUDE.md` apply in full. Every displayed value carries `source_id`, `as_of` and `confidence`.
A value that cannot be sourced is `null`. Individual people are never listed. Editorial text (summaries, advice,
expedition write ups) is drafted only from cited sources and stays `status: draft` until Alexandre marks it
`reviewed`; drafts never render in production. A score is a computed value, never a fact: it carries
`confidence: estimated` and shows its inputs.

## Phases

| Phase | What | Data |
|---|---|---|
| 24 | Snowkite layer: established zones, snowkite events, zone reports | `data/raw/snowkite/zones_*.yaml`, `data/raw/events/snowkite*.yaml` |
| 25 | Ideal zones: criteria from sources, a score from sourced inputs, every outstanding zone marked | `docs/map/snowkite-criteria.md`, `config/definitions.yaml` `snowkite`, `data/raw/snowkite/candidates_*.yaml` |
| 26 | Multiday expeditions across the US and Alaska | `data/raw/snowkite/expeditions_*.yaml` |

## Raw zone files: `data/raw/snowkite/zones_<lane>.yaml`

```yaml
batch: snowkite-zones-<lane>
researched_date: 2026-11-28
sources:
- id: snowkite-<lane>-<topic>          # unique across all snowkite files
  url: https://...
  title: Page title as shown
  accessed_date: 2026-11-28
  note: From a search result for this page; page not opened.   # only when it was not opened
zones:
- id: mille-lacs-lake-mn               # lowercase words and hyphens, stable
  name: Mille Lacs Lake
  status: established                  # established (kiters use it, a source says so) | candidate (phase 25)
  kind: lake                           # lake | reservoir | plateau | valley | glacier | prairie | dunes | alpine_basin | river | other
  state: MN                            # two letter code; for an area crossing states, the state of the center
  location: {lat: 46.2, lon: -93.6, precision: area, source_id: ..., as_of: ..., confidence: ...}   # precision: spot | area | region
  elevation_ft: {value: 1250, source_id: ..., as_of: ..., confidence: ...}     # optional
  surface: [frozen_lake]               # frozen_lake | open_snowfield | glacier | alpine_basin | prairie | frozen_river | dunes_snow
  months: {value: [12, 1, 2, 3], note: "Ice usually safe January to early March", source_id: ..., as_of: ..., confidence: ...}
  wind: {value: "Open fetch in every direction; north and northwest winds after cold fronts are the usual kite wind", source_id: ..., as_of: ..., confidence: ...}   # facts only, at most 240 characters
  snow_ice: {value: "...", source_id: ..., as_of: ..., confidence: ...}       # at most 240 characters
  terrain: {value: "...", source_id: ..., as_of: ..., confidence: ...}        # at most 240 characters
  hazards: [{value: "Pressure ridges and open water near river inlets", source_id: ..., as_of: ..., confidence: ...}]
  access: {road: "Public landing off Highway 169", parking: "...", fees: "...", permit: "...", source_id: ..., as_of: ..., confidence: ...}   # every field optional, sourced as a block
  website: {value: https://..., source_id: ..., as_of: ..., confidence: ...}    # a club, school or official page
  events: [event ids from data/raw/events/*.yaml]                                # optional links
  report:
    status: draft                      # draft | reviewed; only reviewed renders in production
    summary: "Two or three plain sentences from the cited sources."
    source_ids: [...]
    reviewed_date: 2026-12-03          # optional; set by python -m pipeline.review apply (docs/map/REVIEW.md)
    review_note: "..."                # optional; the owner's note from a review
```

* Facts (wind, snow_ice, terrain, hazards, access) render as soon as they pass validation. Only the `report.summary`
  waits for review. A zone with no `report` still shows its facts.
* A zone needs at least one source that names snowkiting there. A road or a lake that merely looks windy is a
  candidate, not an established zone.
* Changes 2026-11-28 (coordinator, from the first research files): `location` is optional. A zone without one still
  validates, lists and searches with a "no map point yet" note and draws no marker; the build warns with the count.
  `surface` and `months` are optional too. A `region` point (a town center standing in for a lake) draws a larger,
  softer marker and the panel says "approximate location". An event joins a zone when the zone lists its id in
  `events` or when the event's venue id equals the zone id or starts with it.
* Coordinates: `spot` when a source names the launch or parking point, `area` for the lake or plateau center from
  Wikipedia or an official page, `region` for a broad range.

## Events

Snowkite events use the existing contract (`docs/map/EVENTS.md`) in `data/raw/events/snowkite*.yaml`, discipline
`snowkiting`, venue a zone's place (a resort id when the event is at a resort, else a `venues:` record). Adults only.
A zone's `events:` list links its events by id.

## Candidates, scoring and expeditions (phases 25 and 26)

Written when those phases start, after `docs/map/snowkite-criteria.md` fixes what the sources say makes a good spot.
Every threshold and weight lives in `config/definitions.yaml` `snowkite`; wind comes from ERA5 10 m winds computed
for each zone (a computed value, `confidence: estimated`); snow from SNOTEL and NOAA normals already in
`data/raw`; terrain from the Terrain Tiles extract; access from sourced research.

## Zone outlines (owner request 2026-11-28: "Outline the zones")

A zone draws as its outline on the map, with its mark at the center, once an outline exists.

* Raw file: `data/raw/snowkite/terrain/zone_outlines.json`, written by `python -m pipeline.snowkite_terrain outlines`
  from the land cover and elevation data that module already reads:
  `{"source_ids": [...], "as_of": "...", "confidence": "estimated", "outlines": {"<zone id>": {"method": "lake" |
  "open_patch" | "none", "rings": [[[lon, lat], ...]], "acres": 12345, "note": "..."}}}`.
  * `lake`: the water body at or nearest the zone point (for lake, reservoir and river zones), at most 60 points a
    ring, largest ring first; islands are dropped.
  * `open_patch`: the connected open, low angle ground (the kiteable mask) containing or nearest the zone point,
    cut at a sensible reach around the point so a prairie zone does not become a whole basin; the note says the reach.
  * `none`: no point, a `region` precision point, or nothing found within the search reach; the zone keeps its mark.
* An outline is computed from data, so it carries `confidence: estimated` and the panel says "Outline traced from
  land cover and elevation data".
* Build: `pipeline/snowkite.py` reads the file when present and adds `outline: {method, rings, acres, source_ids,
  as_of, confidence}` to the zone in `data/build/snowkite.json`. A zone id in the file that matches no zone warns.
* Map: outlines draw as a thin line in the zone's surface color with a faint fill, under the zone marks, from the
  zoom where they are a few pixels wide; the fill fades out at close zoom like the jet stream band. Clicking inside
  an outline opens the zone. The same drawing is reused for ideal zone groups in phase 25.

## Video pins (owner request 2026-11-28: a pin for every snowkite YouTube video at its location)

* Raw files: `data/raw/snowkite/videos_<lane>.yaml`, one record per video found by the YouTube scan:

```yaml
batch: snowkite-videos-<lane>
researched_date: 2026-11-28
videos:
- id: yt-<video id>                    # the YouTube video id after "yt-"; unique across all video files
  url: https://www.youtube.com/watch?v=<video id>
  title: Title as shown                # as the search result shows it
  place: Strawberry Reservoir          # the place the title or description names
  state: UT
  zone_id: strawberry-reservoir-ut     # when the place is a zone in zones_*.yaml, else null
  location: {lat: 40.17, lon: -111.13, precision: area, source_id: wikipedia-strawberry-reservoir, as_of: ..., confidence: reported}   # Wikipedia coordinates of the named place; null when none; never guessed
  year: 2019                           # only when the result shows it
  accessed_date: 2026-11-28
  confidence: estimated
  note: From a search result for this page; page not opened.
sources:                               # only the Wikipedia pages used for coordinates
- {id: wikipedia-strawberry-reservoir, url: ..., title: ..., accessed_date: ...}
```

* A video is listed only when its title or description names snowkiting (kite skiing, snow kiting) at a place.
  Channel names and people's names are never recorded as fields; a title is kept as shown.
* A video with a `zone_id` and no location of its own takes the zone's point. A video with neither is listed under
  "Videos without a map point" and draws no pin.
* Build: `pipeline/snowkite.py` reads every `videos_*.yaml`, validates it (unique ids, a YouTube watch URL whose id
  matches, state codes, coordinates inside the US, zone ids that exist) and writes `videos` in `snowkite.json`, each
  with its resolved point and `point_from: video | zone | none`.
* Map: with the Snowkite layer on, each video with a point draws a pink pin (a new color in `snowkite.video` config,
  apart from the zone and event marks). Several videos at one place share a pin with a count. Clicking a pin lists
  its videos: title, year when known, the place, and a link that opens YouTube in a new tab. The map embeds no
  player and loads nothing from YouTube. A zone report lists its videos too. A "Videos" checkbox in the Snowkite
  box turns the pins on and off (on by default when the layer is on).

## Ideal zones (phase 25)

Computed zones, ranked from wind, snow, terrain and access data. `pipeline/snowkite_terrain.py` writes
`data/raw/snowkite/terrain/groups_<region>.json`; `pipeline/snowkite_ideal.py` reads them. Every value is a model
estimate (`confidence: estimated`), dated, with the sources of the terrain files.

* **Build files.** `data/build/snowkite_ideal.json` holds the first tier (outstanding). When the payload is larger
  than `snowkite.ideal.split_over_kb`, the next tier goes to `data/build/snowkite_ideal_good.json`. Each file
  carries the lists, tiers, labels, weights, months, the rider weight for kite sizes and the zones. `snowkite.json`
  carries a small `ideal` block (lists with colors, shapes and counts, tiers, files, mark size) so the box can show
  the group before any ideal file loads.
* **Link rule.** An ideal zone whose point lies inside an established zone's outline, or within
  `snowkite.ideal.match_km` of its point, gains `established_zone_id`; that established zone gains `ideal_zone_ids`.
* **Lists and tiers.** Three lists: Flat ice, Flat land, Freeride. A zone is kept when a list ranks it in a tier of
  `snowkite.ideal.tiers`. The Freeride list scores the freeride face in place of terrain.
* **Map group.** Inside the Snowkite box, a group "Ideal zones (computed)": one checkbox per list (all off by
  default) and a tier choice, Outstanding (default) or Outstanding and good. `map/js/kiteidealui.js` builds the
  group; `map/js/kiteideal.js` and the first tier's file load when a list is first turned on, and the good file only
  when the wider tier is chosen. Each list has a hollow mark (ring, square, triangle) in its own color from
  `snowkite.ideal.lists`, apart from the kite marks of the established zones and the pink video pins (contrast and
  color distance checked in `tests/pipeline/test_snowkite_ideal.py`). The second tier draws smaller and gives way
  where marks crowd; the first tier always draws. Outlines draw dashed through `drawOutlineSet` from zoom 5, under
  the established zones.
* **Panel.** Name, state, each list with rank and tier, the score with its five inputs as bars (wind of 35, surface
  of 20, terrain of 20, access of 15, season of 10), rider classes, season months, usable wind and prevailing
  direction by month, kite size by month for an 80 kg rider, acres and size rating, elevation, the freeride face
  (aspect, vertical, slope, upslope wind share), nearest road and airport, the wind basis in plain words, the land
  note ("Inside <unit name>. Check the unit's rules."), and a link to the established zone. A standing caution
  opens every panel: "A computed estimate from wind, snow, terrain and access data. Check ice thickness, avalanche
  conditions and land rules on site." The map states no legal conclusion about kiting anywhere.
* **Deep links.** `?kite=1&ideal=<list>[,<list>]` turns lists on; `&itier=good` widens the tier; `?izone=<id>` opens
  one zone and turns on the list and tier that show it.
