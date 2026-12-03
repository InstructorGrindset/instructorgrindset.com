"""Tests for pipeline/review.py, the review queue for draft editorial text (docs/map/REVIEW.md).

Every record and source below is synthetic (example.com and example.org), from tests/pipeline/review_fixture/."""
from __future__ import annotations

import datetime as dt
import difflib
import json
import shutil
from pathlib import Path

import pytest
import yaml

from pipeline import events as ev
from pipeline import freestyle as fs
from pipeline import review
from pipeline import snowkite as sk
from pipeline.config import load_config
from pipeline.editorial import load_editorial
from pipeline.sources import SourceRegistry

REPO = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).resolve().parent / "review_fixture"
TODAY = dt.date(2026, 12, 3)
ZONES = "data/raw/snowkite/zones_fixture.yaml"
PARKS = "data/raw/freestyle/parks_fixture.yaml"
EDITORIAL = "data/raw/editorial/fixture.yaml"
LAKE = f"{ZONES}#fixture-review-lake-mn/report.summary"
PLATEAU = f"{ZONES}#fixture-review-plateau-co/report.summary"
REVIEWED = f"{ZONES}#fixture-review-reviewed-wy/report.summary"
PARK = f"{PARKS}#alpha-peak-review-park/overview.summary"
RESORT_PARKS = f"{PARKS}#alpha-peak-review-parks/overview.summary"
CLUSTER = f"{EDITORIAL}#cluster:i70-corridor/overview_md"
RESORT = f"{EDITORIAL}#resort:fixture-peak/overview_md"


@pytest.fixture
def repo(tmp_path) -> Path:
    shutil.copytree(FIXTURE, tmp_path, dirs_exist_ok=True)
    return tmp_path


def queue(repo: Path) -> dict:
    return {i["key"]: i for i in review.export_items(repo)["items"]}


def decide(repo: Path, **by_key) -> review.Result:
    return review.apply(repo, by_key, today=TODAY)


def changed_lines(before: str, after: str) -> tuple[list[str], list[str]]:
    a, b = before.splitlines(keepends=True), after.splitlines(keepends=True)
    removed, added = [], []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if op != "equal":
            removed += a[i1:i2]
            added += b[j1:j2]
    return removed, added


# ------------------------------------------------------------------ export
def test_export_finds_each_kind(repo):
    q = review.export_items(repo)
    assert q["counts"] == {"snowkite_zone": 2, "freestyle_park": 1, "freestyle_resort_summary": 1,
                           "resort_editorial": 1, "cluster_editorial": 1}
    assert q["total"] == 6 and len(q["items"]) == 6
    items = {i["key"]: i for i in q["items"]}
    assert REVIEWED not in items      # a reviewed text is not in the queue
    lake = items[LAKE]
    assert lake["kind"] == "snowkite_zone" and lake["title"] == "Fixture Review Lake, MN"
    assert lake["text"].startswith("Fixture Review Lake is a wide frozen lake") and "\n" not in lake["text"]
    assert lake["hash"] == review.text_hash({"summary": lake["text"]}) and len(lake["hash"]) == 16
    assert lake["sources"] == [
        {"id": "fixture-rv-club", "title": "Synthetic fixture: kite club page", "url": "https://example.com/fixture/review/club"},
        {"id": "fixture-rv-guide", "title": "Synthetic fixture: kite guide", "url": "https://example.com/fixture/review/guide"}]
    assert lake["as_of"] == "2026-11-28" and lake["researched_date"] == "2026-11-28"
    facts = {f["field"]: f for f in lake["facts"]}
    assert facts["terrain"] == {"field": "terrain", "value": "Flat ice with no trees for 5 miles", "source_id": "fixture-rv-guide"}
    assert facts["location"]["value"] == "46.2, -93.6 (area)"
    assert all(len(f["value"]) <= review.FACT_MAX_CHARS for i in q["items"] for f in i["facts"])
    assert items[PLATEAU]["text"] == "Fixture Review Plateau sits above the tree line. A folded block scalar holds this draft."
    park = items[PARK]
    assert park["kind"] == "freestyle_park" and park["review_note"] == "An earlier note"
    assert {f["field"] for f in park["facts"]} == {"theme", "uphill"}
    assert items[RESORT_PARKS]["kind"] == "freestyle_resort_summary"
    assert items[CLUSTER]["kind"] == "cluster_editorial" and items[RESORT]["kind"] == "resort_editorial"
    assert items[RESORT]["other_texts"] == {"culture_md": "Locals ski early and often."}
    assert set(q["decisions_format"]["<key>"]) == {"action", "hash", "text", "note"}


