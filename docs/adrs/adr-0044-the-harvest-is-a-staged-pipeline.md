---
type: adr
id: ADR-0044
title: The harvest is a staged pipeline — fetch, describe, infer, record
status: accepted
date: 2026-12-16
deciders: [project author (OST)]
related: [adr-0026-change-detection-by-source-key, adr-0029-scheduling-and-the-heartbeat-commit, adr-0031-the-harvest-never-fails-on-llm-unavailability, adr-0037-events-are-the-source-of-truth, adr-0041-a-mapping-improvement-must-reach-the-existing-corpus, adr-0042-the-concept-doi-is-the-record, run-a-harvest-locally, add-a-source-adapter]
tags: [harvest, pipeline, events, scheduling]
---

# ADR-0044 — The harvest is a staged pipeline

## Status

**Accepted.** Amends [[adr-0026-change-detection-by-source-key]] (where change
detection happens and what the cap counts),
[[adr-0029-scheduling-and-the-heartbeat-commit]] (the workflow's shape and what
a failed run commits) and [[adr-0041-a-mapping-improvement-must-reach-the-existing-corpus]]
(the cap a bump's re-writes are spread under). It retires the per-host time
budgets of fixture `x-28` (#46, H8) and the `max_changes` write cap (#41).

## Context

The scheduled run of 16 December 2026 (`97f62e7`) stripped 21 records to a DOI
and a Task (#78). The cause was the shape of the harvest, not one adapter:

1. **One pass, three overlapping limits.** `harvest run` fetched, resolved DOIs,
   described them, classified pages and appended events, source after source,
   in one step. Three limits stopped it: `max_changes` (records written per
   source), a per-host request-time budget (300 s by default) and the job's
   timeout. A spent budget surfaced as a transport error, which an adapter read
   as "unreachable" and the DOI resolver as "did not resolve".
2. **Partial work was written.** Each adapter appended to `data/events/` while
   it read. iea-wind.org's thin reading of a DOI was written before the
   describe step had described that DOI, and the describe step never ran:
   OSTI's and iea-wind.org's repeated DOI checks had spent api.crossref.org's
   300 s first.
3. **The commit step could not tell** whether a run that "succeeded" had
   processed everything it wrote.

The owner's requirement, verbatim:

> "Review the harvesters for atomicity. If you're harvesting data, it should
> pull data into local files that don't compete with each other or overwrite
> other prior versions of themselves. The harvest should continue until either
> the time limit of the harvest step is exceeded, or the max_records of the
> harvest run has been exceeded. Once that is met, you have the raw harvested
> data. If there's a second step of harvesting (eg you then check another
> service for the same record), exactly the same principle applies. Once you
> have the raw harvested data, you run any inference required. Again,
> outputting files. You adjust the maximum time allowed for each of these
> steps so that if the first step times out, there's a comfortable amount of
> time to complete the subsequent steps on the data which it has read. The
> overall CI should have a timeout that comfortably spans the combination of
> the step timeouts. Anything not processed within a step should not cause
> errors in subsequent steps, and no catalogue data should be committed that
> hasn't been passed thorugh all steps."

With three decisions: `max_records` is **per source**; the work directory is
**per run**, carried between runs in the Actions cache, with what a run did
not finish counted against `max_records`; and each adapter is **split** into
the halves the stages call, rather than recorded and replayed.

## Decision

**Four stages, each its own CLI verb and its own workflow step, handing on
whole files in a work directory (`.harvest/`). Nothing reaches `data/events/`
or `data/records/` unless it has passed every stage.**

| # | Verb | Network | Writes | Stops at |
|---|---|---|---|---|
| 1 | `harvest fetch` | each source's own routes | `.harvest/fetched/<source>/` | its deadline, or `max_records` changed observations per source |
| 2 | `harvest describe` | DataCite, Crossref, Zenodo, arXiv; Crossref's title search | `.harvest/described/<authority>/`, `.harvest/titles/` | its deadline |
| 3 | `harvest infer` | Claude only | `.harvest/observations/<source>/` | its deadline |
| 4 | `harvest record` | none | `data/events/`, then `data/records/`, the fetch state, `last-run.json` | completion |

`harvest run` runs the four in turn, for local use.

1. **Every file is written whole** (`harvest.pipeline.write_atomic`: a
   temporary file, then `os.replace`) and **named by its content**, so a killed
   step leaves only complete files and nothing overwrites another file or an
   earlier version of itself. A later stage reads whatever complete files exist.
2. **A deadline stops a stage cleanly; it is never an error.** The pacer stops
   sending requests once the stage's deadline passes (`PACER.until`,
   `DeadlinePassed`). What was not read is reported as not read and waits for
   the next run. Sources take weighted turns of the fetch deadline
   (`pipeline.fetch_weights`), authorities of the describe deadline
   (`pipeline.describe_weights`); time one leaves unused passes to the next.
   Per-host pacing and rate-limit handling stay: that is honouring an API's
   limit, not a time budget.
3. **A registry's answer has three states**: described; not found (the only
   state that drops a DOI, and only when both DataCite and Crossref say so);
   and not reached, which defers. "Not reached" is never reported as "did not
   resolve".
