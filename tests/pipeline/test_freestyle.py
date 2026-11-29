"""Tests for pipeline/freestyle.py and the freestyle contract (docs/map/FREESTYLE.md).

Every park, venue, club, event and source below is synthetic (example.com), from tests/map/freestyle_fixture.yaml and
tests/map/events_fixture.yaml."""
from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest
import yaml

from pipeline import events as ev
from pipeline import freestyle as fs
from pipeline.build import build
from pipeline.config import FreestyleDefs, load_config
from pipeline.schemas.freestyle import (CLUB_KINDS, DIFFICULTIES, FEATURE_STYLES, UPHILL_METHODS, VENUE_KINDS,
                                        FreestyleBatch)
from pipeline.sources import SourceRegistry
from pipeline.tier_a import BuildError

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "tests" / "map" / "freestyle_fixture.yaml"
EVENTS = REPO / "tests" / "map" / "events_fixture.yaml"
HEADER = {"version": 1, "generated_at": "2026-11-28T12:00:00Z"}
PLACES = {rid: ev.ResortPlace(name, state, lat, lon, "fixture-location") for rid, name, state, lat, lon in (
    ("alpha-peak", "Alpha Peak", "CO", 39.64, -106.37), ("bravo-bowl", "Bravo Bowl", "CO", 39.48, -106.07),
    ("charlie-hill", "Charlie Hill", "CO", 39.68, -105.9), ("delta-ridge", "Delta Ridge", "CO", 39.58, -105.8),
    ("echo-mesa", "Echo Mesa", "CO", 37.47, -107.81), ("foxtrot-basin", "Foxtrot Basin", "UT", 40.59, -111.64),
    ("golf-canyon", "Golf Canyon", "UT", 40.62, -111.59), ("hotel-lake", "Hotel Lake", "CA", 39.2, -120.24),
    ("india-crest", "India Crest", "CA", 39.1, -120.15), ("juliet-summit", "Juliet Summit", "NV", 39.32, -119.88),
    ("kilo-notch", "Kilo Notch", "VT", 44.53, -72.78))}
CITE = {"source_id": "fixture-fs-alpha-parks", "as_of": "2026-11-28", "confidence": "published"}


@pytest.fixture(scope="module")
def cfg():
    return load_config(REPO / "config")


@pytest.fixture(scope="module")
def defs(cfg) -> FreestyleDefs:
    return cfg.definitions.freestyle


def raw() -> dict:
    return yaml.safe_load(FIXTURE.read_text())


def rec(data: dict, kind: str, rid: str) -> dict:
    return next(x for x in data[kind] if x["id"] == rid)


def write_tree(tmp_path: Path, *files, names=None) -> Path:
    d = tmp_path / "freestyle"
    d.mkdir(exist_ok=True)
    for i, data in enumerate(files):
        name = names[i] if names else f"parks_lane{i}.yaml"
        (d / name).write_text(data if isinstance(data, str) else yaml.safe_dump(data, sort_keys=False))
    return tmp_path


def load(tmp_path: Path, cfg, *files, names=None, registry=None):
    write_tree(tmp_path, *files, names=names)
    reg = SourceRegistry() if registry is None else registry
    return (*fs.load_freestyle(tmp_path, reg, PLACES, cfg.definitions.freestyle, rel=lambda p: p.name), reg)


def errors_for(tmp_path, cfg, mutate) -> list[str]:
    data = raw()
    mutate(data)
    return load(tmp_path, cfg, data)[1]


def has(errors: list[str], *words: str) -> bool:
    return any(all(w in e for w in words) for e in errors)


def events_compiled(tmp_path: Path, cfg, registry=None) -> dict:
    (tmp_path / "events").mkdir(exist_ok=True)
    shutil.copy(EVENTS, tmp_path / "events" / "fixture.yaml")
    reg = SourceRegistry() if registry is None else registry
    edata, errors, _ = ev.load_events(tmp_path, reg, PLACES, cfg.definitions.events, rel=lambda p: p.name)
    assert errors == []
    return ev.compile_events(edata, PLACES, cfg.definitions.events, HEADER)


def compiled(tmp_path: Path, cfg, mutate=None) -> dict:
    data = raw()
    if mutate:
        mutate(data)
    reg = SourceRegistry()
    fdata, errors, _, _ = load(tmp_path, cfg, data, registry=reg)
    assert errors == []
    return fs.compile_freestyle(fdata, cfg.definitions.freestyle, PLACES, events_compiled(tmp_path, cfg, reg), HEADER)


def resort(out: dict, rid: str) -> dict:
    return next(r for r in out["resorts"] if r["id"] == rid)


# ---------------------------------------------------------------- the valid file


def test_missing_or_empty_folder_gives_an_empty_file(tmp_path, defs):
    data, errors, warnings = fs.load_freestyle(tmp_path, SourceRegistry(), PLACES, defs)
    assert (data.parks, data.venues, data.clubs, errors) == ([], [], [], [])
    assert len(warnings) == 1 and "no freestyle files" in warnings[0]
    (tmp_path / "freestyle").mkdir()
    data, errors, warnings = fs.load_freestyle(tmp_path, SourceRegistry(), PLACES, defs)
    assert data.parks == [] and errors == [] and "no freestyle files" in warnings[0]
    out = fs.compile_freestyle(data, defs, PLACES, None, HEADER)
    assert out["resorts"] == [] and out["venues"] == [] and out["clubs"] == [] and out["events"] == []
    assert out["overviews_waiting"] == 0 and out["counts"]["parks"] == 0
    assert fs.search_index(out)["resorts"] == [] and fs.resort_freestyle(data) == {}


def test_an_empty_lane_file_is_not_an_error(tmp_path, cfg):
    data, errors, warnings, _ = load(tmp_path, cfg, "", raw(), names=["parks_empty.yaml", "parks_fixture.yaml"])
    assert errors == [] and len(data.parks) == 9 and data.files == 1


