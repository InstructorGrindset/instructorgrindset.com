"""Tests for pipeline/snowkite_ideal.py: the ideal zones build (ROADMAP item 25; docs/map/SNOWKITE.md "Ideal zones").

Every zone, station, park unit and source below is synthetic: tests/map/snowkite_terrain_fixture/groups_fixture.json
with the established zones of tests/map/snowkite_fixture.yaml. No value here is real."""
from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest
import yaml

from pipeline import events as ev
from pipeline import snowkite as sk
from pipeline import snowkite_ideal as si
from pipeline.config import SnowkiteDefs, load_config
from pipeline.sources import SourceRegistry

REPO = Path(__file__).resolve().parents[2]
ZONES = REPO / "tests" / "map" / "snowkite_fixture.yaml"
EVENTS = REPO / "tests" / "map" / "snowkite_events_fixture.yaml"
TERRAIN = REPO / "tests" / "map" / "snowkite_terrain_fixture"
HEADER = {"version": 1, "generated_at": "2026-11-28T12:00:00Z"}
PLACES = {"alpha-peak": ev.ResortPlace("Alpha Peak", "CO", 39.64, -106.37, "fixture-location")}


@pytest.fixture(scope="module")
def cfg():
    return load_config(REPO / "config")


@pytest.fixture(scope="module")
def defs(cfg) -> SnowkiteDefs:
    return cfg.definitions.snowkite


def groups_raw() -> dict:
    return json.loads((TERRAIN / "groups_fixture.json").read_text())


def group(d: dict, zid: str) -> dict:
    return next(z for z in d["groups"] if z["id"] == zid)


def load(tmp_path: Path, cfg, groups=None, outlines=True, zones=True, terrain_source=True, more=None, defs=None):
    """The fixture zones, outlines and groups (dicts or text; None: no groups file) through the real loaders."""
    root = tmp_path / "raw"
    shutil.rmtree(root, ignore_errors=True)
    (root / "snowkite" / "terrain").mkdir(parents=True)
    (root / "events").mkdir()
    shutil.copy(EVENTS, root / "events" / "snowkite.yaml")
    if zones:
        shutil.copy(ZONES, root / "snowkite" / "zones_fixture.yaml")
    t = root / "snowkite" / "terrain"
    if outlines:
        shutil.copy(TERRAIN / "zone_outlines.json", t / "zone_outlines.json")
    if terrain_source:
        shutil.copy(TERRAIN / "source.json", t / "source.json")
    for name, g in {"groups_fixture.json": groups, **(more or {})}.items():
        if g is not None:
            (t / name).write_text(g if isinstance(g, str) else json.dumps(g))
    reg = SourceRegistry()
    edata, _, _ = ev.load_events(root, reg, PLACES, cfg.definitions.events, rel=lambda p: p.name)
    data, errors, warnings = sk.load_snowkite(root, reg, edata, PLACES, defs or cfg.definitions.snowkite, rel=lambda p: p.name)
    return data, errors, warnings, reg, ev.compile_events(edata, PLACES, cfg.definitions.events, HEADER)


def errs(tmp_path, cfg, fn, **kw) -> list[str]:
    d = groups_raw()
    fn(d)
    return load(tmp_path, cfg, d, **kw)[1]


def has(errors: list[str], *words: str) -> bool:
    return any(all(w in e for w in words) for e in errors)


def by_id(zones: list[dict]) -> dict[str, dict]:
    return {z["id"]: z for z in zones}


# ---------------------------------------------------------------- no file, the valid file


def test_no_groups_file_is_nothing(tmp_path, cfg, defs):
    data, errors, warnings, _, events = load(tmp_path, cfg)
    assert errors == [] and data.ideal is None and not any("ideal" in w for w in warnings)
    assert si.compile_ideal(data, defs, HEADER) == {}
    out = sk.compile_snowkite(data, defs, events, HEADER)
    assert "ideal" not in out and not any("ideal_zone_ids" in z for z in out["zones"])


