---
type: runbook
id: RUN-run-a-harvest-locally
status: current
date: 2026-08-31
related: [adr-0026-change-detection-by-source-key, adr-0031-the-harvest-never-fails-on-llm-unavailability, adr-0029-scheduling-and-the-heartbeat-commit, materialize-and-validate, add-a-source-adapter, adr-0041-a-mapping-improvement-must-reach-the-existing-corpus, adr-0044-the-harvest-is-a-staged-pipeline]
tags: [runbook, harvest]
last_executed: 2026-09-01
---

# Runbook — run a harvest locally

**Goal:** run the pipeline end to end against the real sources, understand what
it did, and know how to lift the prototype cap when you mean to.
**Prerequisites:** [[local-dev-setup]] done.
**Governed by:** [[adr-0026-change-detection-by-source-key]],
[[adr-0031-the-harvest-never-fails-on-llm-unavailability]],
[[adr-0044-the-harvest-is-a-staged-pipeline]].

---

## 1. The one-liner

```sh
make harvest
```

which is exactly:

```sh
uv run python -m harvest run
```

That runs the four stages in turn
([[adr-0044-the-harvest-is-a-staged-pipeline]]), each stopping itself at its
deadline in `sources.yaml -> pipeline`, and handing the next whole files in the
work directory `.harvest/` (gitignored):

1. `harvest fetch` reads each enabled source's own routes into
   `.harvest/fetched/<source>/`, skipping what the event log already records,
   until its routes end, `max_records` changed observations are pending (§2)
   or its turn of the deadline passes.
