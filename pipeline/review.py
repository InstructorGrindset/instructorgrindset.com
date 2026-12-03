"""Review queue for draft editorial text: export every draft to one JSON file, apply the owner's decisions in place.

    python -m pipeline.review export --out <path>
    python -m pipeline.review apply <decisions.json> [--dry-run] [--date YYYY-MM-DD]

Drafts covered (every place a draft text waits behind ``status: draft``):

* snowkite_zone             data/raw/snowkite/zones_*.yaml   zones[].report.summary
* freestyle_park            data/raw/freestyle/*.yaml        parks[].overview.summary (scope park)
* freestyle_resort_summary  data/raw/freestyle/*.yaml        parks[].overview.summary (scope resort)
* resort_editorial          data/raw/editorial/*.yaml        entries[].overview_md (target resort)
* cluster_editorial         data/raw/editorial/*.yaml        entries[].overview_md (target cluster)

The ``status: draft`` lines in data/raw/tier_a are batch statuses of resort records (each record carries its own
``tier_a_status``), not text, so they are out of scope.

The export file holds draft text, so it is refused under data/build, map/ or any other folder the site publishes.
``apply`` edits the raw YAML with minimal line edits (the status value, the text value, one inserted line per new key),
reloads the file and checks that every other value equals the original load before anything is written. Unknown keys,
records that are no longer drafts and stale hashes refuse the whole run. Contract: docs/map/REVIEW.md.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import fnmatch
import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "pipeline"

REPO_ROOT = Path(__file__).resolve().parent.parent
ACTIONS = ("approve", "edit", "reject", "skip")
DECISION_KEYS = {"action", "text", "note", "hash"}
FACT_MAX_CHARS = 200
FACTS_MAX = 8
_META = {"source_id", "as_of", "confidence", "note"}


# ------------------------------------------------------------------ specs
@dataclass(frozen=True)
class Spec:
    folder: str                       # under data/raw
    pattern: str                      # file glob in that folder
    list_key: str                     # the top level list of records
    block: tuple[str, ...]            # path from the record to the mapping that holds `status`
    text_field: str                   # the draft text inside that mapping
    extra_fields: tuple[str, ...]     # further draft text fields of the same mapping (read only here)
    kind: Callable[[dict], str]
    facts: tuple[str, ...]            # record fields shown to the reviewer, in this order
    limit: Optional[Callable[[Any], int]] = None   # the text's character limit from config, if any


SPECS: tuple[Spec, ...] = (
    Spec("snowkite", "zones_*.yaml", "zones", ("report",), "summary", (), lambda r: "snowkite_zone",
         ("kind", "surface", "location", "terrain", "wind", "snow_ice", "months", "elevation_ft", "access", "hazards",
          "website"),
         lambda d: d.snowkite.limits.summary_max_chars),
    Spec("freestyle", "*.yaml", "parks", ("overview",), "summary", (),
         lambda r: "freestyle_resort_summary" if r.get("scope") == "resort" else "freestyle_park",
         ("theme", "difficulty", "size", "halfpipe", "uphill", "feature_style", "jump_shape", "builder", "park_pass",
          "night", "limits", "website"),
         lambda d: d.freestyle.limits.summary_max_chars),
    Spec("editorial", "*.yaml", "entries", (), "overview_md", ("culture_md", "alexandre_take_md"),
         lambda r: f"{r.get('target')}_editorial", ()),
)
KIND_ORDER = ("snowkite_zone", "freestyle_park", "freestyle_resort_summary", "resort_editorial", "cluster_editorial")


@dataclass
class Item:
    spec: Spec
    path: Path
    rel: str
    index: int            # position in the record list
    record: dict
    batch: dict
    status: Any
    kind: str

    @property
    def record_key(self) -> str:
        rid = str(self.record.get("id"))
        return f"{self.record.get('target')}:{rid}" if self.spec.folder == "editorial" else rid

    @property
    def field_path(self) -> str:
        return ".".join(self.spec.block + (self.spec.text_field,))

    @property
    def key(self) -> str:
        return f"{self.rel}#{self.record_key}/{self.field_path}"

    @property
    def block(self) -> dict:
        b = self.record
        for k in self.spec.block:
            b = b[k]
        return b

    @property
    def text(self) -> str:
        return self.block.get(self.spec.text_field) or ""

    def texts(self) -> dict[str, str]:
        b = self.block
        return {f: b[f] for f in (self.spec.text_field,) + self.spec.extra_fields if isinstance(b.get(f), str)}

    @property
    def hash(self) -> str:
        return text_hash(self.texts())


def text_hash(texts: dict[str, str]) -> str:
    """Hash of the draft text. One text field hashes as the text itself; several as their sorted JSON."""
    payload = next(iter(texts.values())) if len(texts) == 1 else json.dumps(texts, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _rel(path: Path, repo: Path) -> str:
    try:
        return path.relative_to(repo).as_posix()
    except ValueError:
        return path.as_posix()


def collect(repo: Path) -> tuple[list[Item], list[str]]:
    """Every status block of every spec (draft or not), in file order. Returns (items, errors)."""
    items: list[Item] = []
    errors: list[str] = []
    raw = repo / "data" / "raw"
    for spec in SPECS:
        folder = raw / spec.folder
        if not folder.is_dir():
            continue
        for p in sorted(x for x in folder.glob(spec.pattern) if x.is_file()):
            try:
                data = yaml.safe_load(p.read_text(encoding="utf-8"))
            except yaml.YAMLError as e:
                errors.append(f"{_rel(p, repo)}: YAML parse error: {e}")
                continue
            if not isinstance(data, dict) or not isinstance(data.get(spec.list_key), list):
                continue
            for i, rec in enumerate(data[spec.list_key]):
                if not isinstance(rec, dict):
                    continue
                b: Any = rec
                for k in spec.block:
                    b = b.get(k) if isinstance(b, dict) else None
                if not isinstance(b, dict) or "status" not in b:
                    continue
                items.append(Item(spec, p, _rel(p, repo), i, rec, data, b.get("status"), spec.kind(rec)))
    return items, errors


# ----------------------------------------------------------------- export
def _sources(repo: Path) -> dict[str, dict]:
    """Every source declared in a top level `sources` list under data/raw (one folder level deep)."""
    out: dict[str, dict] = {}
    raw = repo / "data" / "raw"
    if not raw.is_dir():
        return out
    for p in sorted(raw.glob("*/*.y*ml")):
        try:
            text = p.read_text(encoding="utf-8")
            if "sources:" not in text:
                continue
            data = yaml.safe_load(text)
        except (yaml.YAMLError, UnicodeDecodeError, OSError):
            continue
        if isinstance(data, dict) and isinstance(data.get("sources"), list):
            for s in data["sources"]:
                if isinstance(s, dict) and s.get("id") and s["id"] not in out:
                    out[s["id"]] = {"id": s["id"], "title": s.get("title"), "url": s.get("url")}
    return out


def _names(repo: Path) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, list[str]]]]:
    """Resort id -> (name, state) and cluster id -> (name, states), from the compiled resorts (else the Tier A
    research) and config/clusters.yaml."""
    resorts: dict[str, tuple[str, str]] = {}
    for p in sorted((repo / "data" / "raw" / "tier_a").glob("*.yaml")):
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        for r in data.get("resorts") or []:
            if isinstance(r, dict) and r.get("id"):
                resorts[r["id"]] = (r.get("name") or r["id"], r.get("state") or "")
    geo = repo / "data" / "build" / "resorts.geojson"
    if geo.is_file():
        try:
            for f in json.loads(geo.read_text(encoding="utf-8")).get("features", []):
                pr = f.get("properties") or {}
                if pr.get("id"):
                    resorts[pr["id"]] = (pr.get("name") or pr["id"], pr.get("state") or "")
        except (json.JSONDecodeError, AttributeError):
            pass
    clusters: dict[str, tuple[str, list[str]]] = {}
    cfg = repo / "config" / "clusters.yaml"
    if cfg.is_file():
        try:
            for c in (yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}).get("clusters") or []:
                if isinstance(c, dict) and c.get("id"):
                    clusters[c["id"]] = (c.get("name") or c["id"], list(c.get("states") or []))
        except yaml.YAMLError:
            pass
    return resorts, clusters


def _title(item: Item, resorts, clusters) -> str:
    r = item.record
    if item.spec.folder == "snowkite":
        return ", ".join(x for x in (r.get("name"), r.get("state")) if x)
    if item.spec.folder == "freestyle":
        rname, state = resorts.get(r.get("resort_id"), (r.get("resort_id"), ""))
        name = r.get("name")
        parts = [rname] if item.kind == "freestyle_resort_summary" and name == rname else [name, rname]
        return ", ".join(str(x) for x in parts + [state] if x)
    if r.get("target") == "cluster":
        name, states = clusters.get(r.get("id"), (r.get("id"), []))
        return f"{name} ({', '.join(states)})" if states else str(name)
    name, state = resorts.get(r.get("id"), (r.get("id"), ""))
    return ", ".join(str(x) for x in (name, state) if x)


def _short(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= FACT_MAX_CHARS else text[:FACT_MAX_CHARS - 3].rstrip() + "..."


def _fact_value(v: Any) -> Optional[str]:
    if v is None or v == [] or v == {}:
        return None
    if isinstance(v, list):
        if all(not isinstance(x, (dict, list)) for x in v):
            return ", ".join(str(x) for x in v)
        return "; ".join(filter(None, (_fact_value(x) for x in v)))
    if isinstance(v, dict):
        if "lat" in v and "lon" in v:
            return f"{v['lat']}, {v['lon']}" + (f" ({v['precision']})" if v.get("precision") else "")
        if "value" in v:
            return _fact_value(v["value"])
        parts = [f"{k.replace('_', ' ')}: {_fact_value(x)}" for k, x in v.items()
                 if k not in _META and _fact_value(x) is not None]
        return "; ".join(parts) or None
    return str(v)


def _facts(item: Item) -> list[dict]:
    out = []
    for k in item.spec.facts:
        v = item.record.get(k)
        text = _fact_value(v)
        if text is None:
            continue
        sid = v.get("source_id") if isinstance(v, dict) else (
            v[0].get("source_id") if isinstance(v, list) and v and isinstance(v[0], dict) else None)
        fact = {"field": k, "value": _short(text)}
        if sid:
            fact["source_id"] = sid
        out.append(fact)
        if len(out) >= FACTS_MAX:
            break
    return out


def _as_of(record: dict) -> Optional[str]:
    """The newest `as_of` among the record's cited blocks."""
    found: list[str] = []

    def walk(o: Any) -> None:
        if isinstance(o, dict):
            if o.get("as_of") is not None:
                found.append(str(o["as_of"]))
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(record)
    return max(found) if found else None


