import datetime as dt
import json

import pytest

from pipeline import rent

HUD_COUNTY = {"data": {"county_name": "Fixture County", "smallarea_status": "0",
                       "basicdata": {"zip_code": "MSA level", "Efficiency": 1478, "One-Bedroom": 1640,
                                     "Two-Bedroom": 2094, "Three-Bedroom": 2773, "year": "2026"}}}
HUD_SAFMR = {"data": {"county_name": "Fixture Metro County", "smallarea_status": "1", "basicdata": [
    {"zip_code": "MSA level", "Efficiency": 1200, "One-Bedroom": 1300, "Two-Bedroom": 1600, "year": "2026"},
    {"zip_code": "80001", "Efficiency": 1100, "One-Bedroom": 1250, "Two-Bedroom": 1500, "year": "2026"},
    {"zip_code": "80002", "Efficiency": "", "One-Bedroom": 1400, "Two-Bedroom": 1700, "year": "2026"},
]}}
ACS_COUNTY = [["NAME", "B25064_001E", "state", "county"], ["Fixture County, Colorado", "1950", "08", "998"]]
ACS_MULTI = [["NAME", "B25064_001E", "state", "county"], ["A", "1000", "08", "001"], ["B", "-666666666", "08", "002"]]
ACS_ZCTA = [["NAME", "B25064_001E", "zip code tabulation area"], ["ZCTA5 80001", "1777", "80001"]]


def test_county_for(counties_geojson):
    counties = rent.load_counties(counties_geojson)
    assert rent.county_for(39.6, -106.3, counties).fips == "08998"
    assert rent.county_for(40.6, -111.6, counties).fips == "49998"  # MultiPolygon
    assert rent.county_for(30.0, -90.0, counties) is None


def test_point_in_real_counties(repo_root):
    path = repo_root / "data" / "raw" / "geo" / "us-counties.geojson"
    if not path.exists():
        pytest.skip("us-counties.geojson not built")
    counties = rent.load_counties(path)
    assert rent.county_for(39.6403, -106.3742, counties).fips == "08037"   # Vail, Eagle County CO
    assert rent.county_for(40.5884, -111.6386, counties).fips == "49035"   # Alta, Salt Lake County UT


def test_parse_hud_fmr_county_and_zip():
    p = rent.parse_hud_fmr(HUD_COUNTY)
    assert (p["county_name"], p["year"], p["studio"], p["one_br"], p["two_br"], p["zips"]) == \
        ("Fixture County", 2026, 1478, 1640, 2094, {})
    p = rent.parse_hud_fmr(HUD_SAFMR)
    assert p["studio"] == 1200 and p["year"] == 2026
    assert p["zips"] == {"80001": {"studio": 1100, "one_br": 1250, "two_br": 1500},
                         "80002": {"studio": None, "one_br": 1400, "two_br": 1700}}
    assert rent.parse_hud_fmr({})["studio"] is None


def test_parse_hud_csv(tmp_path):
    path = tmp_path / "hud_fmr_2026.csv"
    path.write_text("fips,countyname,fmr_0,fmr_1,fmr_2\n0899899999,Fixture County,1478,1640,2094\n49998,Basin,900,1000,1200\nbad,x,1,2,3\n")
    rows = rent.parse_hud_fmr_csv(path)
    assert rows["08998"] == {"county_name": "Fixture County", "studio": 1478, "one_br": 1640, "two_br": 2094}
    assert set(rows) == {"08998", "49998"}


def test_parse_acs():
    assert rent.parse_acs(ACS_COUNTY) == {"08998": 1950}
    assert rent.parse_acs(ACS_MULTI) == {"08001": 1000, "08002": None}  # Census null sentinel
    assert rent.parse_acs(ACS_ZCTA) == {"80001": 1777}
    assert rent.parse_acs([]) == {}


def _cache(rent_dir, hud=HUD_COUNTY, acs=ACS_COUNTY):
    (rent_dir / "hud_fmr").mkdir(parents=True)
    (rent_dir / "acs").mkdir()
    if hud is not None:
        (rent_dir / "hud_fmr" / "08998.json").write_text(json.dumps({"fetched_date": "2026-10-02", "url": "u", "response": hud}))
    if acs is not None:
        (rent_dir / "acs" / "2024_county_08998.json").write_text(json.dumps({"fetched_date": "2026-10-03", "url": "u", "response": acs}))