def test_export_titles_from_names_and_clusters(repo):
    (repo / "config").mkdir()
    (repo / "config" / "clusters.yaml").write_text("clusters:\n  - {id: i70-corridor, name: I 70 Corridor, states: [CO]}\n")
    (repo / "data" / "build").mkdir(parents=True)
    (repo / "data" / "build" / "resorts.geojson").write_text(json.dumps({"features": [
        {"properties": {"id": "alpha-peak", "name": "Alpha Peak", "state": "CO"}},
        {"properties": {"id": "fixture-peak", "name": "Fixture Peak", "state": "UT"}}]}))
    items = queue(repo)
    assert items[PARK]["title"] == "Fixture Review Park, Alpha Peak, CO"
    assert items[CLUSTER]["title"] == "I 70 Corridor (CO)"
    assert items[RESORT]["title"] == "Fixture Peak, UT"


def test_export_refuses_published_folders(tmp_path):
    site = tmp_path / "site"
    (site / "docs").mkdir(parents=True)
    (site / "CNAME").write_text("example.com\n")
    (site / "_config.yml").write_text("exclude:\n  - docs\n  - data/raw\n  - \"*.py\"\n")
    for bad in ("data/build/queue.json", "map/queue.json", "queue.json", "images/queue.json", "data/queue.json"):
        assert review.check_out_path(site / bad), bad
        with pytest.raises(PermissionError):
            review.export(FIXTURE, site / bad)
        assert not (site / bad).exists()
    assert review.check_out_path(site / "docs" / "queue.json") is None
    assert review.check_out_path(tmp_path / "scratch" / "queue.json") is None
    review.export(FIXTURE, tmp_path / "scratch" / "queue.json")
    assert json.loads((tmp_path / "scratch" / "queue.json").read_text())["total"] == 6
    # the real repository: data/build and map are refused
    assert review.check_out_path(REPO / "data" / "build" / "queue.json")
    assert review.check_out_path(REPO / "map" / "queue.json")


# ------------------------------------------------------------------- apply
def test_approve(repo):
    h = queue(repo)[LAKE]["hash"]
    res = decide(repo, **{LAKE: {"action": "approve", "hash": h}})
    assert res.errors == [] and res.written == [ZONES]
    rec = yaml.safe_load((repo / ZONES).read_text())["zones"][0]["report"]
    assert rec["status"] == "reviewed" and rec["reviewed_date"] == TODAY
    assert rec["summary"].startswith("Fixture Review Lake is a wide")
    assert LAKE not in queue(repo)


def test_edit_replaces_text_and_marks_reviewed(repo):
    items = queue(repo)
    res = decide(repo, **{
        PLATEAU: {"action": "edit", "hash": items[PLATEAU]["hash"], "text": "New text: a plateau with a full-time crew — here."},
        PARK: {"action": "edit", "hash": items[PARK]["hash"], "text": "  Fixture Review Park has fast tow laps.  ",
               "note": "Shortened"}})
    assert res.errors == []
    assert any("full-time" in w for w in res.warnings) and any("dash" in w for w in res.warnings)
    zone = yaml.safe_load((repo / ZONES).read_text())["zones"][1]["report"]
    assert zone == {"status": "reviewed", "reviewed_date": TODAY,
                    "summary": "New text: a plateau with a full-time crew — here.", "source_ids": ["fixture-rv-guide"]}
    park = yaml.safe_load((repo / PARKS).read_text())["parks"][0]["overview"]
    assert park["status"] == "reviewed" and park["summary"] == "Fixture Review Park has fast tow laps."
    assert park["review_note"] == "Shortened"


def test_approve_drops_an_earlier_review_note(repo):
    res = decide(repo, **{PARK: {"action": "approve", "hash": queue(repo)[PARK]["hash"]}})
    assert res.errors == []
    park = yaml.safe_load((repo / PARKS).read_text())["parks"][0]["overview"]
    assert park["status"] == "reviewed" and "review_note" not in park


def test_reject_keeps_draft_and_records_note(repo):
    items = queue(repo)
    res = decide(repo, **{LAKE: {"action": "reject", "hash": items[LAKE]["hash"], "note": "Needs a second source"},
                          PARK: {"action": "reject", "hash": items[PARK]["hash"], "note": "Too vague"},
                          RESORT_PARKS: {"action": "reject", "hash": items[RESORT_PARKS]["hash"]}})
    assert res.errors == []
    lake = yaml.safe_load((repo / ZONES).read_text())["zones"][0]["report"]
    assert lake["status"] == "draft" and lake["review_note"] == "Needs a second source" and "reviewed_date" not in lake
    parks = yaml.safe_load((repo / PARKS).read_text())["parks"]
    assert parks[0]["overview"]["review_note"] == "Too vague"            # replaced in place
    assert parks[1]["overview"]["review_note"] == "Rejected 2026-12-03"
    after = queue(repo)
    assert after[LAKE]["review_note"] == "Needs a second source" and after[LAKE]["hash"] == items[LAKE]["hash"]


