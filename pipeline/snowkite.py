"""Snowkite layer (ROADMAP item 24): data/raw/snowkite/zones_*.yaml -> data/build/snowkite.json.

Contract: docs/map/SNOWKITE.md (the raw files, one per research lane) and docs/map/ARCHITECTURE.md "Snowkite layer"
(the build output). The map loads snowkite.json, with the layer's script and style sheet, only when a visitor turns
the Snowkite layer on or opens a link to it.

Every file is validated (pipeline/schemas/snowkite.py), then checked across files and against the build:

* zone ids are unique across files; every source a file declares is used by some zone, and every source a zone
  cites is declared (the schema checks that one);
* an established zone cites something that names snowkiting (a config ``snowkite.source_words`` word in a source's title, address or note, or in a cited text of the zone); a state is a US state code; the point lies in the lower 48 box (any state but
  Alaska) or the Alaska box (Alaska), so a swapped sign or a swapped latitude and longitude is an error;
* text stays within ``snowkite.limits`` (wind, snow and ice, terrain, each hazard, each access field, the months
  note and the report summary);
* a zone's ``events`` ids are events of data/raw/events. An event joins a zone when the zone lists it or the event's
  venue id equals the zone id or starts with it. A zone may have no location (no marker), no surface and no months.

Warnings (the build goes on): no ``data/raw/snowkite`` folder or no zone file (an empty file is written), a candidate
zone (phase 25, left out for now), a listed event with its venue far from the zone or abroad, a snowkite event near
a zone that does not list it, and report summaries still in draft.

Zone outlines (data/raw/snowkite/terrain/zone_outlines.json, docs/map/SNOWKITE.md "Zone outlines") join the zone as `outline`:
a missing file is nothing, an id that matches no zone warns, a ring outside the zone's box or over the point and ring
limits is an error.

Video pins (data/raw/snowkite/videos_*.yaml, docs/map/SNOWKITE.md "Video pins"): every file is validated, a video takes
its own location, else its zone's point, else none, and `videos` joins snowkite.json.

Ideal zones (data/raw/snowkite/terrain/groups_*.json, docs/map/SNOWKITE.md "Ideal zones (phase 25)"): pipeline/snowkite_ideal.py
reads them into `data.ideal`, joins them to the established zones, and its files are written beside snowkite.json; a
zone gains `ideal_zone_ids` and the file an `ideal` block with the lists and the file names.

The output has the zone facts and their sources, never a draft summary: a report summary is written only when its
status is ``reviewed`` (drafts never render in production), and ``summaries_waiting`` says how many wait for review.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from pydantic import ValidationError

from .config import SnowkiteDefs
from .events import EventsData, ResortPlace, _km, event_dates
from .schemas.common import Source
from .schemas.snowkite import OutlinesFile, VideosBatch, ZoneIn, ZonesBatch
from .sources import SourceRegistry
from .states import STATE_NAMES

RAW_SUBDIR = "snowkite"
FILE_GLOB = "zones_*.yaml"
VIDEO_GLOB = "videos_*.yaml"
OUTLINES_PATH = ("terrain", "zone_outlines.json")   # under data/raw/snowkite
TERRAIN_SOURCES = ("terrain", "source.json")
OUT_NAME = "snowkite.json"
# Keys of an event kept in the layer's file: enough for its line in a zone report and its mark on the map.
EVENT_KEYS = ("id", "name", "discipline", "series", "organizer", "format", "edition_2026_27", "last_edition",
              "usual_timing", "season_long", "signup", "website", "months", "program")


@dataclass
class SnowkiteData:
    zones: list[ZoneIn] = field(default_factory=list)     # established zones, in file order
    candidates: int = 0                                    # candidate zones left out (phase 25)
    files: int = 0
    files_seen: list[str] = field(default_factory=list)
    outlines: dict[str, dict] = field(default_factory=dict)   # zone id -> outline for snowkite.json
    videos: list[dict] = field(default_factory=list)          # videos with their resolved points, for snowkite.json
    video_files: int = 0
    ideal: Any = None                                         # snowkite_ideal.IdealData: the computed zones (phase 25), or None


def _label(path: str, z: Any) -> str:
    return f"{path} zone '{z}'"


def event_point(e, events: EventsData, places: dict[str, ResortPlace]) -> Optional[tuple[float, float]]:
    """The (lat, lon) of an event's venue: a resort of the build or a venue of an events file (None: not found)."""
    if e.venue.resort_id and e.venue.resort_id in places:
        r = places[e.venue.resort_id]
        return r.lat, r.lon
    v = events.venues.get(e.venue.venue_id or "")
    return (v.location.lat, v.location.lon) if v is not None else None


