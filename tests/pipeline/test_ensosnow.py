"""El Niño and La Niña snow block (pipeline/ensosnow.py, pipeline/climate/ghcn_winters.py, docs/map/ENSO_SNOW.md).

Synthetic winters, stations, cells and index values only."""

from __future__ import annotations

import datetime as dt
import json
import shutil

import pytest
import yaml

from pipeline import ensosnow as es
from pipeline.build import build
from pipeline.climate import era5_snowfall, ghcn_winters as gw
from pipeline.config import EnsoSnowDefs, JetstreamEnso, load_config

CFG = EnsoSnowDefs.model_validate({
    "first_season": "1990/91",
    "groups": [
        {"id": "el_nino_weak", "label": "El Niño, weak", "phase": "el_nino", "strengths": ["weak"], "jet": "el_nino_weak"},
        {"id": "el_nino_moderate_strong", "label": "El Niño, moderate and strong", "phase": "el_nino",
         "strengths": ["moderate", "strong"], "jet": "el_nino_moderate_strong"},
        {"id": "la_nina", "label": "La Niña", "phase": "la_nina", "strengths": ["weak", "moderate", "strong"], "jet": "la_nina"},
        {"id": "neutral", "label": "Neutral", "phase": "neutral", "jet": "neutral"},
    ],
    "station": {"max_distance_km": 15, "below_base_ft": 1500, "above_summit_ft": 500, "min_day_share": 0.9,
                "min_winters": 3, "elements": ["SNOW", "WESD"], "wesd_min_gain_mm": 5},
    "model": {"min_mean_mm": 30},
    "min_winters": 2,
    "signal": {"min_winters": 4, "median_pct": 10, "side_share": 0.7,
               "labels": {"snowier": "tends snowier", "leaner": "tends leaner", "none": "no clear signal"}},
    "percentiles": [25, 75],
    "basis_labels": {"snowfall": "daily snowfall", "snow_water": "snow water gained", "model": "model snowfall"},
    "method": "Test method.",
})
ENSO = JetstreamEnso.model_validate({"threshold": 0.5, "episode_min_seasons": 5, "season_value": "DJF",
                                     "strength": {"weak": 0.5, "moderate": 1.0, "strong": 1.5},
                                     "strength_min_seasons": 3})
CODES = ("DJF", "JFM", "FMA", "MAM", "AMJ", "MJJ", "JJA", "JAS", "ASO", "SON", "OND", "NDJ")


# ----------------------------------------------------------------------------------------------- statistics


def test_percentile_matches_linear_interpolation():
    xs = [50, 90, 100, 130]
    assert es.percentile(xs, 50) == pytest.approx(95.0)
    assert es.percentile(xs, 25) == pytest.approx(80.0)    # rank 0.75 between 50 and 90
    assert es.percentile(xs, 75) == pytest.approx(107.5)   # rank 2.25 between 100 and 130
    assert es.percentile([7], 25) == 7
    with pytest.raises(ValueError):
        es.percentile([], 50)


def test_percent_of_average_uses_every_winter_with_a_value():
    out = es.percent_of_average({"a": 50.0, "b": 150.0, "c": None, "d": 100.0})
    assert out == {"a": 50.0, "b": 150.0, "d": 100.0}
    assert es.percent_of_average({"a": 0.0, "b": None}) == {}


def test_signal_needs_median_and_share_on_one_side():
    assert es.signal([120, 125, 130, 90, 115], 120, CFG) == "snowier"     # 4 of 5 above
    assert es.signal([80, 70, 85, 120, 75], 80, CFG) == "leaner"          # 4 of 5 below
    # Median far above average but only 3 of 5 winters above: noise, not a tendency.
    assert es.signal([130, 140, 150, 60, 70], 130, CFG) == "none"
    # Share is there but the median sits within 10 points of average.
    assert es.signal([105, 104, 108, 103, 90], 104, CFG) == "none"
    # Too few winters for a call, however one sided.
    assert es.signal([150, 160, 170], 160, CFG) == "none"


