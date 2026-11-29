"""Ideal snowkite zones (ROADMAP item 25): data/raw/snowkite/terrain/groups_<region>.json -> data/build/snowkite_ideal.json.

Contract: docs/map/SNOWKITE.md "Ideal zones (phase 25)". pipeline/snowkite_terrain.py computes the zones from wind,
snow, terrain and access data and ranks them in three lists (flat ice, flat land, freeride). This module only reads
its files. Every value is a model estimate: the build file carries ``confidence: estimated``, the date and the sources
of the terrain files, and the map says so on every block.

* Every ``groups_*.json`` is validated (pipeline/schemas/snowkite.py ``GroupsFile``). A key the build reads and a
  file does not give is an error; a key the build does not read is ignored, so a later run may add fields.
* A zone is kept when one of its lists ranks it in a tier of config ``snowkite.ideal.tiers`` (outstanding, good).
* Kept fields are the ones the panel shows. Coordinates are rounded to 4 decimals.
* Link rule: an ideal zone whose point lies inside an established zone's outline, or within
  ``snowkite.ideal.match_km`` of its point, gains ``established_zone_id``; the established zone gains
  ``ideal_zone_ids`` in snowkite.json (pipeline/snowkite.py writes them).
* One file up to ``snowkite.ideal.split_over_kb``; above it one file for each tier (``snowkite_ideal.json`` for the
  first tier, ``snowkite_ideal_<tier>.json`` for the next), so the map fetches the wider tier only when asked.

No groups file is nothing: no ideal build file, and a stale one is removed.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from pydantic import ValidationError

from .config import SnowkiteDefs
from .events import _km
from .schemas.snowkite import GroupsFile, IdealZoneIn
from .sources import SourceRegistry
from .states import STATE_NAMES

GROUPS_DIR = "terrain"                 # under data/raw/snowkite
GROUPS_GLOB = "groups_*.json"
OUT_NAME = "snowkite_ideal.json"
# The text the terrain model writes for a month whose wind is too light to size a kite; the build file says "light".
LIGHT_WIND = "light wind: largest kites"
LIGHT = "light"
KITE_TEXT_MAX_CHARS = 60


@dataclass
class IdealData:
    zones: list[dict] = field(default_factory=list)          # kept zones as the build file holds them, best first
    tier_of: dict[str, str] = field(default_factory=dict)    # zone id -> its best tier (the file it goes to)
    months: list[int] = field(default_factory=list)
    as_of: Optional[str] = None
    source_ids: list[str] = field(default_factory=list)
    ranked: dict[str, int] = field(default_factory=dict)     # list id -> zones ranked in the whole country
    tiered: dict[str, dict[str, int]] = field(default_factory=dict)   # list id -> tier id -> zones before the regional cut
    links: dict[str, list[str]] = field(default_factory=dict)         # established zone id -> ideal zone ids
    files: int = 0
    read: int = 0                                            # zones read, before the tier filter


def out_name(defs: SnowkiteDefs, tier_id: Optional[str] = None) -> str:
    """The build file of a tier: the first tier (and the single file) is snowkite_ideal.json."""
    first = defs.ideal.tiers[0].id
    return OUT_NAME if tier_id in (None, first) else OUT_NAME.replace(".json", f"_{tier_id}.json")


def unit_name(unit: str, kind: Optional[str]) -> str:
    """A park unit's name in plain words: "Denali NP & PRES" of type "National Park and Preserve" reads "Denali
    National Park and Preserve". The trailing capital letter codes give way to the type; a name without them stays."""
    words = unit.split()
    kept = list(words)
    while kept and re.fullmatch(r"[A-Z]{1,4}|&", kept[-1]):
        kept.pop()
    if not kind or not kept or len(kept) == len(words):
        return " ".join(words)
    return f"{' '.join(kept)} {kind}"


def point_in_ring(lon: float, lat: float, ring: list) -> bool:
    """Ray casting; a ring is a list of [lon, lat], open or closed."""
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _num(v: float, digits: int = 1) -> float | int:
    r = round(v, digits)
    return int(r) if r == int(r) else r


