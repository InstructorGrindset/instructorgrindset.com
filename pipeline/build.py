"""Compile data/raw + config into data/build (docs/map/ARCHITECTURE.md).

    python pipeline/build.py [--fetch] [--no-report] [--no-routes]
    python -m pipeline.build ...

Outputs: resorts.json, resorts.geojson, clusters.geojson, states.json, definitions.json,
sources.json, events.json and events-summary.json (pipeline/events.py), snowkite.json (pipeline/snowkite.py), freestyle.json and freestyle-search.json (pipeline/freestyle.py), us-states.geojson (when missing, via scripts/build-states.mjs),
and the Tier A review document docs/map/tier-a-draft.md.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

if __package__ in (None, ""):  # executed as a script: python pipeline/build.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "pipeline"

from pydantic import ValidationError  # noqa: E402

from pipeline import heat as heat_mod  # noqa: E402
from pipeline import openskimap  # noqa: E402
from pipeline.climate import noaa_normals  # noqa: E402
from pipeline.climate import snotel_stations  # noqa: E402
from pipeline import terrain as terrain_mod  # noqa: E402
from pipeline import lifts as lifts_mod  # noqa: E402
from pipeline import rent as rent_mod  # noqa: E402
from pipeline import rent_median as rent_median_mod  # noqa: E402
from pipeline import rent_zillow as zillow_mod  # noqa: E402
from pipeline import heat_lucrativeness as heat_luc_mod  # noqa: E402
from pipeline.rent_used import rent_used  # noqa: E402
from pipeline import runs as runs_mod  # noqa: E402
from pipeline.career import CareerData, build_career, load_career_data  # noqa: E402
from pipeline.editorial import load_editorial, render_review, resort_editorial  # noqa: E402
from pipeline.facts import load_facts, merge_facts  # noqa: E402
from pipeline.trailmaps_official import as_output as official_trailmap_output, load_official_trailmaps  # noqa: E402
from pipeline import jobs as jobs_mod  # noqa: E402
from pipeline.webcams import as_output as webcams_output, load_webcams  # noqa: E402
from pipeline import passes as passes_mod  # noqa: E402
from pipeline import events as events_mod  # noqa: E402
from pipeline import jetstream as jet_mod  # noqa: E402
from pipeline import ensosnow as ensosnow_mod  # noqa: E402
from pipeline import snowkite as snowkite_mod  # noqa: E402
from pipeline import freestyle as freestyle_mod  # noqa: E402
from pipeline.housing import assemble_detail, housing_summary, load_housing  # noqa: E402
from pipeline import housing_search as housing_search_mod  # noqa: E402
from pipeline import reports as reports_mod  # noqa: E402
from pipeline import staleness as staleness_mod  # noqa: E402
from pipeline.routing import RoutingClient  # noqa: E402
from pipeline.transit import current_extracts as current_transit  # noqa: E402
from pipeline.transit import load_extracts as load_transit  # noqa: E402
from pipeline.clusters import ClusterAssignmentError, ClusterInfo, Member, assign_clusters, build_clusters  # noqa: E402
from pipeline.config import Config, load_config  # noqa: E402
from pipeline.names import slugify  # noqa: E402
from pipeline.schemas import Cluster, DetailFile, Resort, Source, State, TrailmapFile, TransitExtract  # noqa: E402
from pipeline.schemas.raw import TierABatch, TierARecord  # noqa: E402
from pipeline.sources import SourceConflictError, SourceRegistry  # noqa: E402
from pipeline.states import STATE_NAMES, build_states, build_us_states_geojson  # noqa: E402
from pipeline.tier_a import (  # noqa: E402
    BuildError, RawInputs, load_raw, match_openskimap, ownership_cross_check, ownership_source_age_check,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_VERSION = 1


@dataclass
class BuildResult:
    out_dir: Path
    resorts: list[Resort]
    clusters: list[Cluster]
    states: list[State]
    source_count: int
    warnings: list[str] = field(default_factory=list)
    inputs: Optional[RawInputs] = None

    @property
    def tier_a_count(self) -> int:
        return sum(1 for r in self.resorts if r.tier == "A")


def generated_at() -> str:
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    now = dt.datetime.fromtimestamp(int(epoch), dt.timezone.utc) if epoch else dt.datetime.now(dt.timezone.utc)
    return now.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _write_json(path: Path, data: Any, compact: bool = False) -> None:
    """Write ``data``; leave the file untouched when only ``generated_at`` would change."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and isinstance(data, dict):
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = None
        if isinstance(old, dict) and {**old, "generated_at": None} == {**data, "generated_at": None}:
            return
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":")) if compact else json.dumps(
        data, ensure_ascii=False, indent=2)
    path.write_text(text + "\n", encoding="utf-8")


def _sourced(value: Any, source_id: str, as_of: dt.date, note: str) -> dict:
    return {"value": value, "source_id": source_id, "as_of": as_of.isoformat(), "confidence": "estimated", "note": note}


LIFTS_NOTE = "lifts mapped in OpenStreetMap (OpenSkiMap)"
VERTICAL_NOTE = "highest minus lowest mapped lift or downhill run elevation (OpenSkiMap)"
BASE_NOTE = "lowest mapped lift or downhill run elevation (OpenSkiMap)"
SUMMIT_NOTE = "highest mapped lift or downhill run elevation (OpenSkiMap)"


def _osm_fill(d: dict, area: openskimap.SkiArea, as_of: dt.date) -> None:
    """Fill null size and elevation fields from one OpenSkiMap area (confidence estimated)."""
    size, elev = d.setdefault("size", {}), d.setdefault("elevation", {})
    for block, key, value, note in (
        (size, "lifts", area.lift_count, LIFTS_NOTE),
        (size, "vertical_ft", area.vertical_ft, VERTICAL_NOTE),
        (elev, "base_ft", area.base_ft, BASE_NOTE),
        (elev, "summit_ft", area.summit_ft, SUMMIT_NOTE),
    ):
        # zero mapped lifts or zero vertical says nothing; an elevation of 0 ft is still a value
        if block.get(key) is None and value is not None and (value or block is elev):
            block[key] = _sourced(value, openskimap.SOURCE_ID, as_of, note)


def _tier_a_draft(batch: TierABatch, rec: TierARecord, matches: list[openskimap.SkiArea],
                  osm_as_of: Optional[dt.date]) -> dict:
    d = rec.model_dump(mode="json")
    d.pop("cluster_hint")
    # Owner decision 2026-10-13: the professionalism rating is off the public site. operator_scale stays in
    # data/raw/tier_a as an internal note and never reaches data/build.
    d.pop("operator_scale", None)
    d.pop("openskimap_names")
    if len(matches) == 1 and osm_as_of is not None:
        _osm_fill(d, matches[0], osm_as_of)
    status = batch.status_of(rec)
    d.update(tier="A", tier_a_status=status, approval=d["approval"] if status == "approved" else None,
             career=None, editorial=None)
    return d


