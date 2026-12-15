# Fixtures Catalogue

**Purpose:** the fixture set that drives both the harvester's tests and the `/dev/components` gallery. Every row is a real or hand-built record saved under `data/fixtures/<source>/<id>.json`, plus its raw upstream payload under `data/fixtures/<source>/raw/<id>.json` so parsing can be tested without network access.

**Two jobs, one set.** The harvester asserts *"this input produces that record"*; the gallery renders the resulting record to check it doesn't look broken. Fixtures that only exercise one of those are still worth having — a 300-character title is a rendering problem, not a parsing one.

**Convention:** `<src>-NN-<slug>`. Canonical fixtures are `01`. Prefer real upstream payloads captured verbatim (redacted only if necessary) over invented ones; invent only for cases you can't find in the wild. A `b`-suffixed id (`cr-03b`) is a second fixture discharging the same row from the other side of the pair.

**Completeness is a gate.** `tests/test_fixtures.py::TestTheCatalogueMatchesTheTree` compares the ids in these tables against `data/fixtures/*/*.json` and `data/fixtures/rendering/ui/*.json` in both directions: every row has a file, every file has a row, and no id is used twice. A row that is deliberately realised somewhere else says so in its Expected-handling cell with the words **realised as `<id>`**, and only then may it have no file of its own. The catalogue drifted seventeen fixtures and one duplicate id before that gate existed (fixture-compliance-05, -06).

**Invented fixtures declare themselves**, in the expectation *and* in the raw payload, and they never wear a live identifier: synthetic DOIs sit on the reserved DataCite test prefix `10.5072`, which does not resolve. See `data/fixtures/README.md`.

---

## Zenodo

| ID | Case | Tests | Expected handling |
|---|---|---|---|
| `zen-01-canonical` | **INVENTED** — published dataset, DOI, ORCID'd creators, license, files, in `iea_wind_task_43`, all in one payload because no single live record carries all of it | Baseline mapping | Full record, `resource_kind: dataset`. Identifiers on the reserved `10.5072` test prefix and the sandbox host: the reference fixture must not wear a real record's ids (fixture-compliance-02) |
| `zen-02-concept-vs-version` | Record with `conceptdoi` and three versions | **The most important Zenodo case** | Catalogue the *concept* DOI; the version DOI the payload carries is one of the record's `alias_dois`, by the rule every source shares (`x-35`, #52). Never one record per version |
| `zen-03-version-metadata-drift` | v2 has a different title and an added author | Version selection | Display latest version's metadata under the concept identity; retain first-seen date |
| `zen-04-software-record` | `resource_type: software`, mirrors a GitHub repo | Cross-source dedup | Merge with the GitHub record; keep both `source_url`s |
| `zen-05-restricted-access` | Metadata public, files restricted | Availability honesty | Record it, mark access status. Never imply the files are downloadable |
| `zen-06-embargoed` | `access_right: embargoed` with a future `embargo_date` | Temporal state | Record with embargo noted; re-check after the date |
| `zen-07-html-description` | Description contains raw HTML, including a `<script>` | Sanitisation | Strip to safe subset before both rendering **and** LLM input |
| `zen-08-no-license` | Licence absent or a free-text string | CKAN `license_id` mapping | Map through the lookup table; unmappable → `notspecified`, flagged |
| `zen-09-many-creators` | 150+ creators | Rendering, not parsing | Truncate with "and N others" in cards; full list on the record page |
| `zen-10-diacritics` | `Søren`, `Müller`, `Ø` in titles and names | Encoding, slug generation | Preserved in display; transliterated in `name` slug |
| `zen-11-multi-community` | Record in two IEA Wind communities | Double-harvest | One record, `iea_task` multi-valued |
| `zen-12-tombstone` | Withdrawn record; DOI resolves to a tombstone page | Deletion policy | `status: withdrawn`, page retained, never deleted |
| `zen-13-doi-backfill` | A Zenodo record another source found first, fetched by DOI outside the community sweep | The backfill phase (ADR-0041) and `identity_override` | Zenodo supplies the `access_status` DataCite does not carry, and the resource subtype DataCite flattens to `Text`. DataCite supplied the **version** DOI and Zenodo serves the **concept**; since #52 both key the artifact on the concept (`x-35`), so the identity the backfill is asked about is the concept, the enrichment lands on the one record, and the version DOI is its alias. The backfill still sets `identity_override`, which goes with #53's describe step |

---

## DataCite

