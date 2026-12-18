---
type: adr
id: ADR-0031
title: LLM degradation — the harvest never fails because the LLM is unavailable
status: accepted
date: 2026-08-31
deciders: [project author (OST)]
related: [adr-0024-the-llm-boundary, adr-0025-the-extraction-cache-is-committed, adr-0030-llm-access-via-github-models, adr-0029-scheduling-and-the-heartbeat-commit, drain-the-pending-extraction-queue]
tags: [llm, degradation, operations]
---

# ADR-0031 — The harvest never fails because the LLM is unavailable

## Status

> **Amended 2026-12-18 (#89): an implausible answer makes the run go red,
> though the run itself succeeds.** This ADR's Consequences argued against
> failing loudly in CI, because a red badge nobody sees in a dormant
> repository is worth less than a report. That holds for a source that cannot
> be reached. It does not hold for a source that answers, wrongly: on 17
> December 2026 Zenodo answered two community listings with records from all
> of Zenodo, and the run report said nothing a human would read before 50
> unrelated deposits were listed as Task work. So a source can now raise an
> **alarm** (`Adapter.alarms`, `last-run.json -> alarms`): something it refused
> to believe and did not use, with what was seen, why, and what to do. `harvest
> run` exits 3. The workflow treats that run as sound: it commits it, which
> keeps the heartbeat, and builds and deploys the site. Then a separate
> `alarm` job fails, so the workflow run is red, GitHub emails whoever last
> changed the schedule, and the error annotations say what to do, which may
> simply be to raise a threshold. An unreachable source, an unavailable model
> and a page read in part are still reported, never alarms; the CKAN gate is
> still the one thing that fails the harvest itself.

> **Amended 2026-12-15 (#40): the degradation notice is on the home page, and
> it names each source with the date it was last read.** The mitigation below
> had lapsed. From September 2026 the home page drew a status card of its own
> and the banner that rendered `unreachable_sources` was left in the component
> gallery, so iea-wind.org went unread for seven weeks and no page said so (F7).
> The banner is now the home page's status card. Each source in the run report
> says how it was read (`read-in-full`, `read-in-part`, `not-read`, terms in
> `vocabulary.yaml`), and `last_read` carries the date a run last read it from
> one report to the next, so the card names each source a run had read and the
> latest could not, with that date. A source read in part (a failed later page,
> a spent host budget) is named as that, not as stale. Each phrase links to its
> definition on the About page, whose status sentence links the Actions run. A
> source no run has read, like the Wind Data Hub, is not named, because a line
> that never goes away is one nobody reads; the About page says it is not read.
> The render gate fails a build whose home page or gallery names a source it
> should not, or misses one it should. Fixtures `r-10` to `r-13`.

**Accepted, then amended (above).** The design called this "the part that actually
matters"; `CLAUDE.md` makes it an invariant.

## Context

The organisation may take a year to decide anything, and there is no budget
holder. Any design in which an expired key, exhausted credits, a provider
outage or a rate limit stops the catalogue is a design that will eventually stop
the catalogue — quietly, at the worst moment, with nobody watching.

Turn 5 asked how to plug the LLM in and whether that meant a billing account.
Turn 7 pushed further, and the resulting posture goes beyond graceful failure:
the *stronger* fallback — no LLM in CI at all — is worth building even if
GitHub Models works, because it makes the project immune to any future change in
GitHub's free-tier terms. The delta is roughly fifteen pages a week. That does
not need to be automated.

## Decision

**Degradation is the default path, not the exception.**

1. **Tier 1 is fully deterministic and carries the majority of records.** Zenodo,
   DataCite, Crossref, GitHub and OSTI keep working regardless of any model
   ([[adr-0024-the-llm-boundary]]).
2. **Tier 3 reads the committed cache first.** On a cache hit, no call is made
   at all ([[adr-0025-the-extraction-cache-is-committed]]).
3. **On a cache miss with no working model**, `harvest.extract.extract` returns
   **`None`** — not an exception. `None` is not an error. The caller appends the
   page to `data/state/pending-extraction.json` via
   `harvest.extract.queue_pending` and moves on. **`extract()` must never raise
   for an LLM-side reason.** Fixture
   `data/fixtures/cross-cutting/x-07-cache-miss-no-llm` exists to hold this line, and
   `tests/test_extract.py::TestTheQueue` drives it: the page it holds is
   deliberately unclassifiable by pattern, so it escalates, and Tier 3 then has
   neither a cache entry nor a credential. This stopped being hypothetical on
   2026-09-01, when GitHub Models entered its retirement brownout and began
   answering `410 Gone` ([[adr-0030-llm-access-via-github-models]] §Status): the
   live harvest takes exactly this path today, and reports `ok: true`.
4. **The run succeeds.** The site renders normally; only new task-site records
   stop appearing.
5. **The backlog is visible.** `data/state/last-run.json` → `pending_extraction`
   carries the queue length, and the site shows it next to the freshness banner
   ([[adr-0029-scheduling-and-the-heartbeat-commit]]).
6. **The queue is drained by a human, whenever they care** — monthly, quarterly,
   never — with `make extract` on their own machine, using whatever key they
   personally have. The resulting cache entries are committed. See
   [[drain-the-pending-extraction-queue]].

The consequence is that **the LLM is a human-operated tool rather than a system
dependency.** Recommended posture: default to the CI model, fall through to the
pending queue on any failure, rate limit or unavailability. (The CI model was
GitHub Models when this was written. Since December 2026 it is Claude through
Workload Identity Federation, which costs cents and needs one Console
organization: [[adr-0030-llm-access-via-github-models]] as amended. A refused
token exchange is one more unavailability, and it queues like any other.)

The same rule generalises to the rest of the harvest, and `run_adapter`
implements it: an unreachable source, an auth wall, an upstream schema change or
a 500 becomes a line in the `SourceResult` and then in `data/state/last-run.json`,
and the other six sources finish (fixtures `wdh-07`, `iea-12`). **An exception
escaping `run_adapter` is a bug in `run_adapter`.**

## Consequences

**Good**

- **An unfunded year costs some new microsite records and nothing else.** That
  is what makes the billing dependency tolerable in an organisation that may
  take a year to decide anything.
- Tier 1 keeps the catalogue current and automatic throughout.
- It removes the temptation to fail loudly in CI, which in a dormant repository
  means a red badge nobody sees and a cron that eventually gets disabled.

**Costs**

- Silent partial coverage. The mitigation is that the backlog is a number on the
  homepage rather than a line in a log, and that the homepage names each source
  a run had read and the latest could not, with the date it was last read, and
  each read in part (`data/state/last-run.json` → `sources.*.read`,
  `last_read`; amended above).
- "Never fails" makes genuine bugs harder to notice, because everything is a
  report rather than an exit code. The countermeasure is that the run report is
  short and human-readable, and reading it is the monthly curator task.
- `validate-ckan-compat` is the one thing that *does* fail the run
  ([[adr-0021-canonical-record-is-a-ckan-package-dict]]). That asymmetry is
  deliberate: a malformed record breaks the promotion contract, whereas a
  missing record is merely a gap.

## Source

`harvest/extract.py`; `harvest/adapters/base.py::run_adapter`;
`harvest/runreport.py`; `site/src/components/FreshnessBanner.astro`; fixtures
`x-07`, `wdh-07`, `r-10` … `r-13`; [[decision-history]] §2 turns 5, 7.