def _tier_b_draft(area: openskimap.SkiArea, rid: str, as_of: dt.date) -> dict:
    d: dict[str, Any] = {
        "id": rid, "name": area.name, "tier": "B", "facility_type": "ski_area", "tier_a_criteria": [],
        "tier_a_status": None, "approval": None,
        "owner": None, "lat": round(area.lat, 5), "lon": round(area.lon, 5),
        "location_source_id": openskimap.SOURCE_ID, "state": area.state,
        "size": {"acres": None, "vertical_ft": None, "lifts": None, "ski_school_staff_est": None},
        "elevation": {"base_ft": None, "summit_ft": None}, "snow": None, "access": None,
        "career": None, "editorial": None,
    }
    _osm_fill(d, area, as_of)
    return d


def _merge_climate_sources(path: Path, registry: SourceRegistry, errors: list[str], rel=str) -> None:
    """Add the climate ETL's sources (data/build/climate/sources.json) to the registry."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        errors.append(f"{rel(path)}: unreadable ({e})")
        return
    for i, raw in enumerate(data.get("sources") or []):
        try:
            registry.add(Source.model_validate(raw), rel(path))
        except ValidationError as e:
            for m in e.errors():
                errors.append(f"{rel(path)}: sources[{i}].{'.'.join(map(str, m['loc']))}: {m['msg']}")
        except ValueError as e:
            errors.append(f"{rel(path)}: {e}")


def _unique_id(base: str, state: str, taken: set[str]) -> str:
    base = base or "ski-area"
    for cand in (base, f"{base}-{state.lower()}"):
        if cand not in taken:
            return cand
    i = 2
    while f"{base}-{state.lower()}-{i}" in taken:
        i += 1
    return f"{base}-{state.lower()}-{i}"


def _load_openskimap(raw_dir: Path, fetch: bool, warnings: list[str], rel=str, *,
                     filter_kw: Optional[dict] = None, state_shapes_path: Optional[Path] = None,
                     ) -> Optional[openskimap.Extract]:
    """Refresh the committed US extract from the cached full download when the download is newer
    (or the same download with changed filter rules), then load it."""
    osm_dir = raw_dir / "openskimap"
    full = osm_dir / openskimap.FULL_NAME
    extract_path = osm_dir / openskimap.US_NAME
    kw = dict(filter_kw or {})
    if state_shapes_path is not None and state_shapes_path.exists():
        kw["state_shapes"] = openskimap.load_state_shapes(state_shapes_path)
    fetched_today = False
    if fetch:
        try:
            print(f"fetching {openskimap.URL} ...")
            openskimap.fetch(full)
            fetched_today = True
        except Exception as e:  # network failures must not stop a Tier A build
            warnings.append(f"OpenSkiMap download failed ({type(e).__name__}: {e}); using the cached data if any")
    if fetched_today or openskimap.extract_needs_refresh(full, extract_path, **kw):
        n = openskimap.write_us_extract(full, extract_path, dt.date.today() if fetched_today else None, **kw)
        print(f"filtered {rel(full)} -> {rel(extract_path)}: {n} US operating downhill areas")
    elif full.exists():
        print(f"kept {rel(extract_path)}: it is as new as or newer than {rel(full)}")
    if not extract_path.exists():
        warnings.append(
            f"no OpenSkiMap extract at {rel(extract_path)}; building Tier A only (no Tier B resorts). "
            f"Run `python pipeline/build.py --fetch` with network access to add them."
        )
        return None
    return openskimap.load_us_extract(extract_path)


def build(
    repo_root: Path = REPO_ROOT,
    *,
    raw_dir: Optional[Path] = None,
    config_dir: Optional[Path] = None,
    out_dir: Optional[Path] = None,
    report_path: Optional[Path] = None,
    fetch: bool = False,
    write_report: bool = True,
    states_geojson: bool = True,
) -> BuildResult:
    raw_dir = raw_dir or repo_root / "data" / "raw"

    def rel(p: Path) -> str:
        return str(p.relative_to(repo_root)) if p.is_relative_to(repo_root) else str(p)

    out_dir = out_dir or repo_root / "data" / "build"
    report_path = report_path or repo_root / "docs" / "map" / "tier-a-draft.md"
    cfg: Config = load_config(config_dir or repo_root / "config")
    warnings: list[str] = []
    errors: list[str] = []

    registry = SourceRegistry()
    inputs = load_raw(raw_dir, registry, repo_root)
    if not inputs.batches:
        warnings.append(f"no Tier A research files in {rel(raw_dir / 'tier_a')}; no Tier A resorts in this build")
    if not inputs.ownership:
        warnings.append(f"no ownership files in {rel(raw_dir / 'ownership')}")

    own_errors, own_warnings = ownership_cross_check(inputs, cfg.definitions.ownership.missing_tier_a_record)
    errors += own_errors
    warnings += own_warnings
    # One build cycle: a Vail Resorts or Alterra portfolio source older than this fails the build (ROADMAP item 17).
    errors += ownership_source_age_check(inputs, registry, build_date(), cfg.definitions.ownership.max_source_age_days, rel)

    us_states_path = out_dir / "us-states.geojson"
    if states_geojson and not us_states_path.exists() and not build_us_states_geojson(repo_root, us_states_path):
        warnings.append("us-states.geojson is missing and node or node_modules is unavailable; run `npm install && npm run build:states`")
    extract = _load_openskimap(raw_dir, fetch, warnings, rel, filter_kw=cfg.definitions.openskimap.filter_kwargs(),
                               state_shapes_path=us_states_path if us_states_path.exists() else repo_root / "data" / "build" / "us-states.geojson")
    areas = extract.areas if extract else []
    if extract:
        _add_source(registry, extract.source, "data/raw/openskimap", errors)

    climate_sources = out_dir / "climate" / "sources.json"
    if climate_sources.exists():
        _merge_climate_sources(climate_sources, registry, errors, rel)
    noaa = _load_noaa_normals(raw_dir, cfg, registry, errors, warnings, rel)
    snotel_snow = _load_snotel_snowfall(raw_dir, cfg, registry, errors, warnings, rel) if noaa else None
    dems = _load_terrain(raw_dir, cfg, registry, errors, warnings, rel) if noaa else None

    records = inputs.records
    match = match_openskimap([r for _, r in records], areas, cfg.definitions.matching)
    for rid, names in sorted(match.missing_names.items()):
        warnings.append(f"Tier A resort '{rid}': openskimap_names not found nearby: {', '.join(names)}")
    for rid, extra in sorted(match.runners_up.items()):
        warnings.append(
            f"Tier A resort '{rid}' took its best OpenSkiMap area only; also close: "
            f"{', '.join(a.name for a in extra)}. List them in openskimap_names if the record covers them."
        )

    drafts: list[dict] = []
    members: list[Member] = []
    taken: set[str] = set()
    for batch, rec in records:
        drafts.append(_tier_a_draft(batch, rec, match.by_tier_a.get(rec.id, []),
                                    extract.fetched_date if extract else None))
        members.append(Member(rec.id, rec.state, rec.lat, rec.lon, "A", rec.cluster_hint))
        taken.add(rec.id)
    unknown_state = 0
    for area in sorted(match.unmatched, key=lambda a: (a.state, a.name.lower(), a.osm_id)):
        if area.state not in STATE_NAMES:
            unknown_state += 1
            continue
        rid = _unique_id(slugify(area.name), area.state, taken)
        taken.add(rid)
        drafts.append(_tier_b_draft(area, rid, extract.fetched_date))
        members.append(Member(rid, area.state, area.lat, area.lon, "B"))
    if unknown_state:
        warnings.append(f"skipped {unknown_state} OpenSkiMap areas with an unknown state code")

    try:
        assignment = assign_clusters(members, cfg.clusters, STATE_NAMES)
    except ClusterAssignmentError as e:
        errors += str(e).splitlines()
        assignment = {}

    vocab = cfg.definitions.career.vocab.model_dump()
    career_data, career_errors = load_career_data(raw_dir, registry, vocab, rel)
    errors += career_errors
    known_ids = {d["id"] for d in drafts}
    for rid in sorted((set(career_data.pay) | set(career_data.inputs)) - known_ids):
        errors.append(f"data/raw/pay or data/raw/career: resort_id '{rid}' matches no resort in this build")
    for d in drafts:
        for key, block, vk in (("profile_tags", "clients", "client_profiles"),
                               ("enthusiast_types", "fit", "enthusiast_types"),
                               ("professional_types", "fit", "professional_types")):
            unknown = [t for t in (d.get(block) or {}).get(key) or [] if t not in vocab[vk]]
            if unknown:
                errors.append(f"resort '{d['id']}': {block}.{key} tags {unknown} are not in config career.vocab.{vk}")

    facts, facts_errors = load_facts(raw_dir, registry, known_ids, rel)
    errors += facts_errors
    for d in drafts:
        if d["id"] in facts:
            merge_facts(d, facts[d["id"]], cfg.definitions.display.priority)
    official_maps, official_errors = load_official_trailmaps(raw_dir, registry, known_ids, rel,
                                                             cfg.definitions.trailmap.official_image_domains)
    errors += official_errors
    for d in drafts:
        d["official_trailmap"] = official_trailmap_output(official_maps.get(d["id"]))
    webcams, webcam_errors = load_webcams(raw_dir, registry, known_ids, rel)
    errors += webcam_errors
    jobs_cfg = cfg.definitions.jobs
    jobs_data, jobs_errors = jobs_mod.load_jobs(raw_dir, registry, known_ids,
                                                {k: set(v) for k, v in jobs_cfg.ats_domains.items()}, rel,
                                                set(jobs_cfg.blocked_domains))
    errors += jobs_errors
    passes_cfg = cfg.definitions.passes
    pass_data, pass_errors, pass_warnings = passes_mod.load_passes(
        raw_dir, registry, known_ids, passes_cfg.season, passes_cfg.domain_sets(), set(passes_cfg.supplemental_domains), rel,
        passes_cfg.fallback_previous_season)
    errors += pass_errors
    warnings += pass_warnings
    for d in drafts:
        d["webcams"] = webcams_output(webcams.get(d["id"]), cfg.definitions.webcams.max_named_cams)
        d["jobs"] = jobs_mod.resort_jobs(jobs_data, d["id"], jobs_cfg.hiring_windows.max_months)
        d["passes"] = passes_mod.as_output(pass_data.get(d["id"]))
    cluster_ids = {c.id for c in cfg.clusters.clusters} | set(assignment.values())
    editorial, editorial_errors = load_editorial(raw_dir, registry, known_ids, cluster_ids, rel)
    errors += editorial_errors
    # Housing loads after editorial, so a site may cite a place source declared in data/raw/editorial.
    housing, housing_errors = load_housing(raw_dir, registry, known_ids, rel)
    errors += housing_errors
    for rid in sorted(set(housing) & {d["id"] for d in drafts if d["tier"] != "A"}):
        warnings.append(f"housing sites at Tier B resort '{rid}' are not shown: detail maps are Tier A only")
    hs_cfg = cfg.definitions.housing_search
    search_data, search_errors = housing_search_mod.load_housing_search(
        raw_dir, registry, known_ids, cluster_ids, hs_cfg.furnished_finder_domains, rel)
    errors += search_errors
    agg = _report_aggregates(raw_dir, cfg, known_ids, housing, registry, errors, warnings, rel)
    for rid, rows in agg.pay.items():
        career_data.pay.setdefault(rid, []).extend(rows)
    site_keys = {(rid, s.id) for rid, ss in housing.items() for s in ss}
    for rid, sid in sorted(set(agg.housing) - site_keys):
        warnings.append(f"housing report aggregate for '{sid}' at '{rid}' matches no housing site of that resort; not shown")
    # Median rent figures across sources (owner decision 2026-10-14), the first lucrativeness rent step.
    median_rents, median_errors = rent_median_mod.load_median_rent(raw_dir, registry, known_ids, rel)
    errors += median_errors
    # Events and competitions (ROADMAP item 22): their sources join the registry, so source links work in the panel.
    events_cfg = cfg.definitions.events
    places = {d["id"]: events_mod.ResortPlace(d["name"], d["state"], d["lat"], d["lon"], d["location_source_id"])
              for d in drafts}
    events_data = events_mod.EventsData()
    if events_cfg is not None:
        events_data, events_errors, events_warnings = events_mod.load_events(raw_dir, registry, places, events_cfg, rel)
        errors += events_errors
        warnings += events_warnings
    resort_events = events_mod.resort_events(events_data, events_cfg) if events_cfg is not None else {}
    # Snowkite layer (docs/map/SNOWKITE.md): zones and their sources; its events come from the events above.
    kite_cfg = cfg.definitions.snowkite
    kite_data = snowkite_mod.SnowkiteData()
    if kite_cfg is not None:
        kite_data, kite_errors, kite_warnings = snowkite_mod.load_snowkite(raw_dir, registry, events_data, places, kite_cfg, rel)
        errors += kite_errors
        warnings += kite_warnings
    # Freestyle layer (docs/map/FREESTYLE.md): terrain parks, off snow venues and clubs; their sources join the registry.
    park_cfg = cfg.definitions.freestyle
    park_data = freestyle_mod.FreestyleData()
    if park_cfg is not None:
        park_data, park_errors, park_warnings = freestyle_mod.load_freestyle(raw_dir, registry, places, park_cfg, rel)
        errors += park_errors
        warnings += park_warnings
    resort_parks = freestyle_mod.resort_freestyle(park_data)
    # Jet stream layer (docs/map/JETSTREAM.md): ERA5 season winds and the NOAA CPC RONI join the registry.
    jet_cfg = cfg.definitions.jetstream
    jet_inputs = jet_mod.load_inputs(raw_dir) if jet_cfg is not None else None
    if jet_cfg is not None and jet_inputs is None:
        warnings.append("jet stream inputs missing (data/raw/climate/era5_jet, data/raw/climate/enso); jetstream.json not rebuilt")
    if jet_inputs is not None:
        warnings += jet_mod.check_extract(jet_inputs.extract, jet_cfg)
        _add_source(registry, jet_inputs.era5_source["source"], rel(raw_dir / jet_mod.ERA5_DIR / "source.json"), errors)
        _add_source(registry, jet_inputs.enso_source["source"], rel(raw_dir / jet_mod.ENSO_DIR / "source.json"), errors)
    # El Niño and La Niña snow block (docs/map/ENSO_SNOW.md): station and ERA5 winter series join the registry.
    snow_cfg = cfg.definitions.enso_snow
    snow_inputs = ensosnow_mod.load_inputs(raw_dir) if snow_cfg is not None and jet_cfg is not None else None
    for src, path in (ensosnow_mod.source_files(snow_inputs, raw_dir) if snow_inputs is not None else []):
        _add_source(registry, src, rel(path), errors)

    if errors:
        raise BuildError(errors)

    p5 = _prepare_phase5(raw_dir, cfg, registry, match, records, warnings, rel, fetch=fetch, errors=errors)
    if errors:
        raise BuildError(errors)

    climate_dir = out_dir / "climate"
    ctx = registry.context()
    today = build_date()
    header = {"version": OUTPUT_VERSION, "generated_at": generated_at()}
    details: dict[str, dict] = {}
    trailmaps: dict[str, dict] = {}
    resorts: list[Resort] = []
    for d in drafts:
        d["cluster_id"] = assignment[d["id"]]
        d["climate_available"] = (climate_dir / f"{d['id']}.json").is_file()
        sites = housing.get(d["id"], [])
        baseline = p5.baselines.get(d["id"])
        site_reported = {s.id: reports_mod.reported_rent(agg.housing[(d["id"], s.id)])
                         for s in sites if (d["id"], s.id) in agg.housing}
        area_reported = reports_mod.reported_rent(agg.rent.get(d["id"]))
        rent_block = _rent_block(d["id"], cfg, median_rents, p5, baseline, sites, site_reported, area_reported, today,
                                 warnings)
        d["editorial"] = resort_editorial(editorial.reviewed("resort").get(d["id"]))
        d["housing_search"] = housing_search_mod.resort_housing_search(search_data, d["id"], d["cluster_id"], registry,
                                                                       hs_cfg.max_tools)
        _attach_career(d, career_data, cfg, today, warnings, rent_block)
        d["detail_available"], d["housing_summary"], d["trailmap_available"] = False, None, False
        d["events"] = resort_events.get(d["id"])
        d["freestyle"] = resort_parks.get(d["id"])
        if d["tier"] == "A":
            lift_fc = lifts_mod.lifts_for(p5.lift_features, p5.area_ids.get(d["id"], []))
            tm = runs_mod.trailmap(d["id"], p5.run_features, p5.area_ids.get(d["id"], []), lift_fc, header)
            if tm is not None:
                trailmaps[d["id"]] = tm
                d["trailmap_available"] = True
            if lift_fc["features"] or sites:
                details[d["id"]] = assemble_detail(d, sites, lift_fc, baseline, p5.transit, p5.router,
                                                   cfg.definitions, header, site_reported, area_reported)
                d["detail_available"] = True
                d["housing_summary"] = housing_summary(sites, details[d["id"]]["transit"] is not None, site_reported)
        d["sources"] = sorted(_refs(d))
        try:
            resorts.append(Resort.model_validate(d, context=ctx))
        except ValidationError as e:
            for m in e.errors():
                errors.append(f"resort '{d['id']}': {'.'.join(map(str, m['loc'])) or '(record)'}: {m['msg']}")
    resorts.sort(key=lambda r: r.id)

    infos: list[ClusterInfo] = build_clusters(members, assignment, cfg.clusters, STATE_NAMES) if members else []
    tier_by_id = {r.id: r.tier for r in resorts}
    clusters: list[Cluster] = []
    reviewed_clusters = editorial.reviewed("cluster")
    for info in infos:
        ced = reviewed_clusters.get(info.id)
        try:
            clusters.append(Cluster.model_validate({
                "id": info.id, "name": info.name, "states": info.states, "polygon": info.polygon,
                "resort_ids": info.resort_ids,
                "tier_a_count": sum(1 for rid in info.resort_ids if tier_by_id.get(rid) == "A"),
                "overview_md": ced.overview_md if ced else None,
                "alexandre_take_md": ced.alexandre_take_md if ced else None,
                "sources": sorted(set(info.sources) | set(ced.source_ids if ced else [])),
            }, context=ctx))
        except ValidationError as e:
            for m in e.errors():
                errors.append(f"cluster '{info.id}': {'.'.join(map(str, m['loc']))}: {m['msg']}")
    empty = [c.id for c in cfg.clusters.clusters if c.id not in set(assignment.values())]
    if empty:
        warnings.append(f"{len(empty)} configured clusters have no member resorts yet and are not emitted: {', '.join(empty)}")

    states = [State.model_validate(s) for s in build_states((r.id, r.state, r.cluster_id) for r in resorts)]
    if p5.router is not None and p5.router.source() is not None:
        _add_source(registry, p5.router.source(), "data/raw/routing", errors)
    elif details and any(dd["housing"] for dd in details.values()):
        warnings.append("no routing cache: drive commutes and isochrones are empty; run `python -m pipeline.routing run`")
    detail_ctx = registry.context()
    for rid, dd in details.items():
        try:
            DetailFile.model_validate(dd, context=detail_ctx)
        except ValidationError as e:
            for m in e.errors():
                errors.append(f"detail '{rid}': {'.'.join(map(str, m['loc']))}: {m['msg']}")
    for rid, tm in trailmaps.items():
        try:
            TrailmapFile.model_validate(tm, context=detail_ctx)
        except ValidationError as e:
            for m in e.errors()[:5]:
                errors.append(f"trailmap '{rid}': {'.'.join(map(str, m['loc']))}: {m['msg']}")
    postings = jobs_mod.check_postings(out_dir / jobs_mod.OUT_SUBDIR / jobs_mod.POSTINGS_NAME, jobs_data, errors, warnings, rel)
    if errors:
        raise BuildError(errors)

    # ------------------------------------------------------------- write
    resort_dicts = [r.model_dump(mode="json") for r in resorts]
    _write_json(out_dir / "resorts.json", {**header, "resorts": resort_dicts})
    display = cfg.definitions.display

    def num(s: Optional[dict]) -> Any:
        return s["value"] if s else None

    _write_json(out_dir / "resorts.geojson", {
        "type": "FeatureCollection", **header,
        "features": [{
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
            "properties": {
                "id": r["id"], "name": r["name"], "tier": r["tier"], "facility_type": r["facility_type"],
                "cluster_id": r["cluster_id"],
                "state": r["state"], "acres": num(r["size"]["acres"]), "vertical_ft": num(r["size"]["vertical_ft"]),
                "lifts": num(r["size"]["lifts"]), "size_rank": display.size_rank(num(r["size"]["acres"])),
                # map recolor modes (number | null)
                "season_length_days": num(r["season"]["length_days"]),
                "snowfall_annual_in": snowfall_annual(r, climate_dir)[0],
                "snowfall_annual_source": snowfall_annual(r, climate_dir)[1],
                "access_rating": (r.get("access") or {}).get("rating"),
                "lucrativeness_mid": (r["career"] or {}).get("lucrativeness", {}).get("mid"),
            },
        } for r in resort_dicts],
    }, compact=True)
    _write_json(out_dir / "clusters.geojson", {
        "type": "FeatureCollection", **header,
        "features": [{
            "type": "Feature",
            "geometry": c.polygon.model_dump(),
            "properties": {
                "id": c.id, "name": c.name, "states": c.states, "resort_ids": c.resort_ids,
                "tier_a_count": c.tier_a_count, "overview_md": c.overview_md,
                "alexandre_take_md": c.alexandre_take_md, "sources": c.sources,
            },
        } for c in clusters],
    }, compact=True)
    _write_json(out_dir / "definitions.json", {**header, **display_definitions(cfg)})
    for sub, files in (("detail", details), ("trailmap", trailmaps)):
        sub_dir = out_dir / sub
        for rid, dd in files.items():
            _write_json(sub_dir / f"{rid}.json", dd, compact=True)
        if sub_dir.is_dir():
            for old_file in sub_dir.glob("*.json"):
                if old_file.stem not in files:
                    old_file.unlink()
    _write_json(out_dir / jobs_mod.OUT_SUBDIR / jobs_mod.EMPLOYERS_NAME, jobs_mod.employers_output(jobs_data, header))
    if postings is None:  # the jobs feed (pipeline/jobs_feed.py, daily in GitHub Actions) fills it
        _write_json(out_dir / jobs_mod.OUT_SUBDIR / jobs_mod.POSTINGS_NAME, jobs_mod.empty_postings(header, cfg.definitions.jobs))
    _write_json(out_dir / "states.json", {**header, "states": [s.model_dump(mode="json") for s in states]})
    _write_json(out_dir / "sources.json", {**header, "sources": [s.model_dump(mode="json") for s in registry.sorted()]})
    _write_heat(out_dir, repo_root, noaa, resort_dicts, cfg, header, warnings, snotel_snow, dems)
    if events_cfg is not None:
        events_mod.write(out_dir, events_mod.compile_events(events_data, places, events_cfg, header), _write_json)
    if kite_cfg is not None:
        kite_events = events_mod.compile_events(events_data, places, events_cfg, header) if events_cfg is not None else None
        snowkite_mod.write(out_dir, snowkite_mod.compile_snowkite(kite_data, kite_cfg, kite_events, header), _write_json)
        snowkite_mod.write_ideal(out_dir, kite_data, kite_cfg, header, _write_json)   # ideal zones (ROADMAP item 25)
    if park_cfg is not None:
        park_events = events_mod.compile_events(events_data, places, events_cfg, header) if events_cfg is not None else None
        freestyle_mod.write(out_dir, freestyle_mod.compile_freestyle(park_data, park_cfg, places, park_events, header), _write_json)
    if jet_inputs is not None:
        shapes_path = out_dir / "us-states.geojson"
        if not shapes_path.is_file():
            shapes_path = repo_root / "data" / "build" / "us-states.geojson"
        shapes = json.loads(shapes_path.read_text(encoding="utf-8"))
        jet_states = {f["properties"]["code"]: {"name": f["properties"]["name"], "geometry": f["geometry"]}
                      for f in shapes.get("features", [])}
        # Mountains only: indoor slopes and training centers do not count as places a storm track serves.
        jet_resorts = [{"id": d["id"], "state": d["state"], "lat": d["lat"], "lon": d["lon"]} for d in resort_dicts
                       if d.get("facility_type") == "ski_area"
                       and not _placeholder_location(d.get("location_source_id") or "", registry)]
        jet_data = jet_mod.compile_jetstream(jet_inputs, jet_cfg, jet_states, jet_resorts, header)
        warnings += jet_mod.band_warnings(jet_data, jet_cfg)
        jet_mod.write(out_dir, jet_data, _write_json)
    if snow_inputs is not None:
        snow_resorts = [d for d in resort_dicts if not _placeholder_location(d.get("location_source_id") or "", registry)]
        snow_jet = jet_data if jet_inputs is not None else {"current": None, "layers": []}
        ensosnow_mod.write(out_dir, ensosnow_mod.compile_enso_snow(snow_inputs, snow_cfg, jet_cfg.enso, snow_resorts, header,
                           snow_jet["current"], [x["id"] for x in snow_jet["layers"]]), _write_json)


    result = BuildResult(out_dir, resorts, clusters, states, len(registry), warnings, inputs)
    if write_report:
        from pipeline.tier_a_report import write_report as _write_report
        _write_report(report_path, result, registry, cfg)
        # Phase 6 gate: named clusters only; other-<state> fallbacks are state buckets without overviews
        fallback = cfg.clusters.membership.fallback_id_prefix + "-"
        tier_a_clusters = {c.id: c.name for c in clusters if c.tier_a_count and not c.id.startswith(fallback)}
        names = {("resort", r.id): r.name for r in resorts} | {("cluster", c.id): c.name for c in clusters}
        names |= {("cluster", c.id): c.name for c in cfg.clusters.clusters if ("cluster", c.id) not in names}
        (report_path.parent / "editorial-review.md").write_text(
            render_review(editorial, registry, tier_a_clusters, names), encoding="utf-8")
        staleness_mod.write_report(out_dir, report_path.parent / "staleness.md", cfg.definitions.staleness.max_age_months,
                                   today)
    return result


def _load_noaa_normals(raw_dir: Path, cfg: Config, registry: SourceRegistry, errors: list[str], warnings: list[str],
                       rel=str) -> Optional[tuple[list, dict]]:
    """Usable NOAA normals stations (heat.snowfall flags) and the source record; registers the source."""
    d = raw_dir / "climate" / "noaa_normals"
    if not (d / noaa_normals.EXTRACT_NAME).is_file():
        warnings.append(f"no NOAA normals extract in {rel(d)}; snowfall heat rasters not rebuilt "
                        "(python -m pipeline.climate.noaa_normals fetch)")
        return None
    try:
        stations, meta = noaa_normals.load_extract(d)
    except (OSError, ValueError, KeyError) as e:
        errors.append(f"{rel(d)}: unreadable NOAA normals extract ({e})")
        return None
    _add_source(registry, meta.get("source") or {}, rel(d / noaa_normals.SOURCE_NAME), errors)
    snow = cfg.definitions.heat.snowfall
    usable = noaa_normals.filter_usable(stations, snow.accept_completeness, snow.accept_measurement_flags)
    if not usable:
        warnings.append(f"{rel(d)}: no usable NOAA normals stations; snowfall heat rasters not rebuilt")
        return None
    return usable, meta


def _load_snotel_snowfall(raw_dir: Path, cfg: Config, registry: SourceRegistry, errors: list[str],
                          warnings: list[str], rel=str) -> Optional[tuple[list, dict]]:
    """Usable NRCS SNOTEL station snowfall (heat.snowfall.snotel) and its source record; registers the source."""
    d = raw_dir / "climate" / "snotel_snowfall"
    snow = cfg.definitions.heat.snowfall
    if snow.snotel is None:
        return None
    if not (d / snotel_stations.EXTRACT_NAME).is_file():
        warnings.append(f"no SNOTEL snowfall extract in {rel(d)}; snowfall heat map uses NOAA stations only "
                        "(python -m pipeline.climate.snotel_stations fetch, then extract)")
        return None
    try:
        rows, meta = snotel_stations.load_extract(d)
    except (OSError, ValueError, KeyError) as e:
        errors.append(f"{rel(d)}: unreadable SNOTEL snowfall extract ({e})")
        return None
    src = meta.get("source") or {}
    if not src.get("id"):
        errors.append(f"{rel(d / snotel_stations.SOURCE_NAME)}: SNOTEL snowfall extract has no source record")
        return None
    _add_source(registry, src, rel(d / snotel_stations.SOURCE_NAME), errors)
    usable = snotel_stations.usable(rows, snow.snotel.min_complete_years)
    if not usable:
        warnings.append(f"{rel(d)}: no usable SNOTEL stations; snowfall heat map uses NOAA stations only")
        return None
    return usable, meta


def _load_terrain(raw_dir: Path, cfg: Config, registry: SourceRegistry, errors: list[str], warnings: list[str],
                  rel=str) -> Optional[tuple[dict, dict]]:
    """Terrain grids per heat region (pipeline/terrain.py) and their source record; registers the source."""
    if cfg.definitions.heat.snowfall.elevation is None:
        return None
    d = raw_dir / "terrain"
    if not (d / terrain_mod.SOURCE_NAME).is_file():
        warnings.append(f"no terrain extract in {rel(d)}; snowfall heat map is plain station interpolation "
                        "(python -m pipeline.terrain fetch)")
        return None
    try:
        dems, meta = terrain_mod.load(d)
    except (OSError, ValueError, KeyError) as e:
        errors.append(f"{rel(d)}: unreadable terrain extract ({e})")
        return None
    _add_source(registry, meta.get("source") or {}, rel(d / terrain_mod.SOURCE_NAME), errors)
    return dems, meta


def _write_heat(out_dir: Path, repo_root: Path, noaa: Optional[tuple[list, dict]], resort_dicts: list[dict],
                cfg: Config, header: dict, warnings: list[str], snotel_snow: Optional[tuple[list, dict]] = None,
                dems: Optional[tuple[dict, dict]] = None) -> None:
    """data/build/heat/: snowfall rasters and isolines (NOAA and SNOTEL stations, following the terrain, plus
    resort pockets), season length rasters (sourced resort values), and their sidecars."""
    outlines_path = out_dir / "us-states.geojson"
    if not outlines_path.is_file():
        outlines_path = repo_root / "data" / "build" / "us-states.geojson"
    if not outlines_path.is_file():
        warnings.append("us-states.geojson is missing; heat rasters not rebuilt")
        return
    outlines = json.loads(outlines_path.read_text(encoding="utf-8"))
    if noaa:
        stations, meta = noaa
        src = meta["source"]
        mountain, mountain_src = [], None
        if snotel_snow:
            rows, smeta = snotel_snow
            mountain = [heat_mod.Point(r.lon, r.lat, r.annual_snowfall_in, r.elevation_ft * 0.3048) for r in rows]
            mountain_src = {**smeta["source"], "water_years": smeta.get("water_years")}
        heat_mod.write_snowfall(
            out_dir,
            stations=[heat_mod.Point(s.lon, s.lat, s.ann_snow_in, s.elevation_m) for s in stations],
            pockets=heat_mod.resort_pockets(resort_dicts),
            outlines=outlines,
            heat=cfg.definitions.heat, source=src, generated_at=header["generated_at"], as_of=str(src["accessed_date"]),
            mountain_stations=mountain, mountain_source=mountain_src,
            dems=dems[0] if dems else None, terrain_source=dems[1]["source"] if dems else None)
    if heat_mod.write_season(out_dir, resorts=resort_dicts, outlines=outlines, heat=cfg.definitions.heat,
                             generated_at=header["generated_at"]) is None:
        warnings.append("no resort has a sourced season length; season heat rasters not written")
    # Lucrativeness turns on by itself once a resort has pay: its rasters follow the computed mids.
    if heat_luc_mod.write_lucrativeness(out_dir, resorts=resort_dicts, outlines=outlines, heat=cfg.definitions.heat,
                                        generated_at=header["generated_at"]) is None:
        warnings.append("no resort has a computed lucrativeness (pay); lucrativeness heat rasters not written")


def display_definitions(cfg: Config) -> dict:
    """The subset of config/definitions.yaml the UI needs (definitions.json)."""
    d = cfg.definitions
    heat = d.heat.model_dump(mode="json")
    return {
        "heat": {k: heat[k] for k in ("ramp", "neutral", "regions", "field", "modes", "season")},
        "snow": {"powder_day_in": d.snow.powder_day_in, "banner_day_in": d.snow.banner_day_in},
        "density": {"dry_max_pct": d.density.dry_max_pct, "moist_min_pct": d.density.moist_min_pct},
        "display": {"priority": list(d.display.priority)},
        "reports": {"aggregation_min": d.reports.aggregation_min},
        "staleness": {"max_age_months": d.staleness.max_age_months},
        "submissions": {"endpoint": d.submissions.endpoint},
        **({"events": {"season": {"label": d.events.season.label, "start": d.events.season.start.isoformat(),
                                  "end": d.events.season.end.isoformat()},
                       "resort_panel_max": d.events.resort_panel_max}} if d.events is not None else {}),
    }


def build_date() -> dt.date:
    """The reference date for staleness: SOURCE_DATE_EPOCH when set, else today (UTC)."""
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    now = dt.datetime.fromtimestamp(int(epoch), dt.timezone.utc) if epoch else dt.datetime.now(dt.timezone.utc)
    return now.date()


def annual_snowfall_in(path: Path) -> Optional[float]:
    """Sum of monthly snowfall_in in a climate file over months whose snowfall_source is set;
    null when no such month has a value."""
    try:
        months = json.loads(path.read_text(encoding="utf-8")).get("months") or []
    except (OSError, ValueError, AttributeError):
        return None
    vals = [m["snowfall_in"] for m in months if isinstance(m, dict) and m.get("snowfall_source") is not None
            and isinstance(m.get("snowfall_in"), (int, float))]
    return round(sum(vals), 1) if vals else None


def snowfall_annual(resort: dict, climate_dir: Path) -> tuple[Optional[float], Optional[str]]:
    """(inches, "published" | "climate" | None): the resort's published annual average, else the climate sum."""
    published = ((resort.get("snow") or {}).get("annual_avg_in") or {}).get("value")
    if published is not None:
        return published, "published"
    if resort.get("climate_available"):
        total = annual_snowfall_in(climate_dir / f"{resort['id']}.json")
        if total is not None:
            return total, "climate"
    return None, None