def _limits(repo: Path) -> Optional[Any]:
    try:
        from pipeline.config import load_config
        return load_config(repo / "config").definitions
    except Exception:   # a missing or unreadable config only drops the limits from the export
        return None


def export_items(repo: Path) -> dict:
    """The review queue: a header and one entry per draft."""
    items, errors = collect(repo)
    if errors:
        raise ValueError("; ".join(errors))
    sources = _sources(repo)
    resorts, clusters = _names(repo)
    defs = _limits(repo)
    drafts = [i for i in items if i.status == "draft"]
    drafts.sort(key=lambda i: (KIND_ORDER.index(i.kind) if i.kind in KIND_ORDER else 99, i.rel, i.index))
    counts: dict[str, int] = {}
    out_items = []
    for it in drafts:
        counts[it.kind] = counts.get(it.kind, 0) + 1
        block = it.block
        entry: dict[str, Any] = {
            "key": it.key, "kind": it.kind, "title": _title(it, resorts, clusters), "file": it.rel,
            "record_id": it.record.get("id"), "field": it.field_path, "text": it.text, "hash": it.hash,
        }
        extra = {f: t for f, t in it.texts().items() if f != it.spec.text_field}
        if extra:
            entry["other_texts"] = extra
        if defs is not None and it.spec.limit is not None:
            entry["max_chars"] = it.spec.limit(defs)
        if block.get("review_note"):
            entry["review_note"] = block["review_note"]
        entry["sources"] = [sources.get(s, {"id": s, "title": None, "url": None}) for s in block.get("source_ids") or []]
        entry["as_of"] = _as_of(it.record)
        rd = it.batch.get("researched_date")
        entry["researched_date"] = str(rd) if rd is not None else None
        entry["facts"] = _facts(it)
        out_items.append(entry)
    return {
        "review_queue": 1,
        "generated_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "total": len(out_items),
        "counts": {k: counts[k] for k in sorted(counts, key=lambda k: KIND_ORDER.index(k) if k in KIND_ORDER else 99)},
        "decisions_format": {
            "<key>": {"action": "approve | edit | reject | skip", "hash": "<hash from this file>",
                      "text": "<new text, edit only>", "note": "<optional note, recorded as review_note>"}},
        "apply": "python -m pipeline.review apply <decisions.json> [--dry-run]",
        "items": out_items,
    }


