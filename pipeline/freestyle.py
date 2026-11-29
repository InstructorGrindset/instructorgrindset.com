"""Freestyle layer (ROADMAP item 27): data/raw/freestyle/*.yaml -> data/build/freestyle.json.

Contract: docs/map/FREESTYLE.md (the raw files, one per research lane) and docs/map/ARCHITECTURE.md "Freestyle layer"
(the build output). The map loads freestyle.json, with the layer's script and style sheet, only when a visitor turns
the Freestyle layer on or opens a link to it.

Every lane file is validated (pipeline/schemas/freestyle.py), then checked across files and against the build:

* park, venue and club ids are unique across files; every source a file declares is cited by one of its records, and
  every source a record cites is declared (the schema checks that one); a record cites at least one source;
* a park's ``resort_id``, a venue's ``resort_id`` and ``serves_resorts`` and a club's ``resort_ids`` are resorts of
  the build; a park id starts with its resort id;
* size labels, uphill methods, feature styles, venue kinds and club kinds are the contract's (the schema); a club's
  disciplines are ids of config ``freestyle.club_disciplines``;
* text stays within ``freestyle.limits`` (every cited text 200 characters, a `note` fact of a venue or club 240, the
  overview summary 320, a research note on a block 400);
* a state is a US state code, and a venue or club point lies in the lower 48 box (any state but Alaska) or the Alaska
  box, so a swapped sign or a swapped latitude and longitude is an error.

Joins (compile_freestyle): each resort with a park record gets its freestyle events from the events data (a discipline
of ``freestyle.event_disciplines`` held at the resort), the clubs that name it in ``resort_ids`` and the off snow
venues a source ties to it (``serves_resorts``), that sit at it (``resort_id``) or that lie within
``freestyle.offsnow_km`` of its base area point.

A record with ``scope: resort`` holds what a source says about all of a resort's parks together. It is written as the
resort's park summary and is never counted as a park. A resort with a summary and no park record still has parks (a
source says so): it is in the file with ``park_count`` null, since the sources name no park.

Warnings (the build goes on): no ``data/raw/freestyle`` folder or no lane file (an empty file is written), a resort
with a summary and no park record, a cited value whose note asks for a check before display (held back from the file;
a venue whose programs note asks for it is held back whole) and overview summaries still in draft. The output never holds a draft: an overview
is written only when its status is ``reviewed``, and ``overviews_waiting`` says how many wait for review.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from pydantic import ValidationError

from .config import FreestyleDefs
from .events import ResortPlace, _km
from .schemas.freestyle import PARK_CITED_KEYS, ClubIn, FreestyleBatch, ParkIn, VenueIn
from .sources import SourceRegistry
from .states import STATE_NAMES

RAW_SUBDIR = "freestyle"
FILE_GLOB = "*.yaml"
OUT_NAME = "freestyle.json"
SEARCH_NAME = "freestyle-search.json"
RECORD_LISTS = (("parks", "park"), ("venues", "venue"), ("clubs", "club"))
# Keys of an event kept in the layer's file: enough for its card in a park report.
# A cited block whose research note carries one of these phrases is held back from freestyle.json until the note is
# resolved in the raw file (the researcher asked for a check before display). The build warns with the list.
HOLD_WORDS = ("check before display", "verify before display")
EVENT_KEYS = ("id", "name", "discipline", "disciplines_also", "levels", "series", "organizer", "format",
              "edition_2026_27", "last_edition", "usual_timing", "season_long", "signup", "website", "months", "program")


@dataclass
class FreestyleData:
    parks: list[ParkIn] = field(default_factory=list)      # park and resort scope records, in file order
    venues: list[VenueIn] = field(default_factory=list)
    clubs: list[ClubIn] = field(default_factory=list)
    files: int = 0
    files_seen: list[str] = field(default_factory=list)
    held_venues: list[str] = field(default_factory=list)   # venues held back: their note asks for a check before display


def _in_region(defs: FreestyleDefs, state: str, lat: float, lon: float) -> bool:
    box = defs.regions.alaska if state == "AK" else defs.regions.lower48
    return box.contains(lat, lon)


class _Checker:
    """Collects the errors of one record."""

    def __init__(self, label: str, defs: FreestyleDefs):
        self.label = label
        self.lim = defs.limits
        self.errors: list[str] = []

    def err(self, msg: str) -> None:
        self.errors.append(f"{self.label}: {msg}")

    def text(self, what: str, value: Optional[str], limit: Optional[int] = None) -> None:
        limit = limit or self.lim.text_max_chars
        if value is not None and len(value) > limit:
            self.err(f"{what} is {len(value)} characters; keep it to {limit}")

    def notes(self, blocks: dict[str, Any]) -> None:
        for key, block in blocks.items():
            if block is not None:
                self.text(f"{key} note", block.note, self.lim.text_max_chars if key == "size" else self.lim.note_max_chars)

    def facts(self, blocks: list) -> None:
        """The `note` facts of a venue or club: each at most limits.fact_note_max_chars."""
        for i, b in enumerate(blocks):
            self.text(f"note[{i}]", b.value, self.lim.fact_note_max_chars)
            self.text(f"note[{i}] note", b.note, self.lim.note_max_chars)

    def resort(self, what: str, rid: Optional[str], places: dict[str, ResortPlace]) -> None:
        if rid is not None and rid not in places:
            self.err(f"{what} '{rid}' is no resort of this build")

    def point(self, defs: FreestyleDefs, state: Optional[str], loc) -> None:
        if state is not None and state not in STATE_NAMES:
            self.err(f"state {state} is not a US state code")
        elif loc is not None and state is not None and not _in_region(defs, state, loc.lat, loc.lon):
            where = "Alaska" if state == "AK" else "the lower 48 states"
            self.err(f"location {loc.lat}, {loc.lon} is outside {where} (state {state}); check the signs and the "
                     "order (lat, then lon)")


def _check_park(label: str, p: ParkIn, defs: FreestyleDefs, places: dict[str, ResortPlace]) -> list[str]:
    c = _Checker(label, defs)
    c.resort("resort_id", p.resort_id, places)
    if not p.id.startswith(p.resort_id + "-"):
        c.err(f"id starts with the resort id and a hyphen ('{p.resort_id}-...')")
    c.text("name", p.name, c.lim.name_max_chars)
    for key in ("theme", "halfpipe", "jump_shape", "limits", "insurance", "park_pass"):
        block = getattr(p, key)
        if block is not None:
            c.text(key, block.value)
    if p.uphill is not None:
        c.text("uphill.name", p.uphill.name)
        c.text("uphill.lap_note", p.uphill.lap_note)
    if p.builder is not None:
        c.text("builder.name", p.builder.name)
    c.notes({k: getattr(p, k) for k in PARK_CITED_KEYS})
    if p.overview is not None:
        c.text("overview summary", p.overview.summary, c.lim.summary_max_chars)
    if not p.source_ids():
        c.err("cites no source; a park record needs at least one cited value")
    return c.errors


def _check_venue(label: str, v: VenueIn, defs: FreestyleDefs, places: dict[str, ResortPlace]) -> list[str]:
    c = _Checker(label, defs)
    c.resort("resort_id", v.resort_id, places)
    for rid in v.serves_resorts:
        c.resort("serves_resorts", rid, places)
    c.text("name", v.name, c.lim.name_max_chars)
    c.text("town", v.town, c.lim.name_max_chars)
    if v.programs is not None:
        c.text("programs", v.programs.value)
    c.facts(v.note)
    c.notes({"location": v.location, "programs": v.programs, "website": v.website})
    c.point(defs, v.state, v.location)
    if not v.source_ids():
        c.err("cites no source; give a sourced location, programs or website")
    return c.errors


def _check_club(label: str, k: ClubIn, defs: FreestyleDefs, places: dict[str, ResortPlace]) -> list[str]:
    c = _Checker(label, defs)
    for rid in k.resort_ids:
        c.resort("resort_ids", rid, places)
    known = defs.labels("club_disciplines")
    for d in k.disciplines:
        if d not in known:
            c.err(f"discipline '{d}' is not in config freestyle.club_disciplines ({', '.join(known)})")
    c.text("name", k.name, c.lim.name_max_chars)
    c.text("town", k.town, c.lim.name_max_chars)
    for key in ("ages", "sanctioning"):
        block = getattr(k, key)
        if block is not None:
            c.text(key, block.value)
    c.facts(k.note)
    c.notes({"location": k.location, "ages": k.ages, "sanctioning": k.sanctioning, "website": k.website})
    c.point(defs, k.state, k.location)
    if not k.source_ids():
        c.err("cites no source; give a sourced website, ages, sanctioning or location")
    return c.errors


def load_freestyle(raw_dir: Path, registry: SourceRegistry, places: dict[str, ResortPlace], defs: FreestyleDefs,
                   rel=str) -> tuple[FreestyleData, list[str], list[str]]:
    """Validate every data/raw/freestyle/*.yaml. Returns (data, errors, warnings). A missing or empty folder gives
    empty data, no errors and one warning."""
    import yaml
    from .tier_a import _register_sources

    data = FreestyleData()
    errors: list[str] = []
    warnings: list[str] = []
    folder = raw_dir / RAW_SUBDIR
    files = sorted(p for p in folder.glob(FILE_GLOB) if p.is_file()) if folder.is_dir() else []
    if not files:
        warnings.append(f"no freestyle files in {rel(folder)} ({FILE_GLOB}); an empty freestyle.json is written")
        return data, errors, warnings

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

    batches: list[tuple[str, FreestyleBatch]] = []
    for p in files:
        raw = raws.get(p)
        if not isinstance(raw, dict):
            continue
        try:
            batches.append((rel(p), FreestyleBatch.model_validate(raw, context=registry.context())))
        except ValidationError as e:
            for m in e.errors():
                loc = list(m["loc"])
                label = rel(p)
                kind = dict(RECORD_LISTS).get(loc[0]) if loc else None
                if kind and len(loc) >= 2 and isinstance(loc[1], int):
                    try:
                        label = f"{rel(p)} {kind} '{raw[loc[0]][loc[1]].get('id')}'"
                    except (KeyError, IndexError, AttributeError, TypeError):
                        pass
                    loc = loc[2:]
                errors.append(f"{label}: {'.'.join(map(str, loc)) or '(record)'}: {m['msg']}")
    data.files = len(batches)
    data.files_seen = [path for path, _ in batches]

    seen: dict[str, dict[str, str]] = {"park": {}, "venue": {}, "club": {}}
    checks = {"park": _check_park, "venue": _check_venue, "club": _check_club}
    keep = {"park": data.parks, "venue": data.venues, "club": data.clubs}
    for path, batch in batches:
        used: set[str] = set()
        for attr, kind in RECORD_LISTS:
            for rec in getattr(batch, attr):
                label = f"{path} {kind} '{rec.id}'"
                used |= rec.source_ids()
                if rec.id in seen[kind]:
                    errors.append(f"{label}: id also used in {seen[kind][rec.id]}; {kind} ids are unique across files")
                    continue
                seen[kind][rec.id] = path
                errs = checks[kind](label, rec, defs, places)
                errors += errs
                if not errs:
                    keep[kind].append(rec)
        for s in batch.sources:
            if s.id not in used:
                errors.append(f"{path} source '{s.id}': no record of the file cites it; remove it or cite it")

    # A venue whose programs note asks for a check (is it still operating?) is held back whole; any other flagged
    # block is left out alone (venue_dict, club_dict, park_dict).
    whole = [v for v in data.venues if v.programs is not None and needs_check(v.programs)]
    if whole:
        data.venues[:] = [v for v in data.venues if v not in whole]
        data.held_venues = [v.id for v in whole]
        warnings.append(f"{len(whole)} off snow venue(s) are held back, their programs note asks for a check before display: "
                        f"{', '.join(v.id for v in whole)}")
    held = [f"{kind} '{rec.id}' {key}" for kind, recs in (("park", data.parks), ("venue", data.venues), ("club", data.clubs))
            for rec in recs for key in type(rec).model_fields
            for block in (getattr(rec, key) if key == "note" else [getattr(rec, key)])
            if key != "location" and hasattr(block, "source_id") and needs_check(block)]
    if held:
        warnings.append(f"{len(held)} cited value(s) are held back, their note asks for a check before display: {'; '.join(held)}")
    with_park = {p.resort_id for p in data.parks if p.scope == "park"}
    only_summary = sorted({p.resort_id for p in data.parks if p.scope == "resort"} - with_park)
    if only_summary:
        warnings.append(f"{len(only_summary)} resort(s) have a park summary and no park record (a mark with no count): "
                        f"{', '.join(only_summary)}")
    waiting = sum(1 for p in data.parks if p.overview is not None and p.overview.status == "draft")
    if waiting:
        warnings.append(f"{waiting} freestyle overview summar{'y' if waiting == 1 else 'ies'} wait for review (status draft)")
    return data, errors, warnings


# ---------------------------------------------------------------- compile

def _dump(model) -> Optional[dict]:
    return model.model_dump(mode="json", exclude_none=True) if model is not None else None


def needs_check(block) -> bool:
    """True for a cited block whose research note asks for a check before display (HOLD_WORDS)."""
    note = (block.get("note") if isinstance(block, dict) else getattr(block, "note", None)) or ""
    return any(w in note.lower() for w in HOLD_WORDS)


def _held(d: Optional[dict]) -> Optional[dict]:
    """A block held back from the output: its note asks for a check before display."""
    return None if d is not None and needs_check(d) else d


def _put_notes(out: dict, notes: list) -> None:
    """`notes`: the sourced facts of a venue or club (the raw `note` field), without those held back."""
    blocks = [d for d in (_held(_dump(b)) for b in notes) if d is not None]
    if blocks:
        out["notes"] = blocks


def park_dict(p: ParkIn) -> dict:
    """One park (or resort summary) as freestyle.json holds it: facts with their sources; the overview only when
    reviewed."""
    out: dict[str, Any] = {"id": p.id, "name": p.name}
    for key in PARK_CITED_KEYS:
        d = _held(_dump(getattr(p, key)))
        if d is not None:
            out[key] = d
    if p.overview is not None and p.overview.status == "reviewed":
        out["overview"] = {"summary": p.overview.summary, "source_ids": list(p.overview.source_ids)}
    return out


def _point(loc, place: Optional[ResortPlace], own: str) -> Optional[dict]:
    """A venue's or club's map point: its own sourced location, else its resort's base area point."""
    if loc is not None:
        return {"lat": loc.lat, "lon": loc.lon, "precision": loc.precision, "from": own}
    if place is not None:
        return {"lat": place.lat, "lon": place.lon, "precision": "venue", "from": "resort"}
    return None


def venue_dict(v: VenueIn, places: dict[str, ResortPlace]) -> dict:
    out: dict[str, Any] = {"id": v.id, "name": v.name, "kind": list(v.kind), "state": v.state}
    if v.town:
        out["town"] = v.town
    if v.resort_id:
        out["resort_id"] = v.resort_id
    out["point"] = _point(v.location, places.get(v.resort_id or ""), "venue")
    for key in ("location", "programs", "website"):
        d = _dump(getattr(v, key)) if key == "location" else _held(_dump(getattr(v, key)))
        if d is not None:
            out[key] = d
    _put_notes(out, v.note)
    if v.serves_resorts:
        out["serves_resorts"] = list(v.serves_resorts)
    return out


def club_dict(k: ClubIn, places: dict[str, ResortPlace]) -> dict:
    out: dict[str, Any] = {"id": k.id, "name": k.name, "kind": k.kind, "disciplines": list(k.disciplines),
                           "resort_ids": list(k.resort_ids)}
    home = places.get(k.resort_ids[0]) if k.resort_ids else None
    state = k.state or (home.state if home else None)
    if state:
        out["state"] = state
    if k.town:
        out["town"] = k.town
    pt = _point(k.location, home, "club")
    if pt is not None:
        out["point"] = pt
    for key in ("location", "ages", "sanctioning", "website"):
        d = _dump(getattr(k, key)) if key == "location" else _held(_dump(getattr(k, key)))
        if d is not None:
            out[key] = d
    _put_notes(out, k.note)
    return out


def nearby_offsnow(place: ResortPlace, rid: str, venues: list[dict], defs: FreestyleDefs) -> list[dict]:
    """The off snow venues of a resort: one a source ties to it (serves_resorts), one that sits at it (resort_id) or
    one within freestyle.offsnow_km of its base area point; nearest first, at most freestyle.offsnow_max."""
    found = []
    for v in venues:
        pt = v.get("point")
        km = _km(place.lat, place.lon, pt["lat"], pt["lon"]) if pt else None
        tied = rid in v.get("serves_resorts", []) or v.get("resort_id") == rid
        if not tied and (km is None or km > defs.offsnow_km):
            continue
        item: dict[str, Any] = {"id": v["id"]}
        if km is not None:
            item["km"] = round(km, 1)
        if tied:
            item["tied"] = True
        found.append(item)
    found.sort(key=lambda x: (x.get("km", float("inf")), x["id"]))
    return found[:defs.offsnow_max]


def freestyle_events(events_compiled: Optional[dict], defs: FreestyleDefs) -> dict[str, list[dict]]:
    """Resort id -> its freestyle events, in the order of events.json (season order): an event held at the resort
    whose discipline, or one of its extra disciplines, is in freestyle.event_disciplines."""
    wanted = set(defs.event_disciplines)
    venues = {v["id"]: v for v in (events_compiled or {}).get("venues", [])}
    out: dict[str, list[dict]] = {}
    for e in (events_compiled or {}).get("events", []):
        rid = (venues.get(e["venue_id"]) or {}).get("resort_id")
        if not rid or not ({e["discipline"], *e.get("disciplines_also", [])} & wanted):
            continue
        out.setdefault(rid, []).append({**{k: e[k] for k in EVENT_KEYS if k in e}, "resort_id": rid})
    return out


def compile_freestyle(data: FreestyleData, defs: FreestyleDefs, places: dict[str, ResortPlace],
                      events_compiled: Optional[dict], header: dict) -> dict:
    """The freestyle.json payload. events_compiled is the events.json payload (events.compile_events), or None."""
    state_name = STATE_NAMES
    venues = sorted((venue_dict(v, places) for v in data.venues), key=lambda v: (state_name.get(v["state"], v["state"]), v["name"].lower(), v["id"]))
    clubs = sorted((club_dict(k, places) for k in data.clubs), key=lambda k: (state_name.get(k.get("state", ""), "~"), k["name"].lower(), k["id"]))
    by_resort_events = freestyle_events(events_compiled, defs)
    parks_of: dict[str, list[ParkIn]] = {}
    for p in data.parks:
        parks_of.setdefault(p.resort_id, []).append(p)
    clubs_of: dict[str, list[str]] = {}
    for k in clubs:
        for rid in k["resort_ids"]:
            clubs_of.setdefault(rid, []).append(k["id"])

    resorts: list[dict] = []
    out_events: list[dict] = []
    for rid in sorted(parks_of, key=lambda r: (state_name.get(places[r].state, places[r].state), places[r].name.lower(), r)):
        place = places[rid]
        recs = parks_of[rid]
        parks = [park_dict(p) for p in recs if p.scope == "park"]
        # park_count: the parks listed one by one; null when a source gives only a summary (the parks are unnamed).
        r: dict[str, Any] = {"id": rid, "name": place.name, "state": place.state, "lat": place.lat, "lon": place.lon,
                             "park_count": len(parks) or None, "parks": parks}
        summary = [park_dict(p) for p in recs if p.scope == "resort"]
        if summary:
            r["summary"] = summary
        evs = by_resort_events.get(rid, [])
        if evs:
            r["events"] = [e["id"] for e in evs]
            out_events += evs
        if clubs_of.get(rid):
            r["clubs"] = clubs_of[rid]
        near = nearby_offsnow(place, rid, venues, defs)
        if near:
            r["offsnow"] = near
        resorts.append(r)

    all_recs = [p for r in resorts for p in r["parks"] + r.get("summary", [])]
    waiting = sum(1 for p in data.parks if p.overview is not None and p.overview.status == "draft")
    event_labels = {d["id"]: d["label"] for g in (events_compiled or {}).get("groups", []) for d in g["disciplines"]}
    states = {r["state"] for r in resorts} | {v["state"] for v in venues} | {k["state"] for k in clubs if k.get("state")}

    def count(key: str, ids: list[str], sub: str = "value") -> dict[str, int]:
        def has(p: dict, i: str) -> bool:
            v = (p.get(key) or {}).get(sub)
            return i in v if isinstance(v, list) else v == i
        return {i: sum(1 for p in all_recs if has(p, i)) for i in ids}

    return {
        **header,
        "difficulties": [{"id": d.id, "label": d.label, "short": d.short} for d in defs.difficulties],
        "uphill_methods": [{"id": x.id, "label": x.label} for x in defs.uphill_methods],
        "quick_uphill": defs.quick_uphill,
        "feature_styles": [{"id": x.id, "label": x.label} for x in defs.feature_styles],
        "venue_kinds": [{"id": x.id, "label": x.label} for x in defs.venue_kinds],
        "club_kinds": [{"id": x.id, "label": x.label} for x in defs.club_kinds],
        "club_disciplines": [{"id": x.id, "label": x.label} for x in defs.club_disciplines],
        "event_disciplines": [{"id": d, "label": event_labels.get(d, d.replace("_", " ").capitalize())} for d in defs.event_disciplines],
        "colors": defs.colors.model_dump(),
        "offsnow_km": defs.offsnow_km,
        "season": (events_compiled or {}).get("season", {}).get("label"),   # the events season, for date wording
        "states": {c: state_name[c] for c in sorted(states) if c in state_name},
        "resorts": resorts,
        "events": out_events,
        "venues": venues,
        "clubs": clubs,
        "overviews_waiting": waiting,
        "counts": {
            "resorts": len(resorts), "parks": sum(len(r["parks"]) for r in resorts),
            "summaries": sum(len(r.get("summary", [])) for r in resorts),
            "venues": len(venues), "clubs": len(clubs), "events": len(out_events),
            "overviews": sum(1 for p in all_recs if "overview" in p), "overviews_waiting": waiting,
            "limits": sum(1 for p in all_recs if "limits" in p), "insurance": sum(1 for p in all_recs if "insurance" in p),
            "by_difficulty": count("difficulty", [d.id for d in defs.difficulties]),
            "by_uphill": count("uphill", [x.id for x in defs.uphill_methods], "method"),
            "by_style": count("feature_style", [x.id for x in defs.feature_styles]),
            "by_state": {c: sum(1 for r in resorts if r["state"] == c) for c in sorted({r["state"] for r in resorts})},
        },
    }


def search_index(compiled: dict) -> dict:
    """freestyle-search.json: what the map's search box needs to find a park by its name or its resort's name
    (map/js/search.js loads it on the first use of the box, so freestyle.json still waits for the layer). Rows:
    [resort id, resort name, state, [park names]]; a resort with a summary and no park record has no names."""
    keep = ("version", "generated_at")
    return {**{k: compiled[k] for k in keep if k in compiled},
            "resorts": [[r["id"], r["name"], r["state"], [p["name"] for p in r["parks"]]] for r in compiled["resorts"]]}


def resort_freestyle(data: FreestyleData) -> dict[str, dict]:
    """Resort.freestyle for every resort with a park record: {parks} is the number of parks listed one by one (a
    resort summary is never counted; null when the resort has only a summary, its parks unnamed in the sources), so
    the resort panel can link to the park report without loading the layer."""
    out: dict[str, dict] = {}
    for p in data.parks:
        d = out.setdefault(p.resort_id, {"parks": None})
        if p.scope == "park":
            d["parks"] = (d["parks"] or 0) + 1
    return out


def write(out_dir: Path, compiled: dict, write_json) -> None:
    """freestyle.json (compact) and freestyle-search.json."""
    write_json(out_dir / OUT_NAME, compiled, compact=True)
    write_json(out_dir / SEARCH_NAME, search_index(compiled), compact=True)


def source_ids(compiled: dict) -> set[str]:
    """Every source id freestyle.json references."""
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

    for key in ("resorts", "events", "venues", "clubs"):
        walk(compiled.get(key))
    return found
