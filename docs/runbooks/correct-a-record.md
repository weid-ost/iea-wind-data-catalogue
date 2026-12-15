---
type: runbook
id: RUN-correct-a-record
status: current
date: 2026-08-31
related: [adr-0038-source-metadata-is-never-updated-only-annotated, adr-0037-events-are-the-source-of-truth, adr-0028-provenance-is-displayed, materialize-and-validate, handle-a-withdrawn-record, record-format, adr-0040-vocabulary-is-defined-once-and-shown-at-two-levels, adr-0041-a-mapping-improvement-must-reach-the-existing-corpus, adr-0042-the-concept-doi-is-the-record, adr-0043-what-belongs-in-the-catalogue]
tags: [runbook, curation, annotations]
last_executed: 2026-12-15
---

# Runbook — correct a record

**Goal:** change what the catalogue shows, without ever editing what a source
said.
**Prerequisites:** [[local-dev-setup]] done. Read
[[adr-0038-source-metadata-is-never-updated-only-annotated]] first.
**Governed by:** ADR-0038, [[adr-0037-events-are-the-source-of-truth]].

---

## 0. The rule, before anything else

**You cannot correct a source value. You can only add to `local.*`.**

If a Zenodo record has a typo'd title, then "a typo'd title" is *what Zenodo
says*, and the fix belongs at Zenodo. Report it there; every value's origin
note on the record page links to where it can be corrected ("Correct it at
Zenodo"). What you can do here is
add a **curator note** so both truths appear on the page.

Three things follow, and they are the whole runbook:

- **Never edit `data/records/*.json`.** It is generated. Your edit disappears at the
  next `make materialize`.
- **Never edit a line in `data/events/*.jsonl`.** It is append-only.
- **Append an annotation event, then materialise.** That is the only path.

## 1. The matrix — what you are allowed to do

| I want to… | Mechanism | Namespace | Collision behaviour |
|---|---|---|---|
| attribute a record to another task | `local.iea_task` | set-valued | **union** — a later Zenodo community adding Task 43 never erases your Task 49 |
| say the upstream licence is wrong | `local.curator_notes` | set-valued | union; the wrong upstream value is still displayed verbatim, note beside it |
| type a record the source did not type | `local.resource_kind` | scalar | **the source displaces you** if it ever starts providing it, with a notice |
| state availability no source states | `local.access_status` | scalar | **every source's evidence displaces you**, with a notice: the repository's statement, the DOI registry's, or an open licence published for the work. Your value is shown, and the record page says a curator set it, only where no source says anything. If you think the source is wrong, add a curator note beside its value (§3.2, §3.3) |
| add a related link | `local.links` | set-valued | union |
| add a discovery URL | `local.source_urls` | set-valued | union |
| hide a noise record from listings | `local.suppressed` + `local.suppressed_reason` | scalar | latest local event wins; the record is **retained**, and its page shows the reason |
| hold a corrected Tier-3 extraction | `local.pinned` + `local.pin_source_key` | scalar | the pin holds; a `pin_notice` fires when the page moves |
| mark something gone upstream | a `withdrawn` **event**, not an annotation | — | [[handle-a-withdrawn-record]] |

Anything not in that table is either a source's job or a bug in an adapter's
`map()`.

## 2. Record the intent in `data/annotations/`

`data/annotations/` is the human-readable record of curatorial intent — what you did
and why — kept next to the events it produced. One file per identity, named
after the slug:

`data/annotations/doi-10-5281-zenodo-20847799.yaml`   ← one file per identity, named after the record's slug

```yaml
identity_key: "10.5281/zenodo.20847799"
actor: "curator:tom"
annotations:

  - local:
      iea_task: ["task-49"]
    note: "Task 49 attribution from the IDEA workshop participant list"

  - local:
      curator_notes:
        - field: license_id
          note: >-
            OST note: the licence stated at source appears incorrect; the
            archive's LICENCE file says CC-BY-NC-4.0.
    note: "known-wrong upstream licence; reported at source 2026-08-28"
```

Replaying this directory into `annotated` events is **implemented and
idempotent** — the same annotation is appended once however many times you run
it. `python -m harvest materialize` and `python -m harvest run` do the replay
before rebuilding `data/records/`, so the whole loop is one command:

```sh
uv run python -m harvest annotations --dry-run   # say what would be appended
make materialize                                 # replay, then rebuild data/records/
```

The rules the replay enforces, so a typo fails here rather than three steps
downstream (`harvest/annotations.py`):

- a file containing a `source:` key is **refused** — source metadata is never
  edited, only annotated;
- an entry may set only the curator's fields (`harvest.models.LOCAL_CURATOR_FIELDS`:
  `iea_task`, `resource_kind`, `access_status`, `curator_notes`, `links`,
  `source_urls`, `suppressed`, `suppressed_reason`, `pinned`, `pin_source_key`,
  `owner_org`); `license_id: cc-by` is refused, because a correction to a
  source value is a curator note (§3.2);
