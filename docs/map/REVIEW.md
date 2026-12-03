# Reviewing draft text

Draft editorial text stays hidden behind `status: draft` until the owner reviews it. `pipeline/review.py` gathers every
draft into one file for review and writes the decisions back into `data/raw`.

## What it covers

| kind | where | text |
|---|---|---|
| `snowkite_zone` | `data/raw/snowkite/zones_*.yaml` | `zones[].report.summary` |
| `freestyle_park` | `data/raw/freestyle/*.yaml` | `parks[].overview.summary` |
| `freestyle_resort_summary` | `data/raw/freestyle/*.yaml` | `parks[].overview.summary` of a `scope: resort` record |
| `resort_editorial`, `cluster_editorial` | `data/raw/editorial/*.yaml` | `entries[].overview_md` |

The `status: draft` lines in `data/raw/tier_a` are batch statuses of resort records. Each record carries its own
`tier_a_status`, so they hold no draft text.

## Flow

1. `python -m pipeline.review export --out <path>` writes the queue: a header with counts by kind and one item per
   draft with its `key` (file, record id, field), `kind`, `title`, `text`, `hash`, cited `sources` (title and URL),
   `as_of`, and a few sourced `facts` from the record. Write it outside the repository. The command refuses
   `data/build`, `map` and every other folder the site publishes.
2. Write a decisions file, one entry per key:

   ```json
   {"data/raw/snowkite/zones_rockies.yaml#dillon-reservoir-co/report.summary":
     {"action": "edit", "hash": "<hash from the export>", "text": "New text.", "note": "optional"}}
   ```

   `approve` sets `status: reviewed` and `reviewed_date`. `edit` replaces the text and does the same. `reject` keeps
   the draft and records `review_note` (the note, or "Rejected <date>"). `skip` changes nothing. A `note` on approve or
   edit is kept as `review_note`.
3. `python -m pipeline.review apply <decisions.json> --dry-run` prints a summary per file. Run it again without
   `--dry-run` to write.
4. `python pipeline/build.py` publishes the reviewed text.

## Safety rules

* An unknown key, a record that is no longer a draft or a hash that no longer matches the text refuses the whole run.
  Nothing is written. Export again and redo those decisions.
* Edits change only the status line, the text lines and one inserted line per new key. The file is reloaded and every
  other value must equal the original load before anything is written.
* Hyphens, em dashes and negative definitions in edited text are warnings. A text over the build's length limit, or
  any other value the build would reject, is an error.