def test_fixture_loads_clean(tmp_path, cfg):
    data, errors, warnings, reg = load(tmp_path, cfg, raw())
    assert errors == []
    assert len(data.parks) == 9 and len(data.clubs) == 3
    assert [v.id for v in data.venues] == ["fixture-bounce-barn-co", "fixture-water-ramp-ut", "fixture-dry-slope-vt"]
    assert data.held_venues == ["fixture-old-gym-co"]
    assert any("held back" in w and "fixture-old-gym-co" in w for w in warnings)
    assert any("park summary and no park record" in w and w.endswith(": hotel-lake") for w in warnings)
    assert any("1 freestyle overview summary wait" in w for w in warnings)
    assert "fixture-fs-alpha-parks" in reg and "fixture-fs-shop" in reg


def test_every_lane_file_loads_whatever_its_name(tmp_path, cfg):
    """Parks, venues and clubs may arrive in separate lane files; a record may cite a source of another file."""
    data = raw()
    parks = {k: data[k] for k in ("batch", "researched_date", "parks")}
    parks["sources"] = [s for s in data["sources"] if "alpha" in s["id"] or s["id"].split("-")[2] in ("bravo", "foxtrot", "hotel", "kilo")]
    venues = {"batch": "freestyle-offsnow-fixture", "researched_date": "2026-11-28", "venues": data["venues"],
              "sources": [s for s in data["sources"] if s["id"].split("-")[2] in ("barn", "ramp", "slope", "old")]}
    clubs = {"batch": "freestyle-clubs-fixture", "researched_date": "2026-11-28", "clubs": data["clubs"],
             "sources": [s for s in data["sources"] if s["id"].split("-")[2] in ("club", "academy", "shop")]}
    got, errors, _, _ = load(tmp_path, cfg, parks, venues, clubs, names=["parks_a.yaml", "offsnow_national.yaml", "clubs_national.yaml"])
    assert errors == []
    assert (len(got.parks), len(got.venues), len(got.clubs), got.files) == (9, 3, 3, 3)


def test_only_id_resort_and_name_are_needed_beside_one_cited_value(tmp_path, cfg):
    def mutate(d):
        d["parks"].append({"id": "delta-ridge-fixture-bare", "resort_id": "delta-ridge", "name": "Fixture Bare Park",
                           "theme": {"value": "Fixture bare park", **CITE}})
    assert errors_for(tmp_path, cfg, mutate) == []


def test_null_and_empty_blocks_read_as_left_out():
    p = FreestyleBatch.model_validate({"batch": "freestyle-x", "researched_date": "2026-11-28", "parks": [{
        "id": "a-b", "resort_id": "a", "name": "B", "scope": None,
        "theme": {"value": None, **CITE}, "difficulty": {"value": [], **CITE},
        "size": {"features": None, "acres": None, "length_ft": None, "jumps": None, "rails": None, "note": None, **CITE},
        "uphill": {"method": None, "name": None, "lap_note": None, **CITE}, "builder": {"name": None, **CITE},
        "night": {"value": None, **CITE}, "website": None}]}).parks[0]
    assert p.scope == "park" and p.cited() == [] and p.source_ids() == set()
    v = FreestyleBatch.model_validate({"batch": "freestyle-x", "researched_date": "2026-11-28", "venues": [{
        "id": "v", "name": "V", "resort_id": "a", "kind": "airbag", "state": "CO", "location": {"lat": None, "lon": None},
        "programs": {"value": "Camps", **CITE}, "note": {"value": "One fact given as a block", **CITE},
        "more": [{"value": "The first name of the field", **CITE}, {"value": None, **CITE}]}]}).venues[0]
    assert v.location is None and v.kind == ["airbag"] and [b.value for b in v.note] == ["One fact given as a block", "The first name of the field"]
    assert len(v.cited()) == 3


# ---------------------------------------------------------------- validation rules


def test_unknown_key_is_an_error(tmp_path, cfg):
    assert has(errors_for(tmp_path, cfg, lambda d: rec(d, "parks", "alpha-peak-fixture-tow-park").update(vibe="good")),
               "alpha-peak-fixture-tow-park", "vibe")
    assert has(errors_for(tmp_path, cfg, lambda d: rec(d, "venues", "fixture-dry-slope-vt").update(owner="A Person")), "owner")
    assert has(errors_for(tmp_path, cfg, lambda d: rec(d, "clubs", "fixture-shop-team").update(coach="A Person")), "coach")
    assert has(errors_for(tmp_path, cfg, lambda d: d.update(parcs=[])), "parcs")


def test_ids_are_unique_across_files(tmp_path, cfg):
    a, b = raw(), raw()
    b["batch"] = "freestyle-second"
    _, errors, _, _ = load(tmp_path, cfg, a, b)
    assert has(errors, "park 'alpha-peak-fixture-main-line'", "id also used", "unique across files")
    assert has(errors, "venue 'fixture-bounce-barn-co'", "id also used")
    assert has(errors, "club 'fixture-freeski-club'", "id also used")


def test_park_id_starts_with_its_resort_id(tmp_path, cfg):
    def mutate(d):
        rec(d, "parks", "bravo-bowl-fixture-bowl-park")["id"] = "fixture-bowl-park"
    assert has(errors_for(tmp_path, cfg, mutate), "fixture-bowl-park", "starts with the resort id")


