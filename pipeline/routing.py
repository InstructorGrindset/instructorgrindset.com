"""Drive routing and isochrones (Valhalla, OSRM or OpenRouteService) with a response cache.

    python -m pipeline.routing run      # fetch drive routes housing -> base and base isochrones into the cache

The build reads only the cache (data/raw/routing/<provider>/<sha1>.json, committed), so it never calls a routing
server. A response is fetched once and kept: a later run asks the server only for what the cache lacks, or for an
answer older than ``routing.refresh_after_days``. Each cache
file is a compact extract of the response, with only what the build reads (route time, length and shape; isochrone
contour minutes and polygons, rounded to 5 decimals and simplified to ``routing.isochrone_simplify_m``).

The default server is the FOSSGIS Valhalla demo server. Its terms allow at most one request per second and ask
for a User-Agent that names the application, so ``run`` waits ``routing.min_interval_s`` between requests and
stops after a few failures in a row. .github/workflows/routing-cache.yml runs it on GitHub's runners and commits
the cache. Provider settings live in config/definitions.yaml ``routing``. APIs:

* Valhalla  POST {base}/route      {"locations": [{lat, lon}, {lat, lon}], "costing": "auto", "units": "miles"}
            -> trip.summary.time (s), trip.summary.length (mi), trip.legs[].shape (polyline, 6 decimals)
            POST {base}/isochrone  {"locations": [{lat, lon}], "costing": "auto", "contours": [{"time": m}], "polygons": true}
            -> GeoJSON FeatureCollection, properties.contour (minutes)
* OSRM      GET  {base}/route/v1/driving/{lon},{lat};{lon},{lat}?overview=full&geometries=geojson
            -> routes[0].duration (s), routes[0].distance (m), routes[0].geometry (LineString). No isochrones.
* ORS       POST {base}/v2/directions/driving-car/geojson {"coordinates": [[lon, lat], [lon, lat]]}
            -> features[0].properties.summary.duration (s) / distance (m), geometry
            POST {base}/v2/isochrones/driving-car {"locations": [[lon, lat]], "range": [seconds...]}
            -> features[].properties.value (s), geometry. Needs an API key (routing.api_key_env).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "pipeline"

from pipeline.config import RoutingDefs  # noqa: E402
from pipeline.schemas.common import Source  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = REPO_ROOT / "data" / "raw" / "routing"
M_PER_MI = 1609.344
# Names the application, as the FOSSGIS terms ask; never an email address or any personal detail.
USER_AGENT = "SnowsportsCareerMapResearch/1.0"
COORD_DECIMALS = 5          # about one meter
MAX_FAILURES_IN_A_ROW = 5   # `run` stops asking a server that keeps refusing
TITLES = {"valhalla": "Valhalla routing on OpenStreetMap data", "osrm": "OSRM routing on OpenStreetMap data",
          "ors": "openrouteservice routing on OpenStreetMap data"}

Http = Callable[[str, str, Optional[dict], dict, float], Any]  # (method, url, json body, headers, timeout) -> json


def decode_polyline(encoded: str, precision: int = 6) -> list[list[float]]:
    """Google encoded polyline (Valhalla uses 6 decimals) to [[lon, lat], ...]."""
    coords, index, lat, lon = [], 0, 0, 0
    factor = 10 ** precision
    while index < len(encoded):
        for which in (0, 1):
            shift = result = 0
            while True:
                b = ord(encoded[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if result & 1 else result >> 1
            if which == 0:
                lat += delta
            else:
                lon += delta
        coords.append([round(lon / factor, 6), round(lat / factor, 6)])
    return coords


# --------------------------------------------------------------- parsers
def parse_valhalla_route(resp: dict) -> dict:
    trip = resp["trip"]
    line: list[list[float]] = []
    for leg in trip.get("legs") or []:
        pts = decode_polyline(leg["shape"], 6)
        line += pts if not line else pts[1:]
    return {"minutes": round(trip["summary"]["time"] / 60, 1), "distance_mi": round(trip["summary"]["length"], 2),
            "geometry": {"type": "LineString", "coordinates": line}}


def parse_osrm_route(resp: dict) -> dict:
    if resp.get("code") not in (None, "Ok") or not resp.get("routes"):
        raise ValueError(f"OSRM returned {resp.get('code')}")
    r = resp["routes"][0]
    return {"minutes": round(r["duration"] / 60, 1), "distance_mi": round(r["distance"] / M_PER_MI, 2),
            "geometry": r["geometry"]}


def parse_ors_route(resp: dict) -> dict:
    f = resp["features"][0]
    s = f["properties"]["summary"]
    return {"minutes": round(s["duration"] / 60, 1), "distance_mi": round(s["distance"] / M_PER_MI, 2),
            "geometry": f["geometry"]}


def parse_valhalla_isochrone(resp: dict) -> list[dict]:
    out = [{"minutes": int(round(f["properties"]["contour"])), "geometry": f["geometry"]}
           for f in resp.get("features", []) if f.get("geometry", {}).get("type") in ("Polygon", "MultiPolygon")]
    return sorted(out, key=lambda i: i["minutes"])


def parse_ors_isochrone(resp: dict) -> list[dict]:
    out = [{"minutes": int(round(f["properties"]["value"] / 60)), "geometry": f["geometry"]}
           for f in resp.get("features", []) if f.get("geometry", {}).get("type") in ("Polygon", "MultiPolygon")]
    return sorted(out, key=lambda i: i["minutes"])


# --------------------------------------------------------------- compact
def _compact_area(geometry: dict, simplify_m: Optional[float]) -> Optional[dict]:
    from pipeline.runs import simplify_geometry

    if (geometry or {}).get("type") not in ("Polygon", "MultiPolygon"):
        return None
    return simplify_geometry(geometry, simplify_m or 0, COORD_DECIMALS)


def compact_route(provider: str, resp: dict) -> dict:
    """The part of a route response the build reads. Raises when the response holds no route, so a bad answer
    never enters the cache."""
    if provider == "valhalla":
        parse_valhalla_route(resp)
        trip = resp["trip"]
        return {"trip": {"summary": {"time": trip["summary"]["time"], "length": trip["summary"]["length"]},
                         "units": trip.get("units"), "legs": [{"shape": leg["shape"]} for leg in trip.get("legs") or []]}}
    if provider == "osrm":
        parse_osrm_route(resp)
        r = resp["routes"][0]
        return {"code": resp.get("code"), "routes": [{"duration": r["duration"], "distance": r["distance"],
                                                      "geometry": r["geometry"]}]}
    parse_ors_route(resp)
    f = resp["features"][0]
    s = f["properties"]["summary"]
    return {"features": [{"properties": {"summary": {"duration": s["duration"], "distance": s["distance"]}},
                          "geometry": f["geometry"]}]}


def compact_isochrone(provider: str, resp: dict, simplify_m: Optional[float] = None) -> dict:
    """The part of an isochrone response the build reads: one polygon feature per contour, coordinates rounded to
    COORD_DECIMALS and simplified to ``simplify_m`` meters (Douglas Peucker). Raises when no polygon remains."""
    key = "contour" if provider == "valhalla" else "value"
    feats = []
    for f in resp.get("features") or []:
        geom = _compact_area(f.get("geometry") or {}, simplify_m)
        if geom is not None and (f.get("properties") or {}).get(key) is not None:
            feats.append({"type": "Feature", "properties": {key: f["properties"][key]}, "geometry": geom})
    if not feats:
        raise ValueError("the isochrone response holds no polygon")
    return {"type": "FeatureCollection", "features": feats}


# ---------------------------------------------------------------- client
def _http(method: str, url: str, body: Optional[dict], headers: dict, timeout: float) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "User-Agent": USER_AGENT, "Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class RoutingClient:
    """Cached client. ``offline=True`` (the build) answers only from the cache. Online, requests to the server
    are spaced ``routing.min_interval_s`` apart and each answer is cached as a compact extract."""

    def __init__(self, defs: RoutingDefs, cache_dir: Path = CACHE_DIR, offline: bool = True, http: Http = _http,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        self.defs = defs
        self.cache = cache_dir / defs.provider
        self.offline = offline
        self.http = http
        self.sleep = sleep
        self.clock = clock
        self.fetched_dates: list[dt.date] = []
        self.last_fetched: Optional[dt.date] = None   # fetch date of the latest answer
        self.requests = 0                             # requests sent to the server by this client
        self._last_request: Optional[float] = None

    @property
    def source_id(self) -> str:
        return f"routing-{self.defs.provider}"

    def source(self) -> Optional[Source]:
        if not self.fetched_dates:
            return None
        return Source(id=self.source_id, url=self.defs.base_url, title=TITLES[self.defs.provider],
                      accessed_date=max(self.fetched_dates))

    def _headers(self) -> dict:
        key = os.environ.get(self.defs.api_key_env) if self.defs.api_key_env else None
        return {"Authorization": key} if key else {}

    def _throttle(self) -> None:
        """Wait until ``routing.min_interval_s`` has passed since the last request to the server."""
        gap = self.defs.min_interval_s
        if gap > 0 and self._last_request is not None:
            wait = gap - (self.clock() - self._last_request)
            if wait > 0:
                self.sleep(wait)
        self._last_request = self.clock()

    def _call(self, method: str, path: str, body: Optional[dict],
              compact: Callable[[Any], Any] = lambda r: r) -> Optional[Any]:
        """The cached answer, else (online) the server's answer, cached once ``compact`` has accepted and shrunk
        it. ``last_fetched`` then holds the answer's fetch date."""
        url = self.defs.base_url.rstrip("/") + path
        key = hashlib.sha1(json.dumps([method, url, body], sort_keys=True).encode()).hexdigest()
        cpath = self.cache / f"{key}.json"
        self.last_fetched = None
        if cpath.exists():
            cached = json.loads(cpath.read_text(encoding="utf-8"))
            fetched = dt.date.fromisoformat(cached["fetched_date"])
            max_age = self.defs.refresh_after_days
            if self.offline or not max_age or (dt.date.today() - fetched).days <= max_age:
                self.last_fetched = fetched
                self.fetched_dates.append(fetched)
                return cached["response"]
            # Online and older than routing.refresh_after_days: ask again; a failed request keeps the old answer.
        if self.offline:
            return None
        self._throttle()
        self.requests += 1
        resp = compact(self.http(method, url, body, self._headers(), self.defs.timeout_s))
        cpath.parent.mkdir(parents=True, exist_ok=True)
        today = dt.date.today()
        cpath.write_text(json.dumps({"fetched_date": today.isoformat(), "url": url, "request": body,
                                     "response": resp}, separators=(",", ":")) + "\n", encoding="utf-8")
        self.last_fetched = today
        self.fetched_dates.append(today)
        return resp

    def _dated(self, value: dict) -> dict:
        """A routed value is computed by the engine: ``confidence`` estimated, ``as_of`` the day it was fetched."""
        return {**value, "as_of": self.last_fetched.isoformat() if self.last_fetched else None,
                "confidence": "estimated"}

    def route(self, origin: tuple[float, float], dest: tuple[float, float]) -> Optional[dict]:
        """Drive route between (lat, lon) points: {minutes, distance_mi, geometry, as_of, confidence} or None."""
        p = self.defs.provider

        def compact(resp: Any) -> Any:
            return compact_route(p, resp)
        if p == "valhalla":
            resp = self._call("POST", "/route", {"locations": [{"lat": origin[0], "lon": origin[1]},
                                                               {"lat": dest[0], "lon": dest[1]}],
                                                 "costing": "auto", "units": "miles"}, compact)
            return self._dated(parse_valhalla_route(resp)) if resp else None
        if p == "osrm":
            path = f"/route/v1/driving/{origin[1]},{origin[0]};{dest[1]},{dest[0]}?overview=full&geometries=geojson"
            resp = self._call("GET", path, None, compact)
            return self._dated(parse_osrm_route(resp)) if resp else None
        resp = self._call("POST", "/v2/directions/driving-car/geojson",
                          {"coordinates": [[origin[1], origin[0]], [dest[1], dest[0]]]}, compact)
        return self._dated(parse_ors_route(resp)) if resp else None

    def isochrones(self, point: tuple[float, float]) -> list[dict]:
        """Drive isochrones at routing.isochrone_minutes around (lat, lon), each {minutes, geometry, as_of,
        confidence}. OSRM has none."""
        minutes = list(self.defs.isochrone_minutes)
        p = self.defs.provider
        if not minutes or p == "osrm":
            return []

        def compact(resp: Any) -> Any:
            return compact_isochrone(p, resp, self.defs.isochrone_simplify_m)
        if p == "valhalla":
            resp = self._call("POST", "/isochrone", {"locations": [{"lat": point[0], "lon": point[1]}], "costing": "auto",
                                                     "contours": [{"time": m} for m in minutes], "polygons": True}, compact)
            return [self._dated(i) for i in parse_valhalla_isochrone(resp)] if resp else []
        resp = self._call("POST", "/v2/isochrones/driving-car",
                          {"locations": [[point[1], point[0]]], "range": [m * 60 for m in minutes]}, compact)
        return [self._dated(i) for i in parse_ors_isochrone(resp)] if resp else []


