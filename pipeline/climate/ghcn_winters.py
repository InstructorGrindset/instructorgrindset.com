"""Measured winter snowfall per season at GHCN Daily stations near ski areas, for the El Niño and La Niña snow block.

docs/map/ENSO_SNOW.md asks how each resort's winters ran in El Niño, La Niña and neutral years. Where a weather
station close to the resort holds a long record, the per winter series comes from that station. NOAA's Global
Historical Climatology Network Daily sits on the public AWS bucket ``noaa-ghcn-pds``:

    https://noaa-ghcn-pds.s3.amazonaws.com/ghcnd-stations.txt          station list (11 MB)
    https://noaa-ghcn-pds.s3.amazonaws.com/ghcnd-inventory.txt         element years per station (36 MB)
    https://noaa-ghcn-pds.s3.amazonaws.com/csv.gz/by_station/<ID>.csv.gz   one station, every element (about 0.3 MB)

Rows are ``ID,YYYYMMDD,ELEMENT,VALUE,MFLAG,QFLAG,SFLAG,OBSTIME``. Two elements count:

* ``SNOW``: daily snowfall in mm (cooperative observers, CoCoRaHS). A winter sums November 1 to April 30.
* ``WESD``: snow water equivalent in tenths of a mm (SNOTEL pillows). A winter sums the day to day gains of at least
  ``enso_snow.station.wesd_min_gain_mm``; a pillow reports to 0.1 in, so single steps are noise.

A value with a quality flag counts as missing. A winter is complete when every month November to April has
``min_day_share`` of its days with a value (for WESD, of its day pairs). Station selection uses
``config/definitions.yaml`` ``enso_snow.station``: candidates lie within ``max_distance_km`` of a ski area with an
elevation between its base minus ``below_base_ft`` and its summit plus ``above_summit_ft``; the extract keeps every
candidate element with ``min_winters`` complete winters, and the build picks the nearest one per resort.

Commands::

    python -m pipeline.climate.ghcn_winters fetch [--workers 8]
    python -m pipeline.climate.ghcn_winters summary

Downloads go to ``data/raw/climate/enso_snow/download/ghcn/`` (gitignored). The committed extract is
``data/raw/climate/enso_snow/ghcn_station_winters.json`` plus its source record ``ghcn_source.json``.
"""

from __future__ import annotations

import argparse
import calendar
import concurrent.futures as cf
import datetime as dt
import gzip
import json
import math
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Optional

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "data" / "raw" / "climate" / "enso_snow"
DOWNLOAD_DIR = OUT_DIR / "download" / "ghcn"
EXTRACT = OUT_DIR / "ghcn_station_winters.json"
SOURCE = OUT_DIR / "ghcn_source.json"
RESORTS = ROOT / "data" / "build" / "resorts.json"
SOURCE_ID = "noaa-ghcn-daily-aws"
BASE = "https://noaa-ghcn-pds.s3.amazonaws.com"
USER_AGENT = "SnowsportsCareerMapResearch/1.0"
MONTHS = (11, 12, 1, 2, 3, 4)
ELEMENTS = ("SNOW", "WESD")
FT_PER_M = 3.28084


def season_label(start_year: int) -> str:
    return f"{start_year}/{str(start_year + 1)[2:]}"