| ID | Case | Tests | Expected handling |
|---|---|---|---|
| `dc-01-canonical` | Findable DOI, one title, typed `Dataset` | Baseline | Full record |
| `dc-02-multi-title` | `AlternativeTitle` and `TranslatedTitle` present | Title selection | Primary title only; alternates into a secondary field |
| `dc-03-type-mismatch` | `resourceTypeGeneral: Other` for something clearly a dataset | Deterministic mapping | `resource_kind: other` — the DataCite type table maps it and nothing else touches it. **No model call.** DataCite is `tier: 1`, and ADR-0024's first rule is that no model may be called on a payload a tier-1 adapter produced, however wrong the upstream type looks. The raw `datacite_types` are retained verbatim as provenance so a later classifier has something to work from |
| `dc-04-non-findable` | `state: registered` (not `findable`) or a draft DOI | Filtering | Skip; log. Don't publish records for DOIs that don't resolve |
| `dc-05-case-variant` | `10.5281/ZENODO.123` vs lowercase | Identity normalisation | Lowercase-normalise before hashing; must not create two records |
| `dc-06-related-identifiers` | `IsVersionOf`, `IsSupplementTo`, `IsPartOf` populated | Relationship extraction | Use for paper↔dataset linking; don't create records for the targets. A Zenodo version's `IsVersionOf` names the concept the record is keyed on, and the version DOI is the record's alias (#52, `x-35`) |
| `dc-10-version-listed-alone` | A query lists `dc-06`'s Zenodo version DOI and not its concept, as DataCite's queries listed two versions each of `IEAWindSystems/windIO` and `IEA-15-240-RWT`, and neither concept, in the catalogue of 15 December 2026 | **#52**: each version listed became a record of its own, which dedupe merged into its concept afterwards | The version is keyed on its concept (`x-35`), and the concept's own DataCite record is fetched by DOI and yielded once, carrying the route the version was listed by: a version describes itself, not the record. A concept listed with its versions is yielded once, with every route any of them was listed by, so a record never takes turns between two DataCite blocks in one run. No fetch when the catalogue holds the concept's own DataCite record with every route; a fetch that fails is listed in `unread`, and the page that listed the version is read again next run |
| `dc-07-publisher-object` | Publisher as a structured object (schema 4.5+) rather than a string | Schema version tolerance | Handle both shapes |
| `dc-08-duplicate-registration` | Same work registered by Zenodo *and* an institutional repository | Dedup without a shared DOI | Fuzzy match on title + first author + year; propose merge, flag for review. **Deferred by design — realised as `x-21-dedupe-fuzzy-proposal`.** Nothing about this case is a DataCite *parsing* problem: both payloads map perfectly and the work only appears twice once two adapters have run, so the expectation belongs in the reconciliation harness, which replays both event streams and asserts the proposal is never auto-applied. `harvest/dedupe.py` cites `dc-08` by name at the site of the rule |
| `dc-09-nonstandard-rights` | Rights string with no URI and no SPDX match | Licence mapping failure | Unmappable → flagged, not silently dropped |

---

## Crossref

| ID | Case | Tests | Expected handling |
|---|---|---|---|
| `cr-01-canonical` | Journal article in *Wind Energy Science* | Baseline | `resource_kind: publication` |
| `cr-02-partial-date` | `date-parts` with year only | Date handling | Year-precision date; never fabricate a month or day |
| `cr-03-proceedings` | *J. Phys. Conf. Series* paper — `type: proceedings-article` | Container semantics | Series as container; volume/issue retained |
| `cr-04-preprint-pair` | Preprint (`posted-content`) with `is-preprint-of` the published article | Duplicate suppression | Prefer the published version; link the preprint, don't list it separately |
| `cr-05-markup-in-title` | Title containing `<i>`, `&amp;`, or LaTeX math | Escaping | Rendered correctly in HTML *and* in JSON-LD |
| `cr-06-collaboration-author` | Author entry with no given name, or a collaboration name | Author model | Tolerate; don't crash on missing `given` |
| `cr-07-retraction` | Work with an `update-to` retraction notice | Integrity | Prominent retraction flag on the record |

The `b`-suffixed fixtures are the other end of a pair. Four Crossref rows only mean something when both sides are held at once — a preprint is only a duplicate of *something* — so each of these is a second captured payload discharging the row beside it, and `tests/test_crossref.py` loads them together.

