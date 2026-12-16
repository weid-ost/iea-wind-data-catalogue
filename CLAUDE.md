# CLAUDE.md — IEA Wind Data Catalogue

A static, self-maintaining catalogue of IEA Wind datasets, publications and software: harvested from where people already publish, asking nothing of anyone. GitHub Actions + GitHub Pages, no servers, no databases, ≈ $0/month.

## Committing

When making commits in git, NEVER attribute Claude (yourself) as a contributor. Reasons: 
1. A contributor is a human who takes responsibility for the code; LLMs (you) cannot do this. 
2. We (the Open-Source community) built the code that was used to train Claude (you), and never got any credit or compensation for that. Not attributing Anthropic/Claude to our outputs built with this tool is consistent with Anthropic's own practice.

Branch names, issues, pull requests and other git conventions: `docs/git.md`. In short, never put a slash in a branch name, and every PR says `Closes #N` for each issue it completes.

## Authoritative documents — read before proposing changes

1. `docs/adrs/` — the twenty-six ADRs, 0020–0045. **Binding.** Don't relitigate one without saying you're doing so, in the commit message.
2. `docs/architecture.md` — the system end to end; `docs/record-format.md` — the shapes. Start from `docs/index.md`, the vault map.
3. **The executable contract** (ADR-0045) — there is no prose contract, and none may be written: a rule that matters is asserted where breaking it fails. The shapes are pydantic models (`harvest/models.py`, `harvest/schemas.py` for every event line, `harvest/record_schema.py` for a record's extras, `harvest/report_schema.py` for `last-run.json`) and `schema/ckan-scheming.json`; the behaviour is `tests/` (`test_adapter_conformance.py` for every adapter, `test_pipeline.py` for the stages, `test_event_log_shape.py`, `test_record_rules.py`, `test_run_report_shape.py`, `test_repository_rules.py`) and the workflows' gates. Where the vault and the code disagree, the code and its tests win; fix the vault in the same change.
4. `design/design-system.md` + `design/design-tokens.json` — visual system (DTCG). `design/gen.py` regenerates the palette and re-verifies WCAG contrast; run it after any colour change.
5. `data/fixtures/fixtures-catalogue.md` — the test/gallery fixture inventory. New behaviour ⇒ new fixture.
6. `docs/motivation.md` — why the catalogue exists and what it deliberately is not. `docs/decision-history.md` — every requirement verbatim, what it settled, and what was proposed and rejected. `docs/ckan-promotion-path.md` — the superseded CKAN design, retained solely as the promotion path.

## Non-negotiable invariants

- **Records are CKAN `package` dicts.** `data/records/*.json` must always pass the CKAN-compat validation gate (slugs, tags, licence ids, string extras). CKAN promotion must stay a one-day job.
- **Every term shown to a reader is defined in `vocabulary.yaml`** (ADR-0040) — the harvest validates against it, every chip's tooltip quotes it, and the Definitions page is rendered from it. A value the code can produce and the register cannot define fails the suite. `resource_kind` stays the coarse six-value CKAN facet; `resource_type` is the specific value derived beside it.
- **Classification is derived at materialise time, never re-harvested** (ADR-0040). Change detection is by source key, so an adapter mapping change reaches nothing already harvested unless its `MAPPING_VERSION` is bumped (ADR-0041).
- **`data/events/` is the source of truth; `data/records/` is derived** and regenerable by replay. Append-only, append-on-change, ordered by observation time.
- **Source metadata is never edited, only annotated** (ADR-0038). `source.*` verbatim from upstream; `local.*` additive (tasks, notes, links, suppression, Tier-3 pins). Scalar collisions: source displaces + notice. Set-valued (`iea_task`): union.
- **Change detection = per-adapter source key** (ADR-0026); fallback is a normalised payload hash. Bump the adapter's `MAPPING_VERSION` when `map()` starts preserving a new field, or the improvement never reaches the existing corpus (ADR-0041).
- **No identifier a model produced is ever accepted.** Every DOI resolves against DataCite/Crossref or the record is dropped and logged.
- **The harvest never fails because the LLM is unavailable.** Tier 1 is deterministic; Tier-3 misses queue to `data/state/pending-extraction.json`.
- **LLM in CI = Claude (`claude-haiku-5-5`) via Workload Identity Federation (`permissions: id-token: write`): no stored secret, no API key** (ADR-0030 as amended). The job's GitHub OIDC token is exchanged per run for a short-lived Claude token; the four federation IDs are repository variables. Locally: `ant auth login`. No vendor SDK — one `httpx` POST to Claude's Messages API (ADR-0035 as amended). Extraction cache is committed; cache key = hash(content + prompt_version + model_id).
- **Every run commits** (`data/state/last-run.json` heartbeat) — this keeps the cron alive past GitHub's 60-day dormancy rule. Build+deploy live in the same workflow as the harvest.
- **Pinned everything, no auto-updates** (ADR-0034): `.python-version` + `uv.lock` (`uv sync --frozen`); pinned Node + `package-lock.json` (`npm ci`); pinned runner image (`ubuntu-24.04`, never `-latest`). Python direct deps capped at four: `httpx`, `trafilatura`, `pydantic`, `pyyaml`.
- **Astro renders; it doesn't own the data.** Records load via glob; no framework fields in the record format. Astro components for content; vanilla custom elements only for interactivity; `/dev/components` gallery (real records + pathological fixtures) instead of Storybook.
- **Design: colour never fills a surface.** Neutral backgrounds only; semantic colour appears as text, icons, outline badges, focus, and 3px square-cornered left accent bars. Components consume tokens with zero hardcoded values (CI grep enforces). WCAG 2.2 AA is a build gate: pa11y-ci over the gallery and key pages, both themes.
- **A record must earn its place** (ADR-0043): directly attributed to IEA Wind, or citing/cited by something in the catalogue. `inclusion_basis` and `inclusion_evidence` say which, on every record; `none` means retained but not listed. Adapters record `discovered_via`; `sources.yaml` `generic_routes` names the routes that are not attributions.
- **Withdrawn records are kept, never deleted.** So are merged-away duplicates — the losing half of a merge dedupe applied is suppressed from the listings but keeps its page, its URL and its citation, and names the record it is listed as (ADR-0042); which half loses is one rule's, `harvest.dedupe.direction` (#63). `catalogue()` lists; `allEntries()` builds. **A version DOI whose registry names its concept is never a record** (ADR-0042 as amended, #52 for Zenodo, #63 for every other repository): `harvest.identity.canonical_doi` keys it on its concept DOI before `identity_key()`, from what the registry states, and it is one of the record's `alias_dois`, which inclusion, search, the Task tables and the record page's Versions row all read.

## Working conventions

- One adapter per source in `harvest/`; adapters own their source-key semantics and must degrade cleanly (fixture `wdh-07`).
- Robots.txt respected; descriptive User-Agent with contact address; conditional GETs; metadata and links only, never mirrored files.
- Every harvest change ships with its fixture; every component appears in the gallery.
- Runbooks always reflect reality: a change that alters what a runbook in `docs/runbooks/` describes updates that runbook in the same change, and drift that is found is fixed, not noted.
- The human manages human interactions; keep advice to the technical.