def test_tier_filter_keeps_outstanding_and_good(tmp_path, cfg, defs):
    data, errors, _, _, _ = load(tmp_path, cfg, groups_raw())
    assert errors == []
    ideal = data.ideal
    assert ideal.read == 7 and ideal.files == 1
    # best tier first, then the best score of that tier; a zone ranked below both tiers is left out
    assert [z["id"] for z in ideal.zones] == ["fx-ice-1", "fx-free-1", "fx-land-1", "fx-ice-3", "fx-land-2", "fx-ice-2"]
    assert "fx-none-1" not in ideal.tier_of
    assert ideal.tier_of == {"fx-ice-1": "outstanding", "fx-free-1": "outstanding", "fx-land-1": "outstanding",
                             "fx-ice-3": "good", "fx-land-2": "good", "fx-ice-2": "good"}
    # a list entry below the tiers stays on a kept zone, with its rank and no tier
    assert by_id(ideal.zones)["fx-free-1"]["lists"] == {"freeride": {"score": 88.8, "rank": 1, "tier": "outstanding"},
                                                         "flat_land": {"score": 52.3, "rank": 25}}


def test_a_tier_the_config_does_not_keep_is_left_out(tmp_path, cfg, defs):
    d = groups_raw()
    group(d, "fx-ice-3")["lists"]["flat_ice"]["tier"] = "fair"
    data, errors, _, _, _ = load(tmp_path, cfg, d)
    assert errors == [] and "fx-ice-3" not in data.ideal.tier_of
    only = copy.deepcopy(defs.model_dump())
    only["ideal"]["tiers"] = only["ideal"]["tiers"][:1]
    data, errors, _, _, _ = load(tmp_path, cfg, groups_raw(), defs=SnowkiteDefs.model_validate(only))
    assert errors == [] and sorted(data.ideal.tier_of) == ["fx-free-1", "fx-ice-1", "fx-land-1"]


def test_kept_fields_and_rounding(tmp_path, cfg, defs):
    d = groups_raw()
    group(d, "fx-ice-1").update(lat=46.200049, lon=-93.620051)
    group(d, "fx-ice-1")["outline"][0] = [-93.660049, 46.176051]
    data, errors, _, _, _ = load(tmp_path, cfg, d)
    assert errors == []
    z = by_id(data.ideal.zones)
    ice = z["fx-ice-1"]
    assert (ice["lat"], ice["lon"]) == (46.2, -93.6201) and ice["outline"][0] == [-93.66, 46.1761]
    assert all(len(str(v).split(".")[-1]) <= 4 for zz in data.ideal.zones for pt in zz["outline"] for v in pt)
    # nothing the panel does not show
    dropped = {"also_in_block", "tree_shadow_share", "runout_share", "expedition_potential", "beginner_core", "surface_share",
               "kite_m2", "freeride_face", "score.total"}
    assert not dropped & {k for zz in data.ideal.zones for k in zz}
    assert set(ice["wind"]) == {"usable", "from"} and set(ice["station"]) == {"name", "km", "stations"}
    assert ice["station"] == {"name": "FIXTURE FIELD AIRPORT", "km": 12.4, "stations": 2}
    assert ice["score"] == {"wind": 30.1, "surface": 19.4, "terrain": 17.2, "access": 14.5, "season": 10}
    assert ice["kite"][0] == [11.2, 15] and ice["kite"][-1] is None and "kite_face" not in ice and "face" not in ice
    assert "expanse_acres" not in ice and ice["acres"] == 42500 and ice["elev_m"] == [380, 385, 392]
    land = z["fx-land-1"]
    assert land["score"]["face"] == 6 and land["expanse_acres"] == 880000 and land["size"] == "expedition"
    assert land["face"] == {"aspect": "SW", "relief_m": 310, "slope_deg": 14.2, "upslope_share": 0.82}
    # a row where every month is light wind is one word; a direction that never leaves the prevailing one is left out
    assert land["kite"] == "light" and land["kite_face"] == "light" and "from" not in land["wind"] and land["prevailing"] == "W"
    assert land["land_note"] == {"unit": "Fixture Peaks National Park", "relation": "inside", "km": 0}
    assert land["access"] == {"road_km": 0, "airport": "Fixture Int'l", "airport_km": 148}
    assert z["fx-land-2"]["access"] == {"road_km": 7.3}          # no airport named: none shown
    assert z["fx-land-2"]["land_note"] == {"unit": "Fixture Canyon National Monument and Preserve", "relation": "near", "km": 14}
    free = z["fx-free-1"]
    assert free["kite_face"] == [None, "light", [11, 14.9], [10.6, 14.4], "light", None, None]
    assert free["wind"]["from"] == [None, "W", "W", "W", "SW", None, None]
    assert "station" not in free and free["wind_basis"] == "era5_free_air"