def _kite(values: list, where: str, errors: list[str]) -> Any:
    """Kite sizes by month: [smallest, largest] in square metres, "light" for wind too light to size, null for a
    month with no estimate. One "light" stands for a row where every month with an estimate is light."""
    out: list[Any] = []
    for v in values:
        if v is None:
            out.append(None)
        elif isinstance(v, str):
            if v == LIGHT_WIND:
                out.append(LIGHT)
            elif len(v) > KITE_TEXT_MAX_CHARS:
                errors.append(f"{where}: kite size text is {len(v)} characters; keep it to {KITE_TEXT_MAX_CHARS}")
                out.append(None)
            else:
                out.append(v)
        else:
            out.append([_num(v[0]), _num(v[1])])
    known = [v for v in out if v is not None]
    return LIGHT if known and all(v == LIGHT for v in known) else out


def zone_dict(z: IdealZoneIn, months: list[int], where: str, errors: list[str]) -> dict:
    """One zone as the build file holds it: the fields the panel shows."""
    out: dict[str, Any] = {"id": z.id, "name": z.name, "state": z.state, "lat": round(z.lat, 4), "lon": round(z.lon, 4)}
    out["lists"] = {name: {"score": _num(e.score), "rank": e.rank, **({"tier": e.tier} if e.tier else {})}
                    for name, e in z.lists.items()}
    s = z.score
    out["score"] = {"wind": _num(s.wind), "surface": _num(s.surface), "terrain": _num(s.terrain), "access": _num(s.access),
                    "season": _num(s.season)}
    if s.freeride_terrain is not None and "freeride" in z.lists:
        out["score"]["face"] = _num(s.freeride_terrain)
    out["acres"] = round(z.acres)
    if round(z.expanse_acres) != round(z.acres):
        out["expanse_acres"] = round(z.expanse_acres)
    if z.size:
        out["size"] = z.size
    out.update(surface=z.surface, band=z.band, classes=list(z.classes), elev_m=[round(v) for v in z.elev_m])
    if z.freeride_face is not None:
        f = z.freeride_face
        out["face"] = {"aspect": f.aspect, "relief_m": round(f.relief_m), "slope_deg": _num(f.slope_deg),
                       "upslope_share": round(f.upslope_share, 2)}
    out["season"] = list(z.season)
    if z.prevailing:
        out["prevailing"] = z.prevailing
    out["wind_basis"] = z.wind_basis
    if z.station is not None:
        out["station"] = {"name": z.station.name, "km": _num(z.station.km),
                          **({"stations": z.station.stations} if z.station.stations and z.station.stations > 1 else {})}
    n = len(months)
    series = {"wind.usable": z.wind.usable, "wind.from": z.wind.from_, "kite_m2.flat": z.kite_m2.flat}
    if z.kite_m2.on_slope is not None:
        series["kite_m2.on_slope"] = z.kite_m2.on_slope
    for key, values in series.items():
        if len(values) != n:
            errors.append(f"{where}: {key} has {len(values)} values for {n} months")
    out["wind"] = {"usable": [None if v is None else round(v, 2) for v in z.wind.usable]}
    # The direction by month is written only when some month differs from the prevailing direction.
    if any(d != z.prevailing for u, d in zip(z.wind.usable, z.wind.from_) if u is not None or d is not None):
        out["wind"]["from"] = list(z.wind.from_)
    out["kite"] = _kite(z.kite_m2.flat, where, errors)
    if z.kite_m2.on_slope is not None and z.freeride_face is not None:
        out["kite_face"] = _kite(z.kite_m2.on_slope, where, errors)
    a = z.access
    out["access"] = {"road_km": _num(a.road_km)}
    if a.airport and a.airport_km is not None:
        out["access"].update(airport=a.airport, airport_km=round(a.airport_km))
    if z.land_note is not None:
        out["land_note"] = {"unit": unit_name(z.land_note.unit, z.land_note.type), "relation": z.land_note.relation,
                            "km": round(z.land_note.km)}
    out["outline"] = [[round(lon, 4), round(lat, 4)] for lon, lat in z.outline]
    return out