def run_jobs(client: RoutingClient, resorts: dict[str, dict], sites: list[dict],
             max_failures_in_a_row: int = MAX_FAILURES_IN_A_ROW, log: Callable[[str], None] = print) -> tuple[int, int, int]:
    """Cache base area isochrones for every resort in ``resorts`` and a drive route from each of its housing
    sites to its base. Returns (jobs, failures, jobs not tried). Stops once ``max_failures_in_a_row`` requests
    fail back to back, so a server that refuses is left alone; the next run picks up what is missing."""
    jobs = [("iso", rid, None) for rid in sorted(resorts)] + [("route", s["resort_id"], s) for s in sites
                                                               if s["resort_id"] in resorts]
    failures = streak = 0
    for n, (kind, rid, site) in enumerate(jobs):
        base = (resorts[rid]["lat"], resorts[rid]["lon"])
        try:
            if kind == "iso":
                client.isochrones(base)
            else:
                client.route((float(site["lat"]), float(site["lon"])), base)
            streak = 0
        except Exception as e:  # noqa: BLE001 - report every failure, keep going
            failures += 1
            streak += 1
            log(f"{kind} {rid}{' ' + site['id'] if site else ''}: {type(e).__name__}: {e}")
            if streak >= max_failures_in_a_row:
                skipped = len(jobs) - n - 1
                log(f"{streak} requests failed in a row; stopping with {skipped} not tried")
                return len(jobs), failures, skipped
    return len(jobs), failures, 0


def main() -> int:
    """Fetch routes from every housing site to its base area and base area isochrones for Tier A resorts."""
    import yaml

    from pipeline.config import load_config

    defs = load_config().definitions.routing
    client = RoutingClient(defs, offline=False)
    resorts = {r["id"]: r for r in json.loads((REPO_ROOT / "data" / "build" / "resorts.json").read_text())["resorts"]
               if r["tier"] == "A" and r.get("detail_available")}
    sites = []
    for p in sorted((REPO_ROOT / "data" / "raw" / "housing").glob("*.yaml")):
        sites += (yaml.safe_load(p.read_text()) or {}).get("sites") or []
    total, failures, skipped = run_jobs(client, resorts, sites)
    print(f"{total - failures - skipped} of {total} routing answers are in {client.cache.relative_to(REPO_ROOT)} "
          f"({client.requests} requests sent to {defs.base_url}, {failures} failed, {skipped} not tried)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
