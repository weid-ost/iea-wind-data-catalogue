---
type: adr
id: ADR-0026
title: Change detection — a per-adapter record-level source key
status: accepted
date: 2026-08-31
deciders: [project author (OST)]
supersedes: ["ADR-0026 (rev 1, turn 11: value-comparison event stream)"]
related: [adr-0044-the-harvest-is-a-staged-pipeline, adr-0037-events-are-the-source-of-truth, adr-0038-source-metadata-is-never-updated-only-annotated, adr-0025-the-extraction-cache-is-committed, add-a-source-adapter, adr-0042-the-concept-doi-is-the-record, adr-0041-a-mapping-improvement-must-reach-the-existing-corpus, adr-0043-what-belongs-in-the-catalogue]
tags: [harvest, reconciliation, events]
---

# ADR-0026 — Change detection: a per-adapter record-level source key

## Status

> **Amended 2026-12-16 (#80, [[adr-0044-the-harvest-is-a-staged-pipeline]]):
> the source key is compared twice, and the cap counts what is pending.** The
> harvest is now four stages. The fetch stage skips an observation whose key the
> log already holds for its `(source_system, source_id)`, and the record stage
> writes only what changed, by the same rule (with #28's new-route rule). The
> cap is `max_records`, the changed observations pending per source from fetch
> until recorded, and it stops the fetch, not the write; unchanged observations
> never count. `run_adapter` stays, for one source in memory, as the stages'
> composition.

> **Amended 2026-12-15 (#28): a new discovery route is also a change.** The
> source key says whether the source's metadata changed. It cannot say that a
> record was found a new way, and why a record was found is part of what the
> log records ([[adr-0043-what-belongs-in-the-catalogue]]). So `run_adapter`
> also writes an event when a record carries a route the same source has not
> recorded for it, with the unchanged key. Routes already recorded, in any
> order, write nothing, and another source's routes do not count. Without this,
> retiring a query (ADR-0043 §2, as amended) would take the grounds away from
> every record it once reached, however many current routes find them now.
> Fixture `x-30`.
>
> **Amended 2026-12-15 (#29): a page that has not changed is not read again.**
> A listing page the last committed run read is asked conditionally, and a 304
> is served from what that run kept with the page's validator: its records
> count as seen and unchanged without their keys being compared, because the
> page is the one whose changes were all written. Validators are kept only by
> a run that wrote every change it found, and only beside the event log they
> stand for; a `MAPPING_VERSION` bump
> ([[adr-0041-a-mapping-improvement-must-reach-the-existing-corpus]]) or a
> change to the source's `sources.yaml` entry discards them. (Until #86 any
> change to the bytes of the adapter's module or of a harvest module it
> imported did too, comments included; a change that should reach the pages
> already read is now declared by the bump.) So no change can hide
> behind a 304. The run report counts these records as `not_modified`, and a
> no-op run now also changes `data/state/fetch-state.json` wherever a page
> moved. Fixture `x-34`.
>
> **Amended 2026-12-15 (#30): GitHub's key is what the record shows.** The
> default-branch head SHA moved on every push, so every push wrote an event
> although the record shows nothing a push changes unless the README changes:
> by December, 150 of the log's 453 GitHub events had been written because the
> branch head moved and nothing else had. The key is now the latest release
> tag, the README blob SHA and a hash of description, topics, licence, name and
> archived flag, and the branch head is no longer requested. Name and archived
> flag are new to the key: the record shows both, and an archived repository
> never pushes again, so archiving used to reach the record only with some
> later, unrelated change. The adapter's mapping version went to 3
> ([[adr-0041-a-mapping-improvement-must-reach-the-existing-corpus]]), so each
> GitHub record is re-keyed once. Fixture `gh-11`. Two Task 32 repositories
> whose README badges name the same Zenodo DOI share one identity, and each
> still writes an event every run (34 so far, unchanged keys): an identity
> collision, which no key can fix (#18).
>
> **Amended 2026-12-15 (#67): a repository that has not changed is not read
> again.** The #29 amendment above covered listing pages; GitHub's per-repository
> requests are now asked conditionally too, the README and the one-item release
> list, each kept with a memo that stands in for its body (the README's blob
> SHA and what its badge resolved to; the latest release's tag, date and page).
> A repository whose requests all answer 304 is built from its memos, and its
> key and routes are compared as #29 requires: only if it would write nothing
> is it counted `not_modified` instead of yielded. So the memos change what is
> asked, never what is written. A `404` carries no validator, which is why the
> release *list* is asked: `/releases/latest` answers most repositories, those
> with no release, with a 404. Fixture `gh-15`.
>
> **Amended 2026-12-15 (H1, final review of #62): GitHub's key holds the
> badge's resolved DOI.** The record cites the deposit its README's badge
> resolves to, but the key held only the README's blob SHA, so a badge that
> failed to resolve on the first read never reached the record, and one that
> later stopped resolving stayed cited, for as long as the README did not
> change. The resolved DOI is now hashed with what the record shows, only
> where there is one, so a repository with no resolved badge keeps its key
> and no mapping-version bump is needed. A read on which no registry answered
> at all (`resolver-unreachable`, `rate-limited`) keeps the DOI the last scrape
> cited: an outage is not a DOI that stopped resolving. Fixture `gh-03`.

**Accepted (revision 2), then amended five times (above).** Revision 1 — a
value-comparison event stream, agreed in turn 11 — was superseded in turn 12 by
the author's better model.

## Context

Turn 11 proposed a history chain that compared *values* between scrapes. Turn 12
corrected it:

> "You still need a source key for every source - which for most sources will be
> a source_modified (or similar) timestamp; for github repos it'd probably be a
> tag or even a sha. So if the source key changes, you have to assume that the
> metadata has been updated."

That is right, and it is much cheaper. Field-level diffing across seven
heterogeneous sources requires normalisation-for-comparison, an "absence is not
a value" rule, and a philosophy of which timestamp to trust — for sources whose
timestamps are known to be untrustworthy (Crossref's `indexed` churns without
any content change at all).

## Decision

**Every adapter defines exactly one record-level change token — the source key —
whose semantics it owns.**

1. `run_adapter` compares the key to the last `scraped` event **for that same
   source system**. If it differs, upstream is assumed updated and its metadata
   is taken wholesale. **If it does not differ, the record is skipped and no
   event is written at all.** One comparison per record; no field diffing.
2. The design burden moves to *choosing a trustworthy key per source*, which is
   the right place for it, because trustworthiness is source-specific:

| Source | Key | Note |
|---|---|---|
| `zenodo` | record revision id (with the version DOI) | InvenioRDM bumps it on metadata edits — **verify the field name against a live payload** |
| `datacite` | `attributes.updated` | reflects client metadata pushes |
| `crossref` | `deposited` | **not** `indexed`, which churns without content change |
| `github` | latest release tag + README blob SHA + `hash(description, topics, licence, name, archived, badge DOI where resolved)` | no single trustworthy field exists; what the record shows, never the branch head (amended, #30) |
| `osti` | metadata-updated field if provided, else fallback | |
| `wdh` | dataset-updated field if provided, else fallback | |
| `ieawind` | normalised main-content hash | **the same value as the LLM cache-key input** |

3. **Universal fallback: a hash of the normalised source payload.**
   `harvest.adapters.base.payload_hash` — sorted-key JSON → SHA-256 → 16 hex,
   deterministic across runs and interpreters. Key selection can therefore never
   block an adapter.
4. **Hash only the fields that mean something.** Including `pushed_at`, a star
   count or a `retrieved_at` timestamp makes every run a change event, which
   turns append-on-change into append-always and defeats the entire design.
5. `sources.yaml` carries a human-readable `source_key:` string per source
   describing the semantics; the adapter owns the implementation. The two must
   agree, and the class also declares `source_key_semantics` for the run report.

Note what the fallback quietly does: a content hash **is** value comparison,
done at record granularity where it is cheap. The two models from turns 11 and
12 are reunified rather than one discarded.

## Consequences

**Good**

- Growth of `data/events/` stays proportional to real change — roughly 3,000 events
  at seeding and a few hundred a year afterwards, against ~300 MB/year if every
  record were snapshotted every week.
- A no-op weekly run produces no diff in `data/events/` or `data/records/`; the only churn
  is `data/state/last-run.json`, which is exactly what the heartbeat needs
  ([[adr-0029-scheduling-and-the-heartbeat-commit]]).
- Adapters are simple: yield a token, and the shared runner does the rest, once,
  for everybody. The rule cannot be implemented inconsistently seven times.

**Costs**

- **A noisy key costs a redundant re-scrape and a no-op event.** It cannot
  clobber a human edit, because
  [[adr-0038-source-metadata-is-never-updated-only-annotated]] makes local
  annotation additive. This is why a slightly wrong key is a nuisance rather
  than a data-loss event.
- A *stale* key — one the source fails to bump on a real edit — means the
  catalogue silently shows old metadata. This is the failure mode to worry
  about, and it is why the Zenodo revision-id field name must be verified
  against a live payload rather than assumed.
- Change detection is per source system, so an artifact described by four
  systems has four independent keys and four independent replacement cycles.
  That is intentional: see the composition rules in [[record-format]] §3.1.

**Checkable.** `data/state/last-run.json` reports `seen`, `changed` and
`skipped_unchanged` per source. A second identical run must report
`changed: 0` for every source and leave `data/events/` untouched.

## Source

`tests/test_source_keys.py`; `harvest/adapters/base.py`; `harvest/events.py`
`has_changed`; [[decision-history]] §2 turns 11–12.
