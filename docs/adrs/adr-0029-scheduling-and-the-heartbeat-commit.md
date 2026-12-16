---
type: adr
id: ADR-0029
title: Scheduling — weekly cron, workflow_dispatch, and a heartbeat commit every run
status: accepted
date: 2026-08-31
deciders: [project author (OST)]
related: [adr-0044-the-harvest-is-a-staged-pipeline, adr-0022-hosting-and-automation, adr-0026-change-detection-by-source-key, re-enable-a-dormant-cron, architecture]
tags: [scheduling, operations, dormancy]
---

# ADR-0029 — Scheduling, and the 60-day dormancy trap

## Status

> **Amended 2026-12-16 (#80, [[adr-0044-the-harvest-is-a-staged-pipeline]]):
> four steps, and only a recorded run commits catalogue data.** The single
> Harvest step is now Fetch, Describe, Infer and Record, each with its own
> timeout inside the job's 65 minutes. The heartbeat is written by the Record
> step, or by the commit step's fallback when it did not run, and is committed
> every run, as measure 1 requires. `data/events/` and `data/records/` are
> committed only when the Record step succeeded; otherwise they are put back.

> **Amended 2026-12-15 (#40): the reader's browser counts the 45 days.** Measure
> 3 counted them when the site was built, and the site is built in the harvest's
> workflow run, minutes after a harvest succeeds, so the deployed card said
> "today" all week and could never reach 45 days while the harvest was stopped,
> which is the case it is for. The card still renders the date, and the warning
> when a build is already stale; a small custom element on the home page counts
> again with the reader's clock, in UTC calendar days, and past 45 days shows
> "N days ago · refresh due" and turns the bar to the warning colour
> ([[adr-0036-component-architecture-and-the-gallery]] as amended). Under 45
> days the date says it all, so no age is shown. Fixture `r-08`.

**Accepted, then amended (above).**

## Context

Turn 4, immediately after accepting the GitHub-only architecture:

> "No GCP is very good: less billing and admin by far… but how would you
> schedule the rebuild? Github actions schedular stops working if a repo is
> dormant…"

Correct, and it is the sharpest edge of [[adr-0022-hosting-and-automation]].
GitHub disables scheduled workflows after **60 days with no repository
activity**, and **only commits count** — tags, releases, issues and merged PRs
do not. The official wording covers public repositories; reports conflict on
private ones, so assume it applies either way.

For a project that may sit unattended inside a slow federation, "the cron
quietly stopped eleven months ago" is the realistic death, not a crash.

## Decision

**Weekly cron plus `workflow_dispatch`, and every run commits.**

Four measures, in the order they matter:

1. **Always commit, even on a no-op run.** `data/state/last-run.json` is written
   **every time** — timestamp, per-source counts, displacement and pin notices,
   cache hit rate, pending backlog — so a run where nothing upstream changed
   still produces a diff. This is the whole fix and it costs three lines.
   `harvest.runreport.RunReport.write` is called unconditionally in
   `cmd_run`, *including when a source failed*, and its module docstring says
   so: "write it last, write it always, write it even when the harvest failed."
   **Implemented inline, never with a Marketplace keepalive action** — a
   third-party action running in a workflow with repo write permissions is a
   supply-chain risk not worth taking for something this trivial.
2. **Run weekly, not monthly.** With the extraction cache, a week where nothing
   changed costs no LLM calls and about a minute of runner time. It shortens the
   exposure window from 30 days to 7: you would need eight consecutive failures
   to reach dormancy, by which time you would have had eight failure emails.
3. **Surface staleness on the site, not in the Actions tab.** The homepage
   renders "last updated: *date*" from `last-run.json` → `finished_at`, styled
   as a **warning past 45 days** (fixture `r-08`). Nobody checks a CI dashboard
   for a dormant project; a stale banner on the front page is seen by whoever
   next visits, including you. It doubles as honest provenance for users.
4. **Optional dead-man's switch.** A free monitor (healthchecks.io or similar)
   pinged at the end of each run will email if the ping stops. **Prefer a
   monitor over an external cron trigger**: a monitor that dies costs you
   monitoring, whereas an external trigger that dies costs you the catalogue,
   and adding a service to trigger the job would reintroduce exactly the vendor
   sprawl this architecture removed.

Two mechanical requirements that follow:

- **`workflow_dispatch` alongside the cron**, so an on-demand run is a button.
- **Build and deploy must happen in the same workflow run as the harvest.**
  Pushes made with `GITHUB_TOKEN` deliberately do not trigger further workflows,
  so a separate workflow listening for the harvest commit will never fire. This
  one catches everybody once.

## Consequences

**Good**

- The keepalive is a by-product of doing the actual work, not a hack bolted on.
- Byte-stable materialisation ([[adr-0026-change-detection-by-source-key]],
  [[record-format]] §4) means a no-op run's diff is exactly one file, so the
  commit log stays readable rather than becoming noise.
- The worst realistic outcome is a skipped cycle: GitHub warns by email before
  disabling, re-enabling is one click, and the harvest is idempotent so the next
  run catches up completely.

**Costs**

- A commit per week forever. Small, and the alternative is worse.
- `data/state/last-run.json` is in the repository and changes constantly, so it is a
  perpetual source of merge conflicts on long-lived branches. Resolve by taking
  the newer file and re-running; it is generated.
- The freshness banner is a *user-visible* consequence of an operational
  failure. That is the point, but it means an unattended catalogue looks
  unattended, which is honest and occasionally embarrassing.

**Procedure.** [[re-enable-a-dormant-cron]].

## Source

`harvest/runreport.py`; `harvest/cli.py::cmd_run`;
`site/src/components/FreshnessBanner.astro`; fixture `r-08`; [[decision-history]]
§2 turn 4.