def _rent_block(rid: str, cfg: Config, median_rents: "rent_median_mod.MedianRentData", p5: "Phase5",
                baseline: Optional[dict], sites: list, site_reported: dict, area_reported: Optional[dict],
                today: dt.date, warnings: list[str]) -> Optional[dict]:
    """The rent lucrativeness uses (pipeline/rent_used.py): ``rent.lucrativeness_rent`` in order, by default the
    median of the sourced median rent figures, then Zillow ZORI, then ACS median, then HUD FMR one bedroom."""
    rd = cfg.definitions.rent
    median, ignored = rent_median_mod.median_rent_for(rid, median_rents, today, rd.median)
    if ignored:
        warnings.append(f"median rent '{rid}': {ignored} figure(s) older than {rd.median.max_age_months} months ignored")
    block = rent_used(rd.lucrativeness_rent, median=median, zori=p5.zori.get(rid), baseline=baseline,
                      preference=rd.baseline_preference, sites=sites, site_reported=site_reported,
                      area_reported=area_reported, today=today, max_age_months=cfg.definitions.staleness.max_age_months)
    if block and block.get("stale"):
        warnings.append(f"rent for '{rid}' ({block['basis']}, as of {block['as_of']}) is older than "
                        f"{cfg.definitions.staleness.max_age_months} months; shown with Needs update")
    return block