def test_unit_name():
    assert si.unit_name("Denali NP & PRES", "National Park and Preserve") == "Denali National Park and Preserve"
    assert si.unit_name("Sequoia  NP", "National Park") == "Sequoia National Park"
    assert si.unit_name("Noatak N PRES", "National Preserve") == "Noatak National Preserve"
    assert si.unit_name("Fixture Wild Area", "National Park") == "Fixture Wild Area"   # no code to replace
    assert si.unit_name("Fixture Canyon NM", None) == "Fixture Canyon NM"


# ---------------------------------------------------------------- the link rule


def test_link_by_outline_and_by_distance(tmp_path, cfg, defs):
    data, errors, _, _, events = load(tmp_path, cfg, groups_raw())
    assert errors == []
    z = by_id(data.ideal.zones)
    assert z["fx-ice-1"]["established_zone_id"] == "fixture-flat-lake-mn"          # inside the lake outline
    assert z["fx-ice-2"]["established_zone_id"] == "fixture-glacier-field-ak"      # inside an outline in Alaska
    assert z["fx-land-1"]["established_zone_id"] == "fixture-high-plateau-co"      # 4.3 km from a zone with no outline
    for zid in ("fx-land-2", "fx-free-1", "fx-ice-3"):                              # 9.9 km, 20 km, far
        assert "established_zone_id" not in z[zid]
    assert data.ideal.links == {"fixture-flat-lake-mn": ["fx-ice-1"], "fixture-glacier-field-ak": ["fx-ice-2"],
                                "fixture-high-plateau-co": ["fx-land-1"]}
    out = sk.compile_snowkite(data, defs, events, HEADER)
    est = by_id(out["zones"])
    assert est["fixture-flat-lake-mn"]["ideal_zone_ids"] == ["fx-ice-1"]            # ids only
    assert est["fixture-high-plateau-co"]["ideal_zone_ids"] == ["fx-land-1"]
    assert "ideal_zone_ids" not in est["fixture-dune-field-wy"]


def test_link_distance_follows_the_config(tmp_path, cfg, defs):
    near = copy.deepcopy(defs.model_dump())
    near["ideal"]["match_km"] = 4
    data, errors, _, _, _ = load(tmp_path, cfg, groups_raw(), defs=SnowkiteDefs.model_validate(near))
    assert errors == [] and "established_zone_id" not in by_id(data.ideal.zones)["fx-land-1"]
    wide = copy.deepcopy(defs.model_dump())
    wide["ideal"]["match_km"] = 10
    data, _, _, _, _ = load(tmp_path, cfg, groups_raw(), defs=SnowkiteDefs.model_validate(wide))
    z = by_id(data.ideal.zones)
    assert z["fx-land-2"]["established_zone_id"] == "fixture-dune-field-wy" and "established_zone_id" not in z["fx-free-1"]


def test_link_without_outlines_uses_the_points(tmp_path, cfg, defs):
    data, errors, _, _, _ = load(tmp_path, cfg, groups_raw(), outlines=False)
    assert errors == []
    z = by_id(data.ideal.zones)
    assert z["fx-ice-1"]["established_zone_id"] == "fixture-flat-lake-mn"           # 1.5 km from the lake's point
    assert z["fx-ice-2"]["established_zone_id"] == "fixture-glacier-field-ak"       # 2.7 km
    assert z["fx-land-1"]["established_zone_id"] == "fixture-high-plateau-co"


def test_link_picks_the_smallest_outline_then_the_nearest_point():
    class Loc:
        def __init__(self, lat, lon):
            self.lat, self.lon = lat, lon

    class Est:
        def __init__(self, zid, lat=None, lon=None):
            self.id, self.location = zid, (Loc(lat, lon) if lat is not None else None)

    square = lambda c, d: [[c[0] - d, c[1] - d], [c[0] + d, c[1] - d], [c[0] + d, c[1] + d], [c[0] - d, c[1] + d]]  # noqa: E731
    outlines = {"big": {"rings": [square((-100.0, 45.0), 1.0)], "acres": 900000},
                "small": {"rings": [square((-100.0, 45.0), 0.2)], "acres": 40000}}
    est = [Est("big", 45.0, -100.0), Est("small", 45.0, -100.0), Est("near", 46.5, -100.0), Est("nearer", 46.52, -100.0), Est("nopoint")]
    zones = [{"id": "a", "lat": 45.05, "lon": -100.05}, {"id": "b", "lat": 45.6, "lon": -100.6}, {"id": "c", "lat": 46.53, "lon": -100.0},
             {"id": "d", "lat": 48.0, "lon": -100.0}, {"id": "e", "lat": 45.1, "lon": -100.1}]
    links = si.link_established(zones, est, outlines, 8, {"a": (1,), "e": (0,)})
    z = by_id(zones)
    assert z["a"]["established_zone_id"] == "small" and z["b"]["established_zone_id"] == "big"
    assert z["c"]["established_zone_id"] == "nearer" and "established_zone_id" not in z["d"]
    assert links == {"small": ["e", "a"], "big": ["b"], "nearer": ["c"]}            # in the order given, then by id
    assert si.point_in_ring(-100.0, 45.0, square((-100.0, 45.0), 0.2)) and not si.point_in_ring(-99.0, 45.0, square((-100.0, 45.0), 0.2))