2. `harvest describe` asks DataCite, Crossref, Zenodo and arXiv about the DOIs
   (and Crossref's title search about the titles) into `.harvest/described/`
   and `.harvest/titles/`.
3. `harvest infer` builds the observations to record, Tier 3 included, into
   `.harvest/observations/<source>/`, deferring one whose DOI the describe
   stage did not reach.
4. `harvest record` appends events on change only → replays
   `data/annotations/` and checks pins → replays into `data/records/` →
   validates → reconciles the iea-wind.org Task tables against the records →
   saves `data/state/fetch-state.json` (only after a run that passed the gate)
   → writes `data/state/last-run.json`.

Only the record stage writes `data/events/` and `data/records/` (the infer
stage may add to `data/cache/` and the pending-extraction queue). A stage that fails outright still
leaves the next its complete files, so the stages after it carry on. Each verb
can also be run on its own, in order, as CI runs them:

```sh
uv run python -m harvest fetch [--source X] [--max-records N] [--deadline-minutes M]
uv run python -m harvest describe [--deadline-minutes M]
uv run python -m harvest infer [--source X] [--max-records N] [--deadline-minutes M]
uv run python -m harvest record [--dry-run] [--no-materialize] [--no-annotations] [--linkcheck]
```

Each of them, and `run`, takes `--work-dir` (default `<root>/.harvest`). `harvest run` takes
no `--deadline-minutes`: it uses `sources.yaml`'s deadlines.

**Exit codes.** `0` means the run completed and, unless `--no-materialize`
skipped it, the CKAN gate passed. `fetch`, `describe` and `infer` exit `0`
whatever a source did. `1` means the gate failed, and every
violation is printed to stderr, or recording itself failed: `harvest record:
FAILED — …` on stderr, a `run_failed` notice and `ok: false`. Either way
`last-run.json` is written. `2` is a usage error. `3` (from `record`, and so
`run`) means the run was written and passed the gate, but a source answered
something the fetch stage refused to believe: read `alarms` (§4, §7). An
unreachable source does
**not** fail the run — it is reported. That is deliberate
([[adr-0031-the-harvest-never-fails-on-llm-unavailability]]).

## 2. The cap, and the deadlines

There is one cap, `max_records`: the most **changed observations one source may
have pending**, from the fetch that reads them until the record stage appends
them ([[adr-0044-the-harvest-is-a-staged-pipeline]] rule 5). It is
`sources.yaml -> pipeline -> max_records` (`harvest.DEFAULT_MAX_RECORDS ==
50`), one value for every source; `--max-records N` overrides it for one run,
and the GitHub Actions workflow passes its `max_records` dispatch input
straight through. There is no per-source cap.

An unchanged observation never counts against it. The fetch stage first
reconciles what `.harvest/` carried over from an earlier run (dropping what is
recorded, superseded, older than `pipeline.carry_over_days` or unreadable),
then fetches at most `max_records − pending` new changed observations, and
stops the source there (`stopped: "max_records"`). A deferred observation
(awaiting a description, or over the cap) stays pending and keeps counting, so
a backlog never grows past `max_records`. Each is reported in a
`records_deferred` notice, and the next run carries on with it. A crawl
(iea-wind.org) is one observation, and its records are counted where the infer
stage assembles them (fixtures `x-26`, `x-64`, `x-65`).

Each stage also has a deadline (`pipeline.stages.<stage>.deadline_minutes`).
Sources take weighted turns of the fetch deadline (`pipeline.fetch_weights`)
and authorities of the describe deadline (`pipeline.describe_weights`); time
one leaves unused passes to the next. A passed deadline is never an error: the
requests not sent are listed in `unread`, a `deadline_passed` notice names the
host, and what was not read waits for the next run.

Until December 2026 the cap was `max_changes`, on records *written* while
every source was read in full under per-host time budgets; ADR-0044 explains
why it went. Before that it was `max_records` capping what a source *read*,
before change detection, so the same first rows of every listing used it up
every week: iea-wind.org stopped at Task 49 and Zenodo at its second community.
Today's `max_records` counts only changed observations, so unchanged rows never
use it up.

### Overriding it — per run

```sh
uv run python -m harvest run --max-records 500   # one run
make harvest MAX_RECORDS=500                     # identical
```

The `MAX_RECORDS` variable is declared at the top of the `Makefile` for exactly
this. Blank means `sources.yaml`'s. In CI, run the workflow by hand and fill in
`max_records` to write a backlog or a `MAPPING_VERSION` bump in fewer runs; the
scheduled run uses the default. A stage's deadline is lifted for one local run
with `--deadline-minutes M` on that stage's verb.

## 3. Narrowing a run

```sh
uv run python -m harvest run --source zenodo                  # one source
uv run python -m harvest run --source zenodo --source github  # repeatable
uv run python -m harvest run --dry-run                        # run every stage and report, append no scraped events
uv run python -m harvest run --no-materialize                 # skip the replay into data/records/
uv run python -m harvest run --no-annotations                 # skip replaying data/annotations/ and the pin check
uv run python -m harvest -v run                               # debug logging (-v goes before the verb)
```

`--dry-run` is the safe first move against a source you have just changed: it
runs every stage, so it exercises `harvest()` and `map()`, counts what *would* change, appends no
`scraped` events and saves no fetch state. It is not a run that writes
nothing. It still replays `data/annotations/` and checks pins, which append
`annotated` and `pin_notice` events when there is something to append, and
still rewrites `data/records/`. Add `--no-annotations --no-materialize` to keep
both `data/events/` and `data/records/` as they are. It always writes
`data/state/last-run.json`, because that file is written on every run without
exception. A dry run removes nothing from `.harvest/`, so what it fetched stays
pending and counts against the next run's `max_records`; delete `.harvest/` to
start clean (it holds no catalogue data).

## 4. Read the report

```sh
uv run python -m harvest report
```

Prints `data/state/last-run.json`. What to look at, in order:

| Field | Means |
|---|---|
| `ok` | did the CKAN gate pass |
| `alarms` | **read these first.** Each is something a source answered that the harvest refused to believe, and did not use: today, a Zenodo community listing over `sources.yaml -> zenodo.max_community_records`, or one that served a record not naming the community (#89, fixtures `zen-15`, `zen-16`). Each says what was seen (`detail`) and what to do (`action`). `harvest record` (and `harvest run`) exits 3; in CI the run is committed and deployed, then the `alarm` job fails (§7) |
| `sources.<name>.implemented` | `false` = its `harvest()` raised `NotImplementedError`, or its module failed to import (`no adapter registered for source …` in `errors`; the import error is in the log). **All eight are built, so this should never be `false`** |
| `sources.<name>.reachable` | `false` = network, auth wall, robots, or an exception; see `errors` |
| `sources.<name>.read` / `unread` | `read-in-full`, `read-in-part` or `not-read` (#40). `unread` lists what a source that answered could not give: a failed page or query, or requests a stage's deadline stopped. Read in part is not a failure; the next run asks for all of it again |
| `sources.<name>.seen` / `fetched` / `changed` / `skipped_unchanged` | change detection working as designed: `seen` is everything the fetch stage met before the source's routes ended or it stopped, `fetched` the changed observations it wrote to `.harvest/`, `changed` the events the record stage appended |
| `sources.<name>.stopped` | why the fetch stopped before the routes ended: `max_records` or `deadline`; empty when they ran to their end |
| `sources.<name>.pending` / `carried` / `deferred` | `pending`: changed observations still in `.harvest/` after this run, against `max_records` (§2); `carried`: what the fetch stage's reconciliation found from an earlier run; `deferred`: observations the infer stage could not finish (`deferred_reasons`: awaiting description, or `max_records`). The next run carries on with them |
| `sources.<name>.not_modified` | records on pages that answered 304, served from what the last committed run kept (fixture `x-34`); counted in `seen` and `skipped_unchanged` too |
| `unreachable_sources` | the sources not read this run |
| `last_read` | when a run last read each source, carried from the report this one replaced; a run that is not `ok`, or a `--dry-run`, moves no date. The home page names each source a run had read and this one could not, with this date, and each read in part. A source absent here has never been read: only the About page's status table says so ("never"). Its status sentence links `run_url` (the Actions run; `null` locally) |
| `notices` | every notice the run raised, among them displacements (an access displacement also names the system and the basis of the value shown), pins, merge proposals, deferrals (`records_deferred`), rate limits, passed deadlines (`deadline_passed`), a stage that wrote no report (`stage_not_completed`: its step was stopped or did not run), sources read in part, unread pages, unresolved citations, Task-table shortfalls, queued extractions and a failed run — **this is the monthly curator read** |
| `dropped_dois` | DOIs dropped because they are malformed or their registries have no such DOI (both DataCite and Crossref answered "not found"). A DOI the describe stage did not reach is never dropped, only deferred. Never silent |
| `unmapped_licenses` | the source said something the licence table did not recognise |
| `cache.hits` / `misses` / `hit_rate` | pages that needed the model: a hit is one the committed cache answered, a miss one it could not, which then cost a model call or a queue entry. A page the patterns classify is neither (fixture `iea-17`) |
| `hosts.<host>` | pacing for an API that limits the harvester as a whole, from `sources.yaml -> hosts` (fixture `x-27`): `requests`, `refused` (HTTP 429), `retried`, `gave_up`, and `advertised_limits`, the limit the host's own headers stated. Crossref is paced at one request a second and arXiv at one every 3 s. Any refusal also raises a `rate_limited` notice. `refused` above 0 means lengthen `min_request_interval_seconds`; `gave_up` above 0 means answers are missing from the run. Every host the fetch and describe stages asked also appears (fixture `x-28` as amended): `request_seconds` (a measurement, never a limit), `failed` (timeouts and refused connections), `skipped` (requests not sent because their stage's deadline had passed) and `not_modified`, the requests answered 304 (`x-34`), which still count. Any skip raises a `deadline_passed` notice, and what that host wasn't asked waits for the next run |
| `pending_extraction` | the Tier-3 backlog — see [[drain-the-pending-extraction-queue]] |
| `task_tables` | each Task publication table on iea-wind.org that the run read (Task 43's, today), against the catalogue: `rows_with_doi_held` of `rows_with_doi` is its figure; `held_under_another_doi`, `missing` (each with its `cause`) and `unmatched` (each with its `reason`) name every row not held under its own DOI. A shortfall in the DOI rows raises a `task_table_rows_not_held` notice (fixture `iea-18`) |
| `validation_violations` | why `ok` is false |

All eight adapters are built, so a healthy run reports `"implemented": true`
for all eight. `arxiv` has no listing, so the fetch stage reads nothing from
it: the describe stage asks arXiv's API about the arXiv DOIs the catalogue
holds, about 50 a request at one request every 3 s, so a run asks it once or
twice (#65). The describe stage takes no `--source`: whichever sources a run
fetched, it asks every authority. **One source is routinely unreachable locally, and that is
expected:** `wdh`, always. Its listing endpoint is behind an authentication
wall and the adapter disables itself rather than guessing (fixture `wdh-07`).

**`github` is often read in part locally** (`read-in-part`): `unread` and a
`source_read_incomplete` notice say how many of the listed repositories it
read and why it stopped. The next run starts with what this one did not reach
(fixture `gh-13`; the numbers are in `sources.yaml`'s `api.github.com` comments):

- With `$GITHUB_TOKEN` unset, GitHub allows 60 requests an hour, and the read
  stops after about 25 repositories with `set $GITHUB_TOKEN`. Export one
  (`export GITHUB_TOKEN=$(gh auth token)`, or any classic token with no
  scopes: every repository read here is public). A personal token allows
  5,000 requests an hour.
- With a token, a full read with no fetch state is about 940 requests, 934
  of them counted against the hour, which took 344 s from a laptop. Once
  `data/state/fetch-state.json` holds GitHub's validators it is about 840,
  812 of them `304`s, which counted 22 and took 267 s (#67,
  `sources.yaml`). Bumping the adapter's `MAPPING_VERSION`, or editing its
  `sources.yaml` entry, discards its fetch state, so the first run after one
  is the expensive kind; any other code change (a comment, a docstring, a
  refactor) does not (ADR-0041 as amended, #86). GitHub's turn of the fetch deadline is
  weighted (`pipeline.fetch_weights -> github`); a slower connection runs
  out of it first, and a `deadline_passed` notice comes with the other.
- `max_records` stops it too: a read that finds more than `max_records`
  changed repositories stops there (`stopped: "max_records"`) and leaves the
  rest to the next run. Unchanged repositories never count.
- To read everything in one local run, run the stages by hand with a longer
  fetch deadline and a higher cap, for example
  `uv run python -m harvest fetch --source github --deadline-minutes 60
  --max-records 1000`, then `describe`, `infer` and `record` (§1).

`GITHUB_TOKEN` no longer arms the model. Since GitHub Models was replaced
by Claude ([[adr-0030-llm-access-via-github-models]] as amended), only
`$HARVEST_LLM_TOKEN` gives Tier 3 a credential, so exporting `GITHUB_TOKEN`
for the `github` adapter is always safe.

Either way this is correct degradation, not a failure — `ok` stays `true`, the
other sources harvest normally, and existing records are untouched.

## 5. Prove change detection works

Run until no source reports `pending` or `deferred` above 0, a `stopped`
reason or `read-in-part` (a first run fetches at most `max_records` changed
observations a source, a record can wait a run for its description, and
GitHub read without a token stops early), then once more. That run must report `changed: 0` for every source and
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
(`harvest/http.py`; fixture `gh-15`), and nothing else so far.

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
| `harvest: ALARM — zenodo: implausible_listing (community:<slug>)`, exit 3; in CI the `alarm` job ("a source answered implausibly") fails after the harvest committed and the site deployed | a Zenodo community listing was refused (#89): it stated more records than `max_community_records` (a listing whose community filter was not applied states all of Zenodo, about 8.1 million), or it served a record whose own `metadata.communities` does not name the community. Nothing from that listing was used, and the community's records from earlier runs are untouched | do what the alarm's `action` says. Open the community's page and compare its count: if it has really grown past the ceiling, raise `max_community_records` in `sources.yaml`. If a record really is in the community but Zenodo's metadata says otherwise, Zenodo has changed how it states membership: fix `ZenodoAdapter._read_community`. Otherwise it was a Zenodo fault, and the next run reads the listing again |

| `stage_not_completed` notice | a stage wrote no report: its step was stopped or did not run | nothing: the run recorded only what the stages before it completed, and what it did not finish waits for the next run |

Nothing in this table should stop the run. If an exception escapes a stage
(`harvest/stages.py`, `harvest/describe.py`), that is a bug in the stage, not
in your adapter.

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

`.harvest/` is never committed (it is gitignored). In CI the Actions cache
carries it to the next run; locally it simply stays on disk.

---

**Last executed:** 2026-09-01 — the first coherent harvest, in one pass. (The
`--max-records` of then capped what each source *read*; §2 explains how
today's, of the same name, differs.) `uv run python -m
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