def _in_region(defs: SnowkiteDefs, state: str, lat: float, lon: float) -> bool:
    box = defs.regions.alaska if state == "AK" else defs.regions.lower48
    return box.contains(lat, lon)


def _check_zone(path: str, z: ZoneIn, defs: SnowkiteDefs, registry: SourceRegistry) -> list[str]:
    """Every rule that needs only the zone and the config."""
    errors: list[str] = []
    lim = defs.limits
    label = _label(path, z.id)

    def text(what: str, value: Optional[str], limit: int) -> None:
        if value is not None and len(value) > limit:
            errors.append(f"{label}: {what} is {len(value)} characters; keep it to {limit}")

    text("name", z.name, lim.name_max_chars)
    if z.state not in STATE_NAMES:
        errors.append(f"{label}: state {z.state} is not a US state code")
    loc = z.location
    if loc is not None and z.state in STATE_NAMES and not _in_region(defs, z.state, loc.lat, loc.lon):
        where = "Alaska" if z.state == "AK" else "the lower 48 states"
        errors.append(f"{label}: location {loc.lat}, {loc.lon} is outside {where} (state {z.state}); check the signs "
                      "and the order (lat, then lon)")
    for key in ("wind", "snow_ice", "terrain"):
        block = getattr(z, key)
        if block is not None:
            text(key, block.value, lim.text_max_chars)
    if len(z.hazards) > lim.hazards_max:
        errors.append(f"{label}: {len(z.hazards)} hazards; keep it to {lim.hazards_max}")
    for i, hz in enumerate(z.hazards):
        text(f"hazards[{i}]", hz.value, lim.hazard_max_chars)
    if z.access is not None:
        for key in ("road", "parking", "fees", "permit"):
            text(f"access.{key}", getattr(z.access, key), lim.access_field_max_chars)
    if z.months is not None:
        text("months note", z.months.note, lim.months_note_max_chars)
    if z.report is not None:
        text("report summary", z.report.summary, lim.summary_max_chars)
    if z.status == "established":
        words = defs.source_words
        texts = [z.report.summary] if z.report is not None else []
        texts += [b.value for b in (z.wind, z.snow_ice, z.terrain) if b is not None] + [h.value for h in z.hazards]
        texts += [b.note or "" for b in z.cited()]
        for sid in sorted(z.source_ids()):
            if sid in registry:
                s = registry.get(sid)
                texts.append(f"{s.title} {s.url} {s.note or ''}")
        hay = " ".join(texts).lower()
        if not any(w in hay for w in words):
            errors.append(f"{label}: nothing the zone cites names snowkiting (a source title, address or note, or a cited "
                          f"text, with one of {', '.join(words)}); an established zone needs it, else make it a candidate")
    return errors
    return errors


