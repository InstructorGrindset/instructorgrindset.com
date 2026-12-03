import datetime as dt
import json

import pytest

from pipeline.config import RoutingDefs
from pipeline.routing import (
    USER_AGENT, RoutingClient, compact_isochrone, compact_route, decode_polyline, run_jobs, parse_ors_isochrone, parse_ors_route, parse_osrm_route, parse_valhalla_isochrone,
    parse_valhalla_route,
)

LINE = [[-106.2, 39.7], [-106.25, 39.65], [-106.300001, 39.6]]
POLY = {"type": "Polygon", "coordinates": [[[-106.4, 39.5], [-106.2, 39.5], [-106.2, 39.7], [-106.4, 39.5]]]}


def valhalla_route(encoder):
    return {"trip": {"summary": {"time": 1260, "length": 12.345},
                     "legs": [{"shape": encoder(LINE[:2])}, {"shape": encoder(LINE[1:])}]}}


def test_decode_polyline(polyline_encoder):
    assert decode_polyline(polyline_encoder(LINE)) == LINE
    assert decode_polyline(polyline_encoder([[-120.2, 38.5]], 5), 5) == [[-120.2, 38.5]]
    assert decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@", 5) == [[-120.2, 38.5], [-120.95, 40.7], [-126.453, 43.252]]


def test_parse_routes(polyline_encoder):
    r = parse_valhalla_route(valhalla_route(polyline_encoder))
    assert r == {"minutes": 21.0, "distance_mi": 12.35, "geometry": {"type": "LineString", "coordinates": LINE}}
    osrm = {"code": "Ok", "routes": [{"duration": 600, "distance": 16093.44, "geometry": {"type": "LineString", "coordinates": LINE}}]}
    assert parse_osrm_route(osrm) == {"minutes": 10.0, "distance_mi": 10.0, "geometry": {"type": "LineString", "coordinates": LINE}}
    with pytest.raises(ValueError):
        parse_osrm_route({"code": "NoRoute", "routes": []})
    ors = {"features": [{"properties": {"summary": {"duration": 90, "distance": 1609.344}}, "geometry": {"type": "LineString", "coordinates": LINE}}]}
    assert parse_ors_route(ors)["minutes"] == 1.5 and parse_ors_route(ors)["distance_mi"] == 1.0


def test_parse_isochrones():
    v = {"type": "FeatureCollection", "features": [
        {"properties": {"contour": 30}, "geometry": POLY}, {"properties": {"contour": 15}, "geometry": POLY},
        {"properties": {"contour": 45}, "geometry": {"type": "LineString", "coordinates": LINE}}]}
    assert [i["minutes"] for i in parse_valhalla_isochrone(v)] == [15, 30]
    o = {"features": [{"properties": {"value": 2700}, "geometry": POLY}, {"properties": {"value": 900}, "geometry": POLY}]}
    assert [i["minutes"] for i in parse_ors_isochrone(o)] == [15, 45]


def defs(provider="valhalla", **kw):
    base = {"valhalla": "https://valhalla.example.org", "osrm": "https://osrm.example.org", "ors": "https://ors.example.org"}
    kw.setdefault("min_interval_s", 0)
    return RoutingDefs(provider=provider, base_url=base[provider], isochrone_minutes=[15, 30, 45], **kw)


def test_client_cache_offline_online(tmp_path, polyline_encoder):
    calls = []

    def http(method, url, body, headers, timeout):
        calls.append((method, url, body, headers))
        if url.endswith("/route"):
            return valhalla_route(polyline_encoder)
        return {"features": [{"properties": {"contour": m}, "geometry": POLY} for m in (15, 30, 45)]}
    offline = RoutingClient(defs(), cache_dir=tmp_path, offline=True, http=http)
    assert offline.route((39.7, -106.2), (39.6, -106.3)) is None and offline.isochrones((39.6, -106.3)) == []
    assert calls == [] and offline.source() is None
    online = RoutingClient(defs(), cache_dir=tmp_path, offline=False, http=http)
    r = online.route((39.7, -106.2), (39.6, -106.3))
    assert r["minutes"] == 21.0 and calls[0][2]["costing"] == "auto"
    assert [i["minutes"] for i in online.isochrones((39.6, -106.3))] == [15, 30, 45]
    assert calls[1][2]["contours"] == [{"time": 15}, {"time": 30}, {"time": 45}] and calls[1][2]["polygons"] is True
    cached = RoutingClient(defs(), cache_dir=tmp_path, offline=True, http=http)
    assert cached.route((39.7, -106.2), (39.6, -106.3)) == r and len(calls) == 2
    src = cached.source()
    assert src.id == "routing-valhalla" and src.url == "https://valhalla.example.org"
    files = list((tmp_path / "valhalla").glob("*.json"))
    assert len(files) == 2 and "fetched_date" in json.loads(files[0].read_text())


