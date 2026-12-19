---
type: reference
id: record-format
status: current
date: 2026-08-31
related: [architecture, adr-0021-canonical-record-is-a-ckan-package-dict, adr-0037-events-are-the-source-of-truth, adr-0038-source-metadata-is-never-updated-only-annotated, adr-0040-vocabulary-is-defined-once-and-shown-at-two-levels]
tags: [schema, records, events]
---

# The record and event formats

Two shapes, strictly ordered. The event log is written; the record is
generated from it.

```
RawObservation  --map()-->  Event  --replay()-->  CKAN package dict
   adapter              data/events/<slug>.jsonl        data/records/<slug>.json
  (verbatim)            (SOURCE OF TRUTH)              (DERIVED)
```

Authority: `harvest/models.py`, `harvest/materialize.py`,
`harvest/identity.py`, the models in `harvest/schemas.py` and `harvest/record_schema.py`, and the tests that assert them. This page annotates
them; it does not replace them.

Related: [[architecture]] · [[adr-0021-canonical-record-is-a-ckan-package-dict]] ·
[[adr-0037-events-are-the-source-of-truth]] ·
[[adr-0038-source-metadata-is-never-updated-only-annotated]] ·
[[correct-a-record]] · [[materialize-and-validate]]

---

## 1. Identity and slugs

### 1.1 The identity key

`harvest.identity.identity_key(...)` prefers, strictly in order. The worked
identity throughout this document is `10.5072/zenodo.1234566`, which is the
**invented** `zen-01-canonical` fixture: `10.5072` is DataCite's reserved test
prefix and does not resolve, so nothing here is a claim about a real work
(`data/fixtures/README.md`). Real records use their real prefixes.

| # | Rule | Example | `identity_kind()` |
|---|---|---|---|
| 1 | the lowercase-normalised **DOI** | `10.5072/zenodo.1234566` | `doi` |
| 2 | `source_system\|source_id` | `zenodo\|1234567`, `osti\|1854723` | `source` |
| 3 | `hash\|<16 hex>` of normalised title + first-author surname + year | `hash\|ab12cd34ef567890` | `fragile` |

DOI normalisation strips `https://doi.org/`, `http://dx.doi.org/`, `doi:`,
`info:doi/`, angle brackets, embedded whitespace and trailing prose
punctuation, and lowercases. `10.5281/ZENODO.123`,
`https://doi.org/10.5281/zenodo.123`, `doi:10.5281/zenodo.123.` and
`info:doi/10.5281/zenodo.123` therefore all yield one identity (fixture
`dc-05`).

Rule 3 is **fragile and documented as such**: a corrected upstream title
produces a different key and therefore a second record (fixture `x-06`). Use it
only when 1 and 2 are genuinely unavailable, and expect the reconciler to
propose a merge.

### 1.2 The slug

`harvest.identity.slug_for_identity(key)` renders the key once, and the result
is **the same string** in four places — that is the point:

- the CKAN `package.name`
- `data/records/<slug>.json`
- `data/events/<slug>.jsonl`
- the site URL `/record/<slug>/`

| identity key | slug |
|---|---|
| `10.5072/zenodo.1234566` | `doi-10-5072-zenodo-1234566` |
| `zenodo\|1234567` | `zenodo-1234567` |
| `github\|IEA-Task-43/digital-wra-data-standard` | `github-iea-task-43-digital-wra-data-standard` |
| `hash\|ab12cd34ef567890` | `hash-ab12cd34ef567890` |

Diacritics are **preserved in display and transliterated in slugs**, never
dropped: `Søren Ø. Müller` → `soren-o-muller` (fixture `zen-10`). Over-long
keys truncate to 91 characters plus `-<8 hex of the full key>`, keeping the
mapping injective inside CKAN's 100-character limit.

**The slug depends on the identity key and nothing else** — never on the title.
A retitled dataset keeps its citable URL.

### 1.3 Collisions