def test_group_row_figures_and_minimum_count():
    row = es.group_row("la_nina", [120, 125, 130, 90, 115], CFG)
    assert row == ["la_nina", 5, 120, 115, 125, 80, "snowier"]
    # One winter is below enso_snow.min_winters (2): the count shows, the figures stay null.
    assert es.group_row("el_nino_weak", [140], CFG) == ["el_nino_weak", 1, None, None, None, None, None]
    assert es.group_row("neutral", [], CFG) == ["neutral", 0, None, None, None, None, None]
    assert es.ROW_FIELDS == ["group", "n", "median_pct", "p_low", "p_high", "share_above_pct", "signal"]


def test_season_groups_follow_phase_and_strength():
    classes = [{"season": "1990/91", "phase": "el_nino", "strength": "weak"},
               {"season": "1991/92", "phase": "el_nino", "strength": "strong"},
               {"season": "1992/93", "phase": "la_nina", "strength": "moderate"},
               {"season": "1993/94", "phase": "neutral", "strength": None},
               {"season": "1994/95", "phase": None, "strength": None}]
    out = es.season_groups(classes, CFG)
    assert out == {"el_nino_weak": ["1990/91"], "el_nino_moderate_strong": ["1991/92"], "la_nina": ["1992/93"],
                   "neutral": ["1993/94"]}


def test_current_group_matches_phase_and_strength():
    assert es.current_group({"phase": "el_nino", "strength": "strong"}, CFG) == "el_nino_moderate_strong"
    assert es.current_group({"phase": "el_nino", "strength": "weak"}, CFG) == "el_nino_weak"
    assert es.current_group({"phase": "neutral", "strength": None}, CFG) == "neutral"
    assert es.current_group(None, CFG) is None


# ----------------------------------------------------------------------------------------------- stations


def _daily(start_year: int, value_of, skip=()) -> dict[dt.date, float]:
    out = {}
    day = dt.date(start_year, 10, 31)
    while day <= dt.date(start_year + 1, 4, 30):
        if day not in skip:
            out[day] = value_of(day)
        day += dt.timedelta(days=1)
    return out


def test_winter_total_snow_sums_november_to_april():
    vals = _daily(2000, lambda d: 10.0 if d.day == 1 else 0.0)
    assert gw.winter_total(vals, "SNOW", 2000, 0.9, 5) == 60.0   # six first days of the month, Oct 31 left out


def test_winter_total_is_none_when_a_month_misses_days():
    gaps = {dt.date(2001, 1, d) for d in range(1, 5)}   # 4 of 31 January days missing: 87 percent
    vals = _daily(2000, lambda d: 1.0, skip=gaps)
    assert gw.winter_total(vals, "SNOW", 2000, 0.9, 5) is None
    assert gw.winter_total(vals, "SNOW", 2000, 0.85, 5) is not None


def test_winter_total_wesd_sums_gains_above_the_noise_step():
    # Tenths of a mm: +80 (8 mm) on the 10th of each month, a +25 (2.5 mm) jitter on the 20th, melt on the 25th.
    def swe(d):
        base = 1000 + 80 * ((d.month - 11) % 12 + (1 if d.day >= 10 else 0))
        return base + (25 if d.day == 20 else 0) - (30 if d.day >= 25 else 0)
    vals = _daily(2000, swe)
    total = gw.winter_total(vals, "WESD", 2000, 0.9, 5)
    # Six 8 mm gains count. The jitter (2.5 mm) and the step back after the melt on each 1st (3 mm) stay below 5 mm.
    assert total == pytest.approx(6 * 8.0)