- the `local:` block is validated against `LocalNamespace`, so
  `iea_task: task-49` (a string where a list belongs) is an error;
- `suppressed: true` is refused without a `suppressed_reason` in the same
  entry, because the record page shows the reason (§3.5);
- an `owner_org` that is not in `organizations.yaml` is refused;
- an `iea_task` that does not resolve through `harvest.config.canonical_group`
  to a group in `groups.yaml` is refused, because the CKAN gate would otherwise
  fail the whole run for one invented task name.

Each annotation the replay applies carries `curator` provenance for every field
it sets, so the record page says a curator set the value.

**An annotation for an identity nothing has harvested yet waits.** Applying it
would materialise a record whose title is its own identity key and whose every
other field is empty. It is reported as `annotation_pending` in
`data/state/last-run.json` → `notices`, and applies itself on the run that first sees
the record. A file that genuinely means to create an identity from nothing says
`allow_new: true`.

Idempotence is keyed on a fingerprint of `identity_key` + `actor` + `note` +
the `local` block — **not** on `observed_at`. So changing the `note` on an
existing entry appends a *new* event rather than editing the old one, which is
what an append-only log means.

The worked examples live in **`docs/examples/annotations/`** — three files, one
per identity kind, covering every annotation in the matrix above but
`source_urls`. They are *templates*,
not residents: they sit outside `data/annotations/` because the identities they name
have never been harvested, and a permanently-pending sample makes a genuinely
pending curator annotation invisible in the noise (compliance-11). Copy one in
and repoint its `identity_key`. `data/annotations/README.md` is the file-format
reference.

## 3. Append the annotation

The YAML file in §2 is the usual path. Underneath it is
`harvest.events.annotate`, which you can call directly; each call appends
exactly one `annotated` event.

> **`annotate()` checks only that the record exists.** Given an identity nothing
> has harvested, it refuses, as the replay does: `ValueError: no harvested
> record for '…'; pass allow_new=True to create a local-only record
> deliberately` (compliance-02). It checks nothing else the replay checks (§2):
> not the field list, not `suppressed_reason`, not `groups.yaml`. And it adds
> the `curator` provenance the replay adds only if you pass it, as below; the
> snippets after this one leave it out for brevity. Copy the key out of
> `data/records/<slug>.json` → `extras.identity_key`. The `KEY` below is the
> **invented** zen-01 fixture identity; substitute a real one before running it.

```sh
uv run python - <<'PY'
from harvest.annotations import curator_provenance
from harvest.events import annotate
from harvest.models import utcnow

KEY = "10.5072/zenodo.1234566"      # the IDENTITY KEY, not the slug
                                    # (this one is the zen-01 FIXTURE identity —
                                    #  substitute a real key from data/records/)

local = {"iea_task": ["task-49"]}
annotate(
    KEY,
    local,
    actor="curator:tom",
    note="Task 49 attribution from the IDEA workshop participant list",
    provenance=curator_provenance(local),
)
PY
```