Two identities that would render to one slug (`zenodo|a.b` and `zenodo|a-b`)
are refused at `append_event` — the incumbent identity owns the file — and
caught again in `materialize_all` for hand-written logs, where they surface as
a `name` violation. The record stage (`harvest.stages.record_source`) turns
the refusal into one logged, skipped record, not a failed run. If you hit this, your `source_id` needs
disambiguating; the slugifier does not need loosening.

---

## 2. The event log

`data/events/<slug>.jsonl`. One JSON object per line, append-only, ordered by *our*
observation time. Written **only** through `harvest.events.append_event` and
the convenience writers `record_scrape` / `annotate` / `withdraw` /
`raise_notice`.

Serialisation is `sort_keys=True, separators=(",", ":"), ensure_ascii=False`,
`exclude_none=True`, one line, `\n`-terminated.

```python
class Event(BaseModel):
    observed_at: str          # ISO 8601 UTC, second precision, "Z"
    event_type: str           # scraped | annotated | withdrawn
                              # | displacement_notice | pin_notice
    identity_key: str
    source_key: str | None
    source_system: str | None
    source_id: str | None
    source: dict              # the SourceNamespace, JSON-dumped
    local: dict               # the LocalNamespace fields this event sets
    provenance: dict[str, FieldProvenance]
    notice: dict | None       # displacement / pin payload
    actor: str | None         # "harvest/zenodo" | "curator:tom" | "reconcile"
    note: str | None
```

**Append-on-change only.** A scrape whose source key matches the last
`scraped` event *for that same source system* writes nothing at all; the fact
that the run happened is recorded in `data/state/last-run.json`
([[adr-0026-change-detection-by-source-key]]). Growth stays proportional to
real change.

> ADR-0037 speaks of `data/events/<identity-key>.jsonl`. An identity key contains
> `/` and `|`, so the file *stem* is the slug and the unabbreviated
> `identity_key` is a field on every line. Same thing, spelled so it can exist
> on a filesystem.

### 2.1 A `scraped` line, annotated

Written as one line; shown pretty here. This is the shape
`data/fixtures/zenodo/zen-01-canonical.json` describes.

```jsonc
{
  "actor": "harvest/zenodo",              // who wrote it: harvest/<source>, curator:<name>, reconcile
  "event_type": "scraped",
  "identity_key": "10.5072/zenodo.1234566",  // the CONCEPT doi, never the version doi (zen-02)
  "local": {},                            // a scrape never sets local.*
  "observed_at": "2026-08-24T03:11:07Z",  // OUR clock, not the source's
  "provenance": {                         // per field, not per record
    "authors":       { "extraction_method": "api" },
    "doi":           { "extraction_method": "api" },
    "license_id":    { "extraction_method": "pattern" },   // mapped through the licence table
    "notes":         { "extraction_method": "api" },
    "resource_kind": { "extraction_method": "api" },
    "title":         { "extraction_method": "api" }
  },
  "source": {                             // VERBATIM upstream, replaced wholesale on change
    "access_status": "open",
    "authors": [
      { "affiliation": "Technical University of Denmark",
        "name": "Müller, Søren Ø.", "orcid": "0000-0002-1825-0097" },
      { "affiliation": "National Renewable Energy Laboratory",
        "name": "Okafor, Chidi", "orcid": "0000-0001-5109-3700" }
    ],
    "alias_dois": ["10.5072/zenodo.1234567"],  // SET-VALUED, and accumulates across scrapes:
                                          // the version DOIs (#52) — the concept is the record
    "doi": "10.5072/zenodo.1234566",
    "extra": {                            // anything the mapping has no field for; never rendered
      "zenodo_communities": ["iea_wind_task_43"],  // as Zenodo states them; each one's Task is
                                          // sources.yaml's, read at materialise (H4)
      "zenodo_concept_recid": "1234566",
      "zenodo_record_id": 1234567
    },
    "keywords": ["lidar", "wind energy", "Østerild", "remote sensing"],
    "license_id": "cc-by",                // mapped
    "license_raw": "cc-by-4.0",           // exactly what the source said
    "notes": "<p>Ten-minute statistics from a scanning lidar …</p>",  // sanitize_html'd
    "published_date": "2024-06-01",       // may be year-only; NEVER fabricate a month (cr-02)
    "publisher": "Zenodo",
    "resource_kind": "dataset",
    "resources": [                        // LINKS, never mirrors
      { "format": "csv", "name": "osterild-lidar-2021.csv",
        "url": "https://sandbox.zenodo.org/records/1234567/files/osterild-lidar-2021.csv" }
    ],
    "source_urls": ["https://sandbox.zenodo.org/records/1234567"],
    "title": "Lidar measurements from the Østerild campaign, 2021",
    "url": "https://sandbox.zenodo.org/records/1234567",
    "version": "2.0",
    "withdrawn": false
  },
  "source_id": "1234567",
  "source_key": "3",                      // the change token — ADR-0026
  "source_system": "zenodo"
}
```

