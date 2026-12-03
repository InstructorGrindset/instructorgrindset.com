"""El Niño and La Niña snow block: how each resort's winters ran by ENSO class (docs/map/ENSO_SNOW.md).

Inputs, all under data/raw:

* ``climate/enso_snow/ghcn_station_winters.json`` (pipeline/climate/ghcn_winters.py): measured winter totals at GHCN
  Daily stations near ski areas (SNOW snowfall or WESD water gained).
* ``climate/enso_snow/era5_resort_cells.json`` (pipeline/climate/era5_snowfall.py): ERA5 winter snowfall at the grid
  point nearest each ski area.
* ``climate/enso/RONI.ascii.txt``: NOAA CPC RONI, classified with ``pipeline.jetstream.classify_seasons`` and the
  ``jetstream.enso`` config, so the block and the jet stream layer agree on every winter.

Every threshold is in ``config/definitions.yaml`` ``enso_snow``. Output: ``data/build/enso-snow.json``, loaded only
when a resort panel or page asks for it.

Per resort: a station basis when a station qualifies (nearest first), else the model basis when the cell's average
winter is large enough, else nothing. Each winter becomes a percent of the resort's own average winter over every
winter of its series. Per group: the number of winters, the median percent, the percentiles of
``enso_snow.percentiles``, the share of winters above average and a signal label by rule.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

from pipeline import jetstream as jet_mod
from pipeline.climate import era5_snowfall, ghcn_winters

DIR = Path("climate") / "enso_snow"   # under data/raw
STATION_EXTRACT = "ghcn_station_winters.json"
STATION_SOURCE = "ghcn_source.json"
MODEL_EXTRACT = "era5_resort_cells.json"
MODEL_SOURCE = "era5_source.json"
OUT_NAME = "enso-snow.json"
ROW_FIELDS = ["group", "n", "median_pct", "p_low", "p_high", "share_above_pct", "signal"]
ELEMENT_KIND = {"SNOW": "snowfall", "WESD": "snow_water"}
# GHCN Daily station id prefixes of the US networks that report SNOW or WESD.
NETWORKS = {"USS": "SNOTEL", "USC": "COOP", "US1": "CoCoRaHS", "USW": "NWS"}


# ----------------------------------------------------------------------------------------------- statistics


def percentile(values: Sequence[float], q: float) -> float:
    """Linear interpolation between closest ranks (numpy's default method), q in 0..100."""
    if not values:
        raise ValueError("percentile of no values")
    xs = sorted(values)
    pos = (len(xs) - 1) * q / 100.0
    lo = math.floor(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def percent_of_average(series: dict[str, Optional[float]]) -> dict[str, float]:
    """{season: percent of the mean of every non null winter}; empty when the mean is not positive."""
    vals = [v for v in series.values() if v is not None]
    if not vals:
        return {}
    mean = sum(vals) / len(vals)
    if mean <= 0:
        return {}
    return {s: 100.0 * v / mean for s, v in series.items() if v is not None}


def signal(pcts: Sequence[float], median: float, cfg: Any) -> str:
    """"snowier", "leaner" or "none" by the enso_snow.signal rule: enough winters, a median at least median_pct
    from 100, and at least side_share of the winters on that side of the average."""
    s = cfg.signal
    n = len(pcts)
    if n < s.min_winters or n == 0:
        return "none"
    if median >= 100 + s.median_pct and sum(p > 100 for p in pcts) / n >= s.side_share:
        return "snowier"
    if median <= 100 - s.median_pct and sum(p < 100 for p in pcts) / n >= s.side_share:
        return "leaner"
    return "none"


def group_row(group_id: str, pcts: Sequence[float], cfg: Any) -> list:
    """[group, n, median, low, high, share above in percent, signal]; figures null below enso_snow.min_winters."""
    n = len(pcts)
    if n < cfg.min_winters or n == 0:
        return [group_id, n, None, None, None, None, None]
    med = percentile(pcts, 50)
    lo, hi = (percentile(pcts, q) for q in cfg.percentiles)
    above = round(100.0 * sum(p > 100 for p in pcts) / n)
    return [group_id, n, round(med), round(lo), round(hi), above, signal(pcts, med, cfg)]


def season_groups(classes: Sequence[dict], cfg: Any) -> dict[str, list[str]]:
    """{group id: [seasons]} from classify_seasons output and enso_snow.groups."""
    out = {}
    for g in cfg.groups:
        out[g.id] = [c["season"] for c in classes if c["phase"] == g.phase
                     and (g.phase == "neutral" or g.strengths is None or c["strength"] in g.strengths)]
    return out


def resort_rows(series: dict[str, Optional[float]], groups: dict[str, list[str]], cfg: Any) -> list[list]:
    pct = percent_of_average(series)
    return [group_row(gid, [pct[s] for s in seasons if s in pct], cfg) for gid, seasons in groups.items()]


# ----------------------------------------------------------------------------------------------- basis


def display_name(name: str) -> str:
    """GHCN names come in capitals ("MAMMOTH LAKES RS"): words of three letters or more take a capital and lower
    case; short tokens (directions, RS) stay as they are. Mixed case names stay."""
    if name != name.upper():
        return name
    return " ".join(w.capitalize() if len(w) > 2 and w.isalpha() else w for w in name.split())


def pick_station(resort: dict, stations: dict[str, dict], seasons: Sequence[str], cfg: Any) -> Optional[dict]:
    """The nearest qualifying station element for a resort, or None."""
    st_cfg = cfg.station
    elev = resort.get("elevation") or {}
    base = (elev.get("base_ft") or {}).get("value")
    summit = (elev.get("summit_ft") or {}).get("value")
    best = None
    for sid, st in stations.items():
        if abs(st["lat"] - resort["lat"]) > 0.5 or abs(st["lon"] - resort["lon"]) > 0.7:
            continue
        d = ghcn_winters.km_between(resort["lat"], resort["lon"], st["lat"], st["lon"])
        if d > st_cfg.max_distance_km or not ghcn_winters.in_band(st["elevation_m"], base, summit, st_cfg):
            continue
        for rank, el in enumerate(st_cfg.elements):
            vals = st["series"].get(el)
            if vals is None or sum(v is not None for v in vals) < st_cfg.min_winters:
                continue
            key = (round(d, 3), rank, sid)
            if best is None or key < best[0]:
                best = (key, sid, el, d)
            break
    if best is None:
        return None
    _, sid, el, d = best
    st = stations[sid]
    return {"id": sid, "name": display_name(st["name"]), "network": NETWORKS.get(sid[:3]), "element": el,
            "kind": ELEMENT_KIND[el],
            "distance_km": round(d, 1), "elevation_ft": round(st["elevation_m"] * ghcn_winters.FT_PER_M),
            "series": dict(zip(seasons, st["series"][el]))}


def model_series(resort: dict, cells: dict[str, list[int]], seasons: Sequence[str], cfg: Any) -> Optional[dict]:
    """The ERA5 winter series (mm of water) at the resort's grid point, or None outside the extract or below
    enso_snow.model.min_mean_mm."""
    cell = era5_snowfall.cell_of(resort["lat"], resort["lon"])
    if cell is None:
        return None
    vals = cells.get(era5_snowfall.cell_key(*cell))
    if vals is None:
        return None
    mm = [v / 10.0 for v in vals]
    if not mm or sum(mm) / len(mm) < cfg.model.min_mean_mm:
        return None
    return {"cell": [cell[0], cell[1]], "series": dict(zip(seasons, mm))}


# ----------------------------------------------------------------------------------------------- compile


@dataclass
class EnsoSnowInputs:
    stations: dict
    station_source: dict
    model: dict
    model_source: dict
    roni_rows: list
    enso_source: dict


def load_inputs(raw_dir: Path) -> Optional[EnsoSnowInputs]:
    """The input files under raw_dir (data/raw), or None when the model extract or the RONI is missing. The
    station extract is optional (every resort then takes the model basis)."""
    d = raw_dir / DIR
    enso = raw_dir / jet_mod.ENSO_DIR
    need = [d / MODEL_EXTRACT, d / MODEL_SOURCE, enso / jet_mod.RONI_FILE, enso / "source.json"]
    if not all(p.is_file() for p in need):
        return None
    read = lambda p: json.loads(p.read_text(encoding="utf-8"))  # noqa: E731
    have_st = (d / STATION_EXTRACT).is_file() and (d / STATION_SOURCE).is_file()
    return EnsoSnowInputs(
        stations=read(d / STATION_EXTRACT) if have_st else {"stations": {}, "seasons": []},
        station_source=read(d / STATION_SOURCE) if have_st else {},
        model=read(d / MODEL_EXTRACT),
        model_source=read(d / MODEL_SOURCE),
        roni_rows=jet_mod.parse_index((enso / jet_mod.RONI_FILE).read_text(encoding="utf-8")),
        enso_source=read(enso / "source.json"),
    )


def source_files(inputs: EnsoSnowInputs, raw_dir: Path) -> list[tuple[dict, Path]]:
    """(source record, path) of the two extracts and the RONI, for the build's source registry (the jet stream layer
    registers the same RONI record; a duplicate is fine)."""
    out = [(inputs.model_source["source"], raw_dir / DIR / MODEL_SOURCE),
           (inputs.enso_source["source"], raw_dir / jet_mod.ENSO_DIR / "source.json")]
    if inputs.station_source:
        out.append((inputs.station_source["source"], raw_dir / DIR / STATION_SOURCE))
    return out


def _range(seasons: Sequence[str]) -> str:
    return f"{seasons[0]} to {seasons[-1]}" if len(seasons) > 1 else seasons[0]


def compile_enso_snow(inputs: EnsoSnowInputs, cfg: Any, enso_cfg: Any, resorts: Sequence[dict], header: dict,
                      current: Optional[dict] = None, jet_layers: Optional[Sequence[str]] = None) -> dict:
    """The enso-snow.json document. ``resorts`` are resort dicts (id, facility_type, lat, lon, elevation);
    ``current`` is jetstream.json's latest reading; ``jet_layers`` the jet stream layer ids a row may link to."""
    first = jet_mod.season_start(cfg.first_season)
    model_seasons = [s for s in inputs.model["seasons"] if jet_mod.season_start(s) >= first]
    cells = {k: v[len(inputs.model["seasons"]) - len(model_seasons):] for k, v in inputs.model["cells"].items()}
    st_seasons_all = inputs.stations.get("seasons", [])
    keep = [i for i, s in enumerate(st_seasons_all) if jet_mod.season_start(s) >= first]
    st_seasons = [st_seasons_all[i] for i in keep]
    stations = {sid: {**st, "series": {el: [vals[i] for i in keep] for el, vals in st["series"].items()}}
                for sid, st in inputs.stations.get("stations", {}).items()}
    all_seasons = sorted(set(model_seasons) | set(st_seasons), key=jet_mod.season_start)
    classes = jet_mod.classify_seasons(inputs.roni_rows, all_seasons, enso_cfg)
    groups = season_groups(classes, cfg)
    enso_ref = {"source_id": inputs.enso_source["source"]["id"], "as_of": inputs.enso_source["source"]["accessed_date"],
                "confidence": "published"}
    model_ref = {"source_id": inputs.model_source["source"]["id"], "as_of": inputs.model["as_of"]}
    station_ref = ({"source_id": inputs.station_source["source"]["id"], "as_of": inputs.stations["as_of"]}
                   if inputs.station_source else None)
    out_resorts: dict[str, dict] = {}
    for r in resorts:
        if r.get("facility_type") != "ski_area" or r.get("lat") is None or r.get("lon") is None:
            continue
        st = pick_station(r, stations, st_seasons, cfg) if station_ref else None
        if st is not None:
            series, ref = st.pop("series"), station_ref
            rec = {"basis": "station", "station": st}
        else:
            m = model_series(r, cells, model_seasons, cfg)
            if m is None:
                continue
            series, ref = m["series"], model_ref
            rec = {"basis": "model", "cell": m["cell"]}
        used = [s for s in all_seasons if series.get(s) is not None and any(s in g for g in groups.values())]
        if not used:
            continue
        rec.update({
            "winters": len(used),
            "season_range": _range(used),
            "rows": resort_rows({s: series.get(s) for s in used}, groups, cfg),
            "inputs": [ref["source_id"], enso_ref["source_id"]],
            "source_id": ref["source_id"],
            "as_of": ref["as_of"],
            "confidence": "estimated",
        })
        out_resorts[r["id"]] = rec
    layer_ids = set(jet_layers or [])
    return {
        **header,
        "season_label": "November to April",
        "season_range": _range(all_seasons),
        "row_fields": ROW_FIELDS,
        "groups": [{"id": g.id, "label": g.label, "jet": g.jet if g.jet in layer_ids else None,
                    "winters": groups[g.id]} for g in cfg.groups],
        "labels": dict(cfg.signal.labels),
        "percentiles": list(cfg.percentiles),
        "sources": {"enso": enso_ref,
                    "model": {**model_ref, "confidence": "published"},
                    **({"station": {**station_ref, "confidence": "published"}} if station_ref else {})},
        "current": {**current, "group": current_group(current, cfg)} if current else None,
        "basis_labels": dict(cfg.basis_labels),
        "method": cfg.method,
        "resorts": dict(sorted(out_resorts.items())),
    }


def current_group(current: Optional[dict], cfg: Any) -> Optional[str]:
    """The group of enso_snow.groups that holds the latest RONI reading's phase and strength, or None."""
    if not current or not current.get("phase"):
        return None
    for g in cfg.groups:
        if g.phase == current["phase"] and (g.phase == "neutral" or g.strengths is None or current.get("strength") in g.strengths):
            return g.id
    return None


def basis_counts(data: dict) -> dict[str, int]:
    out: dict[str, int] = {}
    for rec in data["resorts"].values():
        out[rec["basis"]] = out.get(rec["basis"], 0) + 1
    return out


def write(out_dir: Path, data: dict, write_json) -> None:
    write_json(out_dir / OUT_NAME, data, compact=True)