def test_parse_stations_and_inventory():
    line = "USS0006K39S  39.6300 -106.3800 3139.4 CO Vail Mountain                                  "
    st = gw.parse_stations(line)
    assert st["USS0006K39S"]["name"] == "Vail Mountain" and st["USS0006K39S"]["elevation_m"] == 3139.4
    inv = gw.parse_inventory("USS0006K39S  39.6300 -106.3800 WESD 1978 2026\nUSS0006K39S  39.6300 -106.3800 PRCP 1978 2026")
    assert inv == {"USS0006K39S": {"WESD": (1978, 2026)}}
    rows = ["X,20010105,SNOW,30,,,0,0700", "X,20010106,SNOW,40,,I,0,0700", "X,20010107,PRCP,5,,,0,0700"]
    assert gw.daily_values(rows, "SNOW") == {dt.date(2001, 1, 5): 30.0}   # flagged value left out


def test_in_band_and_last_complete_winter():
    st = CFG.station
    assert gw.in_band(2500 / gw.FT_PER_M, 8000, 11000, st) is False     # 2,500 ft: far below the base
    assert gw.in_band(7000 / gw.FT_PER_M, 8000, 11000, st) is True      # within 1,500 ft below the base
    assert gw.in_band(11600 / gw.FT_PER_M, 8000, 11000, st) is False    # more than 500 ft above the summit
    assert gw.last_complete_start_year(dt.date(2026, 12, 3)) == 2025
    assert gw.last_complete_start_year(dt.date(2026, 4, 30)) == 2024


RESORT = {"id": "alpha", "facility_type": "ski_area", "lat": 40.0, "lon": -106.0,
          "elevation": {"base_ft": {"value": 8000}, "summit_ft": {"value": 11000}}}
SEASONS = ["1990/91", "1991/92", "1992/93", "1993/94", "1994/95"]


def _station(lat, lon, elev_ft, series, name="NEAR PEAK 2 SW"):
    return {"name": name, "state": "CO", "lat": lat, "lon": lon, "elevation_m": elev_ft / gw.FT_PER_M, "series": series}


def test_pick_station_nearest_qualifying_one_wins():
    full = [100.0, 120.0, 80.0, 90.0, 110.0]
    stations = {
        "USC00000001": _station(40.02, -106.0, 9000, {"SNOW": full}),                     # 2.2 km
        "USS0000002S": _station(40.01, -106.0, 9500, {"WESD": full}, name="Alpha Ridge"),  # 1.1 km: nearest
        "USC00000003": _station(40.005, -106.0, 3000, {"SNOW": full}),                    # nearer, far too low
        "USC00000004": _station(40.004, -106.0, 9000, {"SNOW": [100.0, None, None, None, 90.0]}),  # too few winters
        "USC00000005": _station(40.5, -106.0, 9000, {"SNOW": full}),                      # 55 km away
    }
    st = es.pick_station(RESORT, stations, SEASONS, CFG)
    assert st["id"] == "USS0000002S" and st["element"] == "WESD" and st["kind"] == "snow_water"
    assert st["network"] == "SNOTEL" and st["name"] == "Alpha Ridge"
    assert st["distance_km"] == pytest.approx(1.1, abs=0.05) and st["elevation_ft"] == 9500
    del stations["USS0000002S"]
    st = es.pick_station(RESORT, stations, SEASONS, CFG)
    assert st["id"] == "USC00000001" and st["name"] == "Near Peak 2 SW" and st["network"] == "COOP"
    assert es.pick_station(RESORT, {"USC00000003": stations["USC00000003"]}, SEASONS, CFG) is None


def test_model_series_needs_a_large_enough_average():
    key = era5_snowfall.cell_key(*era5_snowfall.cell_of(40.0, -106.0))
    m = es.model_series(RESORT, {key: [500, 400, 600, 500, 500]}, SEASONS, CFG)   # tenths of a mm: 50 mm average
    assert m["cell"] == [40.0, -106.0] and m["series"]["1990/91"] == 50.0
    assert es.model_series(RESORT, {key: [100, 200, 300, 200, 200]}, SEASONS, CFG) is None   # 20 mm: below 30
    assert es.model_series({**RESORT, "lat": 10.0}, {key: [500] * 5}, SEASONS, CFG) is None   # off the grid bands


