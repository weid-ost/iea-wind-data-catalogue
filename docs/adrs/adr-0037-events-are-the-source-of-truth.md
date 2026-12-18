---
type: adr
id: ADR-0037
title: data/events/ is the source of truth; data/records/ is a derived materialised view
status: accepted
date: 2026-08-31
deciders: [project author (OST)]
related: [adr-0026-change-detection-by-source-key, adr-0038-source-metadata-is-never-updated-only-annotated, adr-0027-withdrawn-records-are-retained, adr-0021-canonical-record-is-a-ckan-package-dict, materialize-and-validate, record-format, adr-0042-the-concept-doi-is-the-record, adr-0041-a-mapping-improvement-must-reach-the-existing-corpus, adr-0043-what-belongs-in-the-catalogue]
tags: [data-model, events, provenance]
---

# ADR-0037 — `data/events/` is the source of truth; `data/records/` is derived

## Status

**Accepted.** Proposed in turn 11, confirmed in turn 12.

## Context

Turn 11 asked for a history chain:

> "So basically you're saving an event stream of scrape / edit events in time
> order … We can always surface history as part of the actual UI later."

The immediate question is which artifact is authoritative. If `data/records/` is
authoritative and events are a log, then the log can drift from the record and
nobody notices. If events are authoritative and records are generated, the two
cannot disagree, because one is a pure function of the other.

## Decision

**`data/events/<slug>.jsonl` is the source of truth. `data/records/<slug>.json` is a
materialised view of it, and is regenerable by replay.**

1. **Append-only.** Events are written only through
   `harvest.events.append_event` and its convenience writers
   (`record_scrape`, `annotate`, `withdraw`, `raise_notice`). Nothing ever
   rewrites or reorders a line.
2. **Append-on-change only.** A scrape whose source key is unchanged writes
   nothing at all ([[adr-0026-change-detection-by-source-key]]); the fact that
   the run happened is recorded in `data/state/last-run.json`.
3. **Ordered by *our* observation time**, not by any source-provided timestamp.
   Source timestamps are unreliable across exactly these sources; the
   source-provided timestamp and the source key are carried as payload instead.
4. **`data/records/` is derived and disposable.** Delete it and
   `uv run python -m harvest materialize` rebuilds it byte-for-byte.
   `make clean` deletes `data/records/` and explicitly **never touches `data/events/`**.
5. **Materialisation is byte-stable**: sorted keys, fixed separators, two-space
   indent, one trailing newline. A run in which nothing changed produces no diff
   in `data/records/`.
6. **`resolve()` is the fold**: it turns an identity's event list into a
   `ResolvedRecord` (source, local, effective, provenance, notices), and
   `replay()` shapes that into the CKAN package dict. Both accept an in-memory
   event list, which is how the reconciliation tests avoid the filesystem
   entirely.

**Filenames.** This ADR is written as `data/events/<identity-key>.jsonl`. An identity
key contains `/` and `|`, so in practice the file *stem* is the slug and the
unabbreviated `identity_key` is a field on every line — the same thing, spelled
so it can exist on a filesystem. See [[record-format]] §1.2.

**What the log is for**, now that
[[adr-0038-source-metadata-is-never-updated-only-annotated]] has deleted most of
the reconciliation it used to carry, is three things: history and provenance for
the record page; the store of local annotations; and displacement and pin
notices for the run report.

## Consequences

**Good**

- The catalogue is reproducible: same events, same records, same bytes.
- Nothing is ever lost. A displaced local value, a superseded title, a
  withdrawn record's last-known metadata — all still in the log.
- The record page can show history later without any new storage, because the
  history is already the storage.
- Growth is proportional to real change, not to run frequency: roughly 3,000
  events at seeding and a few hundred a year afterwards, against ~300 MB/year if
  every record were snapshotted weekly.

**Costs**

- `data/events/` is the one directory that must never be lost, and it is the one
  directory with no automated backup beyond git. Treat a force-push over it as
  data loss.
- Hand-editing an event log is possible and occasionally necessary, and it is
  the only way to put two identities in one log: `append_event` gives a second
  identity whose slug is taken a disambiguated file of its own (site-07,
  `harvest.events.event_path`), and `tests/test_event_log_shape.py` holds every
  committed log to one identity — which is also why `materialize_all` re-checks
  for collisions. Since 2026-12-16 CI holds every log to append-only against
  the pull request's base (`ci.yml`, "the event log only grows"), so a
  hand-edit that rewrites a line fails there, as a relitigation of this ADR
  must.
- Two directories to reason about instead of one, and a standing temptation to
  "just fix the record". The answer is always: append an event, then
  materialise. See [[correct-a-record]].

**Checkable.** `rm -f data/records/*.json && make materialize && git diff --stat` must
report no changes. That is the acceptance test for this ADR and it is the first
step of [[materialize-and-validate]].

## Source

`harvest/events.py`; `harvest/materialize.py`; `harvest/schemas.py` and `tests/test_event_log_shape.py`;
[[decision-history]] §2 turns 11–12.