# ---------------------------------------------------------------- sources and the header


def test_sources_resolve_in_the_registry(tmp_path, cfg, defs):
    data, errors, _, reg, _ = load(tmp_path, cfg, groups_raw(), outlines=False)   # no outlines file: the groups file registers them
    assert errors == []
    files = si.compile_ideal(data, defs, HEADER)
    assert si.source_ids(files) == {"fixture-terrain-landcover", "fixture-terrain-elevation"}
    assert all(s in reg for s in si.source_ids(files)) and "fixture-terrain-unused" not in reg
    assert reg.get("fixture-terrain-landcover").note.endswith("License: synthetic.")
    assert has(errs(tmp_path, cfg, lambda d: d.update(source_ids=["fixture-terrain-nowhere"])), "fixture-terrain-nowhere", "not defined")
    assert has(errs(tmp_path, cfg, lambda d: None, terrain_source=False, outlines=False), "fixture-terrain-landcover", "not defined")
    assert has(errs(tmp_path, cfg, lambda d: d.update(source_ids=[])), "source_ids")
    assert has(errs(tmp_path, cfg, lambda d: d.update(source_ids=["fixture-terrain-landcover"] * 2)), "listed twice")


def test_header_and_single_file(tmp_path, cfg, defs):
    data, errors, _, _, events = load(tmp_path, cfg, groups_raw())
    files = si.compile_ideal(data, defs, HEADER)       # six small zones: far under the split size
    assert list(files) == ["snowkite_ideal.json"]
    f = files["snowkite_ideal.json"]
    assert (f["version"], f["generated_at"], f["as_of"], f["confidence"]) == (1, HEADER["generated_at"], "2026-11-28", "estimated")
    assert f["source_ids"] == ["fixture-terrain-landcover", "fixture-terrain-elevation"]
    assert f["months"] == [11, 12, 1, 2, 3, 4, 5] and f["tier"] is None
    assert f["files"] == {"outstanding": "snowkite_ideal.json", "good": "snowkite_ideal.json"}
    assert f["weights"] == {"wind": 35, "surface": 20, "terrain": 20, "access": 15, "season": 10} == defs.ideal.weights.model_dump()
    assert f["rider_kg"] == 80 and f["match_km"] == defs.ideal.match_km
    assert [t["id"] for t in f["tiers"]] == ["outstanding", "good"]
    lists = {x["id"]: x for x in f["lists"]}
    assert list(lists) == ["flat_ice", "flat_land", "freeride"]
    assert lists["flat_ice"]["counts"] == {"outstanding": 1, "good": 2} and lists["flat_ice"]["ranked"] == 20
    assert lists["flat_land"]["counts"] == {"outstanding": 1, "good": 1} and lists["freeride"]["counts"] == {"outstanding": 1, "good": 1}
    assert lists["flat_land"]["tiered"] == {"outstanding": 3, "good": 8}             # before the regional cut
    assert lists["freeride"]["color"] == "#ff6b4a" and lists["freeride"]["shape"] == "triangle" and lists["freeride"]["label"] == "Freeride"
    assert f["labels"]["wind_basis"]["era5_corrected"] == "Model wind corrected by station bias" and f["labels"]["sizes"]["expedition"]
    assert f["counts"] == {"zones": 6, "all_zones": 6, "linked": 3} and len(f["zones"]) == 6
    # snowkite.json carries what the box needs before an ideal file loads
    block = sk.compile_snowkite(data, defs, events, HEADER)["ideal"]
    assert block["files"] == f["files"] and block["counts"] == {"zones": 6, "linked": 3} and block["confidence"] == "estimated"
    assert block["lists"][0] == {"id": "flat_ice", "label": "Flat ice", "color": "#19c2ff", "shape": "ring", "counts": {"outstanding": 1, "good": 2}}
    assert block["mark"] == defs.ideal.mark.model_dump() and "zones" not in block