# ----------------------------------------------------------------------------------------------- compile


def _roni() -> list[tuple[str, int, float]]:
    """1990/91 strong El Niño, 1991/92 weak El Niño (a second episode), 1992/93 La Niña, 1993/94 neutral,
    1994/95 neutral."""
    years = {
        1990: [0.0] * 6 + [1.6] * 6, 1991: [1.7, 1.6, 1.6, 0.0, 0.0, 0.0, 0.6, 0.6, 0.6, 0.6, 0.6, 0.6],
        1992: [0.6, 0.6, 0.0, 0.0, 0.0, 0.0, -0.6, -0.6, -0.6, -0.6, -0.6, -0.6], 1993: [-0.6, -0.6] + [0.0] * 10,
        1994: [0.0] * 12, 1995: [0.0] * 12,
    }
    return [(code, y, v) for y, vals in sorted(years.items()) for code, v in zip(CODES, vals)]


def _inputs() -> es.EnsoSnowInputs:
    key = era5_snowfall.cell_key(*era5_snowfall.cell_of(45.0, -110.0))
    return es.EnsoSnowInputs(
        stations={"as_of": "2026-12-01", "seasons": SEASONS,
                  "stations": {"USS0000002S": _station(40.01, -106.0, 9500, {"WESD": [150.0, 100.0, 50.0, 100.0, 100.0]},
                                                       name="Alpha Ridge")}},
        station_source={"source": {"id": "ghcn-test", "accessed_date": "2026-12-01"}},
        model={"as_of": "2026-12-02", "seasons": ["1989/90"] + SEASONS,
               "cells": {key: [999, 800, 400, 600, 600, 600]}},
        model_source={"source": {"id": "era5-test", "accessed_date": "2026-12-02"}},
        roni_rows=_roni(),
        enso_source={"source": {"id": "roni-test", "accessed_date": "2026-11-28"}},
    )


def test_compile_enso_snow_bases_rows_and_links():
    resorts = [RESORT,
               {"id": "beta", "facility_type": "ski_area", "lat": 45.0, "lon": -110.0,
                "elevation": {"base_ft": {"value": 6000}, "summit_ft": {"value": 9000}}},
               {"id": "gamma", "facility_type": "ski_area", "lat": 10.0, "lon": -110.0, "elevation": None},
               {"id": "indoor", "facility_type": "indoor", "lat": 40.0, "lon": -106.0, "elevation": None}]
    current = {"phase": "el_nino", "strength": "strong", "value": 1.9, "source_id": "roni-test"}
    out = es.compile_enso_snow(_inputs(), CFG, ENSO, resorts, {"version": 1}, current, ["la_nina", "neutral"])
    assert sorted(out["resorts"]) == ["alpha", "beta"]   # gamma has no data; indoor slopes stay out
    assert [g["winters"] for g in out["groups"]] == [["1991/92"], ["1990/91"], ["1992/93"], ["1993/94", "1994/95"]]
    assert [g["jet"] for g in out["groups"]] == [None, None, "la_nina", "neutral"]   # only layers that exist
    assert out["current"]["group"] == "el_nino_moderate_strong"
    a = out["resorts"]["alpha"]
    assert a["basis"] == "station" and a["station"]["id"] == "USS0000002S" and "series" not in a["station"]
    assert a["source_id"] == "ghcn-test" and a["as_of"] == "2026-12-01" and a["confidence"] == "estimated"
    assert a["inputs"] == ["ghcn-test", "roni-test"]
    assert a["winters"] == 5 and a["season_range"] == "1990/91 to 1994/95"
    rows = {r[0]: r for r in a["rows"]}
    assert rows["el_nino_moderate_strong"] == ["el_nino_moderate_strong", 1, None, None, None, None, None]
    assert rows["neutral"] == ["neutral", 2, 100, 100, 100, 0, "none"]
    b = out["resorts"]["beta"]
    assert b["basis"] == "model" and b["cell"] == [45.0, -110.0] and b["source_id"] == "era5-test"
    assert b["season_range"] == "1990/91 to 1994/95"   # 1989/90 lies before first_season
    assert out["sources"]["enso"] == {"source_id": "roni-test", "as_of": "2026-11-28", "confidence": "published"}
    assert es.basis_counts(out) == {"station": 1, "model": 1}
    assert out["labels"]["none"] == "no clear signal" and out["basis_labels"]["model"] == "model snowfall"