def _attach_career(d: dict, data: CareerData, cfg: Config, today: dt.date, warnings: list[str],
                   rent_block: Optional[dict] = None) -> None:
    """Set d["career"] and merge career tags into clients and fit."""
    inputs = data.inputs.get(d["id"])
    if inputs is not None:
        clients = d.setdefault("clients", {})
        fit = d.setdefault("fit", {})
        for block, key, tags in ((clients, "profile_tags", inputs.client_profile_tags),
                                 (fit, "enthusiast_types", inputs.enthusiast_types),
                                 (fit, "professional_types", inputs.professional_types)):
            merged = list(block.get(key) or [])
            merged += [t for t in tags if t not in merged]
            block[key] = merged
    season_len = ((d.get("season") or {}).get("length_days") or {}).get("value")
    # rent_block (the first rent.lucrativeness_rent step with a value) is echoed for the Housing section only;
    # lucrativeness no longer subtracts rent (owner decision 2026-10-14).
    career, w = build_career(data.pay.get(d["id"], []), inputs, season_len, cfg.definitions, today, rent=rent_block)
    warnings.extend(w)
    d["career"] = career


def _report_aggregates(raw_dir: Path, cfg: Config, known_ids: set[str], housing: dict, registry: SourceRegistry,
                       errors: list[str], warnings: list[str], rel=str) -> "reports_mod.Aggregates":
    """Committed aggregates.json merged with aggregates of this checkout's moderated reports.

    The build never writes aggregates.json (``python -m pipeline.reports aggregate`` does), and a local
    subset of moderated reports never removes a committed group.
    """
    store = reports_mod.ReportStore(raw_dir / "reports")
    agg_path = store.root / "aggregates.json"
    pending, queue_errors = store.pending()
    warnings.extend(f"report queue: {e}" for e in queue_errors)
    if pending:
        warnings.append(f"{len(pending)} reports wait for moderation: python -m pipeline.reports list")
    committed = None
    if agg_path.exists():
        try:
            committed = json.loads(agg_path.read_text(encoding="utf-8"))
        except ValueError as e:
            errors.append(f"{rel(agg_path)}: not valid JSON ({e})")
    local = None
    if store.moderated.is_dir():
        decided, mod_errors = store.decided()
        errors.extend(f"{rel(store.moderated)}: {e}" for e in mod_errors)
        approved = [r for r in decided if r.status == "approved"]
        for r in approved:
            where = f"{rel(store.moderated)}/{r.id}.yaml"
            if r.resort_id not in known_ids:
                errors.append(f"{where}: resort_id '{r.resort_id}' matches no resort in this build")
            elif r.kind == "housing" and r.housing_site_id not in {s.id for s in housing.get(r.resort_id, [])}:
                errors.append(f"{where}: housing site '{r.housing_site_id}' is not a housing site of '{r.resort_id}'")
        if not mod_errors:
            local = reports_mod.aggregate(approved, cfg.definitions.reports.aggregation_min, generated_at())
            if committed and reports_mod.merge_aggregates(committed, local) != committed:
                warnings.append("moderated reports change the aggregates; run `python -m pipeline.reports aggregate` "
                                "to update the committed aggregates.json")
    try:
        agg = reports_mod.load_aggregates(reports_mod.merge_aggregates(committed, local),
                                          cfg.definitions.reports.aggregation_min)
    except ValidationError as e:
        errors.append(f"{rel(agg_path)}: {e.errors()[0]['msg']}")
        return reports_mod.Aggregates()
    if agg.dropped:
        warnings.append(f"{agg.dropped} report aggregates have fewer than {cfg.definitions.reports.aggregation_min} "
                        "reports and are not shown")
    if agg.source is not None:
        _add_source(registry, agg.source, rel(agg_path), errors)
    return agg