Then rebuild and check:

```sh
make materialize
make validate
git diff data/records/
```

### 3.1 Add a task attribution (set-valued — unions)

```python
annotate(KEY, {"iea_task": ["task-49"]},
         actor="curator:tom",
         note="Task 49 attribution from the IDEA workshop participant list")
```

Result, with `task-43` already present from the Zenodo community:

```json
{ "key": "iea_task", "value": "[\"task-43\",\"task-49\"]" }
```

and `"groups": [{"name": "task-43"}, {"name": "task-49"}]`. **Verified.**

Task names must exist in `groups.yaml` or the CKAN gate fails. Renumbered tasks
(19 → 54, 34 → 59) resolve through `harvest.config.canonical_group`, so use the
canonical name or a declared alias — never a string you invented.

### 3.2 Curator note on a known-wrong upstream value (fixture `x-10`)

The upstream value stays on the page, verbatim. The note is rendered *beside*
it.

```python
annotate(
    KEY,
    {"curator_notes": [{
        "field": "license_id",
        "note": ("OST note: the licence stated at source appears incorrect; "
                 "the archive's LICENCE file says CC-BY-NC-4.0."),
        "added_at": utcnow(),
    }]},
    actor="curator:tom",
    note="known-wrong upstream licence; reported at source 2026-08-28",
)
```

`field` is optional — omit it for a record-level note. `curator_notes` is
set-valued, so successive notes accumulate rather than replacing each other.
**Verified**: lands in `extras.curator_notes` as a JSON string.

### 3.3 A scalar addition, and what displaces it

```python
annotate(KEY, {"resource_kind": "dataset"},
         actor="curator:tom", note="source does not type it")
```

If the source later starts providing `resource_kind`, **the source wins**, your
value stays in the log forever, and a notice appears. **Verified** — a Zenodo
scrape with `resource_kind: "software"` after the annotation above yields, from
`resolve(KEY)`:

```
effective resource_kind: software
local still: {'resource_kind': 'dataset'}
NOTICE: {'type': 'displacement', 'identity_key': '10.5072/zenodo.1234566',
         'field': 'resource_kind', 'displaced_local_value': 'dataset',
         'source_value': 'software', 'implicit': True}
```

The notice reaches `data/state/last-run.json` → `notices` on the next
`python -m harvest run` (§4), which is the short list a curator reads monthly.
**This is why a noisy source key is a nuisance rather than a disaster**: it can
never clobber a human edit, only outrank a human scalar and say so.

#### An access status

```python
annotate(KEY, {"access_status": "registration-required"},
         actor="curator:tom", note="the deposit page asks readers to sign in")
```

Use one of the statuses in `vocabulary.yaml` (`open`, `restricted`,
`embargoed`, `registration-required`, `metadata-only`). `unknown`, or any other
value, states nothing: it is never shown and nothing displaces it.

