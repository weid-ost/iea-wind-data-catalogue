---
type: architecture
id: architecture
status: current
date: 2026-08-31
related: [index, record-format, adr-0044-the-harvest-is-a-staged-pipeline]
tags: [architecture, overview]
---

# Architecture

The whole system, end to end. The binding decisions are the ADRs in
`docs/adrs/`; the interfaces are asserted by the models in `harvest/` and by `tests/`. Where
this page and the code disagree, the code is right and this page is a bug.

See [[motivation]] for why any of this exists, [[index]] for the vault map, and
[[record-format]] for the shapes.

---

## 1. In one paragraph

Nobody who has already published a fully-described dataset to Zenodo will log
into a second system to describe it again. So the catalogue asks nothing of
anyone ([[adr-0020-aggregation-only]]): a scheduled job watches the places
where IEA Wind people already publish, records what it finds as an append-only
event log, materialises that log into CKAN-shaped JSON records, validates them
against what CKAN's API would accept, and renders them as a static site whose
listing filters in the reader's browser. There is no database, no server, no
login and no billing account. The repository *is* the system.

---

## 2. The pipeline

```mermaid
flowchart TB
    subgraph SRC["Sources — sources.yaml is the register"]
        Z["Zenodo API<br/><i>tier 1</i>"]
        DC["DataCite API<br/><i>tier 1</i>"]
        CR["Crossref API<br/><i>tier 1</i>"]
        GH["GitHub API<br/><i>tier 1</i>"]
        OS["OSTI API<br/><i>tier 1</i>"]
        AX["arXiv API<br/><i>tier 1, describes arXiv DOIs only</i>"]
        WD["Wind Data Hub<br/><i>tier 2</i>"]
        IW["iea-wind.org task pages + publications library<br/><i>tier 3, HTML; WordPress JSON</i>"]
    end

    subgraph AD["harvest/adapters/* — one per source, called by the stages"]
        A1["harvest fetch: harvest()<br/>RawObservation, verbatim<br/>+ the SOURCE KEY<br/>→ .harvest/fetched/"]
        A2["harvest infer: assemble() + map(raw)<br/>map is pure: no network, no clock<br/>→ .harvest/observations/"]
    end

    DS["harvest describe — harvest/describe.py<br/>each DOI cites() names, and each DOI held,<br/>asked of its authority<br/>→ .harvest/described/"]

    subgraph T3["Tier-3 side-channel — ADR-0024/0025/0031"]
        TR["trafilatura → sanitize.html_to_text"]
        RX["doi.extract_dois<br/><i>identifiers never come from the model</i>"]
        CA[("data/cache/&lt;sha256&gt;.json<br/>COMMITTED<br/>key = content+prompt+model")]
        LLM["extract() — Messages API POST<br/>Claude Haiku via WIF, no secret"]
        PQ[("data/state/pending-extraction.json<br/>cache miss + no model = queue, continue")]
        RES["Adapter.complete() reads the describe stage's answers<br/><i>described · not found: dropped and logged ·<br/>not reached: deferred to the next run</i>"]
    end

    EV[("data/events/&lt;slug&gt;.jsonl<br/><b>SOURCE OF TRUTH</b><br/>append-only, append-on-change")]
    ANN["annotations — curator<br/>events.annotate / withdraw<br/>local.* only, additive"]
    RS["resolve() / replay()<br/>source.* wholesale per system,<br/>local.* latest-wins,<br/>set-valued fields union,<br/>provenance follows the value"]
    REC[("data/records/&lt;slug&gt;.json<br/>DERIVED — CKAN package dicts<br/>byte-stable")]
    VAL{"validate-ckan-compat<br/>slugs · tags · licences · string extras<br/>owner_org · groups · state"}
    RR[("data/state/last-run.json<br/>run report + HEARTBEAT")]

    subgraph SITE["site/ — Astro renders, it does not own the data"]
        GL["glob loader over ../records/*.json<br/>Zod schema = the gate again"]
        PG["astro build → dist/<br/>render gates"]
        GAL["/dev/components gallery<br/>noindex"]
    end

    PAGES["GitHub Pages — HTTPS, custom domain"]

    SRC --> A1 --> DS --> A2
    IW -.-> TR --> RX --> CA
    CA -- miss --> LLM
    LLM -- "None: no key, rate limit, outage" --> PQ
    LLM -- hit --> RES
    CA -- hit --> RES
    DS --> RES
    RES --> A2
    A2 -- "harvest record: source key changed?" --> EV
    A2 -. "unchanged ⇒ NO event at all" .-> RR
    ANN --> EV
    EV --> RS --> REC --> VAL
    VAL -- pass --> GL --> PG --> PAGES
    VAL -- fail --> RR
    RR --> GL
    PQ --> RR
    REC --> RR
```