def load_snowkite(raw_dir: Path, registry: SourceRegistry, events: EventsData, places: dict[str, ResortPlace],
                  defs: SnowkiteDefs, rel=str) -> tuple[SnowkiteData, list[str], list[str]]:
    """Validate data/raw/snowkite/zones_*.yaml. Returns (data, errors, warnings). A missing folder or no zone file
    gives empty data, no errors and one warning."""
    import yaml
    from . import snowkite_ideal
    from .tier_a import _register_sources

    data = SnowkiteData()
    errors: list[str] = []
    warnings: list[str] = []
    folder = raw_dir / RAW_SUBDIR
    files = sorted(p for p in folder.glob(FILE_GLOB) if p.is_file()) if folder.is_dir() else []
    if not files:
        warnings.append(f"no snowkite zone files in {rel(folder)} ({FILE_GLOB}); an empty snowkite.json is written")
        v_errors, v_warnings = load_videos(folder, registry, data, defs, rel)
        i_errors, i_warnings = snowkite_ideal.load_ideal(folder, registry, data, defs, rel)
        return data, errors + v_errors + i_errors, warnings + v_warnings + i_warnings

    raws: dict[Path, Any] = {}
    for p in files:
        try:
            raws[p] = yaml.safe_load(p.read_text(encoding="utf-8"))
        except yaml.YAMLError as e:
            errors.append(f"{rel(p)}: YAML parse error: {e}")
            continue
        if raws[p] is None:   # an empty file holds nothing yet
            continue
        _register_sources(raws[p], rel(p), registry, errors)

    batches: list[tuple[str, ZonesBatch]] = []
    for p in files:
        raw = raws.get(p)
        if not isinstance(raw, dict):
            continue
        try:
            batches.append((rel(p), ZonesBatch.model_validate(raw, context=registry.context())))
        except ValidationError as e:
            for m in e.errors():
                loc = list(m["loc"])
                label = rel(p)
                if len(loc) >= 2 and loc[0] == "zones" and isinstance(loc[1], int):
                    try:
                        label = f"{rel(p)} zone '{raw['zones'][loc[1]].get('id')}'"
                    except (KeyError, IndexError, AttributeError, TypeError):
                        pass
                    loc = loc[2:]
                errors.append(f"{label}: {'.'.join(map(str, loc)) or '(record)'}: {m['msg']}")
    data.files = len(batches)
    data.files_seen = [path for path, _ in batches]

    event_by_id = {e.id: e for e in events.events}
    snowkite_events = [e for e in events.events if e.discipline == defs.event_discipline]
    seen: dict[str, str] = {}
    used_sources: set[str] = set()
    listed: set[str] = set()
    for path, batch in batches:
        for z in batch.zones:
            used_sources |= z.source_ids()
            if z.id in seen:
                errors.append(f"{_label(path, z.id)}: id also used in {seen[z.id]}; zone ids are unique across files")
                continue
            seen[z.id] = path
            errs = _check_zone(path, z, defs, registry)
            for eid in z.events:
                e = event_by_id.get(eid)
                if e is None:
                    errs.append(f"{_label(path, z.id)}: events lists '{eid}', which is no event of data/raw/events")
                    continue
                pt = event_point(e, events, places)
                if pt is None:
                    warnings.append(f"{_label(path, z.id)}: event '{eid}' is at a venue abroad; it is not mapped")
                    continue
                km = _km(z.location.lat, z.location.lon, pt[0], pt[1]) if z.location is not None else 0.0
                if km > defs.event_zone_km:
                    warnings.append(f"{_label(path, z.id)}: event '{eid}' is {km:.0f} km from the zone point "
                                    f"(limit {defs.event_zone_km:g} km); check that the zone is the venue")
                listed.add(eid)
            errors += errs
            if z.status == "candidate":
                data.candidates += 1
                continue
            if not errs:
                data.zones.append(z)
    # A snowkite event whose venue id equals a zone id or starts with it belongs to that zone. Events of other
    # disciplines at the same venue (a snowmobile race on the same lake) join only when the zone lists them.
    for z in data.zones:
        for e in events.events:
            vid = e.venue.venue_id or e.venue.resort_id or ""
            if e.discipline == defs.event_discipline and e.id not in z.events and (vid == z.id or vid.startswith(z.id)):
                z.events.append(e.id)
                listed.add(e.id)
    for path, batch in batches:
        for s in batch.sources:
            if s.id not in used_sources:
                errors.append(f"{path} source '{s.id}': no zone cites it; remove it or cite it")
    nopoint = sum(1 for z in data.zones if z.location is None)
    if nopoint:
        warnings.append(f"{nopoint} zone(s) have no location; they list and search with a no map point note and draw no marker")
    if data.candidates:
        warnings.append(f"{data.candidates} candidate zone(s) are left out of snowkite.json (they arrive with phase 25)")
    # A snowkite event next to a zone that does not list it: the layer shows it at its venue; the zone report only
    # lists the events the zone names.
    for e in snowkite_events:
        pt = event_point(e, events, places)
        if pt is None or e.id in listed:
            continue
        near = sorted((_km(z.location.lat, z.location.lon, pt[0], pt[1]), z.id) for z in data.zones if z.location is not None)
        if near and near[0][0] <= defs.event_zone_km:
            warnings.append(f"snowkite event '{e.id}' is {near[0][0]:.0f} km from zone '{near[0][1]}' but no zone lists "
                            "it; add its id to the zone's events if it is held there")
    o_errors, o_warnings = load_outlines(folder, registry, data, defs, rel)
    v_errors, v_warnings = load_videos(folder, registry, data, defs, rel)
    # Ideal zones (phase 25) join the established zones and outlines read above.
    i_errors, i_warnings = snowkite_ideal.load_ideal(folder, registry, data, defs, rel)
    errors += o_errors + v_errors + i_errors
    warnings += o_warnings + v_warnings + i_warnings
    waiting = sum(1 for z in data.zones if z.report is not None and z.report.status == "draft")
    if waiting:
        warnings.append(f"{waiting} zone report summar{'y' if waiting == 1 else 'ies'} wait for review (status draft)")
    return data, errors, warnings


