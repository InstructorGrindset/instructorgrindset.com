# Freestyle layer: data contract

Owner request (2026-11-28): a whole map layer for freestyle skiing, built like the other layers: terrain parks with
their theme, difficulty, size, uphill method, a cultural overview, nearby off snow progression, local freeski clubs
and teams, rail jams and comps, typical jump shape, and feature style (slopestyle, streetstyle, insurance affected).

The project rules in `CLAUDE.md` apply in full. Every displayed value carries `source_id`, `as_of` and `confidence`.
A value that cannot be sourced is `null`. Organizations and places only, never individual people. Editorial text
(the cultural overview) is drafted only from cited sources and stays `status: draft` until Alexandre marks it
`reviewed`; drafts never render in production.

## What goes on the map

| Thing | Where it comes from |
|---|---|
| Terrain parks | `data/raw/freestyle/parks_<lane>.yaml`, each park tied to a resort of `data/build/resorts.json` |
| Off snow progression | `data/raw/freestyle/offsnow_<lane>.yaml`: trampoline and foam pit gyms, airbags, dry slopes, water ramps, indoor snow, skateparks a source ties to ski or snowboard training |
| Clubs and teams | `data/raw/freestyle/clubs_<lane>.yaml`: freeski and snowboard clubs, teams and academies (organizations) |
| Rail jams and comps | the existing events data (`data/raw/events`), disciplines rail_jam, slopestyle, big_air, halfpipe, moguls, aerials, linked by resort |

## Raw park files: `data/raw/freestyle/parks_<lane>.yaml`

```yaml
batch: freestyle-parks-<lane>
researched_date: 2026-11-28
sources:
- id: freestyle-<lane>-<topic>         # unique across all freestyle files
  url: https://...
  title: Page title as shown
  accessed_date: 2026-11-28
  note: From a search result for this page; page not opened.   # only when it was not opened
parks:
- id: copper-mountain-woodward-central-park    # <resort id>-<park name>, lowercase words and hyphens
  resort_id: copper-mountain
  name: Central Park
  scope: park                          # park (default) | resort: a record that holds counts and facts a source gives for all of the resort's parks together; it is shown as the resort's park summary, not counted as a park
  theme: {value: "Woodward branded progression parks from small to pro line", source_id: ..., as_of: ..., confidence: ...}   # the park's stated idea or brand, at most 200 characters
  difficulty: {value: [small, medium, large], source_id: ..., as_of: ..., confidence: ...}   # sizes the resort labels: extra_small | small | medium | large | extra_large | pro
  size: {features: 60, acres: null, length_ft: null, jumps: 12, rails: 30, note: "...", source_id: ..., as_of: ..., confidence: ...}   # only counts a source states
  halfpipe: {value: "22 ft superpipe", source_id: ..., as_of: ..., confidence: ...}   # optional
  uphill: {method: chairlift, name: "Woodward Express", lap_note: "Dedicated park lift", source_id: ..., as_of: ..., confidence: ...}   # method: chairlift | rope_tow | t_bar | j_bar | platter | magic_carpet | gondola | hike | mixed
  jump_shape: {value: "Step downs and tabletops with long decks", source_id: ..., as_of: ..., confidence: ...}   # what a source says about shape: tabletop, step up, step down, hip, spine, gap; at most 200 characters
  feature_style: {value: [slopestyle, streetstyle], source_id: ..., as_of: ..., confidence: ...}   # slopestyle | streetstyle | jib | big_air | halfpipe | boardercross | natural | transition
  limits: {value: "Small and medium features only; no plans to add large features", source_id: ..., as_of: ..., confidence: ...}   # optional: a limit, removal or closure the operator states, with no reason needed (feature size caps, banned inverts, removed jumps, no halfpipe built)
  insurance: {value: "Jumps over 20 ft removed in 2021; the operator cited its insurer", source_id: ..., as_of: ..., confidence: ...}   # optional: only when the source itself ties a limit to liability or insurance
  park_pass: {value: "Park Smart orientation required", source_id: ..., as_of: ..., confidence: ...}   # optional
  builder: {name: "Snow Park Technologies", source_id: ..., as_of: ..., confidence: ...}   # optional: the park building company or crew (an organization)
  night: {value: true, source_id: ..., as_of: ..., confidence: ...}   # optional
  website: {value: https://..., source_id: ..., as_of: ..., confidence: ...}
  overview:
    status: draft                      # the cultural overview: draft | reviewed
    summary: "Two or three plain sentences from the cited sources on the park's scene and standing."
    source_ids: [...]
    reviewed_date: 2026-12-03          # optional; set by python -m pipeline.review apply (docs/map/REVIEW.md)
    review_note: "..."                # optional; the owner's note from a review
```