def test_client_osrm_and_ors(tmp_path, monkeypatch):
    seen = []

    def http(method, url, body, headers, timeout):
        seen.append((method, url, body, headers))
        if "osrm" in url:
            return {"code": "Ok", "routes": [{"duration": 60, "distance": 1609.344, "geometry": {"type": "LineString", "coordinates": LINE}}]}
        if "isochrones" in url:
            return {"features": [{"properties": {"value": 900}, "geometry": POLY}]}
        return {"features": [{"properties": {"summary": {"duration": 60, "distance": 1609.344}}, "geometry": {"type": "LineString", "coordinates": LINE}}]}
    osrm = RoutingClient(defs("osrm"), cache_dir=tmp_path, offline=False, http=http)
    assert osrm.route((39.7, -106.2), (39.6, -106.3))["distance_mi"] == 1.0
    assert seen[0][1] == "https://osrm.example.org/route/v1/driving/-106.2,39.7;-106.3,39.6?overview=full&geometries=geojson"
    assert osrm.isochrones((39.6, -106.3)) == []  # OSRM has no isochrones
    monkeypatch.setenv("ORS_KEY", "k")
    ors = RoutingClient(defs("ors", api_key_env="ORS_KEY"), cache_dir=tmp_path, offline=False, http=http)
    ors.route((39.7, -106.2), (39.6, -106.3))
    assert seen[-1][2] == {"coordinates": [[-106.2, 39.7], [-106.3, 39.6]]} and seen[-1][3] == {"Authorization": "k"}
    assert [i["minutes"] for i in ors.isochrones((39.6, -106.3))] == [15]
    assert seen[-1][2]["range"] == [900, 1800, 2700]


# A ring with a vertex 1 m off a straight edge and an over long coordinate: both go when the answer is compacted.
WIGGLY = {"type": "Polygon", "coordinates": [[[-106.4, 39.5], [-106.3, 39.500009], [-106.2, 39.5], [-106.2, 39.7],
                                               [-106.4000001234, 39.5]]]}
SIMPLE = {"type": "Polygon", "coordinates": [[[-106.4, 39.5], [-106.2, 39.5], [-106.2, 39.7], [-106.4, 39.5]]]}


def iso_answer(geometry=POLY, **props):
    return {"type": "FeatureCollection", "features": [{"properties": {"contour": 15, **props}, "geometry": geometry}]}


def test_compact_route_keeps_only_what_the_build_reads(polyline_encoder):
    resp = valhalla_route(polyline_encoder)
    resp["trip"]["locations"] = [{"lat": 1, "lon": 2}]
    resp["trip"]["legs"][0]["maneuvers"] = [{"instruction": "Turn left"}] * 50
    c = compact_route("valhalla", resp)
    assert c == {"trip": {"summary": {"time": 1260, "length": 12.345}, "units": None,
                          "legs": [{"shape": leg["shape"]} for leg in resp["trip"]["legs"]]}}
    assert parse_valhalla_route(c) == parse_valhalla_route(resp)
    osrm = {"code": "Ok", "waypoints": [1, 2], "routes": [{"duration": 600, "distance": 16093.44, "legs": [{}],
                                                            "geometry": {"type": "LineString", "coordinates": LINE}}]}
    assert parse_osrm_route(compact_route("osrm", osrm)) == parse_osrm_route(osrm)
    with pytest.raises(ValueError):
        compact_route("osrm", {"code": "NoRoute", "routes": []})
    with pytest.raises(KeyError):
        compact_route("valhalla", {"error": "No path could be found"})


def test_compact_isochrone_simplifies_and_rounds():
    resp = iso_answer(WIGGLY, color="ff0000", metric="time")
    resp["features"].append({"properties": {"contour": 45}, "geometry": {"type": "LineString", "coordinates": LINE}})
    c = compact_isochrone("valhalla", resp, 50)
    assert c == {"type": "FeatureCollection",
                 "features": [{"type": "Feature", "properties": {"contour": 15}, "geometry": SIMPLE}]}
    assert [i["minutes"] for i in parse_valhalla_isochrone(c)] == [15]
    with pytest.raises(ValueError):
        compact_isochrone("valhalla", iso_answer({"type": "Point", "coordinates": [0, 0]}))