# ---------------------------------------------------------------- outlines

def _register_terrain_sources(folder: Path, wanted: list[str], registry: SourceRegistry, rel) -> list[str]:
    """Register the terrain sources an outlines file cites (data/raw/snowkite/terrain/source.json), the way every
    raw file registers its own. The record has a license the Source model has no field for; it joins the note."""
    import json
    errors: list[str] = []
    path = folder.joinpath(*TERRAIN_SOURCES)
    if not path.is_file():
        return errors
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        return [f"{rel(path)}: not valid JSON: {e}"]
    from .sources import SourceConflictError
    for rec in raw.get("sources", []) if isinstance(raw, dict) else []:
        if not isinstance(rec, dict) or rec.get("id") not in wanted or rec["id"] in registry:
            continue
        rec = dict(rec)
        lic = rec.pop("license", None)
        if lic:
            rec["note"] = f"{rec['note'].rstrip()} License: {lic}." if rec.get("note") else f"License: {lic}."
        try:
            registry.add(Source.model_validate(rec), rel(path))
        except (ValueError, SourceConflictError) as e:
            errors.append(f"{rel(path)}: source '{rec.get('id')}': {e}")
    return errors


def load_outlines(folder: Path, registry: SourceRegistry, data: SnowkiteData, defs: SnowkiteDefs, rel=str) -> tuple[list[str], list[str]]:
    """Read data/raw/snowkite/terrain/zone_outlines.json when present and put each zone's outline into data.outlines.
    A missing file is nothing: no outlines, no warning. Returns (errors, warnings)."""
    import json
    path = folder.joinpath(*OUTLINES_PATH)
    if not path.is_file():
        return [], []
    label = rel(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        return [f"{label}: not valid JSON: {e}"], []
    if not isinstance(raw, dict):
        return [f"{label}: expected an object at the top level"], []
    errors = _register_terrain_sources(folder, [s for s in raw.get("source_ids", []) if isinstance(s, str)], registry, rel)
    try:
        file = OutlinesFile.model_validate(raw, context=registry.context())
    except ValidationError as e:
        return errors + [f"{label}: {'.'.join(map(str, m['loc'])) or '(file)'}: {m['msg']}" for m in e.errors()], []
    warnings: list[str] = []
    lim = defs.outlines
    zones = {z.id: z for z in data.zones}
    for zid in sorted(file.outlines):
        o = file.outlines[zid]
        where = f"{label} outline '{zid}'"
        z = zones.get(zid)
        if z is None:
            warnings.append(f"{where}: matches no zone of this build; left out")
            continue
        if o.method == "none":
            continue
        bad: list[str] = []
        if len(o.rings) > lim.max_rings:
            bad.append(f"{len(o.rings)} rings; keep it to {lim.max_rings}")
        if o.note is not None and len(o.note) > lim.note_max_chars:
            bad.append(f"note is {len(o.note)} characters; keep it to {lim.note_max_chars}")
        for i, ring in enumerate(o.rings):
            if len(ring) > lim.max_points:
                bad.append(f"ring {i} has {len(ring)} points; keep it to {lim.max_points}")
            if any(not _in_region(defs, z.state, lat, lon) for lon, lat in ring):
                where_box = "Alaska" if z.state == "AK" else "the lower 48 states"
                bad.append(f"ring {i} has a point outside {where_box} (state {z.state}); a ring is [lon, lat]")
        errors += [f"{where}: {b}" for b in bad]
        if bad:
            continue
        rings = [[[round(lon, 5), round(lat, 5)] for lon, lat in ring] for ring in o.rings]
        rings = [r if r[0] == r[-1] else r + [r[0]] for r in rings]   # every ring closed
        out = {"method": o.method, "rings": rings, "acres": round(o.acres), "source_ids": list(file.source_ids),
               "as_of": file.as_of.isoformat(), "confidence": file.confidence}
        if o.note:
            out["note"] = o.note
        data.outlines[zid] = out
    return errors, warnings


# ---------------------------------------------------------------- videos

def load_videos(folder: Path, registry: SourceRegistry, data: SnowkiteData, defs: SnowkiteDefs, rel=str) -> tuple[list[str], list[str]]:
    """Validate data/raw/snowkite/videos_*.yaml and resolve each video's point into data.videos: its own location
    (`point_from: video`), else its zone's point (`zone`), else none. No video file is nothing, with no warning."""
    import yaml
    from .tier_a import _register_sources
    errors: list[str] = []
    warnings: list[str] = []
    files = sorted(p for p in folder.glob(VIDEO_GLOB) if p.is_file()) if folder.is_dir() else []
    raws: dict[Path, Any] = {}
    for p in files:
        try:
            raws[p] = yaml.safe_load(p.read_text(encoding="utf-8"))
        except yaml.YAMLError as e:
            errors.append(f"{rel(p)}: YAML parse error: {e}")
            continue
        if raws[p] is not None:
            _register_sources(raws[p], rel(p), registry, errors)
    batches: list[tuple[str, VideosBatch]] = []
    for p in files:
        raw = raws.get(p)
        if not isinstance(raw, dict):
            continue
        try:
            batches.append((rel(p), VideosBatch.model_validate(raw, context=registry.context())))
        except ValidationError as e:
            for m in e.errors():
                loc = list(m["loc"])
                label = rel(p)
                if len(loc) >= 2 and loc[0] == "videos" and isinstance(loc[1], int):
                    try:
                        label = f"{rel(p)} video '{raw['videos'][loc[1]].get('id')}'"
                    except (KeyError, IndexError, AttributeError, TypeError):
                        pass
                    loc = loc[2:]
                errors.append(f"{label}: {'.'.join(map(str, loc)) or '(record)'}: {m['msg']}")
    data.video_files = len(batches)
    vdef = defs.video
    zones = {z.id: z for z in data.zones}
    seen: dict[str, str] = {}
    used: set[str] = set()
    nopoint = 0
    for path, batch in batches:
        for v in batch.videos:
            label = f"{path} video '{v.id}'"
            if v.location is not None:
                used.add(v.location.source_id)
            if v.id in seen:
                errors.append(f"{label}: id also used in {seen[v.id]}; video ids are unique across files")
                continue
            seen[v.id] = path
            bad = False
            if v.state not in STATE_NAMES:
                errors.append(f"{label}: state {v.state} is not a US state code")
                bad = True
            if v.zone_id is not None and v.zone_id not in zones:
                errors.append(f"{label}: zone_id '{v.zone_id}' is no zone of data/raw/snowkite/zones_*.yaml")
                bad = True
            for what, text, limit in (("title", v.title, vdef.title_max_chars), ("place", v.place, vdef.place_max_chars)):
                if len(text) > limit:
                    errors.append(f"{label}: {what} is {len(text)} characters; keep it to {limit}")
                    bad = True
            if v.location is not None and v.state in STATE_NAMES and not _in_region(defs, v.state, v.location.lat, v.location.lon):
                where = "Alaska" if v.state == "AK" else "the lower 48 states"
                errors.append(f"{label}: location {v.location.lat}, {v.location.lon} is outside {where} (state {v.state}); "
                              "check the signs and the order (lat, then lon)")
                bad = True
            if bad:
                continue
            if not any(w in v.title.lower() for w in vdef.title_words):
                warnings.append(f"{label}: the title names none of {', '.join(vdef.title_words)}; a video is listed only when it names snowkiting")
            out: dict[str, Any] = {"id": v.id, "url": v.url, "title": v.title, "place": v.place, "state": v.state}
            if v.zone_id:
                out["zone_id"] = v.zone_id
            if v.year:
                out["year"] = v.year
            if v.location is not None:
                out["point_from"] = "video"
                out["point"] = _dump(v.location)
            elif v.zone_id and zones[v.zone_id].location is not None:
                zl = zones[v.zone_id].location
                out["point_from"] = "zone"
                out["point"] = {"lat": zl.lat, "lon": zl.lon, "precision": zl.precision}
            else:
                out["point_from"] = "none"
                nopoint += 1
            out.update(accessed_date=v.accessed_date.isoformat(), confidence=v.confidence)
            if v.note:
                out["note"] = v.note
            data.videos.append(out)
    for path, batch in batches:
        for s_ in batch.sources:
            if s_.id not in used:
                errors.append(f"{path} source '{s_.id}': no video location cites it; remove it or cite it")
    if nopoint:
        warnings.append(f"{nopoint} video(s) have no map point (no location and no zone point); listed without a pin")
    return errors, warnings


# ---------------------------------------------------------------- compile

def _dump(model) -> Optional[dict]:
    return model.model_dump(mode="json", exclude_none=True) if model is not None else None


def zone_dict(z: ZoneIn) -> dict:
    """One zone as snowkite.json holds it: facts with their sources; the summary only when reviewed."""
    out: dict[str, Any] = {"id": z.id, "name": z.name, "kind": z.kind, "state": z.state, "surface": list(z.surface)}
    if z.location is not None:
        out["location"] = _dump(z.location)
    for key in ("elevation_ft", "months", "wind", "snow_ice", "terrain", "access", "website"):
        d = _dump(getattr(z, key))
        if d is not None:
            out[key] = d
    if z.hazards:
        out["hazards"] = [_dump(h) for h in z.hazards]
    if z.events:
        out["events"] = list(z.events)
    if z.report is not None and z.report.status == "reviewed":
        out["report"] = {"summary": z.report.summary, "source_ids": list(z.report.source_ids)}
    return out


def _event_dict(e: dict, venue: dict) -> dict:
    d = {k: e[k] for k in EVENT_KEYS if k in e}
    d["venue"] = {k: venue[k] for k in ("id", "name", "state", "town", "location") if k in venue}
    return d


def compile_snowkite(data: SnowkiteData, defs: SnowkiteDefs, events_compiled: Optional[dict], header: dict,
                     ideal_split_over_kb: Optional[float] = None) -> dict:
    """The snowkite.json payload. events_compiled is the events.json payload (events.compile_events), or None.
    ideal_split_over_kb replaces config snowkite.ideal.split_over_kb (tests split a small fixture)."""
    from . import snowkite_ideal
    state_name = STATE_NAMES
    ideal_block = snowkite_ideal.summary(data, defs, snowkite_ideal.compile_ideal(data, defs, header, ideal_split_over_kb))
    ideal_links = data.ideal.links if data.ideal is not None else {}
    zones = sorted(data.zones, key=lambda z: (state_name.get(z.state, z.state), z.name.lower(), z.id))
    listed = {eid for z in zones for eid in z.events}
    venues = {v["id"]: v for v in (events_compiled or {}).get("venues", [])}
    out_events: list[dict] = []
    for e in (events_compiled or {}).get("events", []):
        if e["discipline"] != defs.event_discipline and e["id"] not in listed:
            continue
        v = venues.get(e["venue_id"])
        if v is None or not v.get("mapped"):
            continue   # a venue abroad is listed in events.json only
        out_events.append(_event_dict(e, v))
    event_ids = {e["id"] for e in out_events}
    zone_dicts = []
    for z in zones:
        d = zone_dict(z)
        if z.id in data.outlines:
            d["outline"] = data.outlines[z.id]
        if ideal_links.get(z.id):
            d["ideal_zone_ids"] = list(ideal_links[z.id])   # computed ideal zones at this zone (ids only)
        if "events" in d:
            d["events"] = [x for x in d["events"] if x in event_ids]
            if not d["events"]:
                del d["events"]
        zone_dicts.append(d)
    waiting = sum(1 for z in zones if z.report is not None and z.report.status == "draft")
    videos = sorted(data.videos, key=lambda v: (state_name.get(v["state"], v["state"]), v["place"].lower(), v["title"].lower(), v["id"]))
    return {
        **header,
        "kinds": [{"id": k.id, "label": k.label} for k in defs.kinds],
        "surfaces": [{"id": s.id, "label": s.label, "color": s.color} for s in defs.surfaces],
        "month_order": list(defs.month_order),
        "season": (events_compiled or {}).get("season", {}).get("label"),   # the events season, for date wording
        "states": {c: state_name[c] for c in sorted({z.state for z in zones}) if c in state_name},
        "zones": zone_dicts,
        "events": out_events,
        "video": {"color": defs.video.color, "label": defs.video.label},
        "videos": videos,
        **({"ideal": ideal_block} if ideal_block else {}),   # the computed ideal zones' lists, marks and files
        "summaries_waiting": waiting,
        "counts": {
            "zones": len(zone_dicts), "videos": len(videos), "video_pins": sum(1 for v in videos if v["point_from"] != "none"),
            "outlines": sum(1 for z in zone_dicts if "outline" in z), "events": len(out_events),
            "reports": sum(1 for z in zone_dicts if "report" in z), "summaries_waiting": waiting,
            "by_surface": {s.id: sum(1 for z in zones if s.id in z.surface) for s in defs.surfaces},
            "by_state": {c: sum(1 for z in zones if z.state == c) for c in sorted({z.state for z in zones})},
        },
    }


def write(out_dir: Path, compiled: dict, write_json) -> None:
    write_json(out_dir / OUT_NAME, compiled, compact=True)


def write_ideal(out_dir: Path, data: SnowkiteData, defs: SnowkiteDefs, header: dict, write_json,
                split_over_kb: Optional[float] = None) -> dict[str, dict]:
    """Write data/build/snowkite_ideal.json (one file, or one for each tier) and return {file name: payload}."""
    from . import snowkite_ideal
    files = snowkite_ideal.compile_ideal(data, defs, header, split_over_kb)
    snowkite_ideal.write(out_dir, files, defs, write_json)
    return files


def source_ids(compiled: dict) -> set[str]:
    """Every source id snowkite.json references."""
    found: set[str] = set()

    def walk(o: Any) -> None:
        if isinstance(o, dict):
            if isinstance(o.get("source_id"), str):
                found.add(o["source_id"])
            if isinstance(o.get("source_ids"), list):
                found.update(s for s in o["source_ids"] if isinstance(s, str))
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(compiled.get("zones"))
    walk(compiled.get("events"))
    walk(compiled.get("videos"))
    return found