def test_baseline_for(tmp_path, counties_geojson):
    county = rent.load_counties(counties_geojson)[0]
    _cache(tmp_path / "rent")
    baseline, sources = rent.baseline_for(county, tmp_path / "rent", 2024)
    assert [s.id for s in sources] == ["hud-fmr-fy2026", "census-acs5-2024-b25064"]
    assert sources[0].accessed_date == dt.date(2026, 10, 2)
    assert baseline["county_fips"] == "08998" and baseline["county_name"] == "Fixture County"
    assert baseline["fmr"]["studio"] == {"value": 1478, "source_id": "hud-fmr-fy2026", "as_of": "2026-10-02",
                                         "confidence": "published", "note": "HUD FMR FY2026, Fixture County"}
    assert baseline["acs_median_gross_rent"]["value"] == 1950
    from pipeline.schemas import RentBaseline
    RentBaseline.model_validate(baseline, context={"source_ids": {s.id for s in sources}})


def test_baseline_acs_only_and_csv_fallback(tmp_path, counties_geojson):
    county = rent.load_counties(counties_geojson)[0]
    _cache(tmp_path / "rent", hud=None)
    baseline, sources = rent.baseline_for(county, tmp_path / "rent", 2024)
    assert [s.id for s in sources] == ["census-acs5-2024-b25064"] and baseline["fmr"]["studio"] is None
    (tmp_path / "rent" / "hud_fmr_2025.csv").write_text("fips,countyname,fmr_0,fmr_1,fmr_2\n08998,Fixture,1400,1500,1900\n")
    baseline, sources = rent.baseline_for(county, tmp_path / "rent", 2024)
    assert sources[0].id == "hud-fmr-fy2025" and baseline["fmr"]["studio"]["value"] == 1400
    assert baseline["fmr"]["studio"]["as_of"] == "2024-10-01"  # FY2025 effective date, never the file mtime
    assert rent.baseline_for(county, tmp_path / "empty", 2024) == (None, [])


def test_baseline_value_preference():
    b = {"fmr": {"studio": None, "one_br": {"value": 1600}, "two_br": None},
         "acs_median_gross_rent": {"value": 1950}, "county_name": "F"}
    assert rent.baseline_value(b, ["fmr_studio", "acs_median"]) == ("acs_median", {"value": 1950})
    assert rent.baseline_value(b, ["fmr_one_br", "acs_median"])[0] == "fmr_one_br"
    assert rent.baseline_value(None, ["fmr_studio"]) is None
    assert rent.baseline_value(b, ["fmr_studio", "fmr_two_br"]) is None


ACS_STATE_08 = [["NAME", "B25064_001E", "state", "county"], ["Fixture County, Colorado", "1950", "08", "998"],
                ["Other County, Colorado", "1200", "08", "001"]]


# Table based Summary File rows: a state, a county, a county with a Census null sentinel, a tract.
SF_TEXT = ("GEO_ID|B25064_E001|B25064_M001\n0400000US08|1700|10\n0500000US08998|1950|55\n"
           "0500000US08997|-666666666|-222222222\n1400000US08998000100|1500|90\n")
SF_URL = "https://www2.census.gov/programs-surveys/acs/summary_file/2024/table-based-SF/data/5YRData/acsdt5y2024-b25064.dat"


def test_parse_acs_summary_file():
    rows = rent.parse_acs_summary_file(SF_TEXT)
    assert rows == {"08998": ["0500000US08998", "1950", "08", "998"],
                    "08997": ["0500000US08997", "-666666666", "08", "997"]}
    assert rent.parse_acs([rent.ACS_SF_HEADER, rows["08998"]]) == {"08998": 1950}
    assert rent.parse_acs([rent.ACS_SF_HEADER, rows["08997"]]) == {"08997": None}
    with pytest.raises(rent.FetchError, match="lacks GEO_ID"):
        rent.parse_acs_summary_file("<html><title>Not Found</title>")
    assert rent.acs_summary_file_url(2024) == SF_URL
    assert rent.acs_summary_file_url(2023, "acs/acs1").endswith("/2023/table-based-SF/data/1YRData/acsdt1y2023-b25064.dat")