def test_sources_must_be_defined_and_cited(tmp_path, cfg):
    def undefined(d):
        rec(d, "parks", "kilo-notch-fixture-notch-park")["theme"]["source_id"] = "fixture-fs-nowhere"
    assert has(errors_for(tmp_path, cfg, undefined), "kilo-notch-fixture-notch-park", "fixture-fs-nowhere", "not defined")

    def unused(d):
        d["sources"].append({"id": "fixture-fs-unused", "url": "https://example.com/fixture/unused", "title": "Unused", "accessed_date": "2026-11-28"})
    assert has(errors_for(tmp_path, cfg, unused), "source 'fixture-fs-unused'", "no record of the file cites it")

    def overview(d):
        rec(d, "parks", "alpha-peak-fixture-main-line")["overview"]["source_ids"] = ["fixture-fs-nowhere"]
    assert has(errors_for(tmp_path, cfg, overview), "overview", "fixture-fs-nowhere")


@pytest.mark.parametrize("key", ["source_id", "as_of", "confidence"])
def test_every_block_is_sourced(tmp_path, cfg, key):
    def park(d):
        del rec(d, "parks", "alpha-peak-fixture-main-line")["uphill"][key]
    assert has(errors_for(tmp_path, cfg, park), "alpha-peak-fixture-main-line", f"uphill.{key}")

    def venue(d):
        del rec(d, "venues", "fixture-bounce-barn-co")["location"][key]
    assert has(errors_for(tmp_path, cfg, venue), "fixture-bounce-barn-co", f"location.{key}")

    def club(d):
        del rec(d, "clubs", "fixture-freeski-club")["ages"][key]
    assert has(errors_for(tmp_path, cfg, club), "fixture-freeski-club", f"ages.{key}")


def test_a_record_cites_at_least_one_source(tmp_path, cfg):
    def park(d):
        p = rec(d, "parks", "kilo-notch-fixture-notch-park")
        del p["theme"], p["uphill"]
        d["sources"] = [s for s in d["sources"] if s["id"] != "fixture-fs-kilo-parks"]
    assert has(errors_for(tmp_path, cfg, park), "kilo-notch-fixture-notch-park", "cites no source")

    def club(d):
        del rec(d, "clubs", "fixture-shop-team")["website"]
        d["sources"] = [s for s in d["sources"] if s["id"] != "fixture-fs-shop"]
    assert has(errors_for(tmp_path, cfg, club), "fixture-shop-team", "cites no source")


def test_resort_ids_must_exist(tmp_path, cfg):
    assert has(errors_for(tmp_path, cfg, lambda d: rec(d, "parks", "kilo-notch-fixture-notch-park").update(
        id="no-such-resort-park", resort_id="no-such-resort")), "resort_id 'no-such-resort' is no resort")
    assert has(errors_for(tmp_path, cfg, lambda d: rec(d, "venues", "fixture-water-ramp-ut").update(resort_id="no-such-resort")),
               "fixture-water-ramp-ut", "resort_id 'no-such-resort'")
    assert has(errors_for(tmp_path, cfg, lambda d: rec(d, "venues", "fixture-water-ramp-ut").update(serves_resorts=["nope"])),
               "serves_resorts 'nope'")
    assert has(errors_for(tmp_path, cfg, lambda d: rec(d, "clubs", "fixture-freeski-club").update(resort_ids=["alpha-peak", "nope"])),
               "fixture-freeski-club", "resort_ids 'nope'")


@pytest.mark.parametrize("kind,rid,path,bad,word", [
    ("parks", "alpha-peak-fixture-main-line", ("difficulty", "value"), ["medium", "huge"], "difficulty"),
    ("parks", "alpha-peak-fixture-main-line", ("feature_style", "value"), ["slopestyle", "freeride"], "feature_style"),
    ("parks", "alpha-peak-fixture-main-line", ("uphill", "method"), "helicopter", "uphill.method"),
    ("parks", "alpha-peak-fixture-main-line", ("uphill", "method"), "j-bar", "uphill.method"),
    ("parks", "alpha-peak-fixture-main-line", ("scope",), "mountain", "scope"),
    ("parks", "alpha-peak-fixture-main-line", ("overview", "status"), "final", "overview.status"),
    ("parks", "alpha-peak-fixture-main-line", ("theme", "confidence"), "certain", "theme.confidence"),
    ("venues", "fixture-bounce-barn-co", ("kind",), ["trampoline", "ball_pit"], "kind"),
    ("venues", "fixture-bounce-barn-co", ("location", "precision"), "region", "location.precision"),
    ("clubs", "fixture-freeski-club", ("kind",), "gang", "kind"),
])
def test_enums_are_checked(tmp_path, cfg, kind, rid, path, bad, word):
    def mutate(d):
        o = rec(d, kind, rid)
        for k in path[:-1]:
            o = o[k]
        o[path[-1]] = bad
    assert has(errors_for(tmp_path, cfg, mutate), rid, word)


def test_club_disciplines_come_from_the_config(tmp_path, cfg):
    errs = errors_for(tmp_path, cfg, lambda d: rec(d, "clubs", "fixture-freeski-club").update(disciplines=["slopestyle", "curling"]))
    assert has(errs, "fixture-freeski-club", "discipline 'curling'", "club_disciplines")


def test_lists_hold_each_value_once(tmp_path, cfg):
    def mutate(d):
        rec(d, "parks", "alpha-peak-fixture-main-line")["difficulty"]["value"] = ["large", "large"]
    assert has(errors_for(tmp_path, cfg, mutate), "difficulty", "listed twice")