def test_build_writes_enso_snow_json(repo_root, raw_dir, tmp_path, monkeypatch):
    """The build step: synthetic extracts and RONI under data/raw give data/build/enso-snow.json with its sources."""
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1790000000")
    inp = _inputs()
    d = raw_dir / es.DIR
    d.mkdir(parents=True)
    # Every grid point over the fixture ski areas (Colorado, Utah, the Sierra, Montana) gets the same series.
    cells = {era5_snowfall.cell_key(37 + i * 0.25, -121 + j * 0.25): [999, 800, 400, 600, 600, 600]
             for i in range(33) for j in range(69)}
    model = {**inp.model, "cells": cells}
    (d / es.MODEL_EXTRACT).write_text(json.dumps(model))
    src = {"source": {"id": "era5-arco-snowfall", "url": "https://example.org/era5", "title": "ERA5 test",
                      "accessed_date": "2026-12-02"}, "confidence": "published"}
    (d / es.MODEL_SOURCE).write_text(json.dumps(src))
    enso = raw_dir / "climate" / "enso"
    enso.mkdir(parents=True)
    (enso / "RONI.ascii.txt").write_text("SEAS YR ANOM\n" + "\n".join(f"{c} {y} {v}" for c, y, v in _roni()) + "\n")
    (enso / "source.json").write_text(json.dumps({"source": {"id": "noaa-cpc-roni", "url": "https://example.org/roni",
                                                             "title": "RONI test", "accessed_date": "2026-11-28"}}))
    out = tmp_path / "build"
    # The real config, with the ownership reverse check as a warning (as tests/pipeline/test_build.py does).
    cfg_dir = tmp_path / "config"
    shutil.copytree(repo_root / "config", cfg_dir)
    defs = yaml.safe_load((cfg_dir / "definitions.yaml").read_text())
    defs["ownership"]["missing_tier_a_record"] = "warn"
    (cfg_dir / "definitions.yaml").write_text(yaml.safe_dump(defs, sort_keys=False, allow_unicode=True))
    build(repo_root, raw_dir=raw_dir, out_dir=out, config_dir=cfg_dir, report_path=tmp_path / "tier-a-draft.md",
          states_geojson=False)
    data = json.loads((out / es.OUT_NAME).read_text())
    assert data["version"] == 1 and data["generated_at"] == "2026-09-21T14:13:20Z"
    assert data["current"] is None   # no jet stream extract in the fixture: no latest reading to copy
    assert data["sources"]["model"]["source_id"] == "era5-arco-snowfall" and "station" not in data["sources"]
    assert data["resorts"], "fixture ski areas near the synthetic cell take the model basis"
    for rec in data["resorts"].values():
        assert rec["basis"] == "model" and rec["confidence"] == "estimated" and len(rec["rows"]) == 4
    sources = {s["id"] for s in json.loads((out / "sources.json").read_text())["sources"]}
    assert {"era5-arco-snowfall", "noaa-cpc-roni"} <= sources


def test_real_config_block_loads():
    cfg = load_config().definitions
    assert cfg.enso_snow is not None and cfg.jetstream is not None
    assert [g.id for g in cfg.enso_snow.groups] == ["el_nino_weak", "el_nino_moderate_strong", "la_nina", "neutral"]
