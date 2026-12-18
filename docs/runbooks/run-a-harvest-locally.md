---
type: runbook
id: RUN-run-a-harvest-locally
status: current
date: 2026-08-31
related: [adr-0026-change-detection-by-source-key, adr-0031-the-harvest-never-fails-on-llm-unavailability, adr-0029-scheduling-and-the-heartbeat-commit, materialize-and-validate, add-a-source-adapter, adr-0041-a-mapping-improvement-must-reach-the-existing-corpus]
tags: [runbook, harvest]
last_executed: 2026-09-01
---

# Runbook — run a harvest locally

**Goal:** run the pipeline end to end against the real sources, understand what
it did, and know how to lift the prototype cap when you mean to.
**Prerequisites:** [[local-dev-setup]] done.
**Governed by:** [[adr-0026-change-detection-by-source-key]],
[[adr-0031-the-harvest-never-fails-on-llm-unavailability]].

---

## 1. The one-liner

```sh
make harvest
```

which is exactly:

```sh
uv run python -m harvest run
```

That performs the whole pipeline in one pass: harvest every enabled source →
change detection → append events on change only → replay `data/annotations/`
and check pins → replay into `data/records/` → validate → reconcile the
iea-wind.org Task tables against the records → save
`data/state/fetch-state.json` (only after a run that passed the gate) → write
`data/state/last-run.json`.

**Exit codes.** `0` means the run completed and, unless `--no-materialize`
skipped it, the CKAN gate passed. `1` means the gate failed, and every
violation is printed to stderr, or the run itself failed: `harvest run:
FAILED — …` on stderr, a `run_failed` notice and `ok: false`. Either way
`last-run.json` is written. `2` is a usage error. An unreachable source does
**not** fail the run — it is reported. That is deliberate
([[adr-0031-the-harvest-never-fails-on-llm-unavailability]]).

## 2. The cap on writes

Every source is read in full on every run. There is one knob, `max_changes`:
the most new or changed records any one source may **write** in a run.
`harvest.DEFAULT_MAX_CHANGES == 50` is its default; `harvest run
--max-changes N` overrides it for that run, and the GitHub Actions workflow
passes its `max_changes` dispatch input straight through. `sources.yaml`
carries no per-source cap.

An unchanged record never counts against it. Changed records over the cap are
read, counted as `deferred` in that source's entry in `last-run.json`, and
counted again in a `changes_deferred` notice; they are still changed on the next run,
which writes them. So the cap only ever spreads a large batch over several
weekly runs, and nothing has to remember where a run stopped (fixture `x-26`).

Until December 2026 this knob was `max_records` and capped what a source
*read*, before change detection. The same first rows of every listing used it
up every week, and nothing past them was read again: iea-wind.org stopped at
Task 49 and Zenodo at its second community.

### Overriding it — per run

```sh
uv run python -m harvest run --max-changes 500   # one run
make harvest MAX_CHANGES=500                     # identical
```

The `MAX_CHANGES` variable is declared at the top of the `Makefile` for exactly
this. Blank means the default. In CI, run the workflow by hand and fill in
`max_changes` to write a backlog or a `MAPPING_VERSION` bump in one go; the
scheduled run uses the default.

## 3. Narrowing a run

```sh
uv run python -m harvest run --source zenodo                  # one source
uv run python -m harvest run --source zenodo --source github  # repeatable
uv run python -m harvest run --dry-run                        # harvest and report, append no scraped events
uv run python -m harvest run --no-materialize                 # skip the replay into data/records/
uv run python -m harvest run --no-annotations                 # skip replaying data/annotations/ and the pin check
uv run python -m harvest -v run                               # debug logging (-v goes before the verb)
```

`--dry-run` is the safe first move against a source you have just changed: it
exercises `harvest()` and `map()`, counts what *would* change, appends no
`scraped` events and saves no fetch state. It is not a run that writes
nothing. It still replays `data/annotations/` and checks pins, which append
`annotated` and `pin_notice` events when there is something to append, and
still rewrites `data/records/`. Add `--no-annotations --no-materialize` to keep
both `data/events/` and `data/records/` as they are. It always writes
`data/state/last-run.json`, because that file is written on every run without
exception.

## 4. Read the report

```sh
uv run python -m harvest report
```