def test_text_limits(tmp_path, cfg, defs):
    lim = defs.limits
    assert (lim.text_max_chars, lim.summary_max_chars) == (200, 320)
    long = "x" * (lim.text_max_chars + 1)
    cases = [("parks", "alpha-peak-fixture-main-line", ("theme", "value"), "theme"),
             ("parks", "alpha-peak-fixture-main-line", ("halfpipe", "value"), "halfpipe"),
             ("parks", "alpha-peak-fixture-main-line", ("uphill", "name"), "uphill.name"),
             ("parks", "alpha-peak-fixture-main-line", ("uphill", "lap_note"), "uphill.lap_note"),
             ("parks", "alpha-peak-fixture-main-line", ("jump_shape", "value"), "jump_shape"),
             ("parks", "alpha-peak-fixture-main-line", ("limits", "value"), "limits"),
             ("parks", "alpha-peak-fixture-main-line", ("insurance", "value"), "insurance"),
             ("parks", "alpha-peak-fixture-main-line", ("park_pass", "value"), "park_pass"),
             ("parks", "alpha-peak-fixture-main-line", ("builder", "name"), "builder.name"),
             ("parks", "alpha-peak-fixture-main-line", ("size", "note"), "size note"),
             ("venues", "fixture-bounce-barn-co", ("programs", "value"), "programs"),
             ("clubs", "fixture-freeski-club", ("ages", "value"), "ages"),
             ("clubs", "fixture-freeski-club", ("sanctioning", "value"), "sanctioning")]
    for kind, rid, path, word in cases:
        def mutate(d, kind=kind, rid=rid, path=path):
            rec(d, kind, rid)[path[0]][path[1]] = long
        tmp = tmp_path / word.replace(" ", "_").replace(".", "_")
        tmp.mkdir()
        assert has(errors_for(tmp, cfg, mutate), rid, word, f"keep it to {lim.text_max_chars}"), word

    def at_limit(d):
        rec(d, "parks", "alpha-peak-fixture-main-line")["theme"]["value"] = "x" * lim.text_max_chars
        rec(d, "parks", "alpha-peak-fixture-main-line")["overview"]["summary"] = "y" * lim.summary_max_chars
    (tmp_path / "ok").mkdir()
    assert errors_for(tmp_path / "ok", cfg, at_limit) == []

    def summary(d):
        rec(d, "parks", "alpha-peak-fixture-main-line")["overview"]["summary"] = "y" * (lim.summary_max_chars + 1)
    (tmp_path / "sum").mkdir()
    assert has(errors_for(tmp_path / "sum", cfg, summary), "overview summary", f"keep it to {lim.summary_max_chars}")

    def name(d):
        rec(d, "parks", "alpha-peak-fixture-main-line")["name"] = "n" * (lim.name_max_chars + 1)
    (tmp_path / "name").mkdir()
    assert has(errors_for(tmp_path / "name", cfg, name), "name is", f"keep it to {lim.name_max_chars}")

    def fact(d, n=lim.fact_note_max_chars + 1):
        rec(d, "venues", "fixture-bounce-barn-co")["note"]["value"] = "f" * n
        rec(d, "clubs", "fixture-freeski-club")["note"][0]["value"] = "f" * n
    (tmp_path / "fact").mkdir()
    errs = errors_for(tmp_path / "fact", cfg, fact)
    assert has(errs, "fixture-bounce-barn-co", "note[0]", f"keep it to {lim.fact_note_max_chars}") and has(errs, "fixture-freeski-club", "note[0]")
    (tmp_path / "fact_ok").mkdir()
    assert lim.fact_note_max_chars == 240 and errors_for(tmp_path / "fact_ok", cfg, lambda d: fact(d, 240)) == []

    def note(d):   # a research note may run longer than a field value
        rec(d, "venues", "fixture-bounce-barn-co")["programs"]["note"] = "n" * (lim.text_max_chars + 50)
    (tmp_path / "note").mkdir()
    assert errors_for(tmp_path / "note", cfg, note) == []

    def long_note(d):
        rec(d, "venues", "fixture-bounce-barn-co")["programs"]["note"] = "n" * (lim.note_max_chars + 1)
    (tmp_path / "long_note").mkdir()
    assert has(errors_for(tmp_path / "long_note", cfg, long_note), "programs note", f"keep it to {lim.note_max_chars}")


@pytest.mark.parametrize("lat,lon,state,ok", [
    (39.7, -106.3, "CO", True),
    (39.7, 106.3, "CO", False),       # the sign of the longitude
    (-106.3, 39.7, "CO", False),      # latitude and longitude swapped
    (61.2, -149.9, "AK", True),
    (61.2, -149.9, "CO", False),      # an Alaska point with a lower 48 state
    (39.7, -106.3, "AK", False),
    (51.5, -0.1, "CO", False),        # abroad
])
def test_points_lie_in_the_united_states(tmp_path, cfg, lat, lon, state, ok):
    def venue(d):
        v = rec(d, "venues", "fixture-bounce-barn-co")
        v["state"] = state
        v["location"].update(lat=lat, lon=lon)
    errs = errors_for(tmp_path, cfg, venue)
    # A latitude beyond 90 fails in the schema; every other bad point fails the box check.
    assert (errs == []) if ok else (has(errs, "fixture-bounce-barn-co", "outside") or has(errs, "fixture-bounce-barn-co", "location.lat"))

    def club(d):
        k = rec(d, "clubs", "fixture-ridge-academy")
        k["state"] = state
        k["location"].update(lat=lat, lon=lon)
    (tmp_path / "club").mkdir()
    errs = errors_for(tmp_path / "club", cfg, club)
    assert (errs == []) if ok else (has(errs, "fixture-ridge-academy", "outside") or has(errs, "fixture-ridge-academy", "location.lat"))


def test_state_codes_and_places(tmp_path, cfg):
    assert has(errors_for(tmp_path, cfg, lambda d: rec(d, "venues", "fixture-bounce-barn-co").update(state="ZZ")), "state ZZ is not a US state code")
    # A venue needs a resort of the build or its own sourced point; a club needs a home hill or a point.
    assert has(errors_for(tmp_path, cfg, lambda d: rec(d, "venues", "fixture-water-ramp-ut").update(resort_id=None)),
               "fixture-water-ramp-ut", "resort_id", "sourced location")
    assert has(errors_for(tmp_path, cfg, lambda d: rec(d, "clubs", "fixture-ridge-academy").update(location=None)),
               "fixture-ridge-academy", "home hill")
    assert has(errors_for(tmp_path, cfg, lambda d: rec(d, "clubs", "fixture-ridge-academy").update(state=None)),
               "fixture-ridge-academy", "needs its state")