def test_fetch_counties_mocked(tmp_path, monkeypatch):
    calls = []

    def getter(url, headers):
        calls.append((url, headers))
        return HUD_COUNTY

    def text_getter(url):
        calls.append((url, None))
        return SF_TEXT
    monkeypatch.delenv("HUD_API_TOKEN", raising=False)
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    res = rent.fetch_counties(["08998", "09001"], tmp_path, 2024, getter=getter, text_getter=text_getter)
    assert "HUD_API_TOKEN is not set" in res.messages[0] and "ACS 09001: not in the Summary File" in res.messages
    # Without a Census key: one keyless Summary File download for every county, no HUD request.
    assert calls == [(SF_URL, None)] and (res.acs, res.hud) == (1, 0)
    cached = json.loads((tmp_path / "acs" / "2024_county_08998.json").read_text())
    assert cached["url"] == SF_URL and rent.parse_acs(cached["response"]) == {"08998": 1950}
    monkeypatch.setenv("HUD_API_TOKEN", "t0ken")
    calls.clear()
    res = rent.fetch_counties(["08998", "08997"], tmp_path, 2024, hud_year=2026, getter=getter, text_getter=text_getter)
    hud = [c for c in calls if "huduser" in c[0]]
    assert hud[0][0].endswith("/fmr/data/0899799999?year=2026") and hud[0][1] == {"Authorization": "Bearer t0ken"}
    assert (res.hud, res.acs) == (2, 2) and "t0ken" not in " ".join(res.messages)
    cached = json.loads((tmp_path / "hud_fmr" / "08998.json").read_text())["response"]
    assert cached == rent.compact_hud(HUD_COUNTY) and rent.parse_hud_fmr(cached) == rent.parse_hud_fmr(HUD_COUNTY)
    assert "t0ken" not in (tmp_path / "hud_fmr" / "08998.json").read_text()
    # A Summary File that cannot be read is reported with its URL, and nothing is written.

    def broken(url):
        raise rent.FetchError("HTTP 404: 'Not Found'")
    res = rent.fetch_counties(["08996"], tmp_path / "x", 2024, getter=getter, text_getter=broken)
    assert res.acs == 0 and f"ACS Summary File {SF_URL}: FetchError: HTTP 404: 'Not Found'" in res.messages


def test_acs_source_names_the_file_the_values_came_from():
    d = dt.date(2026, 12, 3)
    assert rent.acs_source(2024, d, "acs/acs5", SF_URL).url == SF_URL
    api = "https://api.census.gov/data/2024/acs/acs5"
    assert rent.acs_source(2024, d, "acs/acs5", api + "?get=NAME,B25064_001E&for=county:*&in=state:08").url == api
    assert rent.acs_source(2024, d).url == api and rent.acs_source(2024, d, "acs/acs5", SF_URL).id == "census-acs5-2024-b25064"


def test_fetch_counties_with_a_census_key_asks_the_api_once_per_state(tmp_path, monkeypatch):
    calls = []
    monkeypatch.delenv("HUD_API_TOKEN", raising=False)
    monkeypatch.setenv("CENSUS_API_KEY", "k")

    def getter(url, headers):
        calls.append(url)
        if "state:09" in url:
            raise OSError("blocked")
        return ACS_STATE_08
    res = rent.fetch_counties(["08998", "08997", "09001"], tmp_path, 2024, getter=getter, text_getter=lambda u: 1 / 0)
    assert calls[0] == "https://api.census.gov/data/2024/acs/acs5?get=NAME,B25064_001E&for=county:*&in=state:08&key=k"
    assert len(calls) == 2 and res.acs == 1
    assert "ACS 08997: not in the answer for state 08" in res.messages
    assert "ACS state 09 (1 counties): OSError: blocked" in res.messages
    cached = json.loads((tmp_path / "acs" / "2024_county_08998.json").read_text())["response"]
    assert cached == [ACS_STATE_08[0], ACS_STATE_08[1]] and rent.parse_acs(cached) == {"08998": 1950}


def test_census_key_is_sent_but_never_stored_or_logged(tmp_path, monkeypatch):
    calls = []
    monkeypatch.delenv("HUD_API_TOKEN", raising=False)
    monkeypatch.setenv("CENSUS_API_KEY", "s3cret/key")

    def getter(url, headers):
        calls.append(url)
        if "state:09" in url:
            raise rent.FetchError("HTTP 200, the body is not JSON: '<title>Missing Key</title>'")
        return ACS_STATE_08
    res = rent.fetch_counties(["08998", "09001"], tmp_path, 2024, getter=getter)
    assert calls[0] == "https://api.census.gov/data/2024/acs/acs5?get=NAME,B25064_001E&for=county:*&in=state:08&key=s3cret%2Fkey"
    stored = (tmp_path / "acs" / "2024_county_08998.json").read_text()
    assert "s3cret" not in stored and json.loads(stored)["url"].endswith("in=state:08")
    assert res.acs == 1 and "s3cret" not in " ".join(res.messages)
    assert not any(m.startswith("ACS without a key") for m in res.messages)


def test_main_names_the_missing_census_key(monkeypatch, capsys):
    monkeypatch.setattr(rent, "fetch_counties", lambda *a, **k: rent.FetchResult(
        ["ACS state 08 (8 counties): FetchError: HTTP 200, the body is not JSON: '<title>Missing Key</title>'"]))
    assert rent.main(["fetch"]) == 1
    assert "the Census API asked for a key: set CENSUS_API_KEY" in capsys.readouterr().err