def _check_zone(z: IdealZoneIn, months: list[int], defs: SnowkiteDefs, where: str) -> list[str]:
    from .snowkite import _in_region
    cfg = defs.ideal
    errors: list[str] = []
    if len(z.name) > defs.limits.name_max_chars:
        errors.append(f"{where}: name is {len(z.name)} characters; keep it to {defs.limits.name_max_chars}")
    if z.state not in STATE_NAMES:
        errors.append(f"{where}: state {z.state} is not a US state code")
        return errors
    box = "Alaska" if z.state == "AK" else "the lower 48 states"
    if not _in_region(defs, z.state, z.lat, z.lon):
        errors.append(f"{where}: point {z.lat}, {z.lon} is outside {box} (state {z.state}); check the signs and the order")
    if len(z.outline) > cfg.outline_max_points:
        errors.append(f"{where}: outline has {len(z.outline)} points; keep it to {cfg.outline_max_points}")
    if any(not _in_region(defs, z.state, lat, lon) for lon, lat in z.outline):
        errors.append(f"{where}: outline has a point outside {box} (state {z.state}); a point is [lon, lat]")
    known = {"lists": (list(z.lists), cfg.labels("lists")), "surface": ([z.surface], cfg.labels("surfaces")),
             "band": ([z.band], cfg.labels("bands")), "classes": (z.classes, cfg.labels("classes")),
             "size": ([z.size] if z.size else [], cfg.labels("sizes")), "wind_basis": ([z.wind_basis], cfg.labels("wind_basis"))}
    for key, (values, labels) in known.items():
        bad = [v for v in values if v not in labels]
        if bad:
            errors.append(f"{where}: {key} {bad} has no label in config snowkite.ideal (known: {', '.join(labels)})")
    if any(m not in months for m in z.season):
        errors.append(f"{where}: season {z.season} names a month outside the file's months {months}")
    if z.wind_basis == "station" and z.station is None:
        errors.append(f"{where}: wind_basis is station and no station is named")
    return errors


def link_established(zones: list[dict], established: list, outlines: dict[str, dict], match_km: float,
                     order: Optional[dict[str, tuple]] = None) -> dict[str, list[str]]:
    """Join ideal zones to established zones (zones gain ``established_zone_id``). An ideal zone joins the zone whose
    outline holds its point (the smallest outline when several do), else the nearest zone point within ``match_km``.
    Returns {established zone id: ideal zone ids}, each list in ``order`` (a sort key for an ideal zone id) then id."""
    links: dict[str, list[str]] = {}
    points = [(e.id, e.location.lat, e.location.lon) for e in established if e.location is not None]
    shapes = [(zid, o["rings"], o.get("acres") or 0) for zid, o in outlines.items()]
    for z in zones:
        lat, lon = z["lat"], z["lon"]
        inside = sorted((acres, zid) for zid, rings, acres in shapes if any(point_in_ring(lon, lat, r) for r in rings))
        if inside:
            match = inside[0][1]
        else:
            near = sorted((km, zid) for zid, elat, elon in points
                          if abs(elat - lat) <= 1.0 and (km := _km(lat, lon, elat, elon)) <= match_km)
            match = near[0][1] if near else None
        if match is not None:
            z["established_zone_id"] = match
            links.setdefault(match, []).append(z["id"])
    for ids in links.values():
        ids.sort(key=lambda i: ((order or {}).get(i, ()), i))
    return links