def _add_source(registry: SourceRegistry, src: Any, origin: str, errors: list[str]) -> None:
    """Register a Source (or raw dict), turning conflicts and invalid sources into build errors."""
    try:
        registry.add(src if isinstance(src, Source) else Source.model_validate(src), origin)
    except ValidationError as e:
        errors.append(f"{origin}: invalid source: {'; '.join(m['msg'] for m in e.errors())}")
    except SourceConflictError as e:
        errors.append(f"{origin}: {e}")


def _placeholder_location(source_id: str, registry: SourceRegistry) -> bool:
    """True when a record's location source says its point is a placeholder (MetroSlopes sits at SFO until it opens)."""
    if source_id not in registry:
        return False
    src = registry.get(source_id)
    return "placeholder" in f"{src.note or ''} {src.title}".lower()


@dataclass
class Phase5:
    lift_features: list = field(default_factory=list)
    run_features: list = field(default_factory=list)
    area_ids: dict = field(default_factory=dict)
    baselines: dict = field(default_factory=dict)
    zori: dict = field(default_factory=dict)   # resort id -> Zillow ZORI rent block (rent_zillow.zori_rent)
    transit: list = field(default_factory=list)
    router: Optional[RoutingClient] = None


def _prepare_phase5(raw_dir: Path, cfg: Config, registry: SourceRegistry, match, records, warnings: list[str],
                    rel=str, fetch: bool = False, errors: Optional[list[str]] = None) -> Phase5:
    """Lifts, rent baselines, transit extracts and the cached router. Each skips cleanly without input."""
    errors = errors if errors is not None else []
    p5 = Phase5()
    p5.area_ids = {rid: sorted(a.osm_id for a in areas) for rid, areas in match.by_tier_a.items() if areas}
    osm_dir = raw_dir / "openskimap"
    full, extract = osm_dir / lifts_mod.FULL_NAME, osm_dir / lifts_mod.EXTRACT_NAME
    if fetch:
        try:
            print(f"fetching {lifts_mod.URL} ...")
            lifts_mod.fetch(full)
        except Exception as e:  # noqa: BLE001 - keep building with what is cached
            warnings.append(f"OpenSkiMap lifts download failed ({type(e).__name__}: {e})")
    n = lifts_mod.refresh_extract(full, extract, [i for ids in p5.area_ids.values() for i in ids])
    if n is not None:
        print(f"filtered {rel(full)} -> {rel(extract)}: {n} lifts at Tier A resorts")
    fetched, p5.lift_features = lifts_mod.load_extract(extract)
    if fetched and p5.lift_features:
        _add_source(registry, lifts_mod.source(fetched), rel(extract), errors)
    elif not extract.exists():
        warnings.append(f"no lifts extract at {rel(extract)}; run `python pipeline/build.py --fetch` to add lifts")

    full, extract = osm_dir / runs_mod.FULL_NAME, osm_dir / runs_mod.EXTRACT_NAME
    if fetch:
        try:
            print(f"fetching {runs_mod.URL} ...")
            runs_mod.fetch(full)
        except Exception as e:  # noqa: BLE001 - keep building with what is cached
            warnings.append(f"OpenSkiMap runs download failed ({type(e).__name__}: {e})")
    n = runs_mod.refresh_extract(full, extract, [i for ids in p5.area_ids.values() for i in ids],
                                 cfg.definitions.trailmap.simplify_tolerance_m)
    if n is not None:
        print(f"filtered {rel(full)} -> {rel(extract)}: {n} runs at Tier A resorts")
    fetched, p5.run_features = runs_mod.load_extract(extract)
    if fetched and p5.run_features:
        _add_source(registry, runs_mod.source(fetched), rel(extract), errors)
    elif not extract.exists():
        warnings.append(f"no runs extract at {rel(extract)}; run `python pipeline/build.py --fetch` to add trail maps")

    rent_dir = raw_dir / "rent"
    zdir = rent_dir / zillow_mod.ZILLOW_DIR.name
    rd = cfg.definitions.rent
    has_baseline = rent_dir.is_dir() and (any(rent_dir.glob("hud_fmr_*.csv")) or any(
        p.is_file() and p.suffix == ".json" for sub in ("hud_fmr", "acs") for p in (rent_dir / sub).glob("*")))
    zori_files = zillow_mod.find_inputs(zdir).files if zdir.is_dir() else {}
    extract_path = zdir / zillow_mod.EXTRACT_NAME
    # Rent by place (ZORI, ACS, HUD) needs a real base point: a placeholder location (its source says so) gets none.
    placed = [rec for _, rec in records if not _placeholder_location(rec.location_source_id, registry)]
    county_of: dict[str, Any] = {}
    if has_baseline or zori_files or extract_path.is_file():
        counties = rent_mod.load_counties(raw_dir / "geo" / "us-counties.geojson")
        for rec in placed:
            county = rent_mod.county_for(rec.lat, rec.lon, counties)
            if county is not None:
                county_of[rec.id] = county
    if has_baseline:
        for rec in placed:
            county = county_of.get(rec.id)
            if county is None:
                continue
            baseline, sources = rent_mod.baseline_for(county, rent_dir, rd.acs_year, rd.acs_dataset)
            if baseline:
                for src in sources:
                    _add_source(registry, src, rel(rent_dir), errors)
                p5.baselines[rec.id] = baseline
    else:
        warnings.append(f"no rent baseline cache in {rel(rent_dir)}; run `python -m pipeline.rent fetch` (HUD needs HUD_API_TOKEN)")
    # Zillow ZORI: full CSVs (downloaded or placed by hand) refresh the committed extract; the build reads the extract.
    if zori_files:
        targets = zillow_mod.Targets({c.fips: (c.name, c.state) for c in county_of.values()},
                                     [(rec.lat, rec.lon) for rec in placed], rd.zori.zip_radius_km)
        try:
            n, notes = zillow_mod.refresh_extract(zdir, targets, rd.zori.trailing_months)
            print(f"filtered Zillow ZORI files in {rel(zdir)} -> {rel(extract_path)}: {n} regions")
            warnings.extend(f"Zillow ZORI: {note}" for note in notes)
        except (zillow_mod.ZoriFormatError, OSError, UnicodeDecodeError) as e:
            errors.append(f"{rel(zdir)}: {e}")
    extract = zillow_mod.load_extract(extract_path)
    if extract is None:
        warnings.append(f"no Zillow ZORI extract at {rel(extract_path)}; run `python -m pipeline.rent_zillow fetch` or "
                        "place the ZORI CSVs by hand (data/raw/rent/README.md)")
    else:
        for rec in placed:
            county = county_of.get(rec.id)
            m = zillow_mod.match_resort(rec.lat, rec.lon, county.fips if county else None, extract,
                                        rd.zori.zip_radius_km, rd.zori.match_levels)
            block = zillow_mod.zori_rent(m, rd.zori.value) if m else None
            if block:
                p5.zori[rec.id] = block
        src = zillow_mod.source(extract)
        if p5.zori and src is not None:
            _add_source(registry, src, rel(extract_path), errors)

    extracts = load_transit(raw_dir / "transit")
    for ex in extracts:
        origin = rel(raw_dir / "transit" / f"{ex.get('agency')}.json")
        _add_source(registry, ex.get("source") or {}, origin, errors)
        try:
            TransitExtract.model_validate(ex)
        except ValidationError as e:
            errors.extend(f"{origin}: {'.'.join(map(str, m['loc'])) or '(record)'}: {m['msg']}" for m in e.errors())
    # Feeds that are no longer current (ARCHITECTURE.md, transit) are dropped with a warning.
    p5.transit, stale = current_transit(extracts, build_date(), cfg.definitions)
    warnings.extend(stale)
    if not extracts:
        warnings.append(f"no transit extracts in {rel(raw_dir / 'transit')}; see data/raw/transit/README.md")

    cache = raw_dir / "routing"
    p5.router = RoutingClient(cfg.definitions.routing, cache_dir=cache, offline=True)
    return p5