def test_bad_numbers_dates_and_urls(tmp_path, cfg):
    def size(d):
        rec(d, "parks", "alpha-peak-fixture-main-line")["size"]["jumps"] = 6.5
    assert has(errors_for(tmp_path, cfg, size), "size.jumps", "whole number")

    def negative(d):
        rec(d, "parks", "alpha-peak-fixture-main-line")["size"]["features"] = -1
    assert has(errors_for(tmp_path, cfg, negative), "size.features")

    def night(d):
        rec(d, "parks", "alpha-peak-fixture-main-line")["night"]["value"] = "yes"
    assert has(errors_for(tmp_path, cfg, night), "night.value", "true or false")

    def url(d):
        rec(d, "parks", "alpha-peak-fixture-main-line")["website"]["value"] = "example.com/parks"
    assert has(errors_for(tmp_path, cfg, url), "website.value")

    def date(d):
        rec(d, "parks", "alpha-peak-fixture-main-line")["theme"]["as_of"] = "November 2026"
    assert has(errors_for(tmp_path, cfg, date), "theme.as_of")

    def batch(d):
        d["batch"] = "parks rockies"
    assert has(errors_for(tmp_path, cfg, batch), "batch")


def test_yaml_parse_error_is_reported(tmp_path, cfg):
    _, errors, _, _ = load(tmp_path, cfg, "parks: [unclosed")
    assert has(errors, "YAML parse error")


# ---------------------------------------------------------------- compile and joins


def test_compiled_shape_and_order(tmp_path, cfg, defs):
    out = compiled(tmp_path, cfg)
    assert [r["id"] for r in out["resorts"]] == ["hotel-lake", "alpha-peak", "bravo-bowl", "foxtrot-basin", "kilo-notch"]   # by state name, then name
    assert [d["id"] for d in out["difficulties"]] == list(DIFFICULTIES) and out["difficulties"][0]["short"] == "XS"
    assert [x["id"] for x in out["uphill_methods"]][0] == "rope_tow" and out["quick_uphill"] == "rope_tow"
    assert sorted(x["id"] for x in out["feature_styles"]) == sorted(FEATURE_STYLES)
    assert sorted(x["id"] for x in out["venue_kinds"]) == sorted(VENUE_KINDS)
    assert sorted(x["id"] for x in out["club_kinds"]) == sorted(CLUB_KINDS)
    assert out["colors"] == defs.colors.model_dump() and out["offsnow_km"] == defs.offsnow_km
    assert out["season"] == "2026/27" and out["states"]["VT"] == "Vermont"
    a = resort(out, "alpha-peak")
    assert (a["name"], a["state"], a["lat"], a["lon"]) == ("Alpha Peak", "CO", 39.64, -106.37)
    c = out["counts"]
    assert (c["resorts"], c["parks"], c["summaries"], c["venues"], c["clubs"], c["events"]) == (5, 7, 2, 3, 3, 2)
    assert (c["overviews"], c["overviews_waiting"], c["limits"], c["insurance"]) == (1, 1, 1, 1)
    assert c["by_uphill"]["rope_tow"] == 2 and c["by_difficulty"]["pro"] == 1 and c["by_style"]["halfpipe"] == 2
    assert c["by_state"] == {"CA": 1, "CO": 2, "UT": 1, "VT": 1}


def test_resort_scope_records_are_the_summary_and_never_a_park(tmp_path, cfg):
    out = compiled(tmp_path, cfg)
    a = resort(out, "alpha-peak")
    assert [p["id"] for p in a["parks"]] == ["alpha-peak-fixture-main-line", "alpha-peak-fixture-tow-park", "alpha-peak-fixture-start-park"]
    assert [p["id"] for p in a["summary"]] == ["alpha-peak-terrain-parks"] and a["summary"][0]["size"]["features"] == 55
    h = resort(out, "hotel-lake")
    assert h["parks"] == [] and h["summary"][0]["theme"]["value"].startswith("Fixture parks spread")
    assert "summary" not in resort(out, "bravo-bowl")
    data, _, _, _ = load(tmp_path / "x", cfg, raw()) if (tmp_path / "x").mkdir() is None else None
    # A resort with a summary only still has parks: it is in the file, with a null count (the sources name no park).
    assert (h["park_count"], a["park_count"], resort(out, "kilo-notch")["park_count"]) == (None, 3, 1)
    assert fs.resort_freestyle(data) == {"alpha-peak": {"parks": 3}, "bravo-bowl": {"parks": 1}, "foxtrot-basin": {"parks": 2},
                                         "hotel-lake": {"parks": None}, "kilo-notch": {"parks": 1}}


def test_facts_keep_their_sources_and_nulls_are_left_out(tmp_path, cfg):
    out = compiled(tmp_path, cfg)
    main, tow, start = resort(out, "alpha-peak")["parks"]
    assert main["uphill"] == {"source_id": "fixture-fs-alpha-parks", "as_of": "2026-11-28", "confidence": "published",
                              "method": "chairlift", "name": "Fixture Park Chair", "lap_note": "A park only chair with five minute laps"}
    assert main["size"]["acres"] == 12.5 and main["night"]["value"] is True and main["builder"]["name"] == "Fixture Park Builders"
    assert main["limits"]["value"].startswith("Inverted") and main["insurance"]["value"].startswith("The fixture operator")
    assert tow["uphill"]["method"] == "rope_tow" and "lap_note" not in tow["uphill"] and "insurance" not in tow and "limits" not in tow
    assert sorted(start) == ["id", "name", "theme"]   # the empty size block and the draft overview are left out