def km_between(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great circle distance in km."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def in_band(station_elev_m: float, base_ft: Optional[float], summit_ft: Optional[float], station_cfg: Any) -> bool:
    """True when the station elevation sits in the resort's band (base minus below_base_ft to summit plus
    above_summit_ft). A resort without a base or summit takes the one it has for both."""
    if base_ft is None and summit_ft is None:
        return False
    lo = (base_ft if base_ft is not None else summit_ft) - station_cfg.below_base_ft
    hi = (summit_ft if summit_ft is not None else base_ft) + station_cfg.above_summit_ft
    return lo <= station_elev_m * FT_PER_M <= hi


# ------------------------------------------------------------------------------------------------ parsing


def parse_stations(text: str) -> dict[str, dict]:
    """{id: {lat, lon, elevation_m, state, name}} of the fixed width ghcnd-stations.txt."""
    out = {}
    for line in text.splitlines():
        if len(line) < 71:
            continue
        out[line[0:11]] = {"lat": float(line[12:20]), "lon": float(line[21:30]), "elevation_m": float(line[31:37]),
                           "state": line[38:40].strip(), "name": line[41:71].strip()}
    return out


def parse_inventory(text: str, elements: Iterable[str] = ELEMENTS) -> dict[str, dict[str, tuple[int, int]]]:
    """{id: {element: (first year, last year)}} for the given elements."""
    want = set(elements)
    out: dict[str, dict[str, tuple[int, int]]] = {}
    for line in text.splitlines():
        p = line.split()
        if len(p) == 6 and p[3] in want:
            out.setdefault(p[0], {})[p[3]] = (int(p[4]), int(p[5]))
    return out


def daily_values(rows: Iterable[str], element: str) -> dict[dt.date, float]:
    """{date: value} of one element from by_station CSV rows; rows with a quality flag are left out."""
    out = {}
    for line in rows:
        p = line.rstrip("\n").split(",")
        if len(p) < 6 or p[2] != element or p[5].strip():
            continue
        try:
            day = dt.date(int(p[1][:4]), int(p[1][4:6]), int(p[1][6:8]))
            out[day] = float(p[3])
        except ValueError:
            continue
    return out


def season_days(start_year: int) -> list[dt.date]:
    day, end, out = dt.date(start_year, 11, 1), dt.date(start_year + 1, 4, 30), []
    while day <= end:
        out.append(day)
        day += dt.timedelta(days=1)
    return out


def winter_total(values: dict[dt.date, float], element: str, start_year: int, min_day_share: float,
                 wesd_min_gain_mm: float) -> Optional[float]:
    """Winter total in mm (snowfall for SNOW, water gained for WESD) of the season starting in start_year, or None
    when a month November to April has fewer than min_day_share of its days with a value."""
    have = {m: 0 for m in MONTHS}
    total = 0.0
    for day in season_days(start_year):
        if element == "SNOW":
            v = values.get(day)
            if v is None:
                continue
            have[day.month] += 1
            total += max(v, 0.0)
        else:
            v, prev = values.get(day), values.get(day - dt.timedelta(days=1))
            if v is None or prev is None:
                continue
            have[day.month] += 1
            gain = (v - prev) / 10.0   # tenths of a mm to mm
            if gain >= wesd_min_gain_mm:
                total += gain
    for m in MONTHS:
        year = start_year if m >= 11 else start_year + 1
        if have[m] < min_day_share * calendar.monthrange(year, m)[1]:
            return None
    return round(total, 1)


# ------------------------------------------------------------------------------------------------ fetch


def _download(url: str, path: Path, attempts: int = 5) -> Path:
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = resp.read()
            tmp = path.with_suffix(path.suffix + ".part")
            tmp.write_bytes(data)
            tmp.replace(path)
            return path
        except urllib.error.HTTPError as err:
            if err.code == 404 or attempt == attempts - 1:
                raise
        except Exception:  # noqa: BLE001 - network hiccups: retry with backoff
            if attempt == attempts - 1:
                raise
        time.sleep(2 ** attempt)
    raise RuntimeError("unreachable")


def candidates(stations: dict[str, dict], inventory: dict[str, dict[str, tuple[int, int]]], resorts: list[dict],
               station_cfg: Any, first_year: int, last_year: int) -> dict[str, list[str]]:
    """{station id: [elements]} of stations that could stand for at least one ski area: in reach, in the elevation
    band and with enough inventory years to hold min_winters winters."""
    out: dict[str, set[str]] = {}
    for r in resorts:
        if r.get("facility_type") != "ski_area" or r.get("lat") is None:
            continue
        elev = r.get("elevation") or {}
        base = (elev.get("base_ft") or {}).get("value")
        summit = (elev.get("summit_ft") or {}).get("value")
        for sid, els in inventory.items():
            st = stations.get(sid)
            if st is None or abs(st["lat"] - r["lat"]) > 0.5 or abs(st["lon"] - r["lon"]) > 0.7:
                continue
            if km_between(r["lat"], r["lon"], st["lat"], st["lon"]) > station_cfg.max_distance_km:
                continue
            if not in_band(st["elevation_m"], base, summit, station_cfg):
                continue
            for el, (y0, y1) in els.items():
                if el in station_cfg.elements and min(y1 - 1, last_year) - max(y0, first_year) + 1 >= station_cfg.min_winters:
                    out.setdefault(sid, set()).add(el)
    return {sid: sorted(els) for sid, els in sorted(out.items())}


def station_series(sid: str, elements: list[str], years: list[int], station_cfg: Any) -> dict[str, list[Optional[float]]]:
    path = _download(f"{BASE}/csv.gz/by_station/{sid}.csv.gz", DOWNLOAD_DIR / f"{sid}.csv.gz")
    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as fh:
        rows = [line for line in fh if any(f",{el}," in line for el in elements)]
    out = {}
    for el in elements:
        values = daily_values(rows, el)
        out[el] = [winter_total(values, el, y, station_cfg.min_day_share, station_cfg.wesd_min_gain_mm) for y in years]
    return out


def last_complete_start_year(today: dt.date) -> int:
    """The start year of the newest winter whose April has ended."""
    return today.year - 1 if today.month >= 5 else today.year - 2


def fetch(workers: int) -> None:
    from pipeline.config import load_config

    cfg = load_config().definitions.enso_snow
    if cfg is None:
        raise SystemExit("config/definitions.yaml has no enso_snow block")
    first = int(cfg.first_season.split("/")[0])
    last = last_complete_start_year(dt.date.today())
    years = list(range(first, last + 1))
    st_text = _download(f"{BASE}/ghcnd-stations.txt", DOWNLOAD_DIR / "ghcnd-stations.txt").read_text(encoding="utf-8")
    inv_text = _download(f"{BASE}/ghcnd-inventory.txt", DOWNLOAD_DIR / "ghcnd-inventory.txt").read_text(encoding="utf-8")
    stations = parse_stations(st_text)
    inventory = {k: v for k, v in parse_inventory(inv_text).items() if k.startswith("US")}
    resorts = json.loads(RESORTS.read_text(encoding="utf-8"))["resorts"]
    cand = candidates(stations, inventory, resorts, cfg.station, first, last)
    print(f"{len(cand)} candidate stations", flush=True)
    kept: dict[str, dict] = {}
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(station_series, sid, els, years, cfg.station): sid for sid, els in cand.items()}
        for i, fut in enumerate(cf.as_completed(futures), 1):
            sid = futures[fut]
            try:
                series = fut.result()
            except Exception as err:  # noqa: BLE001 - one station failing should not stop the rest
                print(f"{sid}: {err}", flush=True)
                continue
            good = {el: s for el, s in series.items() if sum(v is not None for v in s) >= cfg.station.min_winters}
            if good:
                st = stations[sid]
                kept[sid] = {"name": st["name"], "state": st["state"], "lat": st["lat"], "lon": st["lon"],
                             "elevation_m": st["elevation_m"], "series": good}
            if i % 50 == 0:
                print(f"{i} of {len(cand)} read, {len(kept)} kept", flush=True)
    accessed = dt.date.today().isoformat()
    seasons = [season_label(y) for y in years]
    EXTRACT.parent.mkdir(parents=True, exist_ok=True)
    EXTRACT.write_text(json.dumps({
        "source_id": SOURCE_ID,
        "as_of": accessed,
        "seasons": seasons,
        "months": list(MONTHS),
        "unit": "mm per winter: SNOW is snowfall, WESD is snow water equivalent gained; null marks an incomplete winter",
        "rules": {"min_day_share": cfg.station.min_day_share, "wesd_min_gain_mm": cfg.station.wesd_min_gain_mm,
                  "min_winters": cfg.station.min_winters, "max_distance_km": cfg.station.max_distance_km,
                  "below_base_ft": cfg.station.below_base_ft, "above_summit_ft": cfg.station.above_summit_ft},
        "stations": dict(sorted(kept.items())),
    }, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")
    SOURCE.write_text(json.dumps({
        "source": {
            "id": SOURCE_ID,
            "url": "https://registry.opendata.aws/noaa-ghcn/",
            "title": "NOAA Global Historical Climatology Network Daily (GHCN Daily), station files on the NOAA Open Data Dissemination bucket on AWS",
            "accessed_date": accessed,
            "note": ("Daily SNOW (snowfall, mm) and WESD (snow water equivalent, tenths of a mm) read from "
                     f"{BASE}/csv.gz/by_station/<station>.csv.gz and summed per winter, November to April. Values "
                     "with a quality flag count as missing. Menne et al. (2012), doi:10.7289/V5D21VHZ. Public domain "
                     "(US government work)."),
        },
        "confidence": "published",
        "license": "public domain",
        "seasons": [seasons[0], seasons[-1]],
        "stations": len(kept),
    }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {EXTRACT.relative_to(ROOT)}: {len(kept)} stations, {EXTRACT.stat().st_size / 1e3:.0f} kB")


def summary() -> None:
    d = json.loads(EXTRACT.read_text(encoding="utf-8"))
    by_el: dict[str, int] = {}
    for st in d["stations"].values():
        for el in st["series"]:
            by_el[el] = by_el.get(el, 0) + 1
    print(f"{EXTRACT.name}: {len(d['stations'])} stations {by_el}; {d['seasons'][0]} to {d['seasons'][-1]}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m pipeline.climate.ghcn_winters")
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--workers", type=int, default=8)
    sub.add_parser("summary")
    args = p.parse_args(argv)
    fetch(args.workers) if args.cmd == "fetch" else summary()
    return 0


if __name__ == "__main__":
    sys.exit(main())