* A resort may have several parks; a resort with a source saying it has no terrain park gets no record.
* Every field except `id`, `resort_id` and `name` is optional. Never fill a count, a size label or a rule from
  memory: leave it out.
* `park_pass` holds an orientation or pass rule, or a park only lift ticket the resort sells.
* "Insurance affected": a limit the operator states goes in `limits`; it moves to `insurance` only when the source
  itself gives liability or insurance as the reason. The map states no cause of its own. The first two lanes found
  one stated limit and no source naming insurance.

## Off snow venues: `data/raw/freestyle/offsnow_<lane>.yaml`

```yaml
venues:
- id: woodward-park-city-ut
  name: Woodward Park City
  resort_id: woodward-park-city        # when the venue is a record of resorts.json, else null with a location
  kind: [trampoline, foam_pit, indoor_ramps, airbag]   # trampoline | foam_pit | airbag | dry_slope | water_ramp | indoor_snow | indoor_ramps | skatepark | gymnastics
  state: UT
  town: Park City
  location: {lat: ..., lon: ..., precision: venue | town, source_id: ..., as_of: ..., confidence: ...}   # Wikipedia or the venue page; never guessed
  programs: {value: "Ski and snowboard camps year round", source_id: ..., as_of: ..., confidence: ...}
  serves_resorts: [park-city, deer-valley]     # optional: resorts a source ties it to; otherwise the build links by distance
  website: {value: https://..., source_id: ..., as_of: ..., confidence: ...}
```

## Clubs and teams: `data/raw/freestyle/clubs_<lane>.yaml`

```yaml
clubs:
- id: park-city-ski-and-snowboard
  name: Park City Ski & Snowboard
  kind: club                           # club | team | academy | college_team | shop_team
  disciplines: [slopestyle, big_air, moguls, aerials]
  resort_ids: [park-city, utah-olympic-park]   # home hills; at least one, or a location
  ages: {value: "Youth to adult programs", source_id: ..., as_of: ..., confidence: ...}   # optional
  sanctioning: {value: "U.S. Ski & Snowboard club", source_id: ..., as_of: ..., confidence: ...}   # optional
  website: {value: https://..., source_id: ..., as_of: ..., confidence: ...}
  state: UT                            # optional
  town: Park City                      # optional
  location: {lat: ..., lon: ..., precision: venue | town, source_id: ..., as_of: ..., confidence: ...}   # for a club with no home hill in resorts.json
  note: {value: "One sourced fact worth showing, at most 240 characters", source_id: ..., as_of: ..., confidence: ...}   # optional, on clubs and venues; one block, or a list of blocks when the facts come from separate sources
```

## Build and map (planned)

* `pipeline/freestyle.py` and `pipeline/schemas/freestyle.py` validate the files and write `data/build/freestyle.json`:
  parks by resort, with each resort's freestyle events (from `events.json`), its clubs, and the off snow venues
  within `freestyle.offsnow_km` (config) or named by `serves_resorts`.
* A Freestyle box in the Layers panel, off by default and lazy like the Snowkite box: resorts with a park get a park
  mark sized by the largest difficulty label; off snow venues and clubs get their own marks; filters by difficulty,
  feature style, uphill method, halfpipe and night parks; a park report in the panel with every fact sourced, the
  resort's rail jams and comps, clubs, and nearby off snow progression; the overview only when reviewed.
* Thresholds, labels and colors live in `config/definitions.yaml` `freestyle`.
