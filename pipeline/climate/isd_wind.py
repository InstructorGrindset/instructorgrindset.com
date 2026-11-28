"""Measured surface wind at US weather stations, November to May, for the snowkite scores.

ERA5's 10 m wind reads far too calm in mountain basins and passes (pipeline/snowkite_terrain.py, calibration). This
fetcher keeps what the stations of NOAA's Integrated Surface Database measured, so the terrain model can compare,
correct and, near a station, replace the model wind.

Source: NOAA NCEI Integrated Surface Database, ISD-Lite, on the AWS Open Data bucket (public domain):

    https://noaa-isd-pds.s3.amazonaws.com/isd-history.csv                           station list
    https://noaa-isd-pds.s3.amazonaws.com/isd-lite/data/YYYY/USAF-WBAN-YYYY.gz      one file per station and year

ISD-Lite is hourly and fixed width: year, month, day, hour, then air temperature, dew point, sea level pressure,
wind direction (degrees the wind blows from, 0 with a calm) and wind speed in tenths of m/s (-9999 = missing).
An observation is the one nearest each whole hour.

Stations: United States stations in ``STATES`` (every state with a candidate cell) whose record starts by
November 2016 and runs to May 2024 or later. Sampling: the same hours as the ERA5 surface extract (``HOURS_UTC`` =
17, 20 and 23 UTC, daylight from Alaska to the East Coast), every day from November 1 to May 31, seasons 2015/16 to
2024/25. A station with fewer than ``MIN_COVERAGE`` (60 percent) of the expected observations is left out.

The extract keeps counts per station and month (``MONTHS`` order):

* ``speed``: observations per wind speed bin (``SPEED_EDGES_MS``, 1 m/s steps, last bin open);
* ``dir``: observations per direction sector (8 from north clockwise) at or above ``DIR_MIN_MS``;
* ``n``: observations with a wind speed; ``calm``: those reported calm (speed 0).

Airport stations report a wind under about 1.5 m/s (3 knots) as calm and speeds in whole knots, so the lowest bins
are coarse. A station measures one mast, usually at an airport on a valley floor; it is a measurement at that
place, never of a whole zone.

Commands::

    python -m pipeline.climate.isd_wind fetch [--workers 16]
    python -m pipeline.climate.isd_wind summary

Per station results are cached in ``data/raw/climate/isd_wind/download/`` (gitignored), so an interrupted fetch
resumes. The committed extract is ``data/raw/climate/isd_wind/us_station_wind_monthly.json`` plus ``source.json``.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import csv
import datetime as dt
import gzip
import io
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Optional

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "data" / "raw" / "climate" / "isd_wind"
DOWNLOAD_DIR = OUT_DIR / "download"
EXTRACT = OUT_DIR / "us_station_wind_monthly.json"
SOURCE = OUT_DIR / "source.json"

BASE = "https://noaa-isd-pds.s3.amazonaws.com"
USER_AGENT = "SnowsportsCareerMapResearch/1.0"
STATES = ("AK", "AZ", "CA", "CO", "CT", "IA", "ID", "IL", "MA", "ME", "MI", "MN", "MT", "ND", "NE", "NH", "NM", "NV",
          "NY", "OR", "PA", "SD", "UT", "VT", "WA", "WI", "WY")
MONTHS = (11, 12, 1, 2, 3, 4, 5)
HOURS_UTC = (17, 20, 23)
FIRST_SEASON, LAST_SEASON = 2015, 2024           # start years: 2015/16 to 2024/25
SPEED_EDGES_MS = list(range(0, 13))              # 0-1, ..., 11-12, 12 and above (the surface extract's bins)
DIR_MIN_MS = 3.0
MIN_COVERAGE = 0.60
BEGIN_BY, END_FROM = "20161101", "20240531"


def select_stations(rows: Iterable[dict], states: Iterable[str] = STATES) -> list[dict]:
    """Stations of the ISD history list that are in the United States, in the wanted states, have a position and
    cover the seasons."""
    wanted = set(states)
    out = []
    for r in rows:
        if r.get("CTRY") != "US" or r.get("STATE") not in wanted or not r.get("LAT") or not r.get("LON"):
            continue
        lat, lon = float(r["LAT"]), float(r["LON"])
        if (lat == 0 and lon == 0) or r["BEGIN"] > BEGIN_BY or r["END"] < END_FROM:
            continue
        elev = r.get("ELEV(M)") or ""
        out.append({"id": f"{r['USAF']}-{r['WBAN']}", "name": r["STATION NAME"].strip(), "state": r["STATE"],
                    "icao": r.get("ICAO") or None, "lat": lat, "lon": lon,
                    "elev_m": float(elev) if elev and float(elev) > -900 else None})
    return out


def in_season(year: int, month: int) -> bool:
    """Whether a month of a calendar year belongs to one of the seasons."""
    if month not in MONTHS:
        return False
    start = year if month >= 11 else year - 1
    return FIRST_SEASON <= start <= LAST_SEASON


def expected_observations() -> int:
    """Observations a complete station has: every day of every season at each hour."""
    days = 0
    for start in range(FIRST_SEASON, LAST_SEASON + 1):
        days += (dt.date(start + 1, 6, 1) - dt.date(start, 11, 1)).days
    return days * len(HOURS_UTC)


def empty_counts() -> dict[str, list]:
    n = len(MONTHS)
    return {"n": [0] * n, "calm": [0] * n, "speed": [[0] * len(SPEED_EDGES_MS) for _ in range(n)],
            "dir": [[0] * 8 for _ in range(n)]}


def add_lines(counts: dict[str, list], lines: Iterable[str]) -> None:
    """Tally ISD-Lite lines (one observation each) of the wanted months, seasons and hours into ``counts``."""
    hours = {f"{h:02d}" for h in HOURS_UTC}
    for line in lines:
        if line[11:13] not in hours:
            continue
        parts = line.split()
        if len(parts) < 9:
            continue
        year, month = int(parts[0]), int(parts[1])
        if not in_season(year, month):
            continue
        speed = int(parts[8])
        if speed < 0:
            continue
        m = MONTHS.index(month)
        counts["n"][m] += 1
        if speed == 0:
            counts["calm"][m] += 1
        counts["speed"][m][min(len(SPEED_EDGES_MS) - 1, speed // 10)] += 1
        direction = int(parts[7])
        if speed >= DIR_MIN_MS * 10 and 0 <= direction <= 360:
            counts["dir"][m][int((direction + 22.5) // 45) % 8] += 1


def _get(url: str, attempts: int = 5) -> Optional[bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                return resp.read()
        except urllib.error.HTTPError as err:
            if err.code in (403, 404):
                return None
            if attempt == attempts - 1:
                raise
        except Exception:  # noqa: BLE001 - network hiccups: retry with backoff
            if attempt == attempts - 1:
                raise
        time.sleep(min(30, 2 ** attempt))
    return None


def fetch_station(station: dict) -> dict:
    """Counts of one station over every year file (cached per station)."""
    cache = DOWNLOAD_DIR / f"{station['id']}.json"
    if cache.is_file():
        return json.loads(cache.read_text(encoding="utf-8"))
    counts = empty_counts()
    files = 0
    for year in range(FIRST_SEASON, LAST_SEASON + 2):
        data = _get(f"{BASE}/isd-lite/data/{year}/{station['id']}-{year}.gz")
        if data is None:
            continue
        files += 1
        with gzip.open(io.BytesIO(data), "rt", encoding="ascii", errors="replace") as fh:
            add_lines(counts, fh)
    counts["files"] = files
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_name(cache.name + f".{time.time_ns()}.part")
    tmp.write_text(json.dumps(counts), encoding="utf-8")
    tmp.replace(cache)
    return counts


def fetch(workers: int) -> None:
    t0 = time.time()
    history = _get(f"{BASE}/isd-history.csv")
    if history is None:
        raise SystemExit("the ISD station list is not reachable")
    stations = select_stations(csv.DictReader(io.StringIO(history.decode("utf-8", "replace"))))
    print(f"{len(stations)} stations in {len(STATES)} states", flush=True)
    expected = expected_observations()
    kept, thin = [], 0
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        for k, (station, counts) in enumerate(zip(stations, pool.map(fetch_station, stations)), 1):
            if sum(counts["n"]) >= MIN_COVERAGE * expected:
                kept.append((station, counts))
            else:
                thin += 1
            if k % 200 == 0:
                print(f"{k} of {len(stations)}: {time.time() - t0:.0f} s", flush=True)
    accessed = dt.date.today().isoformat()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    EXTRACT.write_text(json.dumps({
        "source_id": "noaa-isd-lite",
        "as_of": accessed,
        "seasons": [f"{y}/{str(y + 1)[2:]}" for y in range(FIRST_SEASON, LAST_SEASON + 1)],
        "months": list(MONTHS),
        "hours_utc": list(HOURS_UTC),
        "speed_edges_ms": SPEED_EDGES_MS,
        "dir_min_ms": DIR_MIN_MS,
        "dir_sectors": ["N", "NE", "E", "SE", "S", "SW", "W", "NW"],
        "expected_observations": expected,
        "min_coverage": MIN_COVERAGE,
        "layout": "stations.<field>[station]; n, calm, speed and dir are per month in `months` order",
        "stations": {
            "id": [s["id"] for s, _ in kept], "name": [s["name"] for s, _ in kept], "state": [s["state"] for s, _ in kept],
            "icao": [s["icao"] for s, _ in kept], "lat": [s["lat"] for s, _ in kept], "lon": [s["lon"] for s, _ in kept],
            "elev_m": [s["elev_m"] for s, _ in kept],
            "n": [c["n"] for _, c in kept], "calm": [c["calm"] for _, c in kept],
            "speed": [c["speed"] for _, c in kept], "dir": [c["dir"] for _, c in kept],
        },
    }, separators=(",", ":")) + "\n", encoding="utf-8")
    SOURCE.write_text(json.dumps({
        "source": {
            "id": "noaa-isd-lite",
            "url": "https://www.ncei.noaa.gov/products/land-based-station/integrated-surface-database",
            "title": "NOAA NCEI Integrated Surface Database, ISD-Lite hourly observations (AWS Open Data, noaa-isd-pds)",
            "accessed_date": accessed,
            "note": (f"Wind speed and direction at {' , '.join(str(h) for h in HOURS_UTC).replace(' ,', ',')} UTC, November to "
                     f"May, seasons {FIRST_SEASON}/{str(FIRST_SEASON + 1)[2:]} to {LAST_SEASON}/{str(LAST_SEASON + 1)[2:]}, "
                     f"read from {BASE}/isd-lite/data/YYYY/USAF-WBAN-YYYY.gz; station list {BASE}/isd-history.csv. "
                     "Airport stations report winds under about 3 knots as calm and speeds in whole knots."),
        },
        "confidence": "published",
        "license": "public domain (U.S. Government work, NOAA NCEI)",
        "stations_listed": len(stations), "stations_kept": len(kept), "stations_under_coverage": thin,
        "fetch_seconds": round(time.time() - t0),
    }, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {EXTRACT.relative_to(ROOT)}: {len(kept)} stations kept, {thin} under {MIN_COVERAGE:.0%} coverage, "
          f"{EXTRACT.stat().st_size} bytes, {time.time() - t0:.0f} s", flush=True)


def summary() -> None:
    d = json.loads(EXTRACT.read_text(encoding="utf-8"))
    print(len(d["stations"]["id"]), "stations;", d["seasons"][0], "to", d["seasons"][-1])


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="python -m pipeline.climate.isd_wind")
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--workers", type=int, default=16)
    sub.add_parser("summary")
    args = p.parse_args(argv)
    fetch(args.workers) if args.cmd == "fetch" else summary()
    return 0


if __name__ == "__main__":
    sys.exit(main())