Read the arrows that go *backwards* as carefully as the ones that go forwards:
an unchanged source key writes nothing to `data/events/` but is still counted in
`data/state/last-run.json`; a validation failure is reported rather than silently
skipped; and the run report feeds the site so that staleness is visible to a
visitor rather than only to a CI dashboard.

The harvest is four stages, `harvest fetch` → `harvest describe` → `harvest
infer` → `harvest record`, each its own CLI verb and, in CI, its own workflow
step with its own timeout ([[adr-0044-the-harvest-is-a-staged-pipeline]]).
They hand each other whole files in the work directory `.harvest/`
(gitignored; carried between runs in the Actions cache), and each stops itself
cleanly at its deadline in `sources.yaml -> pipeline`, leaving what it did not
reach for the next run. Only the fetch and describe stages ask the sources and
registries, only infer asks Claude, and only record writes `data/events/` and
`data/records/`. Nothing reaches either unless it has passed every stage.

### 2.1 What a reader is told: five steps

The About page draws the same pipeline as five steps in the reader's words
(`site/src/lib/how-it-works.ts`, rendered by `StepDiagram.astro`, #61). This is
that flow against the code; change the two together.

```mermaid
flowchart LR
    F["<b>Find</b><br/>each adapter reads its routes:<br/>Task pages and IEA Wind's publications,<br/>Zenodo communities and subjects,<br/>Task GitHub orgs and topics,<br/>DataCite, Crossref and OSTI searches<br/><i>discovered_via → the Listed by claims</i>"]
    D["<b>Describe</b><br/>harvest/describe.py: every DOI by its<br/>registry, a Zenodo DOI by Zenodo too;<br/>resolve() composes by sources.yaml<br/>precedence, iea-wind.org last<br/><i>source_system = Described by</i>"]
    C1["<b>Decide</b><br/>harvest/claims.py + inclusion.py:<br/>direct, cites or cited by;<br/>none = kept, not listed<br/><i>inclusion_basis, claims</i>"]
    K["<b>Classify</b><br/>harvest/resource_types.py:<br/>IEA Wind's listing type first,<br/>then the registry's vocabulary<br/><i>resource_type under resource_kind</i>"]
    S["<b>Show</b><br/>materialize → data/records → Astro:<br/>access (harvest/access.py) and<br/>Published at (harvest/published.py)<br/><i>the facets and the record page</i>"]
    F --> D --> C1 --> K --> S
```

Find and describe happen in the harvest's fetch and describe stages, and reach
the log through its infer and record stages; decide, classify
and the derived half of show happen at materialise time, from the log alone
(ADR-0040 §3), so a change to any of them reaches every record on the next
rebuild with nothing re-harvested.

### 2.2 The stages, named

| Stage | Entry point | Writes | Notes |
|---|---|---|---|
| fetch | `harvest fetch`: `harvest.stages.fetch_stage`, calling `Adapter.harvest()` | `.harvest/fetched/<source>/` | verbatim `RawObservation`s, changed ones only; first reconciles what the cache carried over, then stops at the source's turn of the deadline or `max_records` pending per source (`harvest/pipeline.py`: the work directory, deadlines, carry-over) |
| describe | `harvest describe`: `harvest.describe.describe_stage` | `.harvest/described/<authority>/`, `.harvest/titles/` | each DOI an observation `cites()` and each DOI held, asked of its authority (DataCite, Crossref, Zenodo, arXiv) and Crossref's title search, in weighted turns of the deadline |
| infer | `harvest infer`: `harvest.stages.infer_stage`, calling `Adapter.assemble()` | `.harvest/observations/<source>/` | reads the describe stage's answers through `harvest.registry.FileRegistry` (described, not found, not reached); defers an observation awaiting a description; Tier 3 asks Claude here; a crawl's records count against `max_records` here |
| map | `Adapter.map(raw)` | nothing | pure; called in the infer stage; this is what fixture tests call, offline |
| change detection | `harvest.adapters.base.is_unchanged`, over `harvest.events.has_changed` | nothing | in fetch, infer and record; [[adr-0026-change-detection-by-source-key]] |
| append | `harvest record`: `harvest.stages.record_source`, calling `harvest.events.record_scrape` | `data/events/<slug>.jsonl` | append-only, append-on-change; the only writer of scraped events |
| annotate | `harvest.events.annotate` / `withdraw` | `data/events/<slug>.jsonl` | `local.*` only |
| replay annotations | `harvest.annotations.apply_annotations` | `data/events/<slug>.jsonl` | `data/annotations/*.yaml` → `annotated` events, idempotently; part of `record` (so of `run`) and `materialize` |
| check pins | `harvest.annotations.check_pins` | `data/events/<slug>.jsonl` | one `pin_notice` per observed source key when a pinned page moves (§4.3) |
| resolve | `harvest.events.resolve` | nothing | folds a log into a `ResolvedRecord`; each field's provenance comes from the system whose value it shows, by the same precedence (#54), and a value stated with no entry is `api` from that system, so every value shown has an origin (#60) |
| materialise | `harvest.materialize.materialize_all` | `data/records/<slug>.json` | byte-stable; prunes orphans. Derives what no source states alone: the specific type, IEA Wind's own listing type first ([[adr-0040-vocabulary-is-defined-once-and-shown-at-two-levels]] as amended by #56); each record's claims (`harvest.claims`: every route, every Task its own title, keywords or publisher names, every Task its description says the work was done in (#66), every annotation and citation, each with a link), and from them its Tasks and its inclusion basis and evidence ([[adr-0043-what-belongs-in-the-catalogue]] §3 as amended, #59), each route's claim naming the route, its source, the date it first found the work and, when it does not count, why (#39, which the site's Not included page lists and tallies); the access status with its basis, strongest evidence first (`harvest.access`, #55); and where the work is published, one entry per host, named by `vocabulary.yaml` → `hosts` (`harvest.published`, #61) |
| validate | `harvest.ckan_compat.validate_records` | nothing | prints **every** violation, not the first |
| reconcile Task tables | `harvest.tasktables.reconcile` | nothing | each iea-wind.org Task publication table the run read, against the listed records: held, held under another DOI, missing (with cause), unmatched (#41, `iea-18`) |
| keep validators | `harvest.http.save_fetch_states` | `data/state/fetch-state.json` | only after a run that passed the gate, and per source only if its fetch read every route with nothing failing or stopping it and the infer and record stages deferred and erred on nothing of it; ignored beside any other `data/events/` (#29) |
| report | `harvest.runreport.RunReport.write` | `data/state/last-run.json` | **written every run, always** |
| render | `astro build` | `site/dist/` | records load via glob; a record page gives the title, where the work lives, its authors, the opening of its description, and its values, each citing numbered notes that link each source the catalogue read once and say how every other value was inferred, its row marked with its integrity (`RecordDetail.astro`, `lib/provenance.ts`, `lib/footnotes.ts`, #60); then how to cite it, how the catalogue found it, and its history |

`uv run python -m harvest run` runs fetch → describe → infer → record in turn,
for local use; in CI each is its own workflow step. The record stage performs
append → replay `data/annotations/` → check pins → materialise → validate →
reconcile Task tables → keep validators → report. See [[run-a-harvest-locally]]
and [[adr-0044-the-harvest-is-a-staged-pipeline]].

Two steps are deliberately **not** in that run, and are separate verbs:
`harvest dedupe` writes merge decisions into the log, and `harvest linkcheck`
talks to every upstream a record points at. Neither belongs in an unattended
weekly job without being asked for — `record --linkcheck` (or `run
--linkcheck`) opts in. Both write to
`data/state/` (`merge-proposals.json`, `link-check.json`) and to the run report's
`notices`; neither ever edits `data/records/`. See [[correct-a-record]] §6 and §7.

---

## 3. Identity, slugs and URLs

One string ties the whole system together. `harvest.identity.identity_key`
derives it, strictly in preference order — DOI, then `source_system|source_id`,
then a documented-as-fragile hash of title + first-author surname + year.
`harvest.identity.slug_for_identity` renders it once, and that one slug is
simultaneously:

- the CKAN `package.name`,
- `data/records/<slug>.json`,
- `data/events/<slug>.jsonl`,
- the site URL `/record/<slug>/`.

The slug depends on the identity key **and nothing else** — never on the title
— which is what makes record URLs citable across a retitle. Full rules and the
collision behaviour are in [[record-format]].

**One key per artifact (#52, #63).** Before `identity_key` sees a DOI,
`harvest.identity.canonical_doi` keys a version DOI on its concept DOI wherever
the registry names the concept, whichever repository minted it: Zenodo's
`conceptdoi`; a DataCite `IsVersionOf` to the version's own DOI less its suffix
(Mendeley Data's `.1`), or one the concept's record answers with `HasVersion`;
DTU Data's `IsIdenticalTo`; or, for a version whose own record is silent
(4TU.ResearchData's `.v1`), the concept's record relating the two. It reads the
payload the observation already carries and the other registry records the
adapter already holds, with no network call. So a deposit found through
Zenodo, a DataCite query and an iea-wind.org page is one record whichever DOI
each of them saw, and the version DOIs are its
`alias_dois`: a citation of one counts for scope ([[adr-0043-what-belongs-in-the-catalogue]]),
a search for one finds the record, and the record page lists them as its
Version DOIs. Dedupe's `version-pair` merge is left for a version whose concept
only dedupe can tell ([[adr-0042-the-concept-doi-is-the-record]], as amended).
Which record a merge lists is one rule's, `harvest.dedupe.direction`: the
concept beats a version, the published version its preprint, the publishing
site a listing of it, the original a copy, and only then the key. The two
pages of a merge name each other by DOI: "Listed as" on the one merged away,
"Also catalogued as" on the one listed.

**Every DOI is described by its authority (#53).** Whichever source found a
DOI, its description comes from the registry that minted it (DataCite or
Crossref) and, for a Zenodo or arXiv DOI, from that repository too: each
payload mapped by that adapter's own `map()` and filed under its own
`source_system`. The describe stage (`harvest/describe.py`) runs after the
fetch and before the infer stage, so a DOI an iea-wind.org page or a README
badge named this run is described this run; one lacking its authority's
description is asked every run, and the rest are refreshed once every four
weeks, each authority in a weighted turn of the stage's deadline. A DOI the
stage did not reach is never dropped: what cites it waits for the next run,
and a DOI record iea-wind.org only cites is written once an authority has
described it, never before (#78,
[[adr-0044-the-harvest-is-a-staged-pipeline]]). An iea-wind.org
page contributes only what it states (the Task, its link, the row's title and
year), at the lowest precedence. A GitHub repository keeps its own identity
whatever its README badge says: the repository and the deposit the badge names
are two artifacts and two records, and the repository's record `Cites` the
deposit (`tests/test_identity_rules.py`, `tests/test_github.py` gh-02/gh-03).

---

## 4. The Tier-3 side-channel

Tier 1 is deterministic and carries the majority of records. It never involves
a model ([[adr-0024-the-llm-boundary]]). The heterogeneous HTML of the task
microsites is the only place a model earns its keep, and it is fenced in on
four sides:

1. **Clean text in, never raw HTML.** `trafilatura` for main content, then
   `harvest.sanitize.html_to_text`. This cuts tokens by roughly an order of
   magnitude, improves accuracy, and is also the prompt-injection boundary —
   a harvested page is hostile input to a system that then writes records.
2. **Identifiers never come from the model.** `harvest.doi.extract_dois`
   regexes them out deterministically; the model is asked to *assign* them.
   Every one is named in the adapter's `cites()`, the describe stage asks
   DataCite and Crossref about it, and the infer stage reads the answer
   (`harvest/registry.py`): a DOI both registries answer "not found" means the
   record is dropped and logged; one the stage did not reach defers the record
   to the next run. Hallucinated identifiers become structurally impossible
   rather than merely unlikely.
3. **Extraction, not generation.** Titles and abstracts are copied, never
   summarised, which is what makes two model lineages an auditable footnote
   instead of a quality problem.
4. **The cache is committed** ([[adr-0025-the-extraction-cache-is-committed]]).
   `data/cache/<sha256(content + prompt_version + model_id)>.json`. A rebuild
   replays the cache rather than re-inferring, which is the only reason
   "rebuild from the repo" and "AI harvester" are not in direct conflict.

If the model is unavailable for any reason — no token, rate limit, outage,
schema-validation failure — `extract()` returns `None`, the page is appended to
`data/state/pending-extraction.json`, and the run continues and succeeds
([[adr-0031-the-harvest-never-fails-on-llm-unavailability]]). Someone drains
the queue later, or never: see
[[drain-the-pending-extraction-queue]].

---

## 5. The heartbeat and the dormancy loop

GitHub disables scheduled workflows after 60 days with no repository activity,
and **only commits count** — tags, releases, issues and merged PRs do not.

```mermaid
flowchart LR
    CRON["weekly cron<br/>+ workflow_dispatch"] --> RUN["harvest fetch → describe<br/>→ infer → record"]
    RUN --> HB["write data/state/last-run.json<br/><b>always</b>, even a total no-op"]
    HB --> COMMIT["git commit"]
    COMMIT --> ACT["repository activity"]
    ACT -->|"resets the 60-day clock"| CRON
    COMMIT --> BUILD["build + deploy<br/><b>same workflow run</b>"]
    BUILD --> PAGES["GitHub Pages"]
    HB --> BANNER["status card on the homepage<br/>warning past 45 days (the reader's clock),<br/>or when a source read before could not be read"]
```

Consequences that bite people:

- **`data/state/last-run.json` is written on every run, including a complete no-op
  and including a failed one.** That is the entire keepalive. It is implemented
  inline rather than by adding a Marketplace keepalive action, because an
  action running in a workflow with repo write permissions is a supply-chain
  risk not worth taking for three lines of code.
- **A failed or cancelled harvest commits its state, never its events.** If the
  Record step did not succeed, the heartbeat step puts `data/events/` and
  `data/records/` back as they were before committing, so events never reach
  `main` without the records built from them (#48). On 15 December 2026 a run
  cancelled at the job's time limit committed 33 event files and no records,
  and the replay gate failed on every branch until the records were rebuilt.
  Upstream still holds what was put back, so the next run writes it. The
  conditional-GET state, `data/state/fetch-state.json`, goes back with them
  (#29): beside events that were put back, its validators would answer 304
  for changes the log no longer holds, and the next run would never write
  them. It names the event log it was saved beside and is ignored beside any
  other, so a slip costs a full read, never a record.
- **Every stage stops itself well inside its step's timeout.** Fetch has an
  18-minute deadline in a 21-minute step, describe 10 in 13, infer 6 in 9, and
  record a step of 8; the job's 65 minutes span every step, setup, the commit
  and a margin (`sources.yaml -> pipeline`, held to the workflow by
  `tests/test_pipeline.py`). A passed deadline is never an error: the stage
  keeps the files it wrote whole, reports what it did not reach, and the
  stages after it carry on, so a slow day ends with sources read in part and
  a commit, never a cancelled job
  ([[adr-0044-the-harvest-is-a-staged-pipeline]], fixture `x-28` as
  amended). Describe, infer and record run `if: !cancelled()`, so even a step
  that hits its timeout leaves the next its complete files.
- **Pushes made with `GITHUB_TOKEN` deliberately do not trigger further
  workflows**, so build and deploy must live in the *same* workflow run as the
  harvest, not in a separate workflow listening for the commit.
- **Staleness is surfaced on the site, not in the Actions tab.** Nobody checks
  a CI dashboard for a dormant project. See
  [[adr-0029-scheduling-and-the-heartbeat-commit]] and
  [[re-enable-a-dormant-cron]].

---

## 6. Trust boundaries

| Boundary | What crosses it | Control |
|---|---|---|
| upstream API → adapter | JSON | `HarvestClient`: robots-aware, throttled, conditional GET where the call site can serve a 304, never raises |
| upstream HTML → model | cleaned text | `trafilatura` then `sanitize.html_to_text`; the page is untrusted input |
| model → record | structured JSON | JSON-schema-constrained, pydantic-validated on receipt |
| model → identifiers | **nothing** | identifiers are regexed, then resolved against a registry |
| curator → record | `local.*` only | `source.*` is never editable ([[adr-0038-source-metadata-is-never-updated-only-annotated]]) |
| repo → the world | static HTML + JSON | no runtime, no user input, no write API |

The catalogue holds **metadata and links only**. It never mirrors a file. If
you find yourself writing bytes from a resource URL to disk, stop.

---

## 7. Binding invariants

Reproduced verbatim from `CLAUDE.md`. These are not guidance.

- **Records are CKAN `package` dicts.** `data/records/*.json` must always pass the CKAN-compat validation gate (slugs, tags, licence ids, string extras). CKAN promotion must stay a one-day job.
- **`data/events/` is the source of truth; `data/records/` is derived** and regenerable by replay. Append-only, append-on-change, ordered by observation time.
- **Source metadata is never edited, only annotated** (ADR-0038). `source.*` verbatim from upstream; `local.*` additive (tasks, notes, links, suppression, Tier-3 pins). Scalar collisions: source displaces + notice. Set-valued (`iea_task`): union.
- **Change detection = per-adapter source key** (ADR-0026); fallback is a normalised payload hash.
- **No identifier a model produced is ever accepted.** Every DOI resolves against DataCite/Crossref or the record is dropped and logged.
- **The harvest never fails because the LLM is unavailable.** Tier 1 is deterministic; Tier-3 misses queue to `data/state/pending-extraction.json`.
- **LLM in CI = Claude (`claude-haiku-5-5`) via Workload Identity Federation (`permissions: id-token: write`): no stored secret, no API key** (ADR-0030 as amended). The job's GitHub OIDC token is exchanged per run for a short-lived Claude token; the four federation IDs are repository variables. Locally: `ant auth login`. No vendor SDK — one `httpx` POST to Claude's Messages API (ADR-0035 as amended). Extraction cache is committed; cache key = hash(content + prompt_version + model_id).
  *History: GitHub Models answered `410 Gone` from 2026-09-01 and was then retired; the run degraded to the pending queue as designed until Claude replaced it in December 2026 ([[adr-0030-llm-access-via-github-models]] §Status, [[set-up-claude-federation]]).*
- **Every run commits** (`data/state/last-run.json` heartbeat) — this keeps the cron alive past GitHub's 60-day dormancy rule. Build+deploy live in the same workflow as the harvest.
- **Pinned everything, no auto-updates** (ADR-0034): `.python-version` + `uv.lock` (`uv sync --frozen`); pinned Node + `package-lock.json` (`npm ci`); pinned runner image (`ubuntu-24.04`, never `-latest`). Python direct deps capped at four: `httpx`, `trafilatura`, `pydantic`, `pyyaml`.
- **Astro renders; it doesn't own the data.** Records load via glob; no framework fields in the record format. Astro components for content; vanilla custom elements only for interactivity; `/dev/components` gallery (real records + pathological fixtures) instead of Storybook.
- **Design: colour never fills a surface.** Neutral backgrounds only; semantic colour appears as text, icons, outline badges, focus, and 3px square-cornered left accent bars. Components consume tokens with zero hardcoded values (CI grep enforces). WCAG 2.2 AA is a build gate: pa11y-ci over the gallery and key pages, both themes.
- **Withdrawn records are kept, never deleted.**

---

## 8. What is built, and what is not

**Every track has landed.** As of this commit there are no stubs left in
`harvest/adapters/`, no `SPEC — not yet implemented` command in the runbooks,
and the pipeline has been run end to end against the live upstreams. `uv run
pytest` is green.

The foundation: `harvest/models.py`, `identity.py`, `doi.py`, `licenses.py`,
`sanitize.py`, `http.py`, `events.py`, `materialize.py`, `access.py`, `ckan_compat.py`,
`config.py`, `runreport.py`, `cli.py`, the adapter base and registry, the
stages (`pipeline.py`: the work directory, deadlines and carry-over;
`stages.py`: fetch, infer and record; `describe.py`: describe; `registry.py`:
the describe stage's answers, in three states), the three
YAML registers, `schema/ckan-scheming.json`, the `Makefile`, and the
contract as models (`harvest/schemas.py`, `record_schema.py`, `report_schema.py`)
with the tests that assert it.

| Built | Owner | The evidence it is done |
|---|---|---|
| the seven adapters' `harvest()` / `map()` — `zenodo`, `datacite`, `crossref`, `github`, `osti`, `ieawind`, `wdh` — and the eighth, `arxiv`, which only describes the arXiv DOIs the catalogue holds (#65) | tracks A–G; #65 | `uv run python -m harvest run` reports `implemented: true` for every source; each has its own `tests/test_<name>.py` and its fixture family |
| the staged pipeline — `harvest/pipeline.py`, `harvest/stages.py`, `harvest/describe.py`, `harvest/registry.py`, the `fetch` / `describe` / `infer` / `record` verbs ([[adr-0044-the-harvest-is-a-staged-pipeline]]) | #80–#84 | `tests/test_pipeline.py` (fixtures `x-62`–`x-65`, and the deadlines held inside the step and job timeouts) |
| Tier-3 extraction, committed cache, pending queue — `harvest/extract.py` | track H | `uv run python -m harvest extract` exits 0 and prints `extract: resolved N pending extraction(s)`; the committed `data/cache/` entries replay offline |
| reconciliation, merges, link checking, `data/annotations/` replay, Task-table coverage — `harvest/dedupe.py`, `harvest/annotations.py`, `harvest/linkcheck.py`, `harvest/tasktables.py`, the `dedupe` / `linkcheck` / `annotations` verbs | track I | `uv run python -m harvest dedupe` and `linkcheck` exit 0; notices appear in `data/state/last-run.json` |
| `site/` — Astro, the gallery, the a11y gate | track J | `make site` and `make gates` succeed |
| `.github/workflows/` | CI track | `catalogue.yml` and `ci.yml` are present; their YAML parses and every command they invoke exists in the `Makefile` or the `harvest` CLI, cross-checked command by command. `catalogue.yml` commits `data/state/last-run.json` weekly and deploys in the same run; it has run on schedule as the one-pass harvest (16 December 2026, `97f62e7`), but **its four-step shape (ADR-0044) has never executed** — a workflow cannot be run locally, so its first real run is the first proof |

What remains is not a track but a **recorded gap**: publication lists that live
only inside a linked PDF are out of scope for v1 and are reported as a coverage
notice rather than crawled (fixture `iea-11-pdf-only`), and the Wind Data Hub
disables itself behind its authentication wall rather than guessing (fixture
`wdh-07`). Neither is a bug; both are visible in the run report.