def load_ideal(folder: Path, registry: SourceRegistry, data, defs: SnowkiteDefs, rel=str) -> tuple[list[str], list[str]]:
    """Read data/raw/snowkite/terrain/groups_*.json into ``data.ideal`` (pipeline.snowkite.SnowkiteData) and join the
    zones to the established zones and outlines already in ``data``. No file is nothing. Returns (errors, warnings)."""
    from .snowkite import _register_terrain_sources
    cfg = defs.ideal
    tdir = folder / GROUPS_DIR
    files = sorted(p for p in tdir.glob(GROUPS_GLOB) if p.is_file()) if tdir.is_dir() else []
    if cfg is None or not files:
        return [], []
    errors: list[str] = []
    warnings: list[str] = []
    ideal = IdealData()
    tier_ids = [t.id for t in cfg.tiers]
    list_ids = [x.id for x in cfg.lists]
    parsed: list[tuple[str, GroupsFile]] = []
    for p in files:
        label = rel(p)
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except ValueError as e:
            errors.append(f"{label}: not valid JSON: {e}")
            continue
        if not isinstance(raw, dict):
            errors.append(f"{label}: expected an object at the top level")
            continue
        errors += _register_terrain_sources(folder, [s for s in raw.get("source_ids", []) if isinstance(s, str)], registry, rel)
        try:
            parsed.append((label, GroupsFile.model_validate(raw, context=registry.context())))
        except ValidationError as e:
            for m in e.errors():
                loc = list(m["loc"])
                where = label
                if len(loc) >= 2 and loc[0] == "groups" and isinstance(loc[1], int):
                    try:
                        where = f"{label} zone '{raw['groups'][loc[1]].get('id')}'"
                    except (KeyError, IndexError, AttributeError, TypeError):
                        pass
                    loc = loc[2:]
                errors.append(f"{where}: {'.'.join(map(str, loc)) or '(record)'}: {m['msg']}")
    ideal.files = len(parsed)
    if not parsed:
        return errors, warnings
    ideal.months = list(parsed[0][1].months)
    ideal.as_of = min(f.as_of for _, f in parsed).isoformat()   # the oldest file dates the whole build file
    seen: dict[str, str] = {}
    kept: list[tuple[tuple, dict]] = []
    for label, f in parsed:
        if list(f.months) != ideal.months:
            errors.append(f"{label}: months {f.months} differ from {ideal.months} in {parsed[0][0]}; every region uses the same months")
            continue
        for sid in f.source_ids:
            if sid not in ideal.source_ids:
                ideal.source_ids.append(sid)
        for name in list_ids:
            head = f.lists.get(name)
            if head is None:
                continue
            n = head.get("ranked")
            if isinstance(n, bool) or not isinstance(n, int) or n < 0:
                errors.append(f"{label}: lists.{name}.ranked is missing or no whole number")
                continue
            ideal.ranked[name] = ideal.ranked.get(name, 0) + n
            for t in tier_ids:
                if isinstance(head.get(t), int) and not isinstance(head.get(t), bool):
                    ideal.tiered.setdefault(name, {})[t] = ideal.tiered.get(name, {}).get(t, 0) + head[t]
        for name in f.lists:
            if name not in list_ids:
                errors.append(f"{label}: list '{name}' has no entry in config snowkite.ideal.lists")
        for z in f.groups:
            where = f"{label} zone '{z.id}'"
            ideal.read += 1
            if z.id in seen:
                errors.append(f"{where}: id also used in {seen[z.id]}; zone ids are unique across files")
                continue
            seen[z.id] = label
            tiers = [e.tier for e in z.lists.values() if e.tier in tier_ids]
            if not tiers:
                continue
            errs = _check_zone(z, ideal.months, defs, where)
            d = zone_dict(z, ideal.months, where, errs)
            errors += errs
            if errs:
                continue
            best = min(tier_ids.index(t) for t in tiers)
            ideal.tier_of[z.id] = tier_ids[best]
            top = max(e.score for e in z.lists.values() if e.tier == tier_ids[best])
            kept.append(((best, -top, z.id), d))
    for name, n in ideal.ranked.items():
        deepest = max((z["lists"][name]["rank"] for _, z in kept if name in z["lists"]), default=0)
        if deepest > n:
            errors.append(f"list {name}: a zone ranks {deepest} of {n} ranked zones; the file headers and the zones disagree")
    kept.sort(key=lambda t: t[0])
    ideal.zones = [d for _, d in kept]
    ideal.links = link_established(ideal.zones, data.zones, data.outlines, cfg.match_km, {d["id"]: k for k, d in kept})
    data.ideal = ideal
    return errors, warnings


def _counts(zones: list[dict], defs: SnowkiteDefs) -> dict[str, dict[str, int]]:
    """{list id: {tier id: zones of the list in that tier}} over the kept zones."""
    tier_ids = [t.id for t in defs.ideal.tiers]
    out = {x.id: {t: 0 for t in tier_ids} for x in defs.ideal.lists}
    for z in zones:
        for name, e in z["lists"].items():
            if e.get("tier") in tier_ids:
                out[name][e["tier"]] += 1
    return out