def test_split_by_tier_over_the_size_limit(tmp_path, cfg, defs):
    data, _, _, _, events = load(tmp_path, cfg, groups_raw())
    files = si.compile_ideal(data, defs, HEADER, split_over_kb=0)
    assert list(files) == ["snowkite_ideal.json", "snowkite_ideal_good.json"]
    first, second = files["snowkite_ideal.json"], files["snowkite_ideal_good.json"]
    assert first["tier"] == "outstanding" and [z["id"] for z in first["zones"]] == ["fx-ice-1", "fx-free-1", "fx-land-1"]
    assert second["tier"] == "good" and [z["id"] for z in second["zones"]] == ["fx-ice-3", "fx-land-2", "fx-ice-2"]
    names = {"outstanding": "snowkite_ideal.json", "good": "snowkite_ideal_good.json"}
    assert first["files"] == second["files"] == names
    assert first["counts"] == {"zones": 3, "all_zones": 6, "linked": 3} and second["counts"]["zones"] == 3
    assert first["lists"] == second["lists"]            # counts cover every kept zone in both files
    # a zone outstanding in one list and good in another lives with its best tier
    assert by_id(first["zones"])["fx-land-1"]["lists"]["freeride"]["tier"] == "good"
    # the config limit decides: the fixture is under it, a limit under its size splits
    size = len(json.dumps(si.compile_ideal(data, defs, HEADER)["snowkite_ideal.json"], separators=(",", ":")).encode()) / 1000
    assert size < defs.ideal.split_over_kb
    assert len(si.compile_ideal(data, defs, HEADER, split_over_kb=size + 0.01)) == 1
    assert len(si.compile_ideal(data, defs, HEADER, split_over_kb=size - 0.01)) == 2


def test_write_and_stale_files(tmp_path, cfg, defs):
    data, _, _, _, _ = load(tmp_path, cfg, groups_raw())
    out = tmp_path / "build"
    out.mkdir()
    written = {}

    def write_json(path, payload, compact=False):
        written[path.name] = compact
        path.write_text(json.dumps(payload))

    si.write(out, si.compile_ideal(data, defs, HEADER, split_over_kb=0), defs, write_json)
    assert sorted(p.name for p in out.iterdir()) == ["snowkite_ideal.json", "snowkite_ideal_good.json"] and all(written.values())
    files = sk.write_ideal(out, data, defs, HEADER, write_json)     # one file now: the tier file goes
    assert list(files) == ["snowkite_ideal.json"] and [p.name for p in out.iterdir()] == ["snowkite_ideal.json"]
    assert len(json.loads((out / "snowkite_ideal.json").read_text())["zones"]) == 6
    empty, _, _, _, _ = load(tmp_path, cfg)                          # the terrain files are gone: no ideal file stays
    assert sk.write_ideal(out, empty, defs, HEADER, write_json) == {} and list(out.iterdir()) == []


def test_regions_join(tmp_path, cfg, defs):
    a = groups_raw()
    b = groups_raw()
    b["region"] = "other"
    b["as_of"] = "2026-11-20"
    b["groups"] = [dict(copy.deepcopy(group(b, "fx-ice-3")), id="fx-other-1", lat=47.6, lon=-95.0)]
    b["groups"][0]["lists"]["flat_ice"].update(score=95.0, rank=2, tier="outstanding")
    b["groups"][0]["outline"] = [[-95.04, 47.57], [-94.96, 47.57], [-95.0, 47.64]]
    data, errors, _, _, _ = load(tmp_path, cfg, a, more={"groups_other.json": b})
    assert errors == [] and data.ideal.files == 2 and data.ideal.read == 8
    assert data.ideal.zones[0]["id"] == "fx-other-1" and data.ideal.ranked["flat_ice"] == 40
    assert data.ideal.as_of == "2026-11-20"                          # the oldest file dates the build
    dup = copy.deepcopy(b)
    dup["groups"][0]["id"] = "fx-ice-1"
    assert has(load(tmp_path, cfg, a, more={"groups_other.json": dup})[1], "fx-ice-1", "unique across files")
    late = copy.deepcopy(b)
    late["months"] = [12, 1, 2]
    assert has(load(tmp_path, cfg, a, more={"groups_other.json": late})[1], "groups_other.json", "months")