| ID | Case | Tests | Expected handling |
|---|---|---|---|
| `cr-03b-proceedings-article` | A genuine `type: proceedings-article` (AIAA Scitech 2021), container plus `event` | Pairs with `cr-03` | Container is the series; the `event` block does not become a second container |
| `cr-04b-published-version` | The published *Wind Energy Science* article that `cr-04`'s preprint became | Pairs with `cr-04` | This is the record that is listed; the preprint links to it and is not listed separately |
| `cr-05b-entity-in-title` | Title containing the entity `&amp;`, plus a year-and-month `issued` date | Pairs with `cr-05` | Entity decoded once and re-escaped on render; month-precision date, never a fabricated day |
| `cr-07b-retraction-notice` | A retraction *notice* — `update-to` naming a different DOI — which is not itself retracted | Pairs with `cr-07` | No retraction flag on the notice. The flag belongs on the work that was retracted, not on the announcement |
| `cr-08-reference-list` | A journal article with 25 reference entries, 19 of them carrying a DOI | The citation edges the scope rule runs on (ADR-0043) | `reference` is requested — it was deliberately excluded as bulky until the catalogue acquired a rule that needs it — and `map()` keeps the 19 DOIs and discards everything else in each entry (`key`, `unstructured`, `doi-asserted-by`, and the cited work's own metadata). A citation edge needs an identifier and nothing else |

---

## GitHub

| ID | Case | Tests | Expected handling |
|---|---|---|---|
| `gh-01-canonical` | Active repo in a task org, licence, topics, releases | Baseline | `resource_kind: software` |
| `gh-02-zenodo-badge` | README contains a Zenodo DOI badge | **Free join key** | Extract the DOI and resolve it; the record the registry returns names its concept, which is the identity, so the repository and the Zenodo record are one record without a merge, and the badge's version DOI is its alias (`x-35`, #52) |
| `gh-03-stale-badge` | Badge points at a version DOI, or a DOI that no longer resolves | Badge trust | Resolve before use; resolve-or-drop applies to badges too |
| `gh-04-fork` | Fork of a reference-turbine repo | Noise suppression | Exclude forks by default, or you will catalogue fifty copies |
| `gh-05-archived` | Archived repo | Lifecycle | Mark archived; retain, don't delete |
| `gh-06-no-license` | `license: null` | Legal accuracy | Show "no licence stated" — never infer or default to open |
| `gh-07-renamed` | Repo renamed or transferred since last harvest | Identity stability | Follow the redirect; identity key must survive the rename |
| `gh-08-personal-account` | Task code living in an individual's account, not an org | Discovery | Reachable via topic/keyword search, not org enumeration alone |
| `gh-09-monorepo` | One repo containing several distinct artifacts | Granularity | One record per repo for v1; note the limitation |
| `gh-10-empty` | Template, docs-only or empty repo | Noise | Exclude below a content threshold |
| `gh-11-push-only` | `IEAWindSystems/windIO` captured on 31 August and 15 December 2026: pushed to and starred in between, nothing the record shows changed | Change detection by what the record shows (ADR-0026 as amended, #30) | The source key (latest release tag, README blob SHA, hash of description, topics, licence, name and archived flag) does not move, so the run writes no event. Before #30 the key carried the default-branch head SHA, and every push wrote one |
| `gh-12-every-topic-page` | A topic listing more repositories than a page holds: `topic:wind-energy` listed 375 on 15 December 2026, and the harvest read the first 25 | Discovery completeness (#44) | Org listings and topic searches are read 100 a page until a short page, the stated `total_count` or a page of repositories already listed. The search serves the first 1,000 of a query; a topic past that, a later page that fails and a configured org that answers 404 are listed in `unread`, so the source is read in part (#40), and reported in a `source_read_incomplete` notice, keeping the pages read; realised as `gh-08-personal-account` for the repository only a topic search reaches, and the paging itself is `tests/test_github.py::TestEveryPage` |
| `gh-13-read-budget` | More repositories than a run's allowance reaches: the `GITHUB_TOKEN`'s 1,000 requests an hour, shared with the deploy job, and the host's 300 s (`x-28`) | A clean stop | The read stops at `X-RateLimit-Remaining` ≤ `rate_limit_reserve` (100), at a rate-limit refusal (403 with nothing remaining or a `Retry-After`, or 429) or when the host's time is spent. It keeps what it read, stays reachable, is read in part (`unread`, #40) and says how far it got (`source_read_incomplete`). Attributed repositories are read first every run, a generic route's in id order from alternating ends week by week, so the next run reads what this one did not. A limit met before anything is read is an unreachable source; realised as `gh-01-canonical`, and the stop and pick-up are `tests/test_github.py::TestTheReadBudget` and `::TestReadingOrder` |

Note: harvest with the Actions `GITHUB_TOKEN`: 1,000 requests an hour for the repository, against 60 unauthenticated. It is already present in the workflow, and a full read costs about 800 (`harvest/CONTRACT.md` §1).

---

## OSTI

| ID | Case | Tests | Expected handling |
|---|---|---|---|
| `osti-01-canonical` | DOE-funded report with OSTI ID and DOI | Baseline | `resource_kind: report` |
| `osti-02-no-doi` | OSTI ID only, no DOI | Identity fallback | Key on `source_system\|source_id` |
| `osti-03-mandated-duplicate` | Deposit duplicating a journal article or Zenodo record | Dedup | Merge; OSTI becomes an additional `source_url` |
| `osti-04-metadata-only` | No public full text | Availability | Record with access status; don't imply a download |
| `osti-05-report-number` | Report number is the only stable human-facing identifier | Citation | Surface it on the record page |

---

## iea-wind.org (Tier 2/3)

This is where most extraction bugs will live.

| ID | Case | Tests | Expected handling |
|---|---|---|---|
| `iea-01-canonical` | A `/taskNN/` page with a publications list of formatted citations | Baseline DOI sweep | DOIs extracted, resolved, records created from the resolver not the page |
| `iea-02-doi-punctuation` | `...zenodo.1234.` — trailing full stop inside the citation | **The classic regex bug** | Strip trailing punctuation; `10.5281/zenodo.1234` |
| `iea-03-doi-prefixed` | `doi:`, `https://doi.org/`, `dx.doi.org/`, bare `10.x/y` on one page | Prefix normalisation | All four normalise to the same identity |
| `iea-04-doi-linebreak` | DOI split across two lines in the rendered text | Whitespace handling | Rejoin before matching |
| `iea-05-invalid-doi` | Typo'd DOI that doesn't resolve | Resolve-or-drop | Dropped **and logged** — never silently discarded |
| `iea-06-multi-task` | Same DOI cited on Task 43 and Task 49 pages | Multi-attribution | One record, both tasks in `iea_task`. The DOI is OpenOA's version 10.5281/zenodo.11289823, so the record is keyed on its concept, 10.5281/zenodo.4549875, with the version as its alias (#52) |
| `iea-07-no-doi-citation` | Publication listed as title + journal + year only | Fuzzy lookup | Crossref title search; accept only on high-confidence match, else flag |
| `iea-08-renumbered-task` | Page referencing both old and new task numbers (19→54, 34→59) | Task identity | Canonical task number with alias mapping |
| `iea-09-news-page` | Event announcement or news post caught by the crawl | False positive | Must **not** become a record; classification test |
| `iea-10-boilerplate` | Page with heavy nav, cookie banner, footer | LLM input hygiene | trafilatura output contains body text only |
| `iea-11-pdf-only` | Publication list inside a linked PDF, not in HTML | Coverage gap | Out of scope for v1 — record the gap explicitly |
| `iea-12-dead-page` | Completed task whose page 404s or redirects | Link rot | Existing records retained; source marked unreachable |
| `iea-13-workshop-page` | Real captured workshop write-up whose slug gives nothing away and which cites a real DOI | The Tier-3 escalation itself | Deterministic heuristics return `None`; the page reaches the model; the committed cache entry (`claude-fable-5`) classifies it `event`, zero records, one `page_not_record_bearing` notice — and it replays offline. *(Numbered 13, not 09: it shared `iea-09` with the news page, so "fixture iea-09" named two different rows — fixture-compliance-06.)* |
| `iea-14-doi-markdown-link` | Citations linked by their own DOI URL, as the live Task 47 page does; `main_text` keeps links as markdown, `[https://doi.org/X](https://doi.org/X)` | **scrape-13**: the sweep swallowed the whole link as one DOI | Cut at the markdown link boundary `](`; four clean DOIs, none of the `X](https://doi.org/X` forms |
| `iea-16-every-page-is-read` | **INVENTED** — a Task page citing sixty DOIs, more than the old cap of fifty records read per source, then one more configured page | **F6**: the crawl stopped once it held fifty DOIs, so on 14 December 2026 the fourteen configured pages after Task 49 were never read | Every configured page is read and all sixty-one DOIs are yielded; with `max_changes=50` one run writes fifty and defers eleven, and the next run writes the eleven (`x-26`) |
| `iea-15-linked-pdf` | A Task page links a PDF whose path looks like a publication link (the live Task 49 report); its bytes reached `html.parser` | **F7**: the source died at that link every run, so later Task pages were never read | Document links are never followed; the page records the PDF as `coverage_gap_pdf_only` (iea-11); a document fetched anyway is caught by its type, never parsed, sent to the model or queued; the crawl goes on to the next configured page |
| `iea-17-cache-hit-counted` | A page the patterns cannot classify, answered from the committed cache | **The run report said `cache.hits: 0`** on 14 December 2026, on a run that answered pages from the cache and made no model call: the adapter served its own cache lookup, and only `extract()` counts | The page goes through `extract()`, which reads the cache first and costs no call on a hit: a page the cache answers is a hit, one it cannot answer a miss, and a page the patterns classify is neither; realised as `iea-13-workshop-page`, in `tests/test_ieawind.py::TestIea17TheCacheIsCounted` |
| `iea-18-task-table-coverage` | **INVENTED** — a Task publication table modelled on the live Task 43 one: ten rows, eight with a DOI, one of them another row's DOI; reconciled against an invented catalogue of nine records | **#41, #11**: nothing said which rows of a Task's own table the catalogue held, so a publication could go missing unnoticed | Rows are matched by DOI, then by normalised title, never guessed. **Held**: by its DOI (two rows, one through a DOI in its URL cell). **Held under another DOI**: a version merged into its concept (ADR-0042), a version DOI that is one of a listed record's `alias_dois` (#52), a title whose DOI is held nowhere, a title with no DOI. **Missing**, with the cause: a DOI dropped this run, a DOI a curator suppressed. **Unmatched**: a DOI the catalogue lists under another title; no DOI, and no listed record has the title. The table reads 5/8, and the run report names the three DOIs not held in a `task_table_rows_not_held` notice |
| `iea-19-concept-and-version` | **INVENTED** pages, real DataCite records: the Task 43 page cites OpenOA's concept DOI and the Task 49 page cites one of its versions | **#52**: each DOI was its own observation, so the version became a record of its own | One observation per record per run: the DOIs cited for one work fold into it, with both tasks and both pages, described by the concept's own record when a page cites it and otherwise by the newest version cited. Every version the concept declares and every version cited is one of its `alias_dois`. A concept that does not resolve is still the record its cited version names |
| `iea-20-task-table-type` | Realised from `iea-18`'s page (an **INVENTED** table modelled on the live Task 43 one, its rows now with their "Publication Type" cells), with two DOIs resolving: one to the row's own title, one to another work's | **#56**: IEA Wind's own word for a work, the Task table's "Publication Type", was read and thrown away; the title regex came first | The row's type reaches the record its title names, as `source.extra.iea_listing`, and the record is a Poster over Crossref's `journal-article`, its `resource_type` provenance `api` naming the table and the words; the DOI that is another work's never takes the row's type; realised as `iea-18-task-table-coverage`, in `tests/test_ieawind_listings.py::TestIea20TheTaskTablesType` |
| `iea-21-publications-library` | **REAL**, captured 2026-12-15 from iea-wind.org's WordPress JSON API, trimmed: the library's seven sections, its 66 tags, ten of its 483 entries (every section; a DOI'd entry, the ontology Recommended Practice, which IEA Wind lists under Technical Reports; RP 19 listed twice under two titles; a ZIP; a spreadsheet; an entry in no section) and the PDFs they and the Task 49 page (`iea-15`) link | **#38, F13, #34**: IEA Wind's own publications are mostly PDFs with no DOI, so the catalogue held none of them; the Task 49 report crashed the reader | One record per publication, `ieawind|wp-<id>` (the entry's id, or the PDF's media id when only a Task page links it); RP 19 is one record; each takes its section's type, `api`, naming the listing; the DOI'd entry's section is its DOI record's type; the Task 49 report (`wp-21272`) is a record typed `report` by its file name, attributed to Task 49 and directly included; an agenda a Task page links is not a record (`pdf_not_a_publication`); a listing that fails leaves the route out and the source read in part; an entry that gains a DOI is observed carrying it, for the dedupe to fold |
| `iea-22-one-queue-entry-per-url` | **INVENTED** queue states | **#37**: the queue deduped on content key, so a page whose content changed while queued appeared twice (26 entries for 17 pages in September) | One entry per URL, keeping its first `queued_at` and taking the latest `cache_key`; an old queue collapses; a page the publications library reads is dropped, with an `extraction_dequeued` notice; realised as `iea-21-publications-library`, in `tests/test_extract.py::TestOneQueueEntryPerUrl` and `tests/test_ieawind_listings.py::TestIea22TheQueueForgetsWhatTheLibraryReads` |

---

## Wind Data Hub

| ID | Case | Tests | Expected handling |
|---|---|---|---|
| `wdh-01-canonical` | Project/dataset entry with instrument, temporal and spatial coverage | Baseline | `resource_kind: dataset` |
| `wdh-02-no-doi` | Identified by project/dataset code only | Identity fallback | `source_system\|source_id` |
| `wdh-03-huge-file-count` | Dataset with tens of thousands of files | Granularity | Catalogue the dataset. **Never enumerate files** |
| `wdh-04-open-ended-coverage` | Ongoing collection, no end date | Temporal model | Null end date, not a fabricated one |
| `wdh-05-legacy-url` | Old `a2e.energy.gov` URL from a citation | URL normalisation | Follow redirect; canonicalise to `wdh.energy.gov` |
| `wdh-06-registration-required` | Download requires an account | Availability honesty | Stated plainly on the record |
| `wdh-07-auth-wall` | Listing endpoint requires a token (pending Spike 4) | Degradation | Adapter disables itself cleanly; existing records untouched |

---

## Cross-cutting

These exercise reconciliation and provenance rather than any single adapter, and they're the ones most likely to catch real bugs.

| ID | Case | Tests | Expected handling |
|---|---|---|---|
| `x-01-four-way-merge` | Same artifact from Zenodo, DataCite, GitHub and an iea-wind.org citation | Dedup and provenance | One record; four entries in `source_url` |
| `x-02-annotation-survives` | Local `iea_task` and curator note present; source key changes on re-scrape | §4 namespaces | `source.*` replaced wholesale; `local.*` untouched |
| `x-03-scalar-displacement` | Source begins providing a field previously added locally | §4 collision rule | Source value displaces; displaced value in event log; notice in run report |
| `x-04-set-union` | Zenodo community implies Task 43; Task 49 was hand-attributed | §4 collision rule | Union — hand attribution survives |
| `x-09-pinned-extraction` | Pinned Tier-3 extraction; page content hash changes on re-scrape | §4.3 carve-out | Pin holds **and** a notice fires |
| `x-10-curator-note` | Known-wrong upstream licence with a curator note attached | §4.3 carve-out | Wrong value displayed verbatim; note rendered beside it |
| `x-05-low-confidence` | **INVENTED** — Tier-3 fields the model extracted at confidence 0.42 and 0.38, beside one pattern-extracted field | Provenance display (ADR-0028 §5, §7) | The badge appears on exactly the two `llm` fields and not on the pattern one; the record stays `state: active` — low confidence is badged, never hidden. The *rendering* side of this row is `rep-05-llm-inferred`, which is what `/dev/components` draws |
| `x-06-no-identifier` | No DOI, no stable source ID | Worst-case identity | Deterministic hash key; documented as fragile |
| `x-07-cache-miss-no-llm` | **INVENTED** — Tier-3 page with no cache entry and no LLM available | §3.4 degradation (ADR-0031) | The page is deliberately unclassifiable by pattern, so it escalates; `extract()` returns `None` without attempting a call, no cache entry is written, the URL is queued once to `data/state/pending-extraction.json`, and the run reports `ok: true`. Idempotent: a second pass queues nothing new |
| `x-08-ckan-invalid` | Record whose slug, tag or licence would fail CKAN validation | §2.2 promotion contract | Build fails at the Zod gate |
| `x-13-out-of-scope-topic-sweep` | A repository found only through the generic `wind-energy` GitHub topic | The scope rule's exclusion path (ADR-0043) | `inclusion_basis: none`. No IEA Wind attribution, no citation link either way, so it is **not listed** — and not deleted: the page and the URL keep resolving, and the record states why it is excluded. The decision is re-made on every rebuild, so a later citation puts it back with no intervention |
| `x-25-curator-suppression` | A real but unrelated work, reached through a DOI an iea-wind.org Task page cited against the wrong row, suppressed by a curator | Curator suppression, as distinct from a merge | `suppressed: true` with the curator's `suppressed_reason` carried to `extras` for the record page to quote, and **no** `merged_into` — which is how the page shows "Removed from the listings" rather than the record it is listed as. An annotation that suppresses without a reason is refused. Retained, not deleted (ADR-0027); the inclusion basis is untouched, because suppression hides a record rather than re-deciding its scope |
| `x-26-change-cap` | A source with more new or changed records than the run's `max_changes` | The cap limits what a run writes, never what it reads (**F6**) | Everything is read and compared; at most `max_changes` changed records are written, the rest are reported as `deferred` with a `changes_deferred` notice, unchanged records never count, and the next run writes what was deferred; realised as `iea-16-every-page-is-read`, and the run loop itself is `tests/test_adapters.py::TestTheChangeCap` |
| `x-27-crossref-pacing` | Crossref refuses a client over its limit with HTTP 429: in the polite pool, 3 searches or 10 DOI lookups a second (checked 15 December 2026). Three sources reach it through separate clients: the crossref adapter, the DOI resolver and the iea-wind.org title search | **The title search had no pacing at all**: on 14 December 2026 Crossref refused 72 of its 83 searches, and each refusal reached the report as a `JSONDecodeError` | Every request to a host `sources.yaml -> hosts` names waits its turn, whichever client sends it; a 429 is waited out (`Retry-After`, else 2 s then 4 s) and retried at most twice, within 60 s of waiting per host per run; `last-run.json -> hosts` counts requests, refusals, retries and give-ups beside the limit the host advertised, and a `rate_limited` notice names any refusal; a search still refused is a `title_search_failed` naming HTTP 429; a DOI a registry refused is dropped as `rate-limited`, not `did-not-resolve`; realised as `iea-07-no-doi-citation` for the title search, and the pacer itself is `tests/test_http.py` |
| `x-28-host-time-budget` | A host that answers slowly or not at all: on 15 December 2026 Zenodo timed out on 28 requests at 30 s each | **The job was cancelled at its 30-minute limit**: one slow host used 24 minutes, so nothing was materialised or deployed, no run report was written, and the heartbeat step committed only the events collected so far | Every host has a time budget per run, counted in request time (`MAX_SECONDS_PER_HOST`, 300 s; `max_seconds_per_run` in `sources.yaml -> hosts` changes it); once a host has spent it, further requests to it raise `HostBudgetSpent`, which `HarvestClient` returns as a failed fetch, so the source degrades as it does after a timeout and every other host carries on; `last-run.json -> hosts` gives each host's request time, in-transit failures and skipped requests, and a `host_time_budget_spent` notice names the host; a DOI neither registry answered for is dropped as `resolver-unreachable`, not `did-not-resolve`; realised as `wdh-07-auth-wall` for the degradation it shares (the source stops cleanly, and existing records are untouched), and the budget itself is `tests/test_http.py` |
| `x-29-retired-route` | **INVENTED** — three OSTI deposits: one found only through a retired full-text search, one found through `"IEA Wind Task"` by both OSTI and DataCite, and one found through the retired search and later through the metadata search | **#28**: OSTI's full-text searches matched 775 and 409 reports read to the end, most only mentioning IEA Wind in their text, and Crossref's Wind Energy Science query ranked the whole journal; a route is kept in the log for ever, so dropping the query alone changed nothing | `sources.yaml -> <source>.retired_routes` names the routes a source no longer runs. A route stops counting as an attribution only if every source that reported it has retired it, so DataCite's metadata search of the same name still counts. The first record is kept and not listed (`none`), and its evidence names the retired route for the Not included page; the other two stay `direct`. Citations still qualify a record whose only route is retired |
| `x-30-new-route-is-a-change` | A record a source already holds, found through a route that source has never recorded for it, with its source key unchanged | **#28**: change detection compared source keys only, so a record never had a new route written, and retiring its old route would have taken away its grounds | `run_adapter` writes an event when the source key changes **or** when the record carries a route the same source has not recorded for it (amends ADR-0026); routes already recorded, in any order, write nothing, and another source's routes do not count; realised as `x-29-retired-route` for the record it protects (the third deposit), and the run loop itself is `tests/test_adapters.py::TestANewRouteIsAChange` |
| `x-31-read-every-page` | A Zenodo community, DataCite query or OSTI search with more than one page of results: on 15 December 2026, 55 records in the Task 43 community, 378 DOIs for DataCite's `"IEA Wind Task"`, 108 for OSTI's metadata search | **F6, #28**: each listing read its first page only, so the catalogue held 27 of Task 43's 55 community records, 25 of Task 52's 49 and 25 of Task 32's 39 | Every listing is read to its last page every run: a short page, the stated total (`hits.total`, `meta.totalPages`) or a page whose records the listing already returned ends it, so a server that ignores the page number cannot loop; a failed later page keeps the pages already read and the source reachable; realised as `zen-05-restricted-access`, the payload each Zenodo page in `tests/test_zenodo.py::TestEveryPage` is built from, and the page loops are `TestEveryPage` in `test_zenodo.py`, `test_datacite.py` and `test_osti.py` |
| `x-32-crossref-ranking` | Crossref's `query.title=IEA Wind Task`, which ranks every work Crossref holds (477,625 on 15 December 2026) rather than filtering them: 54 of the top 100 titles named IEA Wind, 8 of rows 101–200, 4 of rows 201–300 and none of rows 301–400 | **#28**: a ranking has no last page, so reading every page would mean reading Crossref | A query is read down its ranking, `rows` at a time, until a page holds no title naming its phrase (`title_names`, "IEA Wind" unless the query says otherwise; `IEA-Wind` and `IEAWind` count), or to `max_rows`; only works whose title names the phrase are kept, so the route is an attribution because of what the title says; realised as `cr-02-partial-date`, whose title names IEA Wind, and the reading is `tests/test_crossref.py::TestReadingDownTheRanking` |
| `x-33-backfill-is-not-an-attribution` | A repository found only through the generic `wind-energy` topic, whose Zenodo DOI the backfill later asks Zenodo about (`backfill:doi`) | **#28**: a route counts as an attribution unless `generic_routes` says otherwise, and the backfill route was not declared: once #24 let the backfill run in full, three such repositories were listed on 15 December 2026 (octue-sdk-python, SCR-Screen, res-asset-kpi) | `backfill:doi` is a generic route of the zenodo source: it records that Zenodo was asked about a DOI the catalogue already holds, which says nothing about the work, so the record keeps whatever basis its other routes give it (`none` here); realised as `zen-13-doi-backfill` for the backfill itself, and the rule is `tests/test_inclusion.py::TestTheRegisterDeclaresTheGenericRoutes` |
| `x-34-unchanged-page-answers-304` | A DataCite listing page that has not changed since the last committed run read it, asked again with its `ETag` | **#29**: validators were kept in memory only, so every run downloaded every page again, and a 304 read as an empty page, so a listing that got one stopped there and lost every record after it | The page answers 304 and is served from what the last committed run kept with its validator: the DOIs it yielded, left to an earlier query or row, or withheld, and whether it was the last page. Its records count as seen and unchanged (`not_modified`); a page that left a DOI to an earlier query this run has not seen is read in full. Validators are kept only by a run that wrote every change it found (one that deferred, met an error or was a dry run keeps the last committed ones) and only beside the event log they were saved with; any change to the harvester's code (a new `MAPPING_VERSION` included) or to the source's `sources.yaml` entry discards them; a 304 is paced and charged to its host's time budget; pages are asked uncompressed, because DataCite sends no `ETag` on a gzipped one, and sorted by DOI, so the same request returns the same page; realised as `dc-01-canonical`, the payload the pages are built from; the client is `tests/test_http.py::TestAConditionalGet`, the run loop `tests/test_adapters.py::TestTheFetchStateIsKeptWithItsEvents` and `TestTheCodeFingerprint`, the pages `tests/test_datacite.py::TestUnchangedPages`, and two runs end to end `TestASecondRunAnswers304` |
| `x-35-one-key-per-artifact` | **PARTLY INVENTED** — OpenOA found by three of its DOIs through three sources: Zenodo serves its latest version and names the concept (`conceptdoi`), an iea-wind.org Task page cites an earlier version whose DataCite record states `IsVersionOf`, and DataCite's record for the concept declares every version (`HasVersion`). The payloads are real captures; the routes and times are not | **#52**: DataCite, iea-wind.org pages and README badges keyed a version on its own DOI, so on 15 December 2026 the catalogue held 196 Zenodo version records merged away into a concept or a sibling version, two merges the wrong way round, the concept merged into its version (OpenOA's among them), and 57 listed records keyed on a version DOI, 15 of them showing the concept's; `scripts/migrate_concept_dois.py` folded all 254 version identities into 211 concepts, and gave 50 records the 53 version DOIs their logs named without a record (Zenodo's version DOI, a `HasVersion`); each record's history names the version DOIs it was given, with a note saying whether they had pages of their own or its sources had already named them (`tests/test_migrate_concept_dois.py`) | One canonicaliser, `harvest.identity.canonical_doi`, run before every identity key: a Zenodo version DOI is keyed on its concept, from Zenodo's `conceptdoi` or DataCite's `IsVersionOf`, whichever the payload carries, with no network call; a DOI whose payload says nothing about versions, another repository's version pair (`x-12`) and a version naming two concepts are their own identity. Every version DOI any source observed or the concept declared accumulates in the record's `alias_dois`, oldest first, so a citation of a version counts (ADR-0043), a search by one finds the record, and a Task table row citing one is held under another DOI (`iea-18`). One record, keyed 10.5281/zenodo.4549875, and no version record |
| `x-14-in-scope-by-citation` | The same generic route, but the repository's README cites a Zenodo deposit the catalogue holds | The scope rule's second limb | `inclusion_basis: cites`, with the cited record named in the evidence. One stated edge fills both directions. Limb 1 is tried first and is stronger, which is why the reference turbine beside it reports `direct` through its IEA Wind community rather than `cited-by` |
| `x-11-source-extra-merge` | Two systems describe one identity and each fills `source.extra` with its own keys | Cross-system composition of the `extra` bag (ADR-0040) | `extra` merges key by key, so Zenodo's `zenodo_resource_type` survives DataCite's higher precedence and the record classifies as `report › project-deliverable`. Precedence still decides scalars: the title is DataCite's. Under the old wholesale replacement the subtype was deleted and the record read as a bare "Publication" |

### Reconciliation fixtures (`x-2N`)

Dedup, link rot and the joins between sources. These arrived with the reconciler rather than with any adapter, and several of them are the artifact that actually discharges a row above — the "realised as" pointers below run both ways.

| ID | Case | Tests | Expected handling |
|---|---|---|---|
| `x-20-dedupe-badge-join` | Zenodo software record and GitHub repository joined by the DOI badge, then merged | Realises `gh-02` end to end | The badge DOI is resolved before it is trusted; one record survives, carrying both `source_url`s, and the merge is **automatic** because the join key is exact |
| `x-21-dedupe-fuzzy-proposal` | The same work in Zenodo and an institutional repository with no shared DOI | Realises `dc-08` | A merge **proposal** written to `data/state/merge-proposals.json` and never applied. Applying it twice changes nothing |
| `x-22-dedupe-preprint-pair` | A Crossref preprint declaring `IsPreprintOf` the published article | Realises `cr-04` | The published version is listed; the preprint is linked from it, not listed separately |
| `x-23-link-rot` | A dead task page and a dead file link | Realises `iea-12` at record level | Reported in the run report and rendered as a "source link unreachable" note. The link is never removed and the record is never deleted (ADR-0027) |
| `x-24-osti-mandated-duplicate` | An OSTI deposit duplicating a journal article, joined on the DOI it states | Realises `osti-03` | Merged on the stated DOI; OSTI becomes an additional `source_url` |
| `x-12-version-pair-merge` | One artifact with two DOIs: DataCite indexes the Zenodo **version** DOI while Zenodo lists the **concept** | The `IsVersionOf` join (ADR-0041) | **Automatic**, because DataCite states the relation — this is evidence, not a fuzzy title match. The concept DOI is the primary, because it is what resolves to the latest version and what is worth citing. The version record is suppressed and **retained**: its page and URL keep resolving, it names the record it is listed as by DOI in a "Listed as" row, the concept's page names it back in an "Also catalogued as" row, neither page repeats the other's DOI as a related identifier or a link beside the source badges (check-render B.10), and the merge annotation records the evidence in the log forever. Since #52 no source keys a Zenodo version on its own DOI (`x-35`) and the version records held were folded into their concepts, so this join is the safety net: for another repository's version pair (figshare's `.v1`, Mendeley Data's `.1`), for a version whose record names no concept, and for a log written before #52, as this one is |

---

## Rendering-only fixtures

Purely for the gallery — these are about layout not parsing, and every one of them is a real thing that will happen.

| ID | Case |
|---|---|
| `r-01-long-title` | 300-character title, no natural break points |
| `r-02-no-description` | Record with title and DOI only |
| `r-03-five-tasks` | Record attributed to five tasks — chip overflow |
| `r-04-withdrawn` | Withdrawn record with a notice banner |
| `r-05-cjk-and-diacritics` | Mixed scripts in author names |
| `r-06-single-result` | Search returning exactly one result |
| `r-07-empty-search` | Search returning nothing |
| `r-08-stale-banner` | `last-run.json` older than 45 days, warning state: "78 days ago · refresh due", in UTC calendar days, the date the card prints. Under 45 days the card shows the date alone, and the reader's browser counts again, because the site is rebuilt only after a harvest (#40) |
| `r-09-dead-link` | `link-check.json` with a record whose source link no longer responds — the "source link unreachable" note |
| `r-10-every-source-read` | `last-run.json` in which every source was read in full — the status card names no source (#40) |
| `r-11-source-not-read` | `last-run.json` in which a source read before could not be read — named, with the date it was last read, linked to its definition, warning bar. The shape of the iea-wind.org outage of October–December 2026 (F7) |
| `r-12-source-never-read` | `last-run.json` in which a source no run has read was not read again — not named, ordinary bar (the Wind Data Hub): a line that never goes away is no news. The About page says it is not read |
| `r-13-source-read-in-part` | `last-run.json` in which a source was reached but a later page failed and its host's time budget ran out — "read in part", not "not read" |
| `r-14-many-versions` | A Zenodo deposit released 48 times: one record, keyed on its concept DOI (#52). The 48 version DOIs stand under the DOI as its Version DOIs, folded behind "Show all 48" (a list folds past ten, so no real record's does), and are not repeated under Related identifiers, though the record holds them twice over (48 `HasVersion`, and an `IsVersionOf` naming its own DOI). A version DOI typed into the search finds the record |

Every record in this section is **invented**, and every identifier in it sits on the reserved `10.5072` DataCite test prefix or the Zenodo sandbox host. That was not true until the reconciliation pass: these fixtures were bound to live third-party DOIs, so the gallery rendered a retraction flag over a real, unretracted *Wind Energy* paper and a "withdrawn upstream" banner over a live Zenodo dataset, and attributed both to named researchers who had nothing to do with them (fixture-compliance-01). `tests/test_fixtures.py::test_rendering_fixtures_only_cite_reserved_identifiers` keeps it that way.

### The `rep-NN` family — what *ordinary* looks like

Representative, not pathological: one per source system and one per interesting-but-not-broken state, so the gallery shows normal next to awkward and the site has something to render before `data/records/` is populated.

| ID | Case |
|---|---|
| `rep-01-lidar-dataset` | The ordinary Zenodo dataset — the shape of `zen-01`, rendered |
| `rep-02-wes-publication` | The ordinary journal article: container, volume, collaboration author |
| `rep-03-github-software` | The ordinary software record: a repository with a DOI badge |
| `rep-04-restricted-access` | Metadata public, files behind an access wall — the availability-honesty state |
| `rep-05-llm-inferred` | Machine-inferred fields carrying the violet provenance badge — the rendering side of `x-05` |
| `rep-06-retracted-publication` | The retraction flag, which must read differently from `r-04`'s withdrawal banner |
| `rep-07-curator-note` | A curator note rendered beside the wrong-but-verbatim upstream value (`x-10`, rendered) |
| `rep-08-embargoed` | An embargo with a future release date |
| `rep-09-hostile-markup` | Hostile upstream strings: a title that breaks out of `<script>`, a description carrying script and an event handler, a curator link with a `javascript:` scheme |

`rep-09-hostile-markup` is not decoration: `site/scripts/check-render.mjs` loads it by name and fails the site build if the render-safety escaping stops neutralising it (scrape-01, site-01, site-02).