def test_skip_does_nothing(repo):
    before = (repo / ZONES).read_bytes()
    res = decide(repo, **{LAKE: {"action": "skip"}})
    assert res.errors == [] and res.written == [] and (repo / ZONES).read_bytes() == before


def test_stale_hash_refused(repo):
    items = queue(repo)
    before = {p: (repo / p).read_bytes() for p in (ZONES, PARKS)}
    res = decide(repo, **{LAKE: {"action": "approve", "hash": "0" * 16},
                          PARK: {"action": "approve", "hash": items[PARK]["hash"]}})
    assert any("stale hash" in e for e in res.errors)
    assert {p: (repo / p).read_bytes() for p in before} == before     # nothing written, not even the good one
    # a newer text in the file makes the exported hash stale
    path = repo / ZONES
    path.write_text(path.read_text().replace("winter weekends", "winter evenings"))
    res = decide(repo, **{LAKE: {"action": "edit", "hash": items[LAKE]["hash"], "text": "Old decision."}})
    assert any("stale hash" in e for e in res.errors)
    assert "Old decision." not in path.read_text()


def test_unknown_key_and_bad_decisions_refused(repo):
    h = queue(repo)[LAKE]["hash"]
    cases = [
        ({f"{ZONES}#no-such-zone/report.summary": {"action": "approve", "hash": h}}, "unknown key"),
        ({LAKE: {"action": "publish", "hash": h}}, "action must be"),
        ({LAKE: {"action": "approve"}}, "hash is missing"),
        ({LAKE: {"action": "edit", "hash": h}}, "edit needs the new text"),
        ({LAKE: {"action": "approve", "hash": h, "txt": "typo"}}, "unknown decision fields"),
        ({REVIEWED: {"action": "approve", "hash": "x"}}, "not draft"),
    ]
    before = (repo / ZONES).read_bytes()
    for decisions, msg in cases:
        res = review.apply(repo, decisions, today=TODAY)
        assert any(msg in e for e in res.errors), (msg, res.errors)
        assert (repo / ZONES).read_bytes() == before
    assert review.apply(repo, ["not", "an", "object"]).errors
    p = repo / "dup.json"
    p.write_text('{"a": {"action": "skip"}, "a": {"action": "skip"}}')
    with pytest.raises(ValueError, match="listed twice"):
        review.read_decisions(p)


def test_dry_run_writes_nothing(repo):
    items = queue(repo)
    before = (repo / ZONES).read_bytes()
    res = review.apply(repo, {LAKE: {"action": "approve", "hash": items[LAKE]["hash"]},
                              PLATEAU: {"action": "skip"}}, dry_run=True, today=TODAY)
    assert res.errors == [] and res.written == []
    assert res.summary == {ZONES: {"approve": 1, "edit": 0, "reject": 0, "skip": 1}}
    assert (repo / ZONES).read_bytes() == before


def test_formatting_kept_byte_for_byte(repo):
    items = queue(repo)
    before = {p: (repo / p).read_text() for p in (ZONES, PARKS, EDITORIAL)}
    res = decide(repo, **{
        LAKE: {"action": "edit", "hash": items[LAKE]["hash"], "text": "One line now."},
        PLATEAU: {"action": "approve", "hash": items[PLATEAU]["hash"]},
        RESORT_PARKS: {"action": "reject", "hash": items[RESORT_PARKS]["hash"], "note": "Count unclear"},
        RESORT: {"action": "edit", "hash": items[RESORT]["hash"], "text": "Fixture Peak sits above a quiet town."}})
    assert res.errors == []
    removed, added = changed_lines(before[ZONES], (repo / ZONES).read_text())
    assert removed == ["    status: draft   # waiting for the owner\n",
                       "    summary: Fixture Review Lake is a wide frozen lake where the club meets on winter weekends. The text wraps\n",
                       "      onto a second line as a plain scalar.\n",
                       "    status: draft\n"]
    assert added == ["    status: reviewed   # waiting for the owner\n", "    reviewed_date: 2026-12-03\n",
                     "    summary: One line now.\n", "    status: reviewed\n", "    reviewed_date: 2026-12-03\n"]
    removed, added = changed_lines(before[PARKS], (repo / PARKS).read_text())
    assert removed == [] and added == ["      review_note: Count unclear\n"]
    removed, added = changed_lines(before[EDITORIAL], (repo / EDITORIAL).read_text())
    assert removed == ["    overview_md: |\n", "      Fixture Peak sits above a fixture town.\n", "    status: draft\n"]
    assert added == ["    overview_md: Fixture Peak sits above a quiet town.\n", "    status: reviewed\n",
                     "    reviewed_date: 2026-12-03\n"]
    # every other value equals the original load
    old = yaml.safe_load(before[ZONES])
    new = yaml.safe_load((repo / ZONES).read_text())
    assert new["sources"] == old["sources"] and new["zones"][2] == old["zones"][2]
    assert {k: v for k, v in new["zones"][0].items() if k != "report"} == {k: v for k, v in old["zones"][0].items() if k != "report"}


