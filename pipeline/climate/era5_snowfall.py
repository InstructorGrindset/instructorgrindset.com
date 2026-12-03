"""ERA5 snowfall per winter month at the grid cell of every ski area, for the El Niño and La Niña snow block.

docs/map/ENSO_SNOW.md asks how each resort's winters ran in El Niño, La Niña and neutral years. Where no weather
station qualifies (pipeline/climate/ghcn_winters.py), the per winter series comes from ERA5 snowfall, read from the
same public ARCO ERA5 bucket as the jet stream winds and the snowkite surface fields (pipeline/climate/era5_jet.py,
whose netCDF 3 header reader and range reads this module reuses):

    https://storage.googleapis.com/gcp-public-data-arco-era5/raw/date-variable-single_level/YYYY/MM/DD/snowfall/surface.nc

Each day file holds 24 hourly fields of ``sf``: snowfall in metres of water equivalent accumulated over the hour
that ends at the time stamp, on the 0.25 degree grid. The bucket holds no monthly means, so the fetcher samples
every third hour (``HOURS_UTC``: 8 of 24) of every day from November 1 to April 30 and multiplies the sum by 3.
Snow falls in storms of many hours, so the sampled winter total stays close to the full one; ``check-sampling``
measures the difference over one month. Only the rows of two latitude bands are read (``BANDS``: the lower 48 and
Alaska), about 2.4 MB a day instead of 50 MB.

ERA5 is a model on a grid of about 31 km. It smooths mountains, so its snowfall totals run far below what falls on
a ski hill. The site therefore shows these values only as a percent of the cell's own normal winter, never as a
depth.

Commands::

    python -m pipeline.climate.era5_snowfall fetch [--first 1979] [--last 2025] [--workers 24]
    python -m pipeline.climate.era5_snowfall extract        # resort cells from the cached seasons
    python -m pipeline.climate.era5_snowfall check-sampling --month 1998-01
    python -m pipeline.climate.era5_snowfall summary

``fetch`` needs numpy and, for the netCDF 4 day files (9 and 10 November 2023 and everything from about March
2026), h5py; the build needs neither. Per season sums go to ``data/raw/climate/enso_snow/download/`` (gitignored),
so an interrupted fetch resumes. The committed extract is ``data/raw/climate/enso_snow/era5_resort_cells.json``
plus its source record ``era5_source.json``.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Optional

from pipeline.climate import era5_jet as nc

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "data" / "raw" / "climate" / "enso_snow"
DOWNLOAD_DIR = OUT_DIR / "download"
EXTRACT = OUT_DIR / "era5_resort_cells.json"
SOURCE = OUT_DIR / "era5_source.json"
RESORTS = ROOT / "data" / "build" / "resorts.json"
SOURCE_ID = "era5-arco-snowfall"

BASE = "https://storage.googleapis.com/gcp-public-data-arco-era5/raw/date-variable-single_level"
FOLDER, VAR = "snowfall", "sf"
STEP = 0.25
MONTHS = (11, 12, 1, 2, 3, 4)                # November 1 of the start year to April 30
HOURS_UTC = (0, 3, 6, 9, 12, 15, 18, 21)     # every third hourly accumulation
SCALE = 24 // len(HOURS_UTC)
# Latitude bands read from each file, north edge to south edge: Alaska and the lower 48. Every ski area in the
# resort list sits inside one of them (32.4N to 49.0N and 58.3N to 65.0N).
BANDS = ((65.5, 57.5), (49.5, 32.0))
LON_MIN, LON_MAX = -170.0, -66.0
COL0 = int((LON_MIN % 360) / STEP)
COL1 = int((LON_MAX % 360) / STEP)
NCOLS = COL1 - COL0 + 1


def band_rows(band: tuple[float, float]) -> tuple[int, int]:
    """First and last row (0 = 90N) of a (north, south) latitude band."""
    return int(round((90 - band[0]) / STEP)), int(round((90 - band[1]) / STEP))


def season_days(start_year: int) -> list[dt.date]:
    return nc.season_days(start_year)


def season_label(start_year: int) -> str:
    return f"{start_year}/{str(start_year + 1)[2:]}"


def cell_of(lat: float, lon: float) -> Optional[tuple[float, float]]:
    """The 0.25 degree grid point nearest a place, or None outside the bands and the longitude window."""
    glat, glon = round(lat / STEP) * STEP, round(lon / STEP) * STEP
    if not (LON_MIN <= glon <= LON_MAX) or not any(south <= glat <= north for north, south in BANDS):
        return None
    return glat, glon


def cell_key(lat: float, lon: float) -> str:
    return f"{lat:.2f},{lon:.2f}"


def cell_index(lat: float, lon: float) -> tuple[int, int, int]:
    """(band, row inside the band, column inside the window) of a grid point."""
    for b, (north, south) in enumerate(BANDS):
        if south <= lat <= north:
            return b, int(round((north - lat) / STEP)), int(round((lon - LON_MIN) / STEP))
    raise ValueError(f"{lat},{lon} lies outside the bands")


# ------------------------------------------------------------------------------------------------ fetch


def _read(url: str, hours: Iterable[int]) -> list[Any]:
    """Sum of ``sf`` over the given hours, one (rows, NCOLS) float64 array per band, in metres of water."""
    import numpy as np

    hours = tuple(hours)
    head = nc._get(url, 0, nc.HEADER_BYTES - 1)
    if head[:4] == b"\x89HDF":
        return _read_hdf5(url, hours)
    header = nc.parse_header(head)
    v = header["vars"][VAR]
    names = [d for d, _ in v["dims"]]
    # Recent day files (ERA5T before the final release) carry an expver axis: (time, expver, latitude, longitude),
    # with each value filled in one of the two versions and missing in the other.
    nexp = v["dims"][1][1] if names == ["time", "expver", "latitude", "longitude"] else 0
    if v["type"] != 3 or (names != ["time", "latitude", "longitude"] and not nexp) or v["dims"][-2][1] != 721 \
            or v["dims"][0][1] == 0 and nexp:
        raise ValueError(f"{url}: unexpected layout {v['type']} {v['dims']}")
    nlon = v["dims"][-1][1]
    scale, offset = float(v["atts"].get("scale_factor", 1.0)), float(v["atts"].get("add_offset", 0.0))
    fill = v["atts"].get("_FillValue", v["atts"].get("missing_value"))
    out = []
    for band in BANDS:
        r0, r1 = band_rows(band)
        nrow = r1 - r0 + 1
        total = np.zeros((nrow, NCOLS), np.float64)
        for hour in hours:
            vals = np.full((nrow, NCOLS), np.nan)
            for e in range(max(nexp, 1)):
                if nexp:
                    start = v["begin"] + (((hour * nexp) + e) * 721 + r0) * nlon * 2
                else:
                    start = nc.field_offset(header, VAR, hour, r0)
                raw = np.frombuffer(nc._get(url, start, start + nrow * nlon * 2 - 1), dtype=">i2")
                raw = raw.reshape(nrow, nlon)[:, COL0:COL1 + 1]
                part = raw.astype(np.float64) * scale + offset
                if fill is not None:
                    part[raw == int(fill)] = np.nan
                vals = np.where(np.isnan(vals), part, vals)
            total += np.maximum(np.nan_to_num(vals, nan=0.0), 0.0)   # packing noise around zero
        out.append(total)
    return out


def _read_hdf5(url: str, hours: tuple[int, ...]) -> list[Any]:
    """netCDF 4 day file: (valid_time 24, latitude 721, longitude 1440) float32 in gzip chunks. Needs h5py."""
    import h5py
    import numpy as np

    out = []
    with nc._H5_LOCK:  # h5py reads through Python callbacks; one file at a time
        with h5py.File(nc._HttpFile(url), "r") as h:
            ds, lat = h[VAR], h["latitude"]
            if ds.shape != (24, 721, 1440) or float(lat[0]) != 90.0 or float(lat[1]) != 89.75 or float(h["longitude"][0]) != 0.0:
                raise ValueError(f"{url}: unexpected grid {ds.shape}")
            if "scale_factor" in ds.attrs or "add_offset" in ds.attrs or ds.dtype.kind != "f":
                raise ValueError(f"{url}: expected plain float values, got {ds.dtype} {dict(ds.attrs)}")
            for band in BANDS:
                r0, r1 = band_rows(band)
                block = ds[:, r0:r1 + 1, COL0:COL1 + 1].astype(np.float64)
                out.append(np.nansum(np.maximum(block[list(hours)], 0.0), axis=0))
    return out


def _day(day: dt.date, hours: Iterable[int] = HOURS_UTC) -> list[Any]:
    return _read(f"{BASE}/{day:%Y/%m/%d}/{FOLDER}/surface.nc", hours)


def fetch_season(start_year: int, workers: int) -> dict[str, Any]:
    """Per month snowfall of one season: ``band<i>`` is (month, rows, NCOLS) in metres of water equivalent
    (sampled hours times SCALE); ``days`` counts the days read per month."""
    import numpy as np

    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    cache = DOWNLOAD_DIR / f"sf-{start_year}-{start_year + 1}.npz"
    if cache.exists():
        with np.load(cache) as z:
            return {k: z[k] for k in z.files}
    days = season_days(start_year)
    total = {f"band{b}": np.zeros((len(MONTHS), band_rows(band)[1] - band_rows(band)[0] + 1, NCOLS), np.float64)
             for b, band in enumerate(BANDS)}
    count = np.zeros(len(MONTHS), np.int32)
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        for day, parts in zip(days, pool.map(_day, days)):
            m = MONTHS.index(day.month)
            count[m] += 1
            for b, part in enumerate(parts):
                total[f"band{b}"][m] += part * SCALE
    out = {k: a.astype(np.float32) for k, a in total.items()}
    out["days"] = count
    np.savez_compressed(cache, **out)
    return out


def fetch(first: int, last: int, workers: int) -> None:
    for year in range(first, last + 1):
        t0 = time.time()
        fetch_season(year, workers)
        print(f"{season_label(year)}: {time.time() - t0:.0f} s", flush=True)
    extract(first, last)


# ------------------------------------------------------------------------------------------------ extract


def resort_cells(resorts: Iterable[dict]) -> dict[str, tuple[float, float]]:
    """{cell key: (lat, lon)} of the grid points nearest the ski areas."""
    out = {}
    for r in resorts:
        if r.get("facility_type") != "ski_area" or r.get("lat") is None or r.get("lon") is None:
            continue
        cell = cell_of(r["lat"], r["lon"])
        if cell is not None:
            out[cell_key(*cell)] = cell
    return dict(sorted(out.items()))


def extract(first: Optional[int] = None, last: Optional[int] = None) -> None:
    """Write the committed extract from the cached seasons: tenths of a millimetre of water per winter and cell."""
    import numpy as np

    cached = sorted(int(p.name.split("-")[1]) for p in DOWNLOAD_DIR.glob("sf-*.npz"))
    years = [y for y in cached if (first is None or y >= first) and (last is None or y <= last)]
    if not years:
        raise SystemExit("no cached seasons; run fetch first")
    cells = resort_cells(json.loads(RESORTS.read_text(encoding="utf-8"))["resorts"])
    index = {key: cell_index(*cell) for key, cell in cells.items()}
    table: dict[str, list[int]] = {key: [] for key in cells}
    seasons = []
    for year in years:
        part = fetch_season(year, 1)
        want = [len([d for d in season_days(year) if d.month == m]) for m in MONTHS]
        if part["days"].tolist() != want:
            raise SystemExit(f"{season_label(year)}: cached days {part['days'].tolist()} differ from {want}")
        seasons.append(season_label(year))
        for key, (b, r, c) in index.items():
            table[key].append(int(round(float(part[f"band{b}"][:, r, c].astype("float64").sum()) * 10000)))
    accessed = dt.date.today().isoformat()
    EXTRACT.write_text(json.dumps({
        "source_id": SOURCE_ID,
        "as_of": accessed,
        "seasons": seasons,
        "months": list(MONTHS),
        "hours_utc": list(HOURS_UTC),
        "grid": {"step_deg": STEP},
        "unit": "tenths of a millimetre of water equivalent per winter, November to April (sampled hours times 3)",
        "layout": "cells.<lat,lon>[season], seasons in the order of the list above",
        "cells": table,
    }, separators=(",", ":")) + "\n", encoding="utf-8")
    SOURCE.write_text(json.dumps({
        "source": {
            "id": SOURCE_ID,
            "url": "https://cloud.google.com/storage/docs/public-datasets/era5",
            "title": "ERA5 hourly data on single levels: snowfall (ECMWF, Copernicus Climate Change Service), ARCO ERA5 raw files on Google Cloud",
            "accessed_date": accessed,
            "note": (f"Snowfall (sf, metres of water equivalent per hour), every third hour of every day from November "
                     f"to April, read with HTTP range requests from {BASE}/YYYY/MM/DD/{FOLDER}/surface.nc and summed per "
                     "month at the grid point nearest each ski area. Hersbach et al. (2020), ERA5, "
                     "doi:10.24381/cds.adbb2d47. A model on a grid of about 31 km; values describe a grid cell and are "
                     "shown only as a percent of the cell's own normal. Contains modified Copernicus Climate Change "
                     "Service information."),
        },
        "confidence": "published",
        "license": "Copernicus licence (CC BY 4.0 compatible); attribution required",
        "seasons": seasons,
        "cells": len(cells),
    }, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {EXTRACT.relative_to(ROOT)}: {len(cells)} cells, {len(seasons)} seasons, "
          f"{EXTRACT.stat().st_size / 1e3:.0f} kB")


def load_extract(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------------------------------------------ checks


def check_sampling(month: str, workers: int) -> None:
    """Compare the sampled month total (HOURS_UTC times SCALE) with the full 24 hour total at the resort cells."""
    import numpy as np

    year, mon = (int(x) for x in month.split("-"))
    day, days = dt.date(year, mon, 1), []
    while day.month == mon:
        days.append(day)
        day += dt.timedelta(days=1)
    cells = resort_cells(json.loads(RESORTS.read_text(encoding="utf-8"))["resorts"])
    index = [cell_index(*cell) for cell in cells.values()]
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        full = list(pool.map(lambda d: _day(d, range(24)), days))
        part = list(pool.map(_day, days))
    f = np.array([sum(day[b][r, c] for day in full) for b, r, c in index])
    s = np.array([sum(day[b][r, c] for day in part) * SCALE for b, r, c in index])
    ok = f >= 0.005   # at least 5 mm of water in the month
    ratio = s[ok] / f[ok]
    print(f"{month}: {int(ok.sum())} of {len(index)} cells with 5 mm or more; sampled / full: median "
          f"{np.median(ratio):.3f}, 5th to 95th percentile {np.percentile(ratio, 5):.3f} to {np.percentile(ratio, 95):.3f}, "
          f"mean absolute difference {np.mean(np.abs(ratio - 1)) * 100:.1f} percent")


def summary() -> None:
    d = load_extract(EXTRACT)
    print(f"{EXTRACT.name}: {len(d['cells'])} cells; {d['seasons'][0]} to {d['seasons'][-1]}; months {d['months']}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m pipeline.climate.era5_snowfall")
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--first", type=int, default=1979)
    f.add_argument("--last", type=int, default=2025)
    f.add_argument("--workers", type=int, default=24)
    sub.add_parser("extract")
    c = sub.add_parser("check-sampling")
    c.add_argument("--month", default="1998-01")
    c.add_argument("--workers", type=int, default=24)
    sub.add_parser("summary")
    args = p.parse_args(argv)
    if args.cmd == "fetch":
        fetch(args.first, args.last, args.workers)
    elif args.cmd == "extract":
        extract()
    elif args.cmd == "check-sampling":
        check_sampling(args.month, args.workers)
    else:
        summary()
    return 0


if __name__ == "__main__":
    sys.exit(main())