def test_overview_only_when_reviewed(tmp_path, cfg):
    out = compiled(tmp_path, cfg)
    main, _, start = resort(out, "alpha-peak")["parks"]
    assert main["overview"] == {"summary": "Fixture Main Line anchors a fictional park scene. Fixture crews rebuild the jump line every week.",
                                "source_ids": ["fixture-fs-alpha-parks", "fixture-fs-alpha-news"]}
    assert "overview" not in start and out["overviews_waiting"] == 1
    assert "FIXTURE DRAFT OVERVIEW" not in json.dumps(out)


def test_events_join_by_discipline_and_resort(tmp_path, cfg, defs):
    out = compiled(tmp_path, cfg)
    assert resort(out, "alpha-peak")["events"] == ["alpha-peak-rail-jam"]      # its alpine cup and league are no freestyle events
    assert resort(out, "foxtrot-basin")["events"] == ["foxtrot-basin-banked"]
    assert "events" not in resort(out, "bravo-bowl")                           # skimo and uphill events
    assert "events" not in resort(out, "kilo-notch")
    jam = next(e for e in out["events"] if e["id"] == "alpha-peak-rail-jam")
    assert jam["resort_id"] == "alpha-peak" and jam["discipline"] == "rail_jam" and jam["edition_2026_27"]["start"] == "2027-01-16"
    assert jam["signup"]["url"]["value"].endswith("/rail-jam/register") and "venue_id" not in jam
    labels = {d["id"]: d["label"] for d in out["event_disciplines"]}
    assert list(labels) == defs.event_disciplines and labels["rail_jam"] == "Rail jam" and labels["banked_slalom"] == "Banked slalom"


def test_an_extra_discipline_counts_and_other_resorts_do_not(tmp_path, cfg, defs):
    evc = {"season": {"label": "2026/27"}, "groups": [], "venues": [
        {"id": "bravo-bowl", "resort_id": "bravo-bowl"}, {"id": "golf-canyon", "resort_id": "golf-canyon"}, {"id": "a-town"}],
        "events": [
            {"id": "e1", "name": "E1", "discipline": "fun_race", "disciplines_also": ["big_air"], "venue_id": "bravo-bowl"},
            {"id": "e2", "name": "E2", "discipline": "slopestyle", "venue_id": "golf-canyon"},     # a resort with no park record
            {"id": "e3", "name": "E3", "discipline": "rail_jam", "venue_id": "a-town"},            # no resort
            {"id": "e4", "name": "E4", "discipline": "skimo", "venue_id": "bravo-bowl"}]}
    assert {k: [e["id"] for e in v] for k, v in fs.freestyle_events(evc, defs).items()} == {"bravo-bowl": ["e1"], "golf-canyon": ["e2"]}
    data, errors, _, _ = load(tmp_path, cfg, raw())
    out = fs.compile_freestyle(data, defs, PLACES, evc, HEADER)
    assert resort(out, "bravo-bowl")["events"] == ["e1"] and [e["id"] for e in out["events"]] == ["e1"]


def test_clubs_join_by_resort_ids(tmp_path, cfg):
    out = compiled(tmp_path, cfg)
    assert resort(out, "alpha-peak")["clubs"] == ["fixture-freeski-club"]
    assert resort(out, "bravo-bowl")["clubs"] == ["fixture-freeski-club"]
    assert resort(out, "foxtrot-basin")["clubs"] == ["fixture-shop-team"]
    assert "clubs" not in resort(out, "kilo-notch")          # the academy gives its own point and no home hill
    by = {k["id"]: k for k in out["clubs"]}
    assert by["fixture-freeski-club"]["point"] == {"lat": 39.64, "lon": -106.37, "precision": "venue", "from": "resort"}
    assert by["fixture-freeski-club"]["state"] == "CO"
    assert by["fixture-ridge-academy"]["point"] == {"lat": 44.48, "lon": -72.7, "precision": "town", "from": "club"}
    assert by["fixture-ridge-academy"]["resort_ids"] == [] and by["fixture-ridge-academy"]["town"] == "Fixture Ridge Town"


def test_offsnow_joins_by_source_or_distance(tmp_path, cfg, defs):
    out = compiled(tmp_path, cfg)
    by = {v["id"]: v for v in out["venues"]}
    assert by["fixture-bounce-barn-co"]["point"] == {"lat": 39.7, "lon": -106.3, "precision": "venue", "from": "venue"}
    assert by["fixture-water-ramp-ut"]["point"] == {"lat": 40.62, "lon": -111.59, "precision": "venue", "from": "resort"}
    assert "location" not in by["fixture-water-ramp-ut"]
    # Alpha Peak: the barn 9 km away. Bravo Bowl: the barn 31 km away. Both inside freestyle.offsnow_km.
    a = resort(out, "alpha-peak")["offsnow"]
    assert [x["id"] for x in a] == ["fixture-bounce-barn-co"] and 8 < a[0]["km"] < 10 and "tied" not in a[0]
    assert 28 < resort(out, "bravo-bowl")["offsnow"][0]["km"] < 34
    # Foxtrot Basin: a source ties the water ramp at Golf Canyon to it.
    assert resort(out, "foxtrot-basin")["offsnow"] == [{"id": "fixture-water-ramp-ut", "km": pytest.approx(5.4, abs=0.3), "tied": True}]
    # Kilo Notch: the dry slope is about 148 km away, beyond the limit; Hotel Lake has none.
    assert "offsnow" not in resort(out, "kilo-notch") and "offsnow" not in resort(out, "hotel-lake")
    assert "fixture-old-gym-co" not in by and "FIXTURE HELD VENUE" not in json.dumps(out)
    assert by["fixture-bounce-barn-co"]["notes"] == [{"value": "A fixture story counts three trampolines and one foam pit",
                                                      "source_id": "fixture-fs-barn-story", "as_of": "2020-02-05", "confidence": "estimated"}]