# ---------------------------------------------------------------- errors: a missing key fails loudly


@pytest.mark.parametrize("key", ["id", "name", "state", "lat", "lon", "lists", "score", "acres", "expanse_acres", "size", "surface",
                                 "band", "classes", "elev_m", "freeride_face", "season", "prevailing", "wind_basis", "station",
                                 "wind", "kite_m2", "access", "land_note", "outline"])
def test_a_missing_zone_key_is_an_error(tmp_path, cfg, key):
    e = errs(tmp_path, cfg, lambda d: group(d, "fx-land-1").pop(key))
    assert has(e, key, "Field required") and (key == "id" or has(e, "fx-land-1"))


@pytest.mark.parametrize("path", ["lists.flat_land.rank", "lists.flat_land.tier", "lists.flat_land.score", "score.wind", "score.season",
                                  "score.freeride_terrain", "freeride_face.aspect", "freeride_face.relief_m", "freeride_face.slope_deg",
                                  "freeride_face.upslope_share", "wind.usable", "wind.from", "kite_m2.flat", "kite_m2.on_slope",
                                  "access.road_km", "access.airport", "access.airport_km", "land_note.unit", "land_note.relation",
                                  "land_note.km"])
def test_a_missing_nested_key_is_an_error(tmp_path, cfg, path):
    def drop(d):
        o = group(d, "fx-land-1")
        *head, last = path.split(".")
        for k in head:
            o = o[k]
        del o[last]
    assert has(errs(tmp_path, cfg, drop), "fx-land-1", path.split(".")[-1], "Field required")


@pytest.mark.parametrize("key", ["region", "as_of", "confidence", "source_ids", "months", "lists", "groups"])
def test_a_missing_header_key_is_an_error(tmp_path, cfg, key):
    assert has(errs(tmp_path, cfg, lambda d: d.pop(key)), "groups_fixture.json", key, "Field required")


def test_an_unknown_key_is_ignored(tmp_path, cfg):
    def more(d):
        d["new_header_field"] = 1
        group(d, "fx-ice-1")["new_field"] = {"x": 1}
        group(d, "fx-ice-1")["wind"]["new_series"] = [1, 2]
    assert errs(tmp_path, cfg, more) == []