Prints `data/state/last-run.json`. What to look at, in order:

| Field | Means |
|---|---|
| `ok` | did the CKAN gate pass |
| `alarms` | **read these first.** Each is something a source answered that the harvest refused to believe, and did not use: today, a Zenodo community listing over `sources.yaml -> zenodo.max_community_records`, or one that served a record not naming the community (#89, fixtures `zen-15`, `zen-16`). Each says what was seen (`detail`) and what to do (`action`). `harvest run` exits 3; in CI the run is committed and deployed, then the `alarm` job fails (§7) |
| `sources.<name>.implemented` | `false` = its `harvest()` raised `NotImplementedError`, or its module failed to import (`no adapter registered for source …` in `errors`; the import error is in the log). **All seven are built, so this should never be `false`** |
| `sources.<name>.reachable` | `false` = network, auth wall, robots, or an exception; see `errors` |
| `sources.<name>.read` / `unread` | `read-in-full`, `read-in-part` or `not-read` (#40). `unread` lists what a source that answered could not give: a failed page or query, or requests its host's time budget stopped. Read in part is not a failure; the next run asks for all of it again |
| `sources.<name>.seen` / `changed` / `skipped_unchanged` | change detection working as designed: `seen` is everything the source lists |
| `sources.<name>.deferred` | changed records over `max_changes`, read but not written; the next run writes them (§2) |
| `sources.<name>.not_modified` | records on pages that answered 304, served from what the last committed run kept (fixture `x-34`); counted in `seen` and `skipped_unchanged` too |
| `unreachable_sources` | the sources not read this run |
| `last_read` | when a run last read each source, carried from the report this one replaced; a run that is not `ok`, or a `--dry-run`, moves no date. The home page names each source a run had read and this one could not, with this date, and each read in part. A source absent here has never been read: only the About page's status table says so ("never"). Its status sentence links `run_url` (the Actions run; `null` locally) |
| `notices` | every notice the run raised, among them displacements (an access displacement also names the system and the basis of the value shown), pins, merge proposals, deferrals, rate limits, spent time budgets, sources read in part, unread pages, unresolved citations, Task-table shortfalls, queued extractions and a failed run — **this is the monthly curator read** |
| `dropped_dois` | DOIs that failed resolve-or-drop. Never silent |
| `unmapped_licenses` | the source said something the licence table did not recognise |
| `cache.hits` / `misses` / `hit_rate` | pages that needed the model: a hit is one the committed cache answered, a miss one it could not, which then cost a model call or a queue entry. A page the patterns classify is neither (fixture `iea-17`) |
| `hosts.<host>` | pacing for an API that limits the harvester as a whole, from `sources.yaml -> hosts` (fixture `x-27`): `requests`, `refused` (HTTP 429), `retried`, `gave_up`, and `advertised_limits`, the limit the host's own headers stated. Crossref is paced at one request a second and arXiv at one every 3 s. Any refusal also raises a `rate_limited` notice. `refused` above 0 means lengthen `min_request_interval_seconds`; `gave_up` above 0 means answers are missing from the run. Every host the run asked also appears, with its time against its budget (fixture `x-28`): `request_seconds`, `max_seconds_per_run`, `failed` (timeouts and refused connections) and `skipped` (requests not sent because the budget was spent, or the run's 40-minute deadline had passed: those are also `skipped_after_run_deadline`), and `not_modified`, the requests answered 304 (`x-34`), which still count. Any skip raises a `host_time_budget_spent` notice, and what that host wasn't asked waits for the next run |
| `pending_extraction` | the Tier-3 backlog — see [[drain-the-pending-extraction-queue]] |
| `task_tables` | each Task publication table on iea-wind.org that the run read (Task 43's, today), against the catalogue: `rows_with_doi_held` of `rows_with_doi` is its figure; `held_under_another_doi`, `missing` (each with its `cause`) and `unmatched` (each with its `reason`) name every row not held under its own DOI. A shortfall in the DOI rows raises a `task_table_rows_not_held` notice (fixture `iea-18`) |
| `validation_violations` | why `ok` is false |

All eight adapters are built, so a healthy run reports `"implemented": true`
for all eight. `arxiv` has no listing: it asks arXiv's API about the arXiv DOIs
the catalogue holds, about 50 a request at one request every 3 s, so a run
asks it once or twice, and `--source arxiv` alone describes them (#65). **One source is routinely unreachable locally, and that is
expected:** `wdh`, always. Its listing endpoint is behind an authentication
wall and the adapter disables itself rather than guessing (fixture `wdh-07`).

**`github` is often read in part locally** (`read-in-part`): `unread` and a
`source_read_incomplete` notice say how many of the listed repositories it
read and why it stopped. The next run starts with what this one did not reach
(fixture `gh-13`; the numbers are in `harvest/CONTRACT.md` §1):

- With `$GITHUB_TOKEN` unset, GitHub allows 60 requests an hour, and the read
  stops after about 25 repositories with `set $GITHUB_TOKEN`. Export one
  (`export GITHUB_TOKEN=$(gh auth token)`, or any classic token with no
  scopes: every repository read here is public). A personal token allows
  5,000 requests an hour.
- With a token, a full read with no fetch state is about 940 requests, 934
  of them counted against the hour, which took 344 s from a laptop. Once
  `data/state/fetch-state.json` holds GitHub's validators it is about 840,
  812 of them `304`s, which counted 22 and took 267 s (#67,
  `harvest/CONTRACT.md` §1). A change to the adapter's module, or to any
  `harvest/` module it imports, discards its fetch state, so the first run
  after one is the expensive kind; a change to the claims, the materialiser
  or another adapter does not. Both fit the
  480 s `api.github.com` is allowed per run; a slower connection runs out
  first, and a `host_time_budget_spent` notice comes with the other. To read
  everything in one local run, give `api.github.com` a longer
  `max_seconds_per_run` under `sources.yaml -> hosts`, and don't commit that.

`GITHUB_TOKEN` no longer arms the model. Since GitHub Models was replaced
by Claude ([[adr-0030-llm-access-via-github-models]] as amended), only
`$HARVEST_LLM_TOKEN` gives Tier 3 a credential, so exporting `GITHUB_TOKEN`
for the `github` adapter is always safe.

Either way this is correct degradation, not a failure — `ok` stays `true`, the
other sources harvest normally, and existing records are untouched.

## 5. Prove change detection works

Run until no source reports `deferred` above 0 or `read-in-part` (a first run
writes at most `max_changes` a source, and GitHub read without a token stops
early), then once more. That run must report `changed: 0` for every source and
leave `data/events/` byte-identical:

```sh
make harvest
git status --short data/events/     # expect: nothing
make harvest
git status --short data/events/     # expect: still nothing new
git status --short             # expect: data/state/ only
```

**Only `data/state/` changes on a no-op run**: `last-run.json`, the cron
heartbeat ([[adr-0029-scheduling-and-the-heartbeat-commit]]), and
`fetch-state.json`, the conditional-GET validators, wherever a page moved. If
`data/records/` also churns on a no-op run, materialisation has stopped being
byte-stable and that is a bug.

The second run should also be cheaper. Each page the first run read and kept
answers `304 Not Modified` (a log line each), and the run report counts them:
`hosts.<host>.not_modified` for the requests, `sources.<name>.not_modified` for
the records they served without a body (fixture `x-34`). DataCite's listings
and GitHub's READMEs and release lists are asked conditionally
(harvest/CONTRACT.md §2; fixture `gh-15`), and nothing else so far.

## 6. Etiquette — non-negotiable while harvesting

`harvest.http.HarvestClient` implements all of this for you; use it rather than
raw `httpx`:

- descriptive **User-Agent with a contact address**: `harvest.USER_AGENT`,
  which names the repository and `harvest.CONTACT_EMAIL`, the project's shared
  mailbox. That constant is the only place the address is written; Crossref's
  `mailto` reads it too
- **`robots.txt` honoured per host**
- **throttled** to 5 requests/second
- **conditional GETs**, where the call site can serve a 304: `If-None-Match` /
  `If-Modified-Since` from `data/state/fetch-state.json`, which only a run that
  passed the gate writes, beside the events it stands for
- **never raises** on a transport error; returns a `FetchResult` with `error` set

And the rule that overrides convenience: **metadata and links only. The
catalogue never mirrors a file.** The Wind Data Hub in particular is a *federal*
system — do not hammer it.

## 7. When something goes wrong

| Symptom | Cause | Do |
|---|---|---|
| `not implemented: …` | that adapter's `harvest()` raised `NotImplementedError` | a regression: every adapter is built |
| `no adapter registered for source …` | the adapter module failed to import; the log has the error | a regression: fix the import |
| `reachable: false` with an HTTP status | upstream down, rate limited, or robots-blocked | re-run later; the harvest is idempotent |
| `reachable: false` with `Wind Data Hub listing is not machine-readable without credentials …` | the WDH auth wall (fixture `wdh-07`); `$WDH_API_TOKEN` is unset | correct degradation; nothing to fix |
| `map failed for <system>:<id>` | one record's payload broke `map()` | only that record is lost; capture it as a fixture and fix `map()` |
| `slug collision: …` | a hand-edited or renamed event log claims another identity's slug. Two harvested identities that render to one slug no longer collide: the second takes a disambiguated slug (site-07, `tests/test_events.py`) | fix the log file by hand; never loosen the slugifier |
| `validate-ckan-compat: FAIL` | a record would be refused by CKAN | [[materialize-and-validate]] §4 |
| `harvest run: ALARM — zenodo: implausible_listing (community:<slug>)`, exit 3; in CI the `alarm` job ("a source answered implausibly") fails after the harvest committed and the site deployed | a Zenodo community listing was refused (#89): it stated more records than `max_community_records` (a listing whose community filter was not applied states all of Zenodo, about 8.1 million), or it served a record whose own `metadata.communities` does not name the community. Nothing from that listing was used, and the community's records from earlier runs are untouched | do what the alarm's `action` says. Open the community's page and compare its count: if it has really grown past the ceiling, raise `max_community_records` in `sources.yaml`. If a record really is in the community but Zenodo's metadata says otherwise, Zenodo has changed how it states membership: fix `ZenodoAdapter._read_community`. Otherwise it was a Zenodo fault, and the next run reads the listing again |

Nothing in this table should stop the run. If an exception escapes
`run_adapter`, that is a bug in `run_adapter`, not in your adapter.

## 8. Committing a harvest

```sh
git add data/events data/records data/state data/cache
git commit -m "harvest: <what changed>"
```

`data/events/` and `data/state/last-run.json` are always part of the commit. `data/records/` is
derived but **is** committed, because it is what the site globs and what CKAN
would receive on promotion day.

`data/state/fetch-state.json` goes with the events or not at all: its
validators stand for pages whose changes are in them. Discarding a run means
`git checkout -- data/events data/records data/state/fetch-state.json` (and
`git clean` for new files). If you forget it, the next run notices that the
event log is not the one the file was saved beside, ignores it and reads every
page in full.

---

**Last executed:** 2026-09-01 — the first coherent harvest. (`--max-records`
was the knob then, and it capped what each source *read*; §2 explains why it is
now `--max-changes`.) `uv run python -m
harvest run --max-records 5` exited 0 against the live upstreams: all seven adapters
`implemented: true`, six reachable and five records each (30 events, 30
records), `wdh` correctly `reachable: false` behind its auth wall,
`validate-ckan-compat: OK`, `ok: true`.

Two things worth knowing before you repeat it:

- **On this run, `GITHUB_TOKEN` also armed the model.** At the time it gave
  `harvest/extract.py` a credential for GitHub Models. The endpoint answered
  `410 github_models_retirement_brownout`, and the degradation path took over
  exactly as specified: seven pages queued to
  `data/state/pending-extraction.json`, one notice each, and the run still
  exited 0. Since December 2026 only `$HARVEST_LLM_TOKEN` arms Tier 3 locally
  ([[drain-the-pending-extraction-queue]] §2), so leave it unset if you want the
  deterministic path only.
- **The committed `data/cache/` entries did not hit.** They are keyed on page
  content, and the two pages they were captured from are not among the five
  `--max-records 5` reaches. `cache.hit_rate: 0.0` on a first run is therefore not a
  fault; it means the crawl went somewhere else.

A second `run --max-records 5` immediately afterwards reported `changed: 0` for every
source, `events_appended: 0`, and left only `data/state/last-run.json` modified —
the change-detection and heartbeat proof in §5, performed.
