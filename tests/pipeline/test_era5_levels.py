"""ERA5 free air wind fetcher (pipeline/climate/era5_levels.py): the pure parts, no network."""

from __future__ import annotations

import datetime as dt

import pytest

np = pytest.importorskip("numpy")

from pipeline.climate import era5_levels as el  # noqa: E402


def test_standard_atmosphere_heights_and_pressures():
    heights = [el.standard_height_m(p) for p in el.LEVELS_HPA]
    assert [round(h, -1) for h in heights] == [1460, 1950, 2470, 3010, 3590, 4210]
    assert el.standard_height_m(1013.25) == pytest.approx(0.0)
    for p in el.LEVELS_HPA:
        assert el.standard_pressure_hpa(el.standard_height_m(p)) == pytest.approx(p)


def test_levels_for_brackets_the_ground():
    assert el.levels_for(1500, 2000) == [0, 1, 2]        # 850 under the mean, 750 over the top
    assert el.levels_for(900, 1300) == [0]               # all under the lowest level
    assert el.levels_for(2500, 3600) == [2, 3, 4, 5]
    assert el.levels_for(4300, 5000) == [5]              # above the highest level
    assert el.levels_for(3000, 3000) == [2, 3]


def test_season_days_run_november_to_may():
    days = el.season_days(2019)
    assert days[0] == dt.date(2019, 11, 1) and days[-1] == dt.date(2020, 5, 31) and len(days) == 213
    assert {d.month for d in days} == set(el.MONTHS)


def test_select_cells_keeps_high_ground_inside_the_surface_extract():
    surface = {"cells": {"row": [10, 11, 12], "col": [20, 21, 22]}}
    elevation = {"cells": [[10, 20, "CO", 2000, 2600, 3400], [11, 21, "ND", 400, 500, 700], [13, 23, "NV", 1500, 1900, 2500]]}
    assert el.select_cells(surface, elevation) == [(10, 20, 2600, 3400)]
    assert el.select_cells(surface, elevation, 600) == [(10, 20, 2600, 3400), (11, 21, 500, 700)]


def test_bin_speed_dir_uses_the_direction_the_wind_blows_from():
    u = np.array([5.0, -6.0, 0.0, 0.0, 30.0, 1.0])       # eastward component
    v = np.array([0.0, 0.0, 7.5, -4.0, 0.0, 1.0])        # northward component
    b, sector, windy = el.bin_speed_dir(u, v)
    assert b.tolist() == [5, 6, 7, 4, 20, 1]
    assert sector.tolist()[:5] == [6, 2, 4, 0, 6]        # from W, E, S, N, W
    assert windy.tolist() == [True, True, True, True, True, False]
