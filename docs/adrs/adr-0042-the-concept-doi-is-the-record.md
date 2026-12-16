---
type: adr
id: ADR-0042
title: The concept DOI is the record; version DOIs merge into it and are retained (a version DOI whose registry names its concept is its alias, #52, #63)
status: accepted
date: 2026-09-08
deciders: [project author (OST)]
related: [adr-0026-change-detection-by-source-key, adr-0027-withdrawn-records-are-retained, adr-0037-events-are-the-source-of-truth, adr-0038-source-metadata-is-never-updated-only-annotated, adr-0041-a-mapping-improvement-must-reach-the-existing-corpus, correct-a-record, handle-a-withdrawn-record, adr-0043-what-belongs-in-the-catalogue]
tags: [identity, dedupe, doi, site, migration]
---

# ADR-0042 — The concept DOI is the record; version DOIs merge into it

## Status

**Accepted.**

> **Amended 2026-12-15 (#52): a Zenodo version DOI is keyed on its concept on
> entry, and the version records are gone.** Merging after the fact left the
> catalogue holding a record per version anyway. By December, of 803 records,
> 196 were Zenodo versions merged away into a concept or a sibling version, two
> merges ran the wrong way, suppressing the concept under its own version
> (OpenOA's among them), and 57 listed records were keyed on a version DOI, 15 of
> them showing the concept's. DataCite, iea-wind.org pages and README badges each
> keyed a version on its own DOI, and dedupe could only tidy up behind them.
>
> - **One canonicaliser runs before every identity key**,
>   `harvest.identity.canonical_doi`: a Zenodo version DOI is keyed on its
>   concept DOI, from Zenodo's `conceptdoi` or DataCite's `IsVersionOf`,
>   whichever the observation's payload carries, with no network call. A DOI
>   whose payload says nothing about versions is its own identity. Each adapter
>   yields one observation per canonical identity.
> - **The version DOIs become the record's `alias_dois`**, set-valued: every
>   version DOI observed for the record or declared by it (`HasVersion`). They
>   feed `inclusion.alias_index()`, so a citation of a version still counts; the
>   site's search finds the record by one; a Task table row citing one is held
>   under another DOI; and the record page shows them once, quietly, as the
>   record's Version DOIs under its DOI.
> - **The version records were removed, not suppressed** — record files, pages,
>   event logs and the merge banner (`scripts/migrate_concept_dois.py`, run once:
>   254 version identities folded into 211 concepts, and 53 version DOIs the
>   logs named without a record given to their 50 records). This is a prototype, so
>   there are no redirect stubs. What places the work — routes, Task evidence,
>   curator annotations — was carried into the concept's log, re-keyed; the
>   version's description was not, so the concept keeps its own.
>
> §1's `version-pair` join stays as a safety net, for another repository's
> version pairs (DTU Data's and 4TU's `.v1`, Mendeley Data's `.1`), for a version that names no
> concept, and for any log written before #52. Those merged-away records keep
> their pages, as §2 says, and each names the record it is listed as in a
> "Listed as" row rather than a banner; that record names it back in an "Also
> catalogued as" row. These are §2's link and link back, by DOI, because the
> two share a title, and to the page here rather than the landing page. §2's
> citation argument does not reach a Zenodo version: its DOI resolves at
> doi.org, not here, and a search for it lands on the record. Fixtures `x-35`,
> `dc-10`, `iea-19`, `r-14`, `x-12`.

> **Amended 2026-12-15 (#63): every repository's version DOI is keyed on its
> concept, and one rule says which record a merge lists.** #52 canonicalised
> Zenodo's versions only. Every other repository's still went through §1's
> `version-pair` merge, which took the target of an `IsVersionOf` to be the
> concept, and 4TU.ResearchData's DataCite record of a dataset states
> `IsVersionOf` its own `.v1`, the wrong way round. So the dataset and its
> `.v1` were both listed, and `harvest dedupe` proposed merging the dataset
> into its own version. DTU Data's two `.v1` and Mendeley Data's `.1` were
> still merged-away records. Every other pair's direction fell to `sources.yaml`
> precedence, which ranks how well a source describes a record, not where the
> work was published, then to how many sources described each record, then to
> the key.
>
> - **The canonicaliser reads every registry's versions.** A version DOI is
>   keyed on its concept wherever the registry says so: an `IsVersionOf` naming
>   a DOI that is the concept, because that DOI's record declares `HasVersion`
>   back or because it is the version's own DOI less its version suffix (`.v1`,
>   `.1`); DTU Data's `IsIdenticalTo` the same DOI; or, for a version whose own
>   record is silent (4TU's `.v1`), the concept's record relating the two.
>   `IsNewVersionOf` and `IsPreviousVersionOf` relate one version to another and
>   are never read as a concept, and a suffix with no relation is no evidence.
>   The canonicaliser reads the other records its caller already holds (the
>   rest of a DataCite run's listing, the concept's last DataCite observation,
>   the other DOIs a Task page cites), still with no network call. The version
>   DOIs are the record's `alias_dois`, as Zenodo's are.
> - **One direction rule**, `harvest.dedupe.direction`, for every merge and
>   proposal that remains, whatever joined the pair and whichever side stated
>   the relation. The first test that tells the two apart decides: the concept
>   beats a version (the suffix, then the concept's `alias_dois`, then a version
>   relation nothing contradicts); the published version beats its preprint;
>   the publishing site, the repository holding the work, beats a listing of it
>   (a DOI of its own, over a source's id, over a title hash); the original
>   beats a copy (the record declaring itself `IsIdenticalTo` or
>   `IsVariantFormOf` the other; `IsDerivedFrom` until HM-3, below). Only then the keys, in
>   order: no judgement, and a person confirming a pair they decided may turn
>   it round; two DOI records that no statement relates meet only as a fuzzy
>   proposal. Source precedence and the number of describing sources no longer
>   decide any direction. A merge already recorded the other way round is
>   reported, not applied a second time, which would suppress both records.
> - **The migration ran again**, generalised (`scripts/migrate_concept_dois.py`):
>   4 version identities (DTU Data 2, Mendeley Data 1, 4TU.ResearchData 1)
>   folded into their 4 concepts, and their 3 merges dropped. No record in the
>   catalogue is merged away now; §2 still holds for any that is.
>
> §1's `version-pair` join stays the safety net for a version whose concept
> only dedupe can tell: one whose own record names no concept, read where its
> concept's record was not, and any log written before #63. Fixtures `dc-11`,
> `x-41`.
>
> **Amended 2026-12-15 (HM-3, final review of #62): a derived work is not a
> copy.** `IsDerivedFrom`, `IsCompiledBy` and `Compiles` were sameness
> relations, and #63's direction rule read `IsDerivedFrom` as "I am a copy".
> A derived or compiled work is another artifact: `res-asset-kpi`
> (`10.5281/zenodo.23742958`) declares `IsDerivedFrom` three GitHub
> repositories, and dedupe queued three automatic merges that would have
> suppressed them into the deposit, against §1's own rule that a Zenodo
> deposit and a GitHub repository are never merged. The three relations are
> no longer sameness, and the copy test reads `IsIdenticalTo` and
> `IsVariantFormOf` only (`tests/test_dedupe.py`).

## Context

Reported from use, alongside the three classification issues:

> "If you look at the records for 'Perspectives on Wind Lidar Digitalisation' as
> an example, we find that a record can have multiple DOIs… there's one DOI that
> Zenodo gives for latest, and other DOIs for different versions/revisions. We
> want to deduplicate that (but keeping a record of the deduplication so we can
> always show it later if we need to)."

Exactly right about the cause. Zenodo mints a DOI for every deposited version
**and** a *concept* DOI that always resolves to the latest. The Zenodo adapter
already catalogues the concept (`zen-02`). But **DataCite's index carries the
version DOIs**, so an artifact that Zenodo listed under its concept and DataCite
found under a version arrived as two identity keys, and both were listed: one
title, two DOIs, two cards. There were 24 such pairs in a 330-record catalogue.

Two things were already true, and neither was being used:

1. **The reconciler had found every pair** — as *fuzzy* proposals scoring 1.00
   on title, first author and year, which it correctly refuses to auto-apply
   (`dc-08`). But this is not a guess: DataCite **states** `IsVersionOf`. The
   evidence was sitting in `related_identifiers` and no rule looked at it.
2. **The merge machinery already did what was asked.** `harvest/dedupe.py`
   expresses a merge as two `annotated` events — the primary gains the
   secondary's URLs and a cross-link, the secondary gains `local.suppressed` —
   and its own docstring promises the secondary stays "retained, citable, and
   out of the listings". That is precisely "deduplicate but keep a record of it
   so we can show it later", and it was already reversible and auditable.

What was missing was the join rule, and the half of the promise the *site* owed:
`catalogue()` returned every record, suppressed or not, so nothing was ever
actually out of the listings.

## Decision

### 1. `IsVersionOf` / `HasVersion` is an automatic join, concept primary

`VERSION_OF_RELATIONS` and `HAS_VERSION_RELATIONS` join a concept/version pair
at confidence 0.99, kind `version-pair`, from either direction. **The concept
DOI is always the primary**, because it is the identifier that resolves to the
latest version and therefore the one worth citing; listing a version DOI instead
pins the catalogue to a snapshot that the next release silently ages. *(Since
#63 the relation joins the pair but does not say which side is the concept:
4TU.ResearchData states it backwards. `harvest.dedupe.direction` decides, for
this join and every other — see Status.)*

It is automatic — not a proposal — because the relation is *stated by DataCite*,
not inferred from a title. That is the same standard `x-20` (a resolved DOI
badge) and `x-22` (a declared `IsPreprintOf`) already meet. Fixture `x-12`.

Applying it collapsed 24 duplicate pairs and dropped the fuzzy proposal queue
from 24 entries to 5 — and the five that remain are genuinely different works
that a human should look at, which is what that queue is for.

### 2. Merged away is not deleted, and the site now honours the difference

`catalogue()` returns the records the catalogue *lists* and excludes suppressed
ones. A new `allEntries()` returns everything and is what *builds* pages, so the
merged-away record keeps:

- its page,
- its URL,
- its citation,
- a link to the record it was merged into, and a link back from that record,
- the full evidence in the event log, permanently and reversibly.

Somebody may already have cited the version DOI, and a catalogue that breaks
citations has failed at its one job (ADR-0027). Only the listing loses it. A
`MergedBanner` on the page explains what happened and where the artifact is
listed, so a visitor who arrives at the old URL is never confused about why the
page looks orphaned. *(Since #52 the banner is gone: a merged-away record names
the record it is listed as in a "Listed as" row, that record names it in an
"Also catalogued as" row, and a Zenodo version is never merged away at all —
see Status.)*

The sitemap and the DCAT catalogue use `catalogue()` — a duplicate should not be
advertised to search engines — while the page generator uses `allEntries()`.

## Consequences

**Good**

- One artifact, one card. The reported symptom is gone, and the 24 pairs behind
  it with it.
- Nothing was deleted and nothing became uncitable, which is the constraint the
  request itself put on the fix.
- The fuzzy queue is now short enough to actually be read by a human once a
  month, which is what makes it useful.
- The reconciler's promise and the site's behaviour finally agree.

**Costs**

- The listed record count drops visibly — 344 records, 291 listed — and anyone
  comparing to last week's number needs this ADR to explain it.
- The catalogue still holds identities keyed on version DOIs. Suppressing them
  is the honest fix given an append-only log where identity keys are file names
  and citable URLs (ADR-0037); re-keying them would break exactly the citations
  this ADR exists to preserve. The consequence is that `data/records/` contains
  more records than the site lists, and every consumer has to respect
  `suppressed`.
- `IsVersionOf` occasionally points at something that is *not* a Zenodo concept.
  The join is symmetric and evidence-based rather than Zenodo-specific, which is
  deliberate — but if a source ever uses the relation loosely, this becomes a
  wrong automatic merge. A wrong merge is reversible by appending the opposite
  annotation, and shows up as a suppressed record with a visible banner rather
  than as a silent disappearance. *(#63: it is used backwards too, so no
  direction rests on which side states it.)*

## Source

`harvest/dedupe.py` (`VERSION_OF_RELATIONS`); `site/src/lib/catalogue.ts`
(`allEntries` vs `catalogue`); fixture `x-12`. Since #52:
`harvest/identity.py` (`canonical_doi`), `scripts/migrate_concept_dois.py`,
the Version DOIs, "Also catalogued as" and "Listed as" rows
(`identifierRows` in `site/src/lib/record.ts`), check-render B.9 and B.10,
fixtures `x-35`, `dc-10`, `iea-19` and `r-14`. Since #63: `canonical_doi` for
every registry (`is_suffixed_version`, `concepts_stated`), `harvest.dedupe.direction`,
`RawObservation.folded`, fixtures `dc-11` and `x-41`; reported alongside
[GitHub issues #1–#3](https://github.com/weid-ost/iea-wind-data-catalogue/issues).