def _site_root(path: Path) -> Optional[Path]:
    """The published site root (a folder holding CNAME and _config.yml) that contains `path`, if any."""
    for d in [path] + list(path.parents):
        if (d / "CNAME").is_file() and (d / "_config.yml").is_file():
            return d
    return None


def check_out_path(out: Path) -> Optional[str]:
    """Why `out` would publish draft text, or None when it is a private place to write."""
    out = out.resolve()
    root = _site_root(out.parent)
    if root is None:
        return None
    rel = out.relative_to(root).as_posix()
    if rel == "map" or rel.startswith(("map/", "data/build/")) or rel == "data/build":
        return f"{out} is under {'map/' if rel.startswith('map') else 'data/build/'}, which the site publishes"
    try:
        exclude = (yaml.safe_load((root / "_config.yml").read_text(encoding="utf-8")) or {}).get("exclude") or []
    except yaml.YAMLError:
        exclude = []
    for pat in exclude:
        pat = str(pat).rstrip("/")
        if "*" in pat:
            continue
        if rel == pat or rel.startswith(pat + "/"):
            return None
    return (f"{out} is inside the published site {root} and outside every folder _config.yml excludes; "
            f"write it outside the repository (for example a scratch folder)")


def export(repo: Path, out: Path) -> dict:
    why = check_out_path(out)
    if why:
        raise PermissionError(f"refusing to write the review queue: {why}. Drafts never get published.")
    queue = export_items(repo)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(queue, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return queue


# ------------------------------------------------------------------ apply
@dataclass
class Result:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    summary: dict[str, dict[str, int]] = field(default_factory=dict)   # file -> action -> count
    written: list[str] = field(default_factory=list)


def _no_duplicates(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"key listed twice: {k}")
        out[k] = v
    return out


def read_decisions(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_duplicates)


def _check_decision(key: str, d: Any) -> Optional[str]:
    if not isinstance(d, dict):
        return f"{key}: a decision is an object with action and hash"
    extra = set(d) - DECISION_KEYS
    if extra:
        return f"{key}: unknown decision fields {sorted(extra)} (allowed: {sorted(DECISION_KEYS)})"
    if d.get("action") not in ACTIONS:
        return f"{key}: action must be one of {', '.join(ACTIONS)}"
    if d["action"] == "skip":
        return None
    if not isinstance(d.get("hash"), str) or not d["hash"]:
        return f"{key}: hash is missing (copy it from the export)"
    if d["action"] == "edit" and (not isinstance(d.get("text"), str) or not d["text"].strip()):
        return f"{key}: edit needs the new text"
    if d["action"] != "edit" and d.get("text") is not None:
        return f"{key}: text belongs to edit only"
    if d.get("note") is not None and (not isinstance(d["note"], str) or not d["note"].strip()):
        return f"{key}: note must be text"
    return None


def _scalar(s: str) -> str:
    """One line YAML scalar for `s`: plain when it reads back unchanged, else double quoted."""
    if s == s.strip() and "\n" not in s and s:
        try:
            if yaml.safe_load(f"k: {s}\n") == {"k": s}:
                return s
        except yaml.YAMLError:
            pass
    return json.dumps(s, ensure_ascii=False)


def _get(node: yaml.MappingNode, key: str):
    for k, v in node.value:
        if isinstance(k, yaml.ScalarNode) and k.value == key:
            return k, v
    return None


def _eol(text: str, i: int) -> int:
    """Index just after the newline that ends the line holding index i (len(text) at the end)."""
    j = text.find("\n", i)
    return len(text) if j < 0 else j + 1


def _value_span(text: str, v: yaml.Node) -> tuple[int, int, str]:
    """(start, end, kept tail) of a scalar value. A block scalar's span ends after its newlines; keep them."""
    s, e = v.start_mark.index, v.end_mark.index
    span = text[s:e]
    tail = span[len(span.rstrip("\n")):] if isinstance(v, yaml.ScalarNode) and v.style in ("|", ">") else ""
    return s, e, tail


def _block_node(root: yaml.Node, item: Item) -> yaml.MappingNode:
    if not isinstance(root, yaml.MappingNode):
        raise ValueError("the file is no longer a mapping")
    hit = _get(root, item.spec.list_key)
    if hit is None or not isinstance(hit[1], yaml.SequenceNode) or len(hit[1].value) <= item.index:
        raise ValueError(f"no {item.spec.list_key} list")
    node = hit[1].value[item.index]
    for k in item.spec.block:
        h = _get(node, k) if isinstance(node, yaml.MappingNode) else None
        if h is None:
            raise ValueError(f"no {k} block")
        node = h[1]
    if not isinstance(node, yaml.MappingNode):
        raise ValueError("the status block is not a mapping")
    if node.flow_style:
        raise ValueError("the status block is written in flow style ({...}); edit it by hand")
    return node


def edit_file(text: str, edits: list[tuple[Item, dict]], today: dt.date) -> tuple[str, list[str]]:
    """Apply decisions to one file's text with minimal line edits. Returns (new text, warnings). Raises ValueError
    when the file cannot be edited safely or the reload check fails."""
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    original = yaml.safe_load(text)
    expected = copy.deepcopy(original)
    spans: list[tuple[int, int, str]] = []
    warnings: list[str] = []
    for item, d in edits:
        action = d["action"]
        if action == "skip":
            continue
        node = _block_node(root, item)
        exp_block = expected[item.spec.list_key][item.index]
        for k in item.spec.block:
            exp_block = exp_block[k]
        status = _get(node, "status")
        if status is None or not isinstance(status[1], yaml.ScalarNode):
            raise ValueError(f"{item.key}: no status line")
        sk, sv = status
        if sv.start_mark.line != sv.end_mark.line:
            raise ValueError(f"{item.key}: the status value spans several lines; edit it by hand")
        indent = " " * sk.start_mark.column
        insert: list[str] = []

        def set_key(name: str, value: str, typed: Any) -> None:
            hit = _get(node, name)
            if hit is not None:
                k, v = hit
                if not isinstance(v, yaml.ScalarNode) or v.start_mark.line != v.end_mark.line or v.style in ("|", ">"):
                    raise ValueError(f"{item.key}: {name} spans several lines; edit it by hand")
                spans.append((v.start_mark.index, v.end_mark.index, value))
            else:
                insert.append(f"{indent}{name}: {value}\n")
            exp_block[name] = typed

        note = d.get("note")
        if action in ("approve", "edit"):
            spans.append((sv.start_mark.index, sv.end_mark.index, "reviewed"))
            exp_block["status"] = "reviewed"
            set_key("reviewed_date", today.isoformat(), today)
            if action == "edit":
                tk = _get(node, item.spec.text_field)
                if tk is None or not isinstance(tk[1], yaml.ScalarNode):
                    raise ValueError(f"{item.key}: no {item.spec.text_field} value")
                s, e, tail = _value_span(text, tk[1])
                new_text = d["text"].strip()
                spans.append((s, e, _scalar(new_text) + tail))
                exp_block[item.spec.text_field] = new_text
            if note:
                set_key("review_note", _scalar(note.strip()), note.strip())
            elif _get(node, "review_note") is not None:
                k, v = _get(node, "review_note")
                start = text.rfind("\n", 0, k.start_mark.index) + 1
                if text[start:k.start_mark.index].strip() == "" and v.end_mark.line == k.start_mark.line:
                    spans.append((start, _eol(text, v.end_mark.index), ""))
                    del exp_block["review_note"]
                else:
                    warnings.append(f"{item.key}: kept the earlier review_note (edit it by hand)")
        elif action == "reject":
            msg = (note or "").strip() or f"Rejected {today.isoformat()}"
            set_key("review_note", _scalar(msg), msg)
        if insert:
            at = _eol(text, sv.end_mark.index)
            pre = "" if at == 0 or text[at - 1] == "\n" else "\n"
            spans.append((at, at, pre + "".join(insert)))
    spans.sort(key=lambda s: (s[0], s[1]))
    for a, b in zip(spans, spans[1:]):
        if b[0] < a[1]:
            raise ValueError("two edits overlap in one file; apply the decisions in two runs")
    new = text
    for s, e, repl in reversed(spans):
        new = new[:s] + repl + new[e:]
    if yaml.safe_load(new) != expected:
        raise ValueError("the reloaded file differs from the expected values; nothing was written")
    return new, warnings


def _copy_warnings(key: str, text: str) -> list[str]:
    from pipeline.schemas.editorial import lint_text
    errors, warns = lint_text(text)
    return [f"{key}: {w}" for w in errors + warns]


def _validate_block(item: Item, block: dict, defs: Any) -> list[str]:
    """Errors the build would raise for the edited block (schema and the text limit)."""
    from pydantic import ValidationError

    if item.spec.folder == "snowkite":
        from pipeline.schemas.snowkite import Report as Model
    elif item.spec.folder == "freestyle":
        from pipeline.schemas.freestyle import Overview as Model
    else:
        from pipeline.schemas.editorial import EditorialEntry as Model
    errs = []
    try:
        Model.model_validate(block)
    except ValidationError as e:
        errs += [f"{item.key}: {'.'.join(map(str, m['loc'])) or '(block)'}: {m['msg']}" for m in e.errors()]
    if defs is not None and item.spec.limit is not None:
        limit = item.spec.limit(defs)
        n = len(" ".join(str(block.get(item.spec.text_field) or "").split()))
        if n > limit:
            errs.append(f"{item.key}: text has {n} characters; the build allows {limit}")
    return errs


def apply(repo: Path, decisions: Any, *, dry_run: bool = False, today: Optional[dt.date] = None) -> Result:
    """Check every decision, edit every touched file in memory, verify, then write (unless dry_run). Any error
    refuses the whole run and writes nothing."""
    today = today or dt.date.today()
    res = Result()
    if not isinstance(decisions, dict):
        res.errors.append("decisions must be a JSON object of {key: decision}")
        return res
    items, errors = collect(repo)
    res.errors += errors
    by_key = {i.key: i for i in items}
    per_file: dict[Path, list[tuple[Item, dict]]] = {}
    for key, d in decisions.items():
        why = _check_decision(key, d)
        if why:
            res.errors.append(why)
            continue
        item = by_key.get(key)
        if item is None:
            res.errors.append(f"{key}: unknown key (no such record and field in data/raw; export again)")
            continue
        rel = item.rel
        res.summary.setdefault(rel, {a: 0 for a in ACTIONS})[d["action"]] += 1
        if d["action"] == "skip":
            continue
        if item.status != "draft":
            res.errors.append(f"{key}: status is {item.status!r}, not draft; export again")
            continue
        if d["hash"] != item.hash:
            res.errors.append(f"{key}: stale hash (the text changed since the export); export again")
            continue
        if d["action"] == "edit":
            res.warnings += _copy_warnings(key, d["text"])
        per_file.setdefault(item.path, []).append((item, d))
    if res.errors:
        return res
    defs = _limits(repo)
    new_texts: dict[Path, str] = {}
    for path, edits in per_file.items():
        raw = path.read_bytes().decode("utf-8")
        try:
            new, warns = edit_file(raw, edits, today)
        except (ValueError, yaml.YAMLError) as e:
            res.errors.append(f"{_rel(path, repo)}: {e}")
            continue
        res.warnings += warns
        reloaded = yaml.safe_load(new)
        for item, _ in edits:
            block = reloaded[item.spec.list_key][item.index]
            for k in item.spec.block:
                block = block[k]
            res.errors += _validate_block(item, block, defs)
        new_texts[path] = new
    if res.errors or dry_run:
        return res
    for path, new in new_texts.items():
        path.write_bytes(new.encode("utf-8"))
        res.written.append(_rel(path, repo))
    return res


# -------------------------------------------------------------------- cli
def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Review queue for draft editorial text.")
    sub = ap.add_subparsers(dest="command", required=True)
    e = sub.add_parser("export", help="write every draft to one JSON file")
    e.add_argument("--out", required=True, type=Path)
    a = sub.add_parser("apply", help="apply review decisions to data/raw")
    a.add_argument("decisions", type=Path)
    a.add_argument("--dry-run", action="store_true")
    a.add_argument("--date", type=dt.date.fromisoformat, default=None, help="reviewed_date (default today)")
    args = ap.parse_args(argv)

    if args.command == "export":
        try:
            queue = export(REPO_ROOT, args.out)
        except (PermissionError, ValueError) as err:
            print(str(err), file=sys.stderr)
            return 1
        counts = ", ".join(f"{k} {v}" for k, v in queue["counts"].items()) or "none"
        print(f"wrote {queue['total']} drafts to {args.out} ({counts})")
        return 0

    try:
        decisions = read_decisions(args.decisions)
    except (OSError, ValueError) as err:
        print(f"cannot read {args.decisions}: {err}", file=sys.stderr)
        return 1
    res = apply(REPO_ROOT, decisions, dry_run=args.dry_run, today=args.date)
    for f, c in sorted(res.summary.items()):
        print(f"{f}: " + ", ".join(f"{a} {c[a]}" for a in ACTIONS))
    for w in res.warnings:
        print(f"warning: {w}")
    if res.errors:
        for err in res.errors:
            print(f"error: {err}", file=sys.stderr)
        print("nothing was written", file=sys.stderr)
        return 1
    if args.dry_run:
        print("dry run: nothing was written")
    else:
        print(f"updated {len(res.written)} file(s); run python pipeline/build.py to publish the reviewed text")
    return 0


if __name__ == "__main__":
    sys.exit(main())
