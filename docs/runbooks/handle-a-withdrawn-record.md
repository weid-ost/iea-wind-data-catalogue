---
type: runbook
id: RUN-handle-a-withdrawn-record
status: current
date: 2026-08-31
related: [adr-0027-withdrawn-records-are-retained, adr-0037-events-are-the-source-of-truth, correct-a-record, record-format, adr-0042-the-concept-doi-is-the-record]
tags: [runbook, lifecycle, link-rot]
last_executed: 2026-08-31
---

# Runbook — handle a withdrawn record

**Goal:** record that an artifact has vanished upstream, while keeping the
record, the page and the URL.
**Governed by:** [[adr-0027-withdrawn-records-are-retained]].

---

## 0. The rule

**Withdrawn records are kept, never deleted.** Link rot is the failure mode a
catalogue exists to fight; silently dropping records makes it worse. Anyone who
cited `/record/<slug>/` must still land somewhere that explains what happened.

## 1. Recognise the case

| Signal | Fixture | This runbook applies? |
|---|---|---|
| DOI resolves to a Zenodo tombstone page | `zen-12` | **yes** |
| upstream API returns 404/410 for a record it previously returned | — | **yes** |
| GitHub repository deleted | — | **yes** |
| GitHub repository *archived* | `gh-05` | no — mark archived, keep listing it |
| GitHub repository renamed or transferred | `gh-07` | no — follow the redirect; the identity key must survive |
| DataCite marks the DOI inactive (`isActive: false`) | — | no — the DataCite adapter withdraws the record itself |
| Crossref records a retraction of the work (`update-to` naming its own DOI) | `cr-07` | no — the Crossref adapter withdraws the record itself and flags it retracted (`extra.crossref_retraction`) |
| a task page 404s | `iea-12` | no — existing records are retained; the page gets a `page_unreachable` notice and the source is read in part. Only if every configured Task page fails is the *source* unreachable |
| the record is noise and should not be listed | — | no — that is `suppressed`, see [[correct-a-record]] §3.5 |
| the whole source is behind an auth wall | `wdh-07` | no — the adapter disables itself; existing records untouched |

Only the first three are withdrawals you record by hand; the next two are recorded by the adapters. **A source being unreachable is never
withdrawal** — an adapter that cannot reach its API must not conclude that every
record it used to see has vanished. If you are writing adapter code, withdrawal
must come from a positive upstream signal (a tombstone, a 410, an explicit
withdrawn flag), never from absence in a listing you could not fetch.

## 2. Append the withdrawal event

```sh
uv run python - <<'PY'
from harvest.events import withdraw

withdraw(
    "10.5072/zenodo.1234566",             # the IDENTITY KEY, not the slug
    source_system="zenodo",
    note="DOI resolves to a Zenodo tombstone page; checked 2026-08-31",
)
PY
```

Then rebuild:

```sh
make materialize
make validate
```

**Verified** — the record is materialised, not deleted, and carries:

```json
{ "key": "lifecycle_state", "value": "withdrawn" },
{ "key": "withdrawn",       "value": "true" },
{ "key": "withdrawn_at",    "value": "2026-08-31T20:45:06Z" }
```

while `"state": "active"` — because CKAN's `state: deleted` means "hidden and
purgeable", which is exactly what ADR-0027 forbids ([[record-format]] §4.3).

## 3. What the site must do

- Render the **withdrawal banner** `role="status"` at the top of `<main>`
  (fixture `r-04`).
- **Keep the page and keep the URL.** No redirect, no 404, no removal from the
  sitemap.
- Never imply the artifact is downloadable.
- The record may legitimately still appear in search; it must be visibly marked
  when it does.

## 4. Reversal

If the artifact reappears, do **not** delete the withdrawal event. A
withdrawal belongs to the system that recorded it, and only a later `scraped`
event **from that system** whose `source.withdrawn` is `false` clears it
(`harvest.events.resolve`). A scrape from any other system, or one that says
nothing about `withdrawn`, leaves it standing. Two consequences:

- **Always pass `source_system` to `withdraw()`.** A withdrawal recorded
  without one belongs to no system, and no scrape can ever clear it.
- **A re-harvest clears it only if the source key has moved.** An artifact
  that reappears exactly as it was before writes no scrape (ADR-0026), and so
  stays withdrawn. To force it, append a `scraped` event for that system,
  carrying its full source block with `withdrawn: false` (a scrape replaces
  the system's whole block), rather than editing the log.

## 5. What must never happen

```sh
rm data/records/doi-10-5072-zenodo-1234566.json     # NO
rm data/events/doi-10-5072-zenodo-1234566.jsonl     # NO — this is the source of truth
```

Deleting the record file achieves nothing: `make materialize` recreates it from
the events. Deleting the **event log** destroys the record permanently, and it
is the one action in this system that is genuinely irreversible. It also turns
the orphaned record file into the *only* case where `materialize_all(prune=True)`
deletes anything — you will see `pruning orphaned record with no events` in the
log, and by then it is too late.

`make clean` is safe: it removes `data/records/*.json`, `.pytest_cache`, `site/dist`,
`site/.astro` and every `__pycache__`, and explicitly never touches `data/events/`.

## 6. Commit

```sh
git add data/events data/records
git commit -m "withdraw: 10.5072/zenodo.1234566 — tombstoned at Zenodo"
```

---

**Last executed:** 2026-08-31 — `harvest.events.withdraw` run under
`$HARVEST_ROOT` against a scratch repository; `make materialize` retained the
record with `lifecycle_state: withdrawn`, `withdrawn: true`, `withdrawn_at` set
and `state: active`; `validate-ckan-compat: OK`.