def test_offsnow_distance_limit_and_cap(defs):
    place = PLACES["alpha-peak"]
    def venue(i, dlat, **extra):
        return {"id": f"v{i}", "point": {"lat": place.lat + dlat, "lon": place.lon}, **extra}
    edge = defs.offsnow_km / 111.19     # degrees of latitude
    vs = [venue(0, edge * 0.99), venue(1, edge * 1.02), venue(2, 3.0, serves_resorts=["alpha-peak"]), venue(3, 0.0, resort_id="alpha-peak"),
          {"id": "v4"}, {"id": "v5", "serves_resorts": ["alpha-peak"]}]
    got = fs.nearby_offsnow(place, "alpha-peak", vs, defs)
    assert [x["id"] for x in got] == ["v3", "v0", "v2", "v5"]      # nearest first; a tied venue with no point last
    assert got[0] == {"id": "v3", "km": 0.0, "tied": True} and got[2]["tied"] is True and "km" not in got[3]
    many = [venue(i, 0.01 * i) for i in range(defs.offsnow_max + 4)]
    assert len(fs.nearby_offsnow(place, "alpha-peak", many, defs)) == defs.offsnow_max


def test_a_note_that_asks_for_a_check_holds_the_value_back(tmp_path, cfg):
    def mutate(d):
        rec(d, "venues", "fixture-bounce-barn-co")["note"]["note"] = "A fixture page says it may close; check before display."
        rec(d, "clubs", "fixture-freeski-club")["ages"]["note"] = "Verify before display."
        rec(d, "parks", "alpha-peak-fixture-main-line")["halfpipe"]["note"] = "Old page. Check before display."
    data = raw()
    mutate(data)
    fdata, errors, warnings, _ = load(tmp_path, cfg, data)
    assert errors == []
    w = next(w for w in warnings if "cited value(s) are held back" in w)
    assert "venue 'fixture-bounce-barn-co' note" in w and "club 'fixture-freeski-club' ages" in w and "park 'alpha-peak-fixture-main-line' halfpipe" in w
    out = fs.compile_freestyle(fdata, cfg.definitions.freestyle, PLACES, None, HEADER)
    assert "notes" not in next(v for v in out["venues"] if v["id"] == "fixture-bounce-barn-co")
    assert "notes" in next(k for k in out["clubs"] if k["id"] == "fixture-freeski-club")
    assert "ages" not in next(k for k in out["clubs"] if k["id"] == "fixture-freeski-club")
    assert "halfpipe" not in resort(out, "alpha-peak")["parks"][0]


def test_search_index_and_source_ids(tmp_path, cfg):
    reg = SourceRegistry()
    fdata, errors, _, _ = load(tmp_path, cfg, raw(), registry=reg)
    out = fs.compile_freestyle(fdata, cfg.definitions.freestyle, PLACES, events_compiled(tmp_path, cfg, reg), HEADER)
    idx = fs.search_index(out)
    assert idx["version"] == 1 and len(idx["resorts"]) == 5
    assert ["alpha-peak", "Alpha Peak", "CO", ["Fixture Main Line", "Fixture Tow Park", "Fixture Start Park"]] in idx["resorts"]
    assert ["hotel-lake", "Hotel Lake", "CA", []] in idx["resorts"]
    ids = fs.source_ids(out)
    assert ids <= reg.ids() and {"fixture-fs-alpha-rules", "fixture-fs-barn-story", "fixture-fs-shop", "fixture-ev-jam"} <= ids
    assert "fixture-fs-old-gym" not in ids


# ---------------------------------------------------------------- config


def test_config_lists_the_contract_vocabulary(defs):
    assert [d.id for d in defs.difficulties] == list(DIFFICULTIES)
    assert sorted(x.id for x in defs.uphill_methods) == sorted(UPHILL_METHODS)
    assert defs.event_disciplines == ["rail_jam", "slopestyle", "big_air", "halfpipe", "moguls", "aerials", "ski_cross",
                                      "snowboard_cross", "banked_slalom"]
    assert defs.offsnow_km > 0 and defs.quick_uphill == "rope_tow" and "j_bar" in UPHILL_METHODS


def test_config_rejects_bad_settings(cfg):
    base = cfg.definitions.freestyle.model_dump()

    def make(**over):
        d = copy.deepcopy(base)
        d.update(over)
        return FreestyleDefs.model_validate(d)

    with pytest.raises(ValueError, match="smallest first"):
        make(difficulties=list(reversed(base["difficulties"])))
    with pytest.raises(ValueError, match="exactly the ids"):
        make(uphill_methods=base["uphill_methods"][:-1])
    with pytest.raises(ValueError, match="listed twice"):
        make(club_disciplines=base["club_disciplines"] + [base["club_disciplines"][0]])
    with pytest.raises(ValueError, match="contrast"):
        make(colors={**base["colors"], "park": "#202020"})
    with pytest.raises(ValueError, match="apart"):
        make(colors={**base["colors"], "club": base["colors"]["park"]})
    with pytest.raises(ValueError, match="quick_uphill"):
        make(quick_uphill="escalator")
    with pytest.raises(ValueError):
        make(offsnow_km=0)
    with pytest.raises(ValueError):
        make(event_disciplines=[])


def test_event_disciplines_are_events_disciplines(cfg):
    from pipeline.config import Definitions
    d = cfg.definitions.model_dump()
    d["freestyle"]["event_disciplines"] = ["rail_jam", "curling"]
    with pytest.raises(ValueError, match="curling"):
        Definitions.model_validate(d)


# ---------------------------------------------------------------- the build