def test_edit_file_reload_check(repo):
    text = (repo / ZONES).read_text()
    item = next(i for i in review.collect(repo)[0] if i.key == LAKE)
    new, _ = review.edit_file(text, [(item, {"action": "edit", "text": 'Quotes " and: colons # here', "hash": item.hash})], TODAY)
    assert yaml.safe_load(new)["zones"][0]["report"]["summary"] == 'Quotes " and: colons # here'
    block = text[text.index("  report:\n    status: draft   #"):text.index("- status: established\n  id: fixture-review-plateau-co")]
    flow = text.replace(block, "  report: {status: draft, summary: Short., source_ids: [fixture-rv-club]}\n")
    with pytest.raises(ValueError, match="flow style"):
        review.edit_file(flow, [(item, {"action": "approve", "hash": item.hash})], TODAY)


def test_too_long_text_refused(repo):
    items = queue(repo)
    shutil.copytree(REPO / "config", repo / "config")
    limit = load_config(repo / "config").definitions.freestyle.limits.summary_max_chars
    res = decide(repo, **{PARK: {"action": "edit", "hash": items[PARK]["hash"], "text": "Long text. " * (limit // 10 + 1)}})
    assert any("characters" in e for e in res.errors)
    assert "Long text." not in (repo / PARKS).read_text()


def test_build_loaders_accept_an_applied_file(repo):
    items = queue(repo)
    res = decide(repo, **{
        LAKE: {"action": "approve", "hash": items[LAKE]["hash"]},
        PLATEAU: {"action": "reject", "hash": items[PLATEAU]["hash"], "note": "Check the source"},
        PARK: {"action": "edit", "hash": items[PARK]["hash"], "text": "Fixture Review Park has fast tow laps."},
        RESORT_PARKS: {"action": "approve", "hash": items[RESORT_PARKS]["hash"], "note": "Fine"},
        CLUSTER: {"action": "approve", "hash": items[CLUSTER]["hash"]},
        RESORT: {"action": "edit", "hash": items[RESORT]["hash"], "text": "Fixture Peak sits above a quiet town."}})
    assert res.errors == []
    cfg = load_config(REPO / "config")
    raw = repo / "data" / "raw"
    places = {"alpha-peak": ev.ResortPlace("Alpha Peak", "CO", 39.64, -106.37, "fixture-location")}
    reg = SourceRegistry()
    zones, errors, _ = sk.load_snowkite(raw, reg, ev.EventsData(), places, cfg.definitions.snowkite)
    assert errors == []
    out = sk.compile_snowkite(zones, cfg.definitions.snowkite, None, {"version": 1, "generated_at": "2026-12-03T00:00:00Z"})
    lake = next(z for z in out["zones"] if z["id"] == "fixture-review-lake-mn")
    assert lake["report"]["summary"].startswith("Fixture Review Lake") and out["summaries_waiting"] == 1
    parks, errors, _ = fs.load_freestyle(raw, SourceRegistry(), places, cfg.definitions.freestyle)
    assert errors == []
    assert {p.id: p.overview.status for p in parks.parks} == {"alpha-peak-review-park": "reviewed",
                                                              "alpha-peak-review-parks": "reviewed"}
    data, errors = load_editorial(raw, SourceRegistry(), {"fixture-peak"}, {"i70-corridor"})
    assert errors == [] and {e.entry.id: e.entry.status for e in data.entries} == {"i70-corridor": "reviewed",
                                                                                  "fixture-peak": "reviewed"}
    assert data.reviewed("resort")["fixture-peak"].reviewed_date == TODAY


def test_cli(repo, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(review, "REPO_ROOT", repo)
    out = tmp_path / "out" / "queue.json"
    assert review.main(["export", "--out", str(out)]) == 0
    q = json.loads(out.read_text())
    lake = next(i for i in q["items"] if i["key"] == LAKE)
    dec = tmp_path / "decisions.json"
    dec.write_text(json.dumps({LAKE: {"action": "approve", "hash": lake["hash"]}}))
    assert review.main(["apply", str(dec), "--dry-run"]) == 0
    assert "dry run" in capsys.readouterr().out
    assert review.main(["apply", str(dec), "--date", "2026-12-03"]) == 0
    assert yaml.safe_load((repo / ZONES).read_text())["zones"][0]["report"]["status"] == "reviewed"
    assert review.main(["apply", str(dec)]) == 1      # no longer a draft
    assert "not draft" in capsys.readouterr().err