4. **A record is never written half-built.** An observation that needs a DOI
   the describe stage did not reach is deferred, not written and not dropped.
   A source that only cites a work (`describes_work = False`: iea-wind.org)
   has its DOI record written only once an authority has described the DOI,
   earlier or this run.
5. **`max_records` caps what is pending, per source.** An observation is
   pending from fetch until the record stage appends it. The fetch stage
   first reconciles what the cache carried over (dropping what is recorded,
   superseded, older than `pipeline.carry_over_days` or unreadable), then
   fetches at most `max_records − pending` new changed observations. Unchanged
   observations are not counted. A deferred observation stays pending, so a
   backlog never grows past `max_records`. A crawl (iea-wind.org) is one
   observation; its records are counted where they are assembled, in infer.
6. **Change detection stays the source key (ADR-0026)**, applied twice: the
   fetch stage skips an observation whose key is recorded, and the record
   stage writes only what changed.
7. **The fetch state is saved for a source only if everything it fetched was
   recorded** (no deferral, no error), so a conditional read never hides what
   a run did not finish.

### Timing (`sources.yaml → pipeline`)

| Step | Deadline | Step timeout |
|---|---|---|
| setup | – | (in the job's) 5 |
| fetch | 18 min | 21 |
| describe | 10 min | 13 |
| infer | 6 min | 9 |
| record | – | 8 |
| commit | – | 3 |
| **job** | | **65** (59, plus 6 of margin) |

Every deadline is at least three minutes inside its step's timeout, which is
the backstop if the code hangs; the job's timeout spans every step, setup and a
margin. `tests/test_pipeline.py` holds both. Describe, infer and record run
`if: !cancelled()`, so a timed-out step leaves the next its complete files.

### The workflow

- The work directory is restored from the Actions cache before Fetch and saved
  after Record (`if: always()`), and uploaded as an artifact for debugging. It
  holds no catalogue data: with no cache the run behaves the same, and fetches
  again.
- The commit step commits `data/events/` and `data/records/` only when the
  Record step succeeded. Otherwise it puts them back and commits the heartbeat
  alone (ADR-0029 §1, which stands).

## Consequences

- A run that runs out of time writes less, never worse. The worst case is a
  run that records nothing and says why.
- The repeated DOI checks are gone: each DOI is asked once per run, of its
  registry, by the describe stage. Crossref is asked only about a DOI that
  Crossref is known to hold, or that DataCite answered "not found".
- A GitHub badge that stops resolving is noticed when the repository is next
  read as changed, not every run: an unchanged repository's resolved badge
  stands.
- A record can take more than one run to arrive (fetched in one, described in
  the next). The run report says what is pending and why.
- The cache can be evicted; that costs requests, never records.

## Source

`harvest/pipeline.py` (work directory, deadlines, carry-over),
`harvest/stages.py` (fetch, infer, record), `harvest/describe.py` (describe),
`harvest/registry.py` (the three states), `harvest/cli.py` (the verbs),
`.github/workflows/catalogue.yml`, `sources.yaml → pipeline`; fixtures `x-62`
(describe cut short), `x-63` (a killed stage), `x-64` (`max_records` counts
changes), `x-65` (carry-over); epic #80, issues #81–#84.