def test_zone_rules(tmp_path, cfg, defs):
    g = lambda d, zid="fx-ice-1": group(d, zid)  # noqa: E731
    e = lambda fn, **kw: errs(tmp_path, cfg, fn, **kw)  # noqa: E731
    assert has(e(lambda d: g(d).update(state="ZZ")), "fx-ice-1", "not a US state code")
    assert has(e(lambda d: g(d).update(lat=20.0)), "fx-ice-1", "outside the lower 48", "check the signs")
    assert has(e(lambda d: g(d).update(lon=93.62)), "outside the lower 48")
    assert has(e(lambda d: g(d, "fx-ice-2").update(lat=46.2, lon=-93.6)), "fx-ice-2", "outside Alaska")
    assert has(e(lambda d: g(d).update(outline=[[p[1], p[0]] for p in g(d)["outline"]])), "outline has a point outside", "[lon, lat]")
    assert has(e(lambda d: g(d).update(outline=g(d)["outline"][:2])), "outline")
    n = defs.ideal.outline_max_points
    assert has(e(lambda d: g(d).update(outline=[[-93.6 + i * 0.001, 46.2 + (i % 2) * 0.001] for i in range(n + 1)])), f"{n + 1} points", f"keep it to {n}")
    assert e(lambda d: g(d).update(outline=[[-93.6 + i * 0.001, 46.2 + (i % 2) * 0.001] for i in range(n)])) == []
    assert has(e(lambda d: g(d)["lists"].update(steep={"score": 50.0, "rank": 3, "tier": "good"})), "lists ['steep']", "no label in config")
    assert has(e(lambda d: d["lists"].update(steep={"ranked": 4})), "list 'steep'", "snowkite.ideal.lists")
    for key, bad in (("surface", "sand"), ("band", "ridge"), ("size", "vast"), ("wind_basis", "guess")):
        assert has(e(lambda d, key=key, bad=bad: g(d).update({key: bad})), "fx-ice-1", key, bad, "no label in config")
    assert has(e(lambda d: g(d).update(classes=["beginner", "expert"])), "classes ['expert']")
    assert has(e(lambda d: g(d).update(season=[12, 1, 6])), "season", "outside the file's months")
    assert has(e(lambda d: g(d).update(season=[12, 12])), "season")
    assert has(e(lambda d: g(d).update(station=None)), "wind_basis is station and no station is named")
    assert has(e(lambda d: g(d)["wind"].update(usable=[0.5, 0.6])), "wind.usable has 2 values for 7 months")
    assert has(e(lambda d: g(d)["wind"].update({"from": ["NW"] * 6})), "wind.from has 6 values")
    assert has(e(lambda d: g(d)["kite_m2"].update(flat=[[9.0, 12.0]] * 8)), "kite_m2.flat has 8 values")
    assert has(e(lambda d: g(d, "fx-free-1")["kite_m2"].update(on_slope=[None] * 3)), "fx-free-1", "kite_m2.on_slope has 3 values")
    assert has(e(lambda d: g(d)["kite_m2"].update(flat=["x" * 61] + g(d)["kite_m2"]["flat"][1:])), "kite size text is 61 characters")
    assert has(e(lambda d: g(d)["wind"].update(usable=[1.2] + g(d)["wind"]["usable"][1:])), "usable")
    assert has(e(lambda d: g(d)["wind"].update({"from": ["NNW"] + g(d)["wind"]["from"][1:]})), "from")
    assert has(e(lambda d: g(d).update(prevailing="up")), "prevailing")
    assert has(e(lambda d: g(d)["lists"]["flat_ice"].update(rank=0)), "rank")
    assert has(e(lambda d: g(d)["lists"]["flat_ice"].update(score=101)), "score")
    assert has(e(lambda d: g(d, "fx-land-1")["land_note"].update(relation="beside")), "relation")
    assert has(e(lambda d: g(d).update(name="x" * (defs.limits.name_max_chars + 1))), "name is")
    assert has(e(lambda d: g(d).update(id="Bad Id")), "id")
    assert has(e(lambda d: d["lists"]["flat_ice"].pop("ranked")), "lists.flat_ice.ranked")
    assert has(e(lambda d: d["lists"]["flat_ice"].update(ranked=3)), "list flat_ice", "ranks 6 of 3")
    assert has(e(lambda d: d.update(confidence="published")), "confidence")
    assert has(e(lambda d: d.update(as_of="yesterday")), "as_of")
    assert has(e(lambda d: d.update(months=[13])), "months")
    # a zone below the tiers is never checked for labels: the build keeps none of it
    assert e(lambda d: g(d, "fx-none-1").update(surface="sand")) == []
    # other texts for a month's kite size are kept as written
    d = groups_raw()
    g(d)["kite_m2"]["flat"][0] = "strong wind: smallest kites"
    data, errors, _, _, _ = load(tmp_path, cfg, d)
    assert errors == [] and by_id(data.ideal.zones)["fx-ice-1"]["kite"][0] == "strong wind: smallest kites"


def test_file_errors(tmp_path, cfg):
    assert has(load(tmp_path, cfg, "{not json")[1], "groups_fixture.json", "not valid JSON")
    assert has(load(tmp_path, cfg, "[1, 2]")[1], "expected an object")
    data, errors, _, _, _ = load(tmp_path, cfg, "{not json")
    assert data.ideal is None


def test_ideal_zones_load_without_zone_files(tmp_path, cfg, defs):
    data, errors, _, _, events = load(tmp_path, cfg, groups_raw(), zones=False, outlines=False)
    assert errors == [] and len(data.ideal.zones) == 6 and data.ideal.links == {}
    assert sk.compile_snowkite(data, defs, events, HEADER)["ideal"]["counts"] == {"zones": 6, "linked": 0}


# ---------------------------------------------------------------- config


def test_config_ideal(defs):
    from pipeline.color import contrast, delta_e
    ideal = defs.ideal
    assert [t.id for t in ideal.tiers] == ["outstanding", "good"] and ideal.match_km == 8 and ideal.split_over_kb == 700
    assert [x.id for x in ideal.lists] == ["flat_ice", "flat_land", "freeride"]
    assert len({x.shape for x in ideal.lists}) == 3                 # a shape of its own for each list, as well as a color
    others = [s.color for s in defs.surfaces] + [defs.video.color]
    for i, a in enumerate(ideal.lists):
        assert contrast(a.color, "#1e1e1e") >= 4.5
        assert all(delta_e(a.color, c) >= 8 for c in others + [b.color for b in ideal.lists[i + 1:]])


