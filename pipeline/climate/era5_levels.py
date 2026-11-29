"""ERA5 free air winds over the high terrain of the United States, November to May, for the snowkite scores.

ERA5's 10 m wind describes a smoothed model surface, so it reads far too calm on plateaus and broad ridges that
stand in the free air (docs/map/snowkite-criteria.md 8.3, pipeline/snowkite_terrain.py). This fetcher keeps the wind
on pressure levels near mountain top height so the terrain model can blend it in for exposed ground.

Source: the same public ARCO ERA5 bucket as the jet stream winds (pipeline/climate/era5_jet.py, whose netCDF 3 reader
and range reader this module reuses), one file per day, variable and level:

    https://storage.googleapis.com/gcp-public-data-arco-era5/raw/date-variable-pressure_level/YYYY/MM/DD/<variable>/<level>.nc

Levels ``LEVELS_HPA`` (850 to 600 hPa, about 1,460 to 4,200 m in the standard atmosphere). Sampling: every day from
November 1 to May 31 of each season at ``HOURS_UTC`` (20 and 23 UTC: daylight from Alaska to the Rockies). Seasons
default to 2015/16 to 2024/25.

Cells: the 0.25 degree cells of the surface extract (``us_cells_monthly.json``, cells that hold snow or lake ice)
whose highest ground reaches ``MIN_TERRAIN_M``, from ``data/raw/snowkite/terrain/cell_elevation.json``.

The extract keeps counts per cell, level and month:

* ``speed``: hours per wind speed bin (``SPEED_EDGES_MS``, 1 m/s steps, last bin open);
* ``dir``: hours per direction the wind blows from, 8 sectors from north clockwise, for hours at or above
  ``DIR_MIN_MS``.

Only the levels a cell can use are written: from the level under its mean ground height (or the lowest level) to
the level above its highest ground (or the highest level). A level under the model surface is an extrapolation by
ERA5 and is never written unless it is the bracketing one. Values describe the free air over a grid cell of about
31 km; they are estimates, never measurements at a launch.

Commands::

    python -m pipeline.climate.era5_levels fetch [--first 2015] [--last 2024] [--workers 16]
    python -m pipeline.climate.era5_levels summary

``fetch`` needs numpy; the build does not. Per season partial results go to
``data/raw/climate/era5_levels/download/`` (gitignored). The committed extract is
``data/raw/climate/era5_levels/us_high_cells_monthly.json`` plus ``source.json``.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import struct
import sys
import time
from pathlib import Path
from typing import Any, Sequence

from pipeline.climate import era5_jet as nc

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "data" / "raw" / "climate" / "era5_levels"
DOWNLOAD_DIR = OUT_DIR / "download"
EXTRACT = OUT_DIR / "us_high_cells_monthly.json"
SOURCE = OUT_DIR / "source.json"
SURFACE = ROOT / "data" / "raw" / "climate" / "era5_surface" / "us_cells_monthly.json"
CELL_ELEVATION = ROOT / "data" / "raw" / "snowkite" / "terrain" / "cell_elevation.json"

BASE = nc.BASE
FILES = {"u": "u_component_of_wind", "v": "v_component_of_wind"}
LEVELS_HPA = (850, 800, 750, 700, 650, 600)
MONTHS = (11, 12, 1, 2, 3, 4, 5)
HOURS_UTC = (20, 23)
SPEED_EDGES_MS = list(range(0, 21))          # 0-1, ..., 19-20, 20 and above
DIR_MIN_MS = 4.0
MIN_TERRAIN_M = 1200
HEADER_BYTES = 16384
GRID_LAT_MAX = 90.0                           # ERA5 files run from 90 N in 0.25 degree rows


def standard_height_m(hpa: float) -> float:
    """Height (m) of a pressure level in the ICAO standard atmosphere (troposphere)."""
    return 44330.77 * (1.0 - (hpa / 1013.25) ** 0.190263)


def standard_pressure_hpa(height_m: float) -> float:
    """Pressure (hPa) at a height in the ICAO standard atmosphere (troposphere)."""
    return 1013.25 * (1.0 - height_m / 44330.77) ** (1.0 / 0.190263)


def levels_for(mean_m: float, max_m: float, levels: Sequence[int] = LEVELS_HPA) -> list[int]:
    """Indices of the levels a cell can use: from the level at or under its mean ground height (or the lowest
    level) up to the level at or above its highest ground (or the highest level)."""
    heights = [standard_height_m(p) for p in levels]
    low = max([k for k, h in enumerate(heights) if h <= mean_m], default=0)
    high = min([k for k, h in enumerate(heights) if h >= max_m], default=len(levels) - 1)
    return list(range(low, max(low, high) + 1))


class NetCDF4Day(RuntimeError):
    """A day whose file is netCDF 4 (9 and 10 November 2023, and from March 2026): skipped and recorded."""


def season_days(start_year: int) -> list[dt.date]:
    """November 1 of start_year to May 31 of the next year."""
    day, end = dt.date(start_year, 11, 1), dt.date(start_year + 1, 5, 31)
    out = []
    while day <= end:
        out.append(day)
        day += dt.timedelta(days=1)
    return out


def select_cells(surface: dict, elevation: dict, min_terrain_m: float = MIN_TERRAIN_M) -> list[tuple[int, int, int, int]]:
    """(row, col, mean_m, max_m) of the surface extract cells whose highest ground reaches the floor."""
    kept = set(zip(surface["cells"]["row"], surface["cells"]["col"]))
    return [(r, c, mean, top) for r, c, _state, _low, mean, top in elevation["cells"]
            if top >= min_terrain_m and (r, c) in kept]


def bin_speed_dir(u: Any, v: Any) -> tuple[Any, Any, Any]:
    """(speed bin, direction sector, has direction) of wind components; sector 0 = from the north, clockwise."""
    import numpy as np

    s = np.hypot(u, v)
    b = np.clip(np.floor(s), 0, len(SPEED_EDGES_MS) - 1).astype(np.int64)
    frm = (np.degrees(np.arctan2(-u, -v)) + 360.0) % 360.0
    sector = (np.floor((frm + 22.5) / 45.0).astype(np.int64)) % 8
    return b, sector, s >= DIR_MIN_MS


def _fields(day: dt.date, var: str, level: int, row0: int, row1: int, cols: Any, rows: Any) -> list[Any]:
    """Values of `var` at the chosen cells for each hour of ``HOURS_UTC``."""
    import numpy as np

    url = f"{BASE}/{day:%Y/%m/%d}/{FILES[var]}/{level}.nc"
    head = nc._get(url, 0, HEADER_BYTES - 1)
    if head[:4] == b"\x89HDF":
        raise NetCDF4Day(url)
    header = nc.parse_header(head)
    v = header["vars"][var]
    if v["type"] != 3 or [d for d, _ in v["dims"]] != ["time", "latitude", "longitude"] or v["dims"][1][1] != 721:
        raise ValueError(f"{url}: unexpected layout {v['type']} {v['dims']}")
    nt, nlon = v["dims"][0][1], v["dims"][2][1]
    tv = header["vars"]["time"]
    if tv["begin"] + tv["vsize"] <= len(head) and tv["type"] == 4 and nt:
        times = struct.unpack(f">{nt}i", head[tv["begin"]:tv["begin"] + 4 * nt])
        for hour in HOURS_UTC:
            stamp = dt.datetime(1900, 1, 1) + dt.timedelta(hours=times[hour])
            if (stamp.date(), stamp.hour) != (day, hour):
                raise ValueError(f"{url}: time index {hour} is {stamp}")
    scale, offset = float(v["atts"].get("scale_factor", 1.0)), float(v["atts"].get("add_offset", 0.0))
    out = []
    for hour in HOURS_UTC:
        start = nc.field_offset(header, var, hour, row0)
        raw = np.frombuffer(nc._get(url, start, start + (row1 - row0 + 1) * nlon * 2 - 1), dtype=">i2")
        out.append(raw.reshape(row1 - row0 + 1, nlon)[rows - row0, cols].astype(np.float32) * scale + offset)
    return out


def _day(args: tuple[dt.date, int, int, Any, Any]) -> Any:
    try:
        return _day_counts(args)
    except NetCDF4Day:
        return args[0].isoformat()


def _day_counts(args: tuple[dt.date, int, int, Any, Any]) -> tuple[int, Any, Any]:
    import numpy as np

    day, row0, row1, cols, rows = args
    n = len(rows)
    speed = np.zeros((n, len(LEVELS_HPA), len(SPEED_EDGES_MS)), np.int32)
    direction = np.zeros((n, len(LEVELS_HPA), 8), np.int32)
    idx = np.arange(n)
    for k, level in enumerate(LEVELS_HPA):
        us = _fields(day, "u", level, row0, row1, cols, rows)
        vs = _fields(day, "v", level, row0, row1, cols, rows)
        for u, v in zip(us, vs):
            b, sector, windy = bin_speed_dir(u, v)
            np.add.at(speed, (idx, k, b), 1)
            np.add.at(direction, (idx[windy], k, sector[windy]), 1)
    return MONTHS.index(day.month), speed, direction


def fetch_season(start_year: int, workers: int, cells: list[tuple[int, int, int, int]], grid: dict) -> dict[str, Any]:
    import numpy as np

    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    cache = DOWNLOAD_DIR / f"levels-{start_year}-{start_year + 1}.npz"
    key = np.array([[r, c] for r, c, _, _ in cells], np.int32)
    if cache.exists():
        with np.load(cache) as z:
            if z["cells"].shape == key.shape and (z["cells"] == key).all():
                return {k: z[k] for k in z.files}
    # rows and columns of the cells in the global ERA5 grid
    rows = np.array([round((GRID_LAT_MAX - (grid["lat_max"] - grid["step_deg"] * r)) / 0.25) for r, _, _, _ in cells])
    cols = np.array([round(((grid["lon_min"] + grid["step_deg"] * c) % 360) / 0.25) for _, c, _, _ in cells])
    row0, row1 = int(rows.min()), int(rows.max())
    n = len(cells)
    speed = np.zeros((n, len(LEVELS_HPA), len(MONTHS), len(SPEED_EDGES_MS)), np.int32)
    direction = np.zeros((n, len(LEVELS_HPA), len(MONTHS), 8), np.int32)
    skipped: list[str] = []
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        for part in pool.map(_day, [(day, row0, row1, cols, rows) for day in season_days(start_year)]):
            if isinstance(part, str):
                skipped.append(part)
                continue
            m, s, d = part
            speed[:, :, m] += s
            direction[:, :, m] += d
    np.savez_compressed(cache, cells=key, speed=speed, dir=direction, skipped=np.array(skipped, dtype="U10"))
    return {"cells": key, "speed": speed, "dir": direction, "skipped": np.array(skipped, dtype="U10")}


def fetch(first: int, last: int, workers: int) -> None:
    surface = json.loads(SURFACE.read_text(encoding="utf-8"))
    elevation = json.loads(CELL_ELEVATION.read_text(encoding="utf-8"))
    grid = surface["grid"]
    cells = select_cells(surface, elevation)
    print(f"{len(cells)} cells with ground at or above {MIN_TERRAIN_M} m", flush=True)
    total: dict[str, Any] = {}
    seasons = []
    skipped: list[str] = []
    t_all = time.time()
    for year in range(first, last + 1):
        t0 = time.time()
        part = fetch_season(year, workers, cells, grid)
        for k in ("speed", "dir"):
            total[k] = part[k].copy() if k not in total else total[k] + part[k]
        skipped += [str(d) for d in part["skipped"].tolist()]
        seasons.append(f"{year}/{str(year + 1)[2:]}")
        print(f"{seasons[-1]}: {time.time() - t0:.0f} s", flush=True)
    accessed = dt.date.today().isoformat()
    keep = [levels_for(mean, top) for _, _, mean, top in cells]
    EXTRACT.write_text(json.dumps({
        "source_id": "era5-arco-levels",
        "as_of": accessed,
        "seasons": seasons,
        "months": list(MONTHS),
        "hours_utc": list(HOURS_UTC),
        "skipped_days": skipped,
        "grid": grid,
        "levels_hpa": list(LEVELS_HPA),
        "level_height_m": [round(standard_height_m(p)) for p in LEVELS_HPA],
        "speed_edges_ms": SPEED_EDGES_MS,
        "dir_min_ms": DIR_MIN_MS,
        "dir_sectors": ["N", "NE", "E", "SE", "S", "SW", "W", "NW"],
        "min_terrain_m": MIN_TERRAIN_M,
        "layout": "cells.speed[cell][k][month][bin] and cells.dir[cell][k][month][sector], k indexing cells.levels[cell] "
                  "(indices into levels_hpa), months in `months` order",
        "cells": {
            "row": [r for r, _, _, _ in cells], "col": [c for _, c, _, _ in cells],
            "levels": keep,
            "speed": [total["speed"][i, ks].tolist() for i, ks in enumerate(keep)],
            "dir": [total["dir"][i, ks].tolist() for i, ks in enumerate(keep)],
        },
    }, separators=(",", ":")) + "\n", encoding="utf-8")
    SOURCE.write_text(json.dumps({
        "source": {
            "id": "era5-arco-levels",
            "url": "https://cloud.google.com/storage/docs/public-datasets/era5",
            "title": "ERA5 hourly data on pressure levels (ECMWF, Copernicus Climate Change Service), ARCO ERA5 raw files on Google Cloud",
            "accessed_date": accessed,
            "note": (f"u and v wind at {', '.join(str(p) for p in LEVELS_HPA)} hPa, November to May, "
                     f"{' and '.join(str(h) for h in HOURS_UTC)} UTC, read with HTTP range requests from "
                     f"{BASE}/YYYY/MM/DD/<variable>/<level>.nc. Hersbach et al. (2020), ERA5 hourly data on pressure "
                     "levels, doi:10.24381/cds.bd0915c6. Free air wind over a grid cell of about 31 km. "
                     "Contains modified Copernicus Climate Change Service information."),
        },
        "confidence": "published",
        "license": "Copernicus licence (CC BY 4.0 compatible); attribution required",
        "seasons": seasons,
        "cells": len(cells),
        "skipped_days": skipped,
        "skipped_note": "Days whose files are netCDF 4 are skipped (no h5py dependency).",
        "fetch_seconds": round(time.time() - t_all),
    }, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {EXTRACT.relative_to(ROOT)}: {len(cells)} cells, {len(seasons)} seasons, "
          f"{EXTRACT.stat().st_size} bytes, {time.time() - t_all:.0f} s", flush=True)


def summary() -> None:
    d = json.loads(EXTRACT.read_text(encoding="utf-8"))
    print(len(d["cells"]["row"]), "cells;", d["seasons"][0], "to", d["seasons"][-1], "; levels", d["levels_hpa"])


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m pipeline.climate.era5_levels")
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--first", type=int, default=2015)
    f.add_argument("--last", type=int, default=2024)
    f.add_argument("--workers", type=int, default=16)
    sub.add_parser("summary")
    args = p.parse_args(argv)
    fetch(args.first, args.last, args.workers) if args.cmd == "fetch" else summary()
    return 0


if __name__ == "__main__":
    sys.exit(main())