def _refs(d: dict) -> set[str]:
    """Every source_id referenced by a resort draft dict (mirrors schemas.referenced_source_ids)."""
    found = {d["location_source_id"]}

    def walk(o: Any) -> None:
        if isinstance(o, dict):
            for key in ("source_id", "image_source_id"):  # image_source_id: the official trail map file
                if isinstance(o.get(key), str):
                    found.add(o[key])
            if isinstance(o.get("source_ids"), list):
                found.update(x for x in o["source_ids"] if isinstance(x, str))
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    for key in ("tier_a_criteria", "owner", "size", "elevation", "snow", "access", "official_trailmap", "webcams", "jobs",
                "passes", "season", "terrain", "career", "editorial", "housing_search", "events"):
        walk(d.get(key))
    return found


def run_routes(repo_root: Path) -> Optional[int]:
    try:
        from pipeline.routes import generate_routes
    except ImportError as e:
        print(f"skipping deep link routes: pipeline/routes.py is not available ({e})")
        return None
    n = generate_routes(repo_root)
    print(f"generated {n} deep link route stubs")
    return n


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fetch", action="store_true", help="download the OpenSkiMap ski areas file first")
    ap.add_argument("--no-report", action="store_true", help="skip docs/map/tier-a-draft.md")
    ap.add_argument("--no-routes", action="store_true", help="skip pipeline/routes.py deep link stubs")
    args = ap.parse_args(argv)
    try:
        result = build(REPO_ROOT, fetch=args.fetch, write_report=not args.no_report)
    except BuildError as e:
        print(f"BUILD FAILED: {len(e.errors)} validation error(s)", file=sys.stderr)
        for msg in e.errors:
            print(f"  - {msg}", file=sys.stderr)
        return 1
    for w in result.warnings:
        print(f"WARNING: {w}")
    tier_b = len(result.resorts) - result.tier_a_count
    print(
        f"built {len(result.resorts)} resorts ({result.tier_a_count} Tier A, {tier_b} Tier B), "
        f"{len(result.clusters)} clusters, {len(result.states)} states, {result.source_count} sources "
        f"-> {result.out_dir.relative_to(REPO_ROOT) if result.out_dir.is_relative_to(REPO_ROOT) else result.out_dir}"
    )
    if not args.no_routes:
        try:
            run_routes(REPO_ROOT)
        except Exception as e:  # routes are the frontend's; report, but data outputs are already written
            print(f"ERROR: route generation failed: {type(e).__name__}: {e}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