### 2.2 An `annotated` line, exactly as written

```json
{"actor":"curator:tom","event_type":"annotated","identity_key":"10.5072/zenodo.1234566","local":{"curator_notes":[{"added_at":"2026-08-28T09:00:00Z","field":"license_id","note":"OST note: the licence stated at source appears incorrect; see the LICENCE file in the archive."}],"iea_task":["task-49"]},"note":"Task 49 attribution from the IDEA workshop list","observed_at":"2026-08-28T09:00:00Z","provenance":{},"source":{}}
```

Note what is *absent*: no `source` content, no `source_key`. An annotation can
only ever add to `local.*`.

---

## 3. The two namespaces

### 3.1 `source.*` — what upstream says

`harvest.models.SourceNamespace`. All fields optional, `extra="allow"`.
Verbatim in content; mapped only in field *names*.

| field | type | notes |
|---|---|---|
| `title` | `str` | verbatim, typos and all |
| `notes` | `str` | description; **run it through `sanitize_html` first** (fixture `zen-07`) |
| `doi` | `str` | normalised, and **resolved**, before it lands here |
| `url` | `str` | canonical landing page |
| `source_urls` | `list[str]` | **set-valued** |
| `authors` | `list[Author]` | `Author` needs only `name` (fixture `cr-06`) |
| `publisher` | `str` | |
| `published_date` | `str` | ISO 8601; may be year-only. Never fabricate a month |
| `version` | `str` | |
| `license_raw` | `str` | exactly what the source said |
| `license_id` | `str` | mapped through `harvest.licenses.map_license` |
| `resource_kind` | `str` | `dataset` `publication` `software` `report` `model` `other`. The **coarse** facet, fixed by the CKAN promotion contract |
| `access_status` | `str` | `open` `restricted` `embargoed` `registration-required` `metadata-only` `unknown`. Stated only by a repository that holds the work (Zenodo, OSTI, the Wind Data Hub; arXiv states none, its files being its statement); the record's access is derived from every block (§4.6) |
| `embargo_date` | `str` | |
| `container` | `str` | journal / series / community title |
| `keywords` | `list[str]` | **set-valued**; become CKAN tags via `tagify` |
| `resources` | `list[dict]` | CKAN resource dicts. **Links, never mirrors** |
| `related_identifiers` | `list[dict]` | **set-valued**; `{relation, identifier, identifier_type}` |
| `iea_task` | `list[str]` | **set-valued**; group names, when the source itself names the Task (an iea-wind.org Task page). A Task named in free text, and the Task `sources.yaml` says a Zenodo community or a GitHub organisation stands for, are claims, read at materialise time (#59, H4) |
| `alias_dois` | `list[str]` | **set-valued**; the record's version DOIs (#52, #63): every one observed for it or declared by it (`HasVersion`, or any version relation to its DOI with a suffix, `.v1` or `.1`), whichever repository minted it |
| `withdrawn` | `bool` | |
| `extra` | `dict` | anything else, verbatim; never rendered unless a curator opts in. Some keys feed a derivation: the registries' types (`datacite_types`, `crossref_type`, `zenodo_resource_type`, `osti_product_type`) and IEA Wind's own listing, `iea_listing: [{type, listing}]` (#56), are what `resource_type` is derived from (ADR-0040); an iea-wind.org publication with no DOI carries `wordpress_id`, `wordpress_type`, `filename` and `listed_on` (#38) |

**Replaced wholesale** on a source-key change. There is no field-level merge of
successive scrapes: a field the source stops sending disappears from the
record, because that is what the source now says. **Except `alias_dois`**, which
accumulates from every scrape: an older version stays a version of the record
after its repository names a newer one. Each system's accumulated version DOIs
then compose like any other set-valued field, so their provenance names every
system that named one, even one whose latest scrape did not.

When several systems describe one identity (fixture `x-01`), each system's
block is replaced independently and the blocks compose by the `precedence`
declared in `sources.yaml` — **lower wins** for scalars, set-valued fields
union across all of them. Current register: DataCite 10, Crossref 20,
Zenodo 30, OSTI 40, arXiv 45, WDH 50, GitHub 60, `ieawind` 90. A licence is one
statement: `license_id` and `license_raw` come together from the best-placed
system that states one, so a `notspecified` (the system said nothing) never
hides another system's licence.

**Provenance follows the value** (#54, fixture `x-36`): the same composition
says which systems supplied each value, and a field's provenance comes from
those systems' own entries, never from whichever system scraped last. A
scalar's names its one winner; a set-valued field's names every system that
contributed to the union (§4.4). The order in which systems happen to scrape
changes nothing.

### 3.2 `local.*` — what we add

`harvest.models.LocalNamespace`, `extra="allow"`. Additive only.

| field | type | notes |
|---|---|---|
| `iea_task` | `list[str]` | **set-valued** — the one ADR-0038 names explicitly |
| `resource_kind` | `str` | where the source does not type it |
| `access_status` | `str` | shown only where no source says anything: the repository's statement, the DOI registry's or an open licence published for the work displaces it, with a notice (§4.6) |
| `curator_notes` | `list[dict]` | `{field?, note, added_at?}` — rendered beside the value |
| `links` | `list[dict]` | `{url, label}` |
| `source_urls` | `list[str]` | |
| `suppressed` | `bool` | noise; retained but not listed |
| `suppressed_reason` | `str` | why, shown on the record page; a curator's `suppressed: true` is refused without one |
| `pinned` | `bool` | a pinned Tier-3 extraction |
| `pin_source_key` | `str` | the content hash the pin was made against |
| `alias_dois` | `list[str]` | **set-valued**; version DOIs that were records until the migration folded them, written by it: Zenodo's for #52, every other repository's for #63 |

**Latest local event wins, per field** — except set-valued fields, which union
across every annotation.

The set-valued fields are declared once, in
`harvest.models.SET_VALUED_FIELDS`: `iea_task`, `source_urls`, `keywords`,
`related_identifiers`, `curator_notes`, `links`, `alias_dois`.

### 3.3 Resolution, in one table

| situation | result |
|---|---|
| only `source` has the field | source value |
| only `local` has the field | local value |
| both, **scalar** | **source displaces local**; local retained in the log; a `displacement` notice appears in `resolved.notices` and the run report (`x-03`) |
| both, **set-valued** | **union** — a Zenodo community adding Task 43 never erases a hand-added Task 49 (`x-04`) |
| `local.access_status` | weighed, not composed (§4.6): the evidence a record shows displaces it, and the `displacement` notice names the value shown, the system that gave it (`source_system`) and the record's `access_basis`. An `access_status` no rung reads displaces nothing (`x-42`) |
| provenance of a source value | the entry the supplying system recorded: the winner's for a scalar, naming it; every contributor's, named best ranked first, for a union. `api` from the winner if it recorded none (#60, `x-60`, §4.4) |
| provenance of a local value | the annotation's entry, only where no source's entry attributes the field: a displaced local scalar is not shown, so neither is its entry |
| a `withdrawn` event exists | `withdrawn: true`, metadata retained, record still materialised (`zen-12`) |

`resolve()` raises implicit displacement notices itself, so the behaviour is
correct even if nobody remembered to append a `displacement_notice` event.

---

## 4. The record

A CKAN `package` dict, one JSON file per record, **directly POSTable to
`package_create` with no transformation**. That is the promotion contract
([[adr-0021-canonical-record-is-a-ckan-package-dict]]) and the CKAN-compat gate
enforces it on every run.

Written by `harvest.materialize.dump_record`:
`indent=2, sort_keys=True, ensure_ascii=False, separators=(",", ": ")`, one
trailing newline. **Byte-stable**: materialise twice, get identical bytes; a
run in which nothing changed produces no diff in `data/records/`, so the only churn
in a no-op heartbeat commit is `data/state/last-run.json`.

### 4.1 A full record, annotated

`data/records/doi-10-5072-zenodo-1234566.json`, produced by the scrape in §2.1 plus
the annotation in §2.2. This is real output — the procedure that generates it
is [[correct-a-record]].

```jsonc
{
  "extras": [                                   // ALL VALUES ARE STRINGS. Sorted by key.
    { "key": "access_basis", "value": "Stated by Zenodo, the repository that holds the work, which serves its file “osterild-lidar-2021.csv”." },  // why (§4.6)
    { "key": "access_status", "value": "open" },                // derived, strongest evidence first (§4.6)
    { "key": "alias_dois", "value": "[\"10.5072/zenodo.1234567\"]" },   // the version DOIs; the page's Version DOIs
    { "key": "authors", "value": "[{\"affiliation\":\"Technical University of Denmark\",…}]" },
    { "key": "claims", "value": "[{\"basis\":\"direct\",\"first_seen\":\"2026-09-01T23:28:59Z\",\"label\":\"In the Task 43 Zenodo community\",\"provenance\":\"api\",\"route\":\"community:iea_wind_task_43\",\"system\":\"zenodo\",\"task\":\"task-43\",\"url\":\"https://zenodo.org/communities/iea_wind_task_43\"},{\"basis\":\"direct\",\"label\":\"A curator attributes it to Task 49\",…}]" },   // what places it, each with a link (#59)
    { "key": "curator_notes", "value": "[{\"added_at\":\"2026-08-28T09:00:00Z\",\"field\":\"license_id\",…}]" },
    { "key": "doi", "value": "10.5072/zenodo.1234566" },
    { "key": "first_seen", "value": "2026-08-24T03:11:07Z" },   // our clock, first event
    { "key": "identity_key", "value": "10.5072/zenodo.1234566" },
    { "key": "identity_kind", "value": "doi" },                 // doi | source | fragile
    { "key": "iea_task", "value": "[\"task-43\",\"task-49\"]" },  // the Tasks the claims support: 43 from Zenodo, 49 by hand
    { "key": "last_seen", "value": "2026-08-28T09:00:00Z" },
    { "key": "license_mapped", "value": "true" },               // false ⇒ flagged in the run report
    { "key": "license_raw", "value": "cc-by-4.0" },
    { "key": "lifecycle_state", "value": "active" },            // active | archived | withdrawn
    { "key": "provenance", "value": "{\"title\":{\"extraction_method\":\"api\",\"source_system\":\"zenodo\"},…}" },
    { "key": "published_date", "value": "2024-06-01" },
    { "key": "publisher", "value": "Zenodo" },
    { "key": "resource_kind", "value": "dataset" },              // the coarse facet
    { "key": "resource_type", "value": "dataset" },              // the specific type (ADR-0040)
    { "key": "published_at", "value": "[{\"host\":\"zenodo\",\"label\":\"Zenodo\",\"url\":\"https://sandbox.zenodo.org/records/1234567\"}]" },  // Published at (#61)
    { "key": "inclusion_basis", "value": "direct" },             // why it is here (ADR-0043)
    { "key": "inclusion_evidence", "value": "In the Task 43 Zenodo community; a curator attributes it to Task 49." },  // the claims, as a sentence
    { "key": "source_id", "value": "1234567" },                 // the describing system's own id
    { "key": "source_key", "value": "3" },                      // … and its change token (ADR-0026)
    { "key": "source_system", "value": "zenodo" },              // Described by: the title's system (#54)
    { "key": "source_systems", "value": "[\"zenodo\"]" },        // Read from: every system that has (x-01)
    { "key": "source_url", "value": "https://sandbox.zenodo.org/records/1234567" },
    { "key": "source_urls", "value": "[\"https://sandbox.zenodo.org/records/1234567\"]" },
    { "key": "withdrawn", "value": "false" }
  ],
  "groups": [ { "name": "task-43" }, { "name": "task-49" } ],   // must exist in groups.yaml
  "license_id": "cc-by",                                        // must exist in the licence register
  "name": "doi-10-5072-zenodo-1234566",                         // = the slug = the file stem = the URL
  "notes": "<p>Ten-minute statistics from a scanning lidar …</p>",
  "private": false,
  "resources": [
    { "format": "csv", "name": "osterild-lidar-2021.csv",
      "url": "https://sandbox.zenodo.org/records/1234567/files/osterild-lidar-2021.csv" }
  ],
  "state": "active",                                            // see §4.3
  "tags": [ { "name": "lidar" }, { "name": "osterild" },
            { "name": "remote-sensing" }, { "name": "wind-energy" } ],
  "title": "Lidar measurements from the Østerild campaign, 2021",
  "url": "https://sandbox.zenodo.org/records/1234567",
  "version": "2.0"
}
```

### 4.2 Extras encoding — the rules

- **Every `extras` value is a string.** CKAN accepts nothing else.
- Lists and objects are JSON **inside** that string, via
  `harvest.models.json_extra`:
  `json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`.
- Booleans are the strings `"true"` / `"false"`.
- An empty value is **omitted entirely**, not written as `""`. On a record
  page, "absent" and "empty" say different things.
- `extras` is sorted by key; so are `tags` and `groups`. Determinism.

The full key list is `harvest.materialize.EXTRA_KEYS`, and every key in it is
documented in `schema/ckan-scheming.json`. A test enforces that those two
agree — **add a key to one, add it to the other.**

### 4.3 Why `state` is `"active"` on a withdrawn record

CKAN's `state` is its own row lifecycle: `deleted` means "hidden and
purgeable", which is exactly what
[[adr-0027-withdrawn-records-are-retained]] forbids. So `state` stays `active`
for every record the catalogue retains, and withdrawal lives in
`extras.lifecycle_state`, `extras.withdrawn` and `extras.withdrawn_at`. The
site renders the withdrawal banner from those; CKAN still ingests the record on
promotion day; the URL and the citation survive. Procedure:
[[handle-a-withdrawn-record]].

### 4.4 Provenance encoding — read this before rendering anything

`extras.provenance` is a JSON object string, `{field: FieldProvenance}`:

```jsonc
{
  "title":         { "extraction_method": "api",     "source_system": "datacite" },
  "doi":           { "extraction_method": "pattern", "source_system": "ieawind" },
  "resource_kind": { "extraction_method": "llm",     "source_system": "ieawind",
                     "model": "claude-haiku-5-5",
                     "prompt_version": "v1",
                     "confidence": 0.72 },
  "iea_task":      { "extraction_method": "pattern", "source_systems": ["zenodo", "ieawind"] }
}
```

- **Each entry describes the value the record shows** (§3.1, #54). The title
  above is DataCite's, so its entry is the one DataCite recorded, and says so,
  however recently iea-wind.org scraped the same work.
- A **scalar's** entry names the one system whose value won, in
  `source_system`. If that system recorded no entry for the field, the entry
  is `api` from that system (#60), never another system's, which would
  describe a value that is not shown. Zenodo states `published_date` and
  `publisher` without an entry, so a record whose date is Zenodo's carries
  `{"extraction_method": "api", "source_system": "zenodo"}` for it. Only
  `extra`, `withdrawn` and `archived` keep just the entries their systems
  recorded.
- A **set-valued field's** entry names, in `source_systems`, every system that
  contributed to the union, best ranked first, and has no `source_system`.
  Every one of them put members there; none supplied the whole value. Its
  method is the weakest any contributor recorded (`llm`, then `curator`,
  `pattern`, `api`) with that entry's model, prompt and confidence, so one
  Task a model inferred still badges the field. A contributor that recorded
  no entry is still named.
- A value only an annotation supplies carries the annotation's entry
  (`curator`); a local scalar a source displaced has none, because it is not
  shown.
- `extraction_method` is `api` | `pattern` | `llm` | `curator`. `curator` is a
  value a curator set where no source states one, such as an access status
  (§4.6); it renders neutral, never violet.
- `llm` **requires** `model` and `prompt_version` — `FieldProvenance` raises
  otherwise — and should carry `confidence`.
- Absent keys are omitted, so an adapter's entry is exactly
  `{"extraction_method": "api"}`; `resolve()` adds the system.
- `pinned: true` appears only on a pinned Tier-3 extraction.

A value a system stated with no entry of its own is `api` from that system,
and an annotation with none is `pattern` (the catalogue's own rule) or
`curator`, so every value a record shows has an origin (#60). `owner_org`'s
entry is `pattern` with a `basis` naming what the institution was matched
from. The record page names the title's origin once beside it, as the
header's, each section's common origin beside its heading where it differs,
and any other beside its value ([[adr-0028-provenance-is-displayed]] as
amended).

Every field whose `extraction_method` is `llm` **must render with a visible
"AI-inferred" origin of its own**, never a section's ([[adr-0028-provenance-is-displayed]], fixture
`x-05`). The design system reserves violet for exactly this.

**`extras.source_system`** is "Described by": the system whose description
the record shows, the one whose title it shows, or, if no system states a
title, the best-ranked system that scraped it. `extras.source_id` and
`extras.source_key` are that system's own id and change token, so the three
name one system's account, which a CKAN harvester can fetch again. Until #54
all three named the last system to scrape, which a reader had no use for: on
the record behind 10.5281/zenodo.13225353 they said iea-wind.org while the page
showed DataCite's description. `extras.source_systems` is "Read from": every
system that has read the record, in name order. Neither says where the work
is; that is `extras.published_at`.

**`extras.published_at`** is "Published at" (#61): a JSON list of `{host,
label, url}`, one per place that holds the work or a copy of it, the landing
page's first. `host` is a `vocabulary.yaml` → `hosts` name (or the bare
hostname of a host the register does not name), `label` the name a reader sees,
and `url` the work's page there. Derived at materialise time by
`harvest/published.py` from what each system states; a page that lists the work
(a Task page) and doi.org are never hosts. The site's Published at facet counts
a record under each of its hosts (`harvest/record_schema.py` `PublishedAt`, fixture `x-61`).
A DOI that only an iea-wind.org page has named is not written at all until an
authority has described it (`describes_work = False`, #78,
[[adr-0044-the-harvest-is-a-staged-pipeline]]): the describe stage asks
DataCite and Crossref about every DOI a fetched observation cites and every
held DOI neither has described, in weighted turns of its deadline, and what it
does not reach waits for the next run. A DOI record the log already holds
without such a description has no Published at, and is described by
iea-wind.org, until that description arrives. Each source may have at most
`max_records` changed observations pending, so a backlog takes a few weekly
runs to clear ([[adr-0044-the-harvest-is-a-staged-pipeline]], `tests/test_pipeline.py`).

### 4.5 The CKAN-compat gate

`uv run python -m harvest validate` — exits non-zero and prints **every**
violation, not the first.

| field | rule |
|---|---|
| `name` | `^[a-z0-9_-]{2,100}$`, unique, matches the filename stem |
| `title` | non-empty |
| `notes` | a string when present |
| `tags[].name` | `^[A-Za-z0-9._-]{2,100}$`, no duplicates. Use `tagify()` |
| `license_id` | present in `harvest.licenses.LICENSE_REGISTER`, never empty |
| `extras[].value` | **string**; keys non-empty and unique |
| `resources[].url` | present |
| `owner_org` | exists in `organizations.yaml` when present |
| `groups[].name` | exists in `groups.yaml` |
| `state` | `active` \| `deleted` \| `draft` |

Licences map through `harvest.licenses.map_license(raw) -> (license_id, mapped)`.
`mapped is False` means the source said something the table did not recognise:
`license_id` becomes `notspecified` **and the run report flags it** (fixtures
`zen-08`, `dc-09`). An *absent* licence also yields `notspecified` but with
`mapped=True` — nothing went wrong, the source simply said nothing.
**Never infer an open licence.**

### 4.6 Access, and what it rests on

`extras.access_status` is derived when the record is materialised
(`harvest/access.py`, #55; [[adr-0041-a-mapping-improvement-must-reach-the-existing-corpus]]
§3 as amended), from what each system stated, strongest evidence first:

1. stated by the repository that holds the work — Zenodo, then OSTI, then
   arXiv, then the Wind Data Hub (provenance `api`). **A repository that serves
   the work's files states it open** (#65): Zenodo's files, OSTI's full text
   and arXiv's PDF, each listed with its link in the repository's own record
   (`resources`), and the basis names them ("Stated by arXiv, the repository
   that holds the work, which serves its full text as a PDF."). One that
   serves no file of the work states nothing by it: a withdrawn arXiv paper,
   or a journal article OSTI indexes without a copy, whose `metadata-only` is
   not read. A restriction, an embargo or a closed deposit a repository states
   stands;
2. stated by the DOI registry — an `info:eu-repo` or COAR access term, or the
   words ("Open Access"), in DataCite's rights list (`api`);
3. `open`, from an open licence: DataCite's, Crossref's for the version of
   record from publication (`delay-in-days` 0), or a GitHub repository's
   (`pattern`), as `harvest/licenses.py` marks it;
4. `open`, served by IEA Wind's own library: a publication in iea-wind.org's
   publications or media library whose file the site's public WordPress API
   lists at iea-wind.org (`api`, `ieawind`). Last of the sources, because
   iea-wind.org is a web page, and a link a Task page makes is not one;
5. set by a curator, `local.access_status` (`curator`), shown only where none
   of the above answers;
6. otherwise `unknown`, which reads "Not stated", with no provenance.

Restricted is never inferred, and a GitHub repository is never open for being
public. `extras.access_basis` is always written beside the status: one sentence
naming the source, and the licence where one decided it, or saying what was
looked at. The record page shows it under the value and in the availability
badge's tooltip. Fixtures `x-40`, `arx-01`, `arx-02`.

Rungs 1 to 3 are the sources' evidence, and each displaces a curator's value
that it differs from (ADR-0038), with a `displacement` notice in
`resolved.notices` and the run report (#64, fixture `x-42`). A curator who
thinks a source wrong adds a `curator_notes` entry with `field: access_status`,
rendered beside the value, which stays as the source gave it.

---

## 5. What the site is allowed to read

Astro is a renderer. It never writes into `data/records/`, and no framework-specific
field ever enters the record format
([[adr-0032-site-framework-astro]]).

| what | where | for |
|---|---|---|
| records | `data/records/*.json` via glob | list, record pages, JSON-LD, the search island's embedded listing |
| freshness | `data/state/last-run.json` → `finished_at` | the home page's status card ("last updated"); warning past 45 days (`r-08`), counted by the reader's browser |
| backlog | `data/state/last-run.json` → `pending_extraction` | the same card |
| sources not read in full | `data/state/last-run.json` → `sources.*.read`, `last_read`, `run_url` | the same card names each source a run had read and the latest could not, with the date it was last read, and each read in part, linked to the term's definition (`r-10` … `r-13`). The About page links the run |
| notices | `data/state/last-run.json` → `notices` | the curator's short monthly read |
| tasks | `groups.yaml` | task chips, task pages, facet labels |
| institutions | `organizations.yaml` | the record page's Institution row, and the names a search finds it by |
| hosts | `extras.published_at` (named in the harvest by `vocabulary.yaml` → `hosts`) | the Published at facet and row |