Access is not composed like other fields. It is weighed when the record is
materialised, strongest evidence first (`harvest/access.py`;
[[record-format]] §4.6), and every piece of evidence a source gives displaces
your value, with a notice (ADR-0038; ADR-0041 §3 as amended by #64):

| the record also carries | it shows | notice |
|---|---|---|
| the repository's statement: Zenodo's, OSTI's, arXiv's or the Wind Data Hub's: `open` where it serves the work's files, otherwise its access status, anything but `unknown` and OSTI's `metadata-only` (OSTI indexing a work without its full text says nothing about access) | the repository's value, "Stated by …" | yes |
| the DOI registry's statement: an `info:eu-repo` or COAR access term, or the words ("Open Access"), in DataCite's rights list | the registry's value, "Stated by DataCite …" | yes |
| an open licence published for the work: DataCite's, Crossref's for the version of record from publication, or a GitHub repository's | `open`, "Derived by the catalogue from the licence: …" | yes |
| IEA Wind's own library serving the work's file: an iea-wind.org publication whose file the site's WordPress API lists at iea-wind.org | `open`, "Stated by iea-wind.org, where IEA Wind publishes the work: …" | yes |
| none of these | yours, "Set by a curator of this catalogue, as …" and what was looked at | no |

There is no notice when the evidence agrees with you. An `access_status` that no
rung reads is not evidence, so it never displaces you: GitHub's "open" for being
public, in events written before #55; the one DataCite's adapter wrote before
#55; iea-wind.org's; a repository's `unknown`. Fixture `x-42` replays each case.
**Verified** — the annotation above on a record nothing else states access for
reads `registration-required`, "Set by a curator of this catalogue, as no
repository or DOI registry states the access conditions, and none states an open
licence for the work." A Zenodo scrape with `access_status: "open"` then yields:

```
effective access: open — Stated by Zenodo, the repository that holds the work.
NOTICE: {'type': 'displacement', 'identity_key': '10.5072/zenodo.1234566',
         'field': 'access_status', 'displaced_local_value': 'registration-required',
         'source_value': 'open', 'source_system': 'zenodo',
         'basis': 'Stated by Zenodo, the repository that holds the work.',
         'implicit': True}
```

An access notice names the system that gave the value shown, in `source_system`,
and the sentence the record page shows beside it, in `basis`. For a licence,
that sentence names the licence.

If you think the source is wrong, a second annotation will not help: it is
displaced in turn. Report it at the source, and add a curator note beside the
value (§3.2, with `"field": "access_status"`). The source's value stays shown,
as it stated it, with your note beside it (fixture `x-42`).

### 3.4 A related link

```python
annotate(KEY, {"links": [{
    "url": "https://github.com/IEA-Task-43/digital-wra-data-standard",
    "label": "Reference implementation"}]},
    actor="curator:tom")
```

Lands in `extras.local_links`. **Verified.** (Note the extra key is
`local_links`, not `links` — it is namespaced so it can never be confused with
anything a source supplied.)

### 3.5 Suppress a noise record

Suppression **retains** the record and its URL; it removes it from listings.
The record page says why, so give the reason in the same annotation: the YAML
replay refuses a `suppressed: true` without one, and `annotate()` does not check.

```python
annotate(KEY, {"suppressed": True,
               "suppressed_reason": "superseded by the concept-DOI record"},
         actor="curator:tom", note="noise")
```

To reverse it, append the opposite — do not delete the event:

```python
annotate(KEY, {"suppressed": False},
         actor="curator:tom", note="un-suppress: it was not a duplicate")
```

**Verified**: after the second annotation the `suppressed` and
`suppressed_reason` extras are omitted entirely, because an empty value is
never written as `""` and a reason is written only while the record is
suppressed.

Suppression is not deletion and never becomes deletion
([[adr-0027-withdrawn-records-are-retained]]).

### 3.6 Pin a Tier-3 extraction (fixture `x-09`)

ADR-0038's first carve-out: for a Tier-3 record, the "original" is our own
inference, so a human correcting it is outranking a model's guess about our own
output rather than overriding an authority.

```python
annotate(
    KEY,
    {"pinned": True, "pin_source_key": "a1b2c3d4e5f60718"},
    actor="curator:tom",
    note="pinned: model classified this as a report; it is a dataset",
)
```

`pin_source_key` is **the content hash the pin was made against** — the same
value as the Tier-3 source key and the extraction cache-key input
([[adr-0025-the-extraction-cache-is-committed]]). Record it, always: it is what
lets the system detect that the page has moved beneath your judgement.

When the page's content hash later changes, **the pin holds and a `pin_notice`
fires**. A human then decides whether the pin is still right. **Verified**:
`pinned` lands as `extras.pinned = "true"`.

The corrected object should also replace the cache entry and be marked pinned.
Edit `data/cache/<key>.json` in place — it is committed on purpose, so this is a
reviewable diff — and set three fields:

```jsonc
{
  "fields":  { "…": "the corrected extraction" },
  "pinned":  true,
  "pin_source_key": "a1b2c3d4e5f60718",                    // the content hash
  "pin_url": "https://iea-wind.org/task43/t43-publications/" // the page it is for
}
```

`pin_url` is not decoration. A cache entry is keyed on content, so a redesigned
page mints a new key — and a pin found only by content would be reverted by the
first site refresh, silently. `harvest.extract.find_pin` looks a pin up by the
one handle the page keeps, and `harvest.extract.lookup_cache(..., url=…)`
serves it whatever the page says today. **Verified**: after such an edit the
`ieawind` adapter serves the pinned classification and raises one `pin_notice`
in `data/state/last-run.json` naming both hashes.

See [[drain-the-pending-extraction-queue]] §6.

### 3.7 Raise a notice by hand

Rarely needed, since `resolve()` raises implicit displacement notices itself.

```python
from harvest.events import raise_notice
raise_notice(KEY, "pin_notice",
             {"field": "resource_kind", "reason": "page content hash changed"},
             note="page redesigned 2026-09-14")
```

`raise_notice` accepts the three event types in
`harvest.events.NOTICE_EVENT_TYPES`: `displacement_notice`, `pin_notice` and
`merge_proposal`, which is the reconciler's (§6). Anything else is a
`ValueError`. The event's actor is always `reconcile`.

## 4. Verify, then commit

```sh
make materialize
make validate
uv run python -c 'from harvest.events import resolve; print(resolve("10.5072/zenodo.1234566").notices)'
git add data/annotations data/events data/records
git commit -m "annotate: Task 49 attribution and licence note on 10.5072/zenodo.1234566"
```

`make materialize` does not write the run report, so
`python -m harvest report` still shows the last run's notices. The third line
shows what your annotation displaced now, with the key you annotated. The next
`python -m harvest run` puts the same notices in `data/state/last-run.json` →
`notices`.

Rehearse anything you are unsure about under a scratch root first:

```sh
mkdir -p /tmp/drill/schema
cp sources.yaml groups.yaml organizations.yaml /tmp/drill/
cp schema/ckan-scheming.json /tmp/drill/schema/
HARVEST_ROOT=/tmp/drill uv run python - <<'PY'
...
PY
```

## 5. Things that look like corrections and are not

| Situation | Actually |
|---|---|
| the title is wrong | report it at the source; add a curator note if it matters |
| two records are the same artifact | a merge, owned by the reconciler — `python -m harvest dedupe` proposes it, `--apply` records it as two annotations. Fuzzy matches are **never** applied automatically; see §6 |
| a source page 404s | `python -m harvest linkcheck` reports it; the record is retained. A dead link is not a withdrawal |
| the DOI does not resolve | resolve-or-drop already dropped it; it is in `dropped_dois` |
| the record should not exist at all | `suppressed`, never deletion |
| the artifact is gone upstream | a `withdrawn` event — [[handle-a-withdrawn-record]] |
| the licence mapped to `notspecified` and should not have | fix `harvest/licenses.py`'s alias table, with a test; that is a code change, not an annotation |

## 6. Two records that are one artifact

Most of this solves itself: four sources describing one DOI derive one identity
key and compose into one record with four `source_url`s (fixture `x-01`). So do
a deposit's DOIs, whichever repository minted them: a version DOI is keyed on
its concept on the way in wherever the registry names the concept, and is one of
the record's `alias_dois` (#52 and #63, fixtures `x-35` and `dc-11`), so there
is no version record to merge. What needs a decision is a pair whose identity
**keys differ** — an OSTI deposit of an already-published article, a preprint and its published version,
a version whose own record names no concept and whose concept's record the
harvest did not read beside it (fixture `x-41`).

```sh
uv run python -m harvest dedupe            # propose; writes data/state/merge-proposals.json
uv run python -m harvest dedupe --apply    # record the automatic ones as annotations
make materialize
```

**Automatic** merges need an explicit join key: a shared DOI; a sameness
relation (`IsIdenticalTo`, `IsVariantFormOf`, `IsOriginalFormOf`); a version
relation (`IsVersionOf`, `HasVersion`) the canonicaliser could not fold
(fixtures `x-12`, `x-41`); or a preprint relation (`IsPreprintOf`,
`IsPreviousVersionOf`). A repository and the deposit its README badge names
are two records, joined by `Cites`, and never merged (#53). `--apply` records each merge as two
`annotated` events with `actor: reconcile`:

- the **primary** gains the other's `source_urls` and a `local.links` entry, so
  one record carries every way in;
- the **secondary** gains `local.suppressed: true` and `local.merged_into` —
  **retained, citable, out of the listings.** A merge is a suppression, never a
  deletion (ADR-0027). Its
  page names the record it is listed as, by DOI, in a "Listed as" row, and the
  primary's page names it in an "Also catalogued as" row; those rows replace
  the two `local.links` entries on the page.

**Which record is the primary** is one rule's, the same for every merge and
proposal, whichever side declared the relation (`harvest.dedupe.direction`,
#63). The first test that tells the two apart decides: the concept beats a
version (its DOI with a `.v1` or `.1` suffix, then the concept's `alias_dois`,
then a `HasVersion` / `IsVersionOf` nothing contradicts); the published version
beats its preprint; a record with a DOI of its own beats a listing of it (a
source's id, a title hash); the original beats a copy (the record declaring
itself `IsIdenticalTo` or `IsVariantFormOf` the other; a work derived from or
compiled by another is its own record, and never merged).
Otherwise the keys in order, which is no judgement: a pair whose direction
only the keys decided is yours to turn round when you confirm it. Which source
describes a record best (`sources.yaml` precedence) never decides it.

Re-running `--apply` changes nothing; the merge is already in the log. To
reverse one, append the opposite annotation — never delete the events.
`dedupe` reports a merge recorded the other way round from the rule's as a
`dedupe_error` ("already merged the other way round") and leaves it as it is:
applying the rule's merge on top of it would suppress both records. Whether
to reverse it is a person's decision; none is in the log today.

**Fuzzy** matches (title + first-author surname + year, no shared DOI, fixture
`dc-08`) are **proposals only**. They appear in `data/state/merge-proposals.json`;
`--apply` records each in the log as a `merge_proposal` event, never a merge,
and from there it reaches the run report's `notices`. A wrong automatic
merge hides a real record behind a suppression flag, which is worse than two
records a human can see. Confirm one by writing the merge annotation by hand;
reject one by leaving it alone.

## 7. Link rot

```sh
uv run python -m harvest linkcheck         # writes data/state/link-check.json
```

Every record's landing page, `source_urls`, curator links and resource URLs are
checked with the project's usual etiquette. Dead links are **reported, never
acted on**: the result goes to `data/state/link-check.json` and the run report's
`notices`, and no record is edited, withdrawn or deleted. Two reasons:

1. A 404 means the *page* moved, not that the artifact stopped existing.
   Withdrawal is an adapter's finding about the artifact
   ([[handle-a-withdrawn-record]]), never a link checker's inference from an
   HTTP status.
2. Records are byte-stable by contract. Writing HTTP status into a record would
   make one flaky 503 rewrite it, and a weekly run would churn `data/records/`
   forever for no change in what any source said.

`python -m harvest run --linkcheck` folds the same check into a run and puts the
notices in `data/state/last-run.json`. It is off by default: an unattended weekly job
should not add a few hundred requests to seven upstreams without being asked.

---

**Last executed:** 2026-12-15 — every snippet in §3, and §4's `resolve()`
line, was run under `$HARVEST_ROOT` against a scratch repository set up as §4
describes, on one Zenodo record, then materialised and validated
(`validate-ckan-compat: OK — 1 record(s)`). The two transcripts in §3.3 are
real output. First executed 2026-08-31.