def _config_dir(repo_root: Path, tmp_path: Path) -> Path:
    """A copy of the config with the ownership cross check relaxed, as the fixture raw dir needs."""
    cfg_dir = tmp_path / "config"
    if not cfg_dir.exists():
        shutil.copytree(repo_root / "config", cfg_dir)
        p = cfg_dir / "definitions.yaml"
        data = yaml.safe_load(p.read_text())
        data["ownership"]["missing_tier_a_record"] = "warn"
        p.write_text(yaml.safe_dump(data, sort_keys=False))
    return cfg_dir


def _build(repo_root: Path, raw_dir: Path, out: Path, tmp_path: Path):
    return build(repo_root, raw_dir=raw_dir, out_dir=out, report_path=tmp_path / "r.md", states_geojson=False,
                 config_dir=_config_dir(repo_root, tmp_path))


def test_build_writes_an_empty_file_without_raw_data(raw_dir, tmp_path, repo_root):
    out = tmp_path / "build"
    result = _build(repo_root, raw_dir, out, tmp_path)
    assert any("no freestyle files" in w for w in result.warnings)
    file = json.loads((out / "freestyle.json").read_text())
    assert file["resorts"] == [] and file["venues"] == [] and file["clubs"] == [] and file["counts"]["parks"] == 0
    assert json.loads((out / "freestyle-search.json").read_text())["resorts"] == []
    assert all(r.get("freestyle") is None for r in json.loads((out / "resorts.json").read_text())["resorts"])


def test_build_joins_parks_to_resorts_and_registers_sources(raw_dir, tmp_path, repo_root):
    ids = [r["id"] for r in json.loads((_first_build(raw_dir, tmp_path, repo_root) / "resorts.json").read_text())["resorts"]][:2]
    src = {"id": "fixture-fs-build", "url": "https://example.com/fixture/freestyle/build", "title": "Synthetic fixture: build", "accessed_date": "2026-11-28"}
    cite = {"source_id": "fixture-fs-build", "as_of": "2026-11-28", "confidence": "estimated"}
    data = {"batch": "freestyle-build-fixture", "researched_date": "2026-11-28", "sources": [src], "parks": [
        {"id": f"{ids[0]}-fixture-park", "resort_id": ids[0], "name": "Fixture Park", "theme": {"value": "Fixture theme", **cite}},
        {"id": f"{ids[0]}-fixture-second", "resort_id": ids[0], "name": "Fixture Second", "difficulty": {"value": ["small"], **cite}},
        {"id": f"{ids[1]}-terrain-parks", "resort_id": ids[1], "name": "Fixture summary", "scope": "resort", "theme": {"value": "Fixture summary", **cite}}]}
    (raw_dir / "freestyle").mkdir()
    (raw_dir / "freestyle" / "parks_fixture.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
    out = tmp_path / "build2"
    _build(repo_root, raw_dir, out, tmp_path)
    file = json.loads((out / "freestyle.json").read_text())
    assert sorted(r["id"] for r in file["resorts"]) == sorted(ids) and file["counts"]["parks"] == 2 and file["counts"]["summaries"] == 1
    resorts = {r["id"]: r for r in json.loads((out / "resorts.json").read_text())["resorts"]}
    assert resorts[ids[0]]["freestyle"] == {"parks": 2} and resorts[ids[1]]["freestyle"] == {"parks": None}
    assert sum(1 for r in resorts.values() if r.get("freestyle")) == 2
    sources = {s["id"] for s in json.loads((out / "sources.json").read_text())["sources"]}
    assert "fixture-fs-build" in sources
    search = json.loads((out / "freestyle-search.json").read_text())
    assert sorted(len(r[3]) for r in search["resorts"]) == [0, 2]


def _first_build(raw_dir, tmp_path, repo_root) -> Path:
    out = tmp_path / "build1"
    _build(repo_root, raw_dir, out, tmp_path)
    return out


def test_build_fails_on_a_bad_file(raw_dir, tmp_path, repo_root):
    (raw_dir / "freestyle").mkdir()
    (raw_dir / "freestyle" / "parks_bad.yaml").write_text(yaml.safe_dump({
        "batch": "freestyle-bad", "researched_date": "2026-11-28", "sources": [],
        "parks": [{"id": "nowhere-park", "resort_id": "nowhere", "name": "Nowhere Park",
                   "theme": {"value": "x", "source_id": "missing-source", "as_of": "2026-11-28", "confidence": "estimated"}}]}))
    with pytest.raises(BuildError) as e:
        _build(repo_root, raw_dir, tmp_path / "build", tmp_path)
    assert "missing-source" in "\n".join(e.value.errors)


def test_real_files_validate_against_the_real_resorts(cfg):
    """The research files as they are today: every lane file on disk passes every rule (resort ids against the
    committed data/build/resorts.json). Skipped when the checkout has no build or no freestyle files."""
    resorts_path = REPO / "data" / "build" / "resorts.json"
    folder = REPO / "data" / "raw" / "freestyle"
    if not resorts_path.is_file() or not folder.is_dir() or not any(folder.glob("*.yaml")):
        pytest.skip("no real build or no freestyle files in this checkout")
    places = {r["id"]: ev.ResortPlace(r["name"], r["state"], r["lat"], r["lon"], r["location_source_id"])
              for r in json.loads(resorts_path.read_text())["resorts"]}
    data, errors, _ = fs.load_freestyle(REPO / "data" / "raw", SourceRegistry(), places, cfg.definitions.freestyle, rel=lambda p: p.name)
    assert errors == []
    out = fs.compile_freestyle(data, cfg.definitions.freestyle, places, None, HEADER)
    assert out["counts"]["parks"] == sum(1 for p in data.parks if p.scope == "park")
    assert all("overview" not in p or p["overview"] for r in out["resorts"] for p in r["parks"])
    assert "check before display" not in json.dumps(out).lower()