def _payload(ideal: IdealData, defs: SnowkiteDefs, header: dict, zones: list[dict], tier: Optional[str], files: dict[str, str]) -> dict:
    cfg = defs.ideal
    counts = _counts(ideal.zones, defs)
    return {
        **header,
        "as_of": ideal.as_of, "confidence": "estimated", "source_ids": list(ideal.source_ids),
        "tier": tier,                      # the tier whose zones this file holds; null: every kept tier
        "files": files,                    # tier id -> the file that holds the zones whose best tier it is
        "months": list(ideal.months),
        "weights": cfg.weights.model_dump(),
        "rider_kg": cfg.rider_kg,
        "match_km": cfg.match_km,
        "tiers": [{"id": t.id, "label": t.label} for t in cfg.tiers],
        "lists": [{"id": x.id, "label": x.label, "color": x.color, "shape": x.shape, "ranked": ideal.ranked.get(x.id, 0),
                   "counts": counts[x.id], **({"tiered": ideal.tiered[x.id]} if x.id in ideal.tiered else {})} for x in cfg.lists],
        "labels": {k: cfg.labels(k) for k in ("surfaces", "bands", "classes", "sizes", "wind_basis")},
        "mark": cfg.mark.model_dump(),
        "counts": {"zones": len(zones), "all_zones": len(ideal.zones),
                   "linked": sum(1 for z in ideal.zones if "established_zone_id" in z)},
        "zones": zones,
    }


def compile_ideal(data, defs: SnowkiteDefs, header: dict, split_over_kb: Optional[float] = None) -> dict[str, dict]:
    """{file name: payload} for data/build: one file, or one for each tier when the single file would be larger
    than ``split_over_kb`` (config ``snowkite.ideal.split_over_kb`` when not given). {} when there is no ideal data."""
    ideal: Optional[IdealData] = getattr(data, "ideal", None)
    if ideal is None or defs.ideal is None:
        return {}
    limit = defs.ideal.split_over_kb if split_over_kb is None else split_over_kb
    tier_ids = [t.id for t in defs.ideal.tiers]
    one = {t: out_name(defs) for t in tier_ids}
    single = _payload(ideal, defs, header, ideal.zones, None, one)
    size_kb = len(json.dumps(single, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) / 1000
    if size_kb <= limit or len(tier_ids) < 2:
        return {out_name(defs): single}
    names = {t: out_name(defs, t) for t in tier_ids}
    return {names[t]: _payload(ideal, defs, header, [z for z in ideal.zones if ideal.tier_of[z["id"]] == t], t, names)
            for t in tier_ids}


def summary(data, defs: SnowkiteDefs, files: dict[str, dict]) -> Optional[dict]:
    """The `ideal` block of snowkite.json: what the Snowkite box needs before any ideal file loads (the lists with
    their labels, marks and counts, the tiers and the file of each tier). None when there is no ideal build."""
    if not files:
        return None
    head = next(iter(files.values()))
    return {"as_of": head["as_of"], "confidence": head["confidence"], "files": head["files"], "tiers": head["tiers"],
            "lists": [{k: x[k] for k in ("id", "label", "color", "shape", "counts")} for x in head["lists"]],
            "mark": head["mark"], "counts": {"zones": head["counts"]["all_zones"], "linked": head["counts"]["linked"]}}


def write(out_dir: Path, files: dict[str, dict], defs: SnowkiteDefs, write_json) -> None:
    """Write the ideal files and remove the ones this build no longer makes (a tier file after a merge, every file
    when the terrain files are gone)."""
    for name, payload in files.items():
        write_json(out_dir / name, payload, compact=True)
    if defs.ideal is None:
        return
    for name in {out_name(defs, t.id) for t in defs.ideal.tiers} - set(files):
        (out_dir / name).unlink(missing_ok=True)


def source_ids(files: dict[str, dict]) -> set[str]:
    """Every source id the ideal files reference."""
    return {s for payload in files.values() for s in payload.get("source_ids", [])}