def test_config_rejects_bad_ideal_settings(defs):
    base = defs.model_dump()

    def make(**ideal):
        d = copy.deepcopy(base)
        d["ideal"].update(ideal)
        return SnowkiteDefs.model_validate(d)

    lists = base["ideal"]["lists"]
    recolor = lambda i, c: [dict(x, color=c) if k == i else x for k, x in enumerate(lists)]  # noqa: E731
    with pytest.raises(ValueError, match="contrast"):
        make(lists=recolor(0, "#202020"))
    with pytest.raises(ValueError, match="apart"):
        make(lists=recolor(1, lists[0]["color"]))
    with pytest.raises(ValueError, match="surface frozen_lake"):
        make(lists=recolor(0, base["surfaces"][0]["color"]))
    with pytest.raises(ValueError, match="video pin"):
        make(lists=recolor(2, base["video"]["color"]))
    with pytest.raises(ValueError, match="add up to 90"):
        make(weights=dict(base["ideal"]["weights"], access=5))
    with pytest.raises(ValueError, match="listed twice"):
        make(lists=lists + [lists[0]])
    with pytest.raises(ValueError):
        make(lists=[dict(lists[0], shape="star")])
    with pytest.raises(ValueError):
        make(match_km=0)
    with pytest.raises(ValueError):
        make(tiers=[])
    assert SnowkiteDefs.model_validate({k: v for k, v in base.items() if k != "ideal"}).ideal is None


def test_weights_and_rider_match_the_terrain_model(defs):
    """The bars' maxima are config; they follow the terrain model's score terms (its own numbers, wherever they live)."""
    from pipeline import snowkite_terrain as st
    model = (getattr(defs, "terrain", None) or {}) or getattr(st, "SNOWKITE_TERRAIN", None) or {}
    sc = model.get("score")
    if not sc:
        pytest.skip("the terrain model's numbers are not readable here")
    w = defs.ideal.weights
    assert w.wind == sc["wind"]["usable"] + sc["wind"]["gust"] + sc["wind"]["direction"]
    assert w.surface == sc["surface"]["persistence"] + sc["surface"]["type"] + sc["surface"]["reliability"]
    assert w.terrain == sc["terrain"]["area"] + sc["terrain"]["obstacles"] + sc["terrain"]["avalanche"]
    assert w.terrain == sc["freeride"]["relief"] + sc["freeride"]["area"] + sc["freeride"]["upslope"] + sc["freeride"]["avalanche"]
    assert w.access == sc["access"] and w.season == sc["season"]["points"]
    assert defs.ideal.rider_kg == model["kite"]["rider_kg"]
    assert [t.id for t in defs.ideal.tiers] == list(sc["tiers"])


# ---------------------------------------------------------------- the real terrain files, when present


def test_real_groups_files_build(cfg, defs):
    folder = REPO / "data" / "raw" / "snowkite"
    if not list((folder / "terrain").glob("groups_*.json")):
        pytest.skip("no terrain files in data/raw")
    data = sk.SnowkiteData()
    errors, _ = si.load_ideal(folder, SourceRegistry(), data, defs)
    assert errors == []
    files = si.compile_ideal(data, defs, HEADER)
    zones = [z for f in files.values() for z in f["zones"]]
    assert len(zones) == len({z["id"] for z in zones}) == len(data.ideal.zones) > 0
    tiers = {t.id for t in defs.ideal.tiers}
    assert all(any(e.get("tier") in tiers for e in z["lists"].values()) for z in zones)
    for name, f in files.items():
        assert f["confidence"] == "estimated" and f["source_ids"] and f["as_of"]
        if f["tier"] is not None:
            assert all(data.ideal.tier_of[z["id"]] == f["tier"] for z in f["zones"])
    # every input stays within its weight, and the five inputs make the flat list score
    w = defs.ideal.weights.model_dump()
    for z in zones:
        assert all(0 <= z["score"][k] <= w[k] + 0.05 for k in w), z["id"]
        flat = next((e for n, e in z["lists"].items() if n != "freeride"), None)
        if flat is not None:
            assert abs(sum(z["score"][k] for k in w) - flat["score"]) <= 0.3, z["id"]
        if "freeride" in z["lists"]:
            assert abs(sum(z["score"][k] for k in w) - z["score"]["terrain"] + z["score"]["face"] - z["lists"]["freeride"]["score"]) <= 0.3, z["id"]