def test_get_reports_status_and_body_of_a_non_json_answer(monkeypatch):
    import io
    import urllib.error

    class Resp(io.BytesIO):
        status = 204

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    seen = {}

    def opener(req, timeout):
        seen["headers"] = dict(req.header_items())
        return Resp(b"")
    monkeypatch.setattr(rent.urllib.request, "urlopen", opener)
    with pytest.raises(rent.FetchError, match=r"^HTTP 204, the body is not JSON: ''$"):
        rent._get("https://api.census.gov/x", {})
    assert seen["headers"]["User-agent"] == "SnowsportsCareerMapResearch/1.0"
    monkeypatch.setattr(rent.urllib.request, "urlopen", lambda req, timeout: Resp(b"<html>" + b"x" * 500))
    with pytest.raises(rent.FetchError) as e:
        rent._get("https://api.census.gov/x", {})
    assert str(e.value).startswith("HTTP 204, the body is not JSON: '<html>xxx") and len(str(e.value)) < 250

    def refused(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 400, "Bad", {}, io.BytesIO(b"error: unknown variable 'B1'"))
    monkeypatch.setattr(rent.urllib.request, "urlopen", refused)
    with pytest.raises(rent.FetchError, match="HTTP 400: \"error: unknown variable 'B1'\""):
        rent._get("https://www.huduser.gov/x", {"Authorization": "Bearer t0ken"})


def test_main_fails_when_no_county_gets_an_answer(monkeypatch, capsys):
    monkeypatch.delenv("HUD_API_TOKEN", raising=False)

    def fake(fips, rent_dir, *a, **k):
        return rent.FetchResult(["ACS state 08 (1 counties): FetchError: HTTP 204"], 0, 0)
    monkeypatch.setattr(rent, "fetch_counties", fake)
    assert rent.main(["fetch"]) == 1
    assert "no county got a rent answer" in capsys.readouterr().err
    monkeypatch.setattr(rent, "fetch_counties", lambda *a, **k: rent.FetchResult([], 0, 5))
    assert rent.main(["fetch"]) == 0


def test_compact_hud_keeps_what_the_build_reads():
    c = rent.compact_hud(HUD_COUNTY)
    assert c == {"data": {"county_name": "Fixture County", "basicdata": {
        "zip_code": "MSA level", "year": "2026", "Efficiency": 1478, "One-Bedroom": 1640, "Two-Bedroom": 2094}}}
    s = rent.compact_hud(HUD_SAFMR)
    assert s["data"]["basicdata"] == [{"zip_code": "MSA level", "year": "2026", "Efficiency": 1200,
                                       "One-Bedroom": 1300, "Two-Bedroom": 1600}]
    full, small = rent.parse_hud_fmr(HUD_SAFMR), rent.parse_hud_fmr(s)
    assert {k: v for k, v in small.items() if k != "zips"} == {k: v for k, v in full.items() if k != "zips"}
    # No area row: the first row stands in, as parse_hud_fmr would pick it.
    z = {"data": {"county_name": "Z", "basicdata": [{"zip_code": "80001", "Efficiency": 1, "year": "2026"},
                                                   {"zip_code": "80002", "Efficiency": 2, "year": "2026"}]}}
    assert rent.compact_hud(z)["data"]["basicdata"] == [{"zip_code": "80001", "year": "2026", "Efficiency": 1}]


def test_fetch_counties_rejects_a_hud_answer_without_a_year(tmp_path, monkeypatch):
    monkeypatch.setenv("HUD_API_TOKEN", "t0ken")

    def getter(url, headers):
        return {"error": "no data"}
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    res = rent.fetch_counties(["08998"], tmp_path, 2024, getter=getter, text_getter=lambda url: SF_TEXT)
    assert any(m.startswith("HUD FMR 08998: ValueError") for m in res.messages) and (res.hud, res.acs) == (0, 1)
    assert not (tmp_path / "hud_fmr").exists() and (tmp_path / "acs" / "2024_county_08998.json").exists()


def test_hud_csv_date(tmp_path):
    """Regression: the as_of of a HUD CSV survives a fresh checkout (no mtime)."""
    import os
    csv_path = tmp_path / "hud_fmr_2026.csv"
    csv_path.write_text("fips,countyname,fmr_0,fmr_1,fmr_2\n")
    os.utime(csv_path, (0, 0))
    assert rent.hud_csv_date(csv_path, 2026) == dt.date(2025, 10, 1)
    (tmp_path / "hud_fmr_2026.csv.json").write_text(json.dumps({"fetched_date": "2026-09-30"}))
    assert rent.hud_csv_date(csv_path, 2026) == dt.date(2026, 9, 30)