def test_online_answers_are_compact_dated_and_estimated(tmp_path, polyline_encoder):
    def http(method, url, body, headers, timeout):
        if url.endswith("/route"):
            return {**valhalla_route(polyline_encoder), "extra": "x" * 100}
        return iso_answer(WIGGLY, fill="#fff")
    online = RoutingClient(defs(isochrone_simplify_m=50), cache_dir=tmp_path, offline=False, http=http)
    r = online.route((39.7, -106.2), (39.6, -106.3))
    iso = online.isochrones((39.6, -106.3))
    today = dt.date.today().isoformat()
    assert r["as_of"] == today and r["confidence"] == "estimated"
    assert iso == [{"minutes": 15, "geometry": SIMPLE, "as_of": today, "confidence": "estimated"}]
    assert all("extra" not in f.read_text() and "fill" not in f.read_text() for f in (tmp_path / "valhalla").glob("*.json"))
    offline = RoutingClient(defs(isochrone_simplify_m=50), cache_dir=tmp_path, offline=True)
    assert offline.route((39.7, -106.2), (39.6, -106.3)) == r and offline.isochrones((39.6, -106.3)) == iso


def test_a_bad_answer_never_enters_the_cache(tmp_path):
    def http(method, url, body, headers, timeout):
        return {"error_code": 442, "error": "No path could be found for input"}
    online = RoutingClient(defs(), cache_dir=tmp_path, offline=False, http=http)
    with pytest.raises(KeyError):
        online.route((39.7, -106.2), (39.6, -106.3))
    assert not list(tmp_path.rglob("*.json"))


def test_requests_are_spaced_by_min_interval(tmp_path):
    now, slept = [100.0], []

    def sleep(s):
        slept.append(round(s, 3))
        now[0] += s

    def http(method, url, body, headers, timeout):
        now[0] += 0.25   # the server takes a quarter second to answer
        return iso_answer()
    c = RoutingClient(defs(min_interval_s=1.0), cache_dir=tmp_path, offline=False, http=http, sleep=sleep,
                      clock=lambda: now[0])
    for lon in (-106.1, -106.2, -106.3):
        c.isochrones((39.6, lon))
    c.isochrones((39.6, -106.1))   # cached: no request, no wait
    assert slept == [0.75, 0.75] and c.requests == 3


def test_refresh_after_days(tmp_path):
    calls = []

    def http(method, url, body, headers, timeout):
        calls.append(url)
        return iso_answer()
    RoutingClient(defs(), cache_dir=tmp_path, offline=False, http=http).isochrones((39.6, -106.3))
    (f,) = (tmp_path / "valhalla").glob("*.json")
    old = json.loads(f.read_text())
    old["fetched_date"] = (dt.date.today() - dt.timedelta(days=400)).isoformat()
    f.write_text(json.dumps(old))
    # The build (offline) keeps the old answer and its date; so does a run without the setting.
    offline = RoutingClient(defs(refresh_after_days=365), cache_dir=tmp_path, offline=True)
    assert offline.isochrones((39.6, -106.3))[0]["as_of"] == old["fetched_date"]
    RoutingClient(defs(), cache_dir=tmp_path, offline=False, http=http).isochrones((39.6, -106.3))
    assert len(calls) == 1
    # Online with refresh_after_days: asked again and stored with today's date.
    iso = RoutingClient(defs(refresh_after_days=365), cache_dir=tmp_path, offline=False, http=http).isochrones((39.6, -106.3))
    assert len(calls) == 2 and iso[0]["as_of"] == dt.date.today().isoformat()

    def refused(method, url, body, headers, timeout):
        raise OSError("refused")
    f.write_text(json.dumps(old))
    with pytest.raises(OSError):
        RoutingClient(defs(refresh_after_days=365), cache_dir=tmp_path, offline=False, http=refused).isochrones((39.6, -106.3))
    assert json.loads(f.read_text())["fetched_date"] == old["fetched_date"]   # a failed refresh keeps the old answer


def test_run_jobs_stops_after_failures_in_a_row(tmp_path, polyline_encoder):
    resorts = {"a": {"lat": 39.6, "lon": -106.3}, "b": {"lat": 39.5, "lon": -106.1}}
    sites = [{"id": "s1", "resort_id": "a", "lat": 39.7, "lon": -106.2}, {"id": "s2", "resort_id": "zz", "lat": 1, "lon": 1}]
    log = []

    def ok(method, url, body, headers, timeout):
        return valhalla_route(polyline_encoder) if url.endswith("/route") else iso_answer()
    c = RoutingClient(defs(), cache_dir=tmp_path / "ok", offline=False, http=ok)
    assert run_jobs(c, resorts, sites, log=log.append) == (3, 0, 0) and c.requests == 3   # zz is not in the build

    def refused(method, url, body, headers, timeout):
        raise OSError("refused")
    c = RoutingClient(defs(), cache_dir=tmp_path / "no", offline=False, http=refused)
    assert run_jobs(c, resorts, sites, max_failures_in_a_row=2, log=log.append) == (3, 2, 1)
    assert log[-1] == "2 requests failed in a row; stopping with 1 not tried"


def test_user_agent_names_the_application():
    assert USER_AGENT == "SnowsportsCareerMapResearch/1.0"
