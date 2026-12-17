---
type: adr
id: ADR-0041
title: A mapping improvement must reach the records already harvested
status: accepted
date: 2026-09-08
deciders: [project author (OST)]
related: [adr-0044-the-harvest-is-a-staged-pipeline, adr-0026-change-detection-by-source-key, adr-0037-events-are-the-source-of-truth, adr-0038-source-metadata-is-never-updated-only-annotated, adr-0040-vocabulary-is-defined-once-and-shown-at-two-levels, adr-0042-the-concept-doi-is-the-record, run-a-harvest-locally, adr-0043-what-belongs-in-the-catalogue, correct-a-record]
tags: [harvest, adapters, change-detection, backfill]
---

# ADR-0041 — A mapping improvement must reach the records already harvested

## Status

> **Amended 2026-12-17 (#86): the bump is also what discards a source's fetch
> state, and it covers `harvest()` as well as `map()`.** A source's
> conditional-GET validators (#29) were discarded whenever the bytes of the
> adapter's module, or of any harvest module it imports, changed, so a comment
> or docstring edit cost a full read of every source; GitHub's is more requests
> than an hour's Actions token allows. They are now kept by the source's
> `MAPPING_VERSION` and its `sources.yaml` entry only
> (`harvest.adapters.base.fetch_state_scope`). So bump it whenever a change
> should reach what the source has already read: `map()` preserving something
> new, as before, and now also `harvest()` yielding something different for a
> page it has read (a route, a DOI's spelling), including such a change made
> in a module the adapter imports. A change that alters no output needs no
> bump and costs no read.
>
> **Amended 2026-12-16 (#80, [[adr-0044-the-harvest-is-a-staged-pipeline]]):
> the describe step is a stage, and the cap is `max_records`.** Describing is
> the pipeline's second stage, with its own deadline: a DOI the catalogue holds
> and its authority has not described is asked first, and the four-weekly
> refresh comes after, in the time left. "Within each host's time budget" now
> reads "within the describe stage's deadline". A bump's re-writes are spread
> under `max_records` (formerly `max_changes`), 50 per source.

> **Amended 2026-12-15 (#18, #65): IEA Wind's own library serving a
> publication's file states it open, after every other source.** The live
> harvest of 15 December listed 1,047 records, and 551 read "Not stated": 453
> of them were IEA Wind's own publications, PDFs in iea-wind.org's
> publications and media libraries, which the site serves to anyone and
> whose files its public WordPress API lists, entry by entry. Like arXiv's
> full text, serving the file is the statement, found case by case by the
> harvester, never assumed for the site. It is a new rung 4, below the
> repository, the registry and an open licence, because iea-wind.org is a web
> page: any of their words, a restriction among them, comes first. Only a
> library entry's own file at `iea-wind.org/wp-content/uploads/` counts, never
> a link a Task page makes (`harvest.access.iea_wind_statement`). The
> curator's rung and "Not stated" move to 5 and 6, and the new rung displaces
> a curator's value as the others do. No committed record holds a library
> entry yet, so none changed; the next run's do.

> **Amended 2026-12-15 (#64): every piece of source evidence displaces a
> curator's access status, an open licence included, and says so.** As #55
> left it (below), a curator's `local.access_status` stood above an open
> licence, and a statement from the repository or the registry displaced it
> "([[adr-0038-source-metadata-is-never-updated-only-annotated]])". The code
> did less: `resolve()` compared the curator's value with the composed
> `source.access_status`, which a registry's rights statement is not, so
> DataCite displaced a curator silently, and an `access_status` no rung reads
> (GitHub's "open" for being public, DataCite's own before #55, a repository's
> `unknown`) raised a notice while the curator's value was still shown.
>
> A licence published for the work is the source's word, as an access
> statement is, so it displaces a curator too: under ADR-0038 a source value
> displaces a local scalar, with a notice. A curator's value is shown only when
> no source says anything (rung 4 below). A curator who thinks a source wrong
> adds a curator note beside the value, which stays as the source gave it
> (ADR-0038's second carve-out). `resolve()` raises the `displacement` notice
> from the rungs that pick the value shown (`harvest.access.displacing_evidence`),
> and the notice names that value, the system that gave it and the record's
> basis. No committed annotation sets an access status, so no record changed.
> Fixture `x-42`.

> **Amended 2026-12-15 (#55): access is derived from the strongest evidence,
> an open licence included.** This relitigates §3, which rejected inferring
> open access from an open licence and kept the word "Unknown". The review
> behind epic #18 counted 118 of 419 listed records with no access stated, and
> only 27 of them had nothing stated anywhere: 48 were Zenodo DOIs whose access
> only Zenodo states, 2 said "Open Access" in DataCite's rights text, which was
> not read, and 41 carried an open licence. Leaving a CC BY deposit at "Access
> unknown" was not caution; it hid a statement the record carried. GitHub was
> the opposite case: a repository read "open" for being public, whatever its
> licence, and every repository the harvest can see is public.
>
> So access is now derived when a record is materialised (`harvest/access.py`,
> [[adr-0040-vocabulary-is-defined-once-and-shown-at-two-levels]]), from the
> strongest evidence the record carries, and each record says which in one
> sentence, `extras.access_basis`, shown beside the value:
>
> 1. **stated by the repository that holds the work**: Zenodo's
>    `access_right`, OSTI's full text, the Wind Data Hub's access level (`api`);
> 2. **stated by the DOI registry**: an `info:eu-repo` or COAR access term, or
>    the words ("Open Access"), in DataCite's rights list (`api`);
> 3. **an open licence stated for the work**, as `harvest/licenses.py` marks
>    it: in DataCite's rights list, in a Crossref licence for the version of
>    record from publication (`delay-in-days` 0), or as a GitHub repository's
>    licence, the only evidence a repository's access is taken from
>    (`open`, `pattern`);
> 4. **set by a curator** (`local.access_status`), shown only when none of 1
>    to 3 answers: each of them displaces it, with a notice
>    ([[adr-0038-source-metadata-is-never-updated-only-annotated]])
>    (`curator`). *(Amended (#64): #55 ranked the curator above the licence,
>    which displaced nothing.)*
> 5. otherwise **"Not stated"**, the new label of `unknown`, whose value is
>    kept so that facet links keep working.
>
> Restricted is never inferred. The adapters keep what their source stated and
> no longer interpret it: DataCite's eu-repo mapping and GitHub's "public means
> open" are gone from `map()`, and the rights list both read is already kept
> verbatim, so the rule reaches every record on the next rebuild. Crossref's
> `map()` now keeps the `license` array, content version and delay included, as
> `extra.crossref_license`, and its mapping version went to 3 (§1), so each
> Crossref record is re-scraped once. A licence that only iea-wind.org's
> adapter read is not evidence: it is the registry's statement re-read and
> attributed to the page, and #53 describes each DOI by its registry instead.
>
> What §3 feared is answered by the basis: a record that is open because of its
> licence says so, and names the licence. On the committed events, listed
> records with no access stated went from 106 of 398 to 69. Fixture `x-40`.

> **Amended 2026-12-15 (#65): a repository that serves the work's files states
> it open.** This names and refines rung 1 above. Access is decided case by
> case, from whether the repository holding the work actually serves its
> files, and the harvesters find that out; the catalogue never assumes a whole
> repository is open. Three listed arXiv papers read "Not stated" because
> nothing the catalogue asked said whether their files were available:
> DataCite registers arXiv's DOIs and its record names the licence and the
> landing page, never a file. So arXiv, which holds them, now describes every
> arXiv DOI the catalogue holds (the describe step, #53; `harvest/adapters/arxiv.py`,
> 50 ids a request, one request every 3 s as arXiv's API terms ask), and the
> PDF its entry links becomes the record's resource.
>
> **The rule.** Where a repository's own record of the work lists the work's
> files, each with a link (Zenodo's files, OSTI's full text, arXiv's PDF:
> `harvest.access.SERVES_FILES`), the work reads `open`, stated by that
> repository (`api`), and `extras.access_basis` names the file: "Stated by
> arXiv, the repository that holds the work, which serves its full text as a
> PDF." A repository that serves no file of the work states nothing by it, and
> the next rung decides: a withdrawn arXiv paper, whose current version's PDF
> arXiv's API still links but no longer serves (arXiv marks the version's
> comment "Withdrawn"), and a journal article OSTI indexes without a copy,
> whose `metadata-only` the OSTI adapter writes from the missing full-text link
> and which said, wrongly, that the files were available nowhere. A
> restriction, an embargo or a closed deposit a repository states stands over
> its files, and Zenodo's `access_right` and the Wind Data Hub's access level
> are statements of their own. The rule reads only what a repository's payload
> already holds, so no adapter asks anything new for it but arXiv: DataCite's
> `contentUrl` is a registry's, and is held by no record; DTU Data's files reach
> the catalogue only through DataCite; the Wind Data Hub's one resource is the
> dataset's page.
>
> No mapping version moved: the adapters already kept the files, and the rule
> is applied when a record is materialised. On the committed events, listed
> records with no access stated went from 73 of 371 to 74 (the OSTI record of
> an IET conference paper no longer reads "Metadata only", and nothing else
> states its access). A harvest of arXiv on 2026-12-15 asked about the five
> arXiv DOIs in one request and found every PDF served, so all five read "Open",
> stated by arXiv: the three that read "Not stated" and two that were open by
> DataCite's CC BY. Listed records with no access stated then went to 71.
> Fixtures `arx-01`, `arx-02`.

**Accepted, then amended (above).**

> **Amended 2026-12-15 (#53): the Zenodo backfill (§3) is generalised into the
> describe step, and `identity_override` (§4) is gone.** Every DOI the catalogue
> holds is now described by its authority, the registry that minted it (DataCite
> or Crossref) and Zenodo for a Zenodo DOI, each payload mapped by that adapter's
> own `map()` under its own `source_system` (`harvest/describe.py`).
> The "never re-fetches" queue of §3 becomes: a DOI that lacks the authority's
> description is asked every run, and one already described is refreshed once
> every four weeks, within each host's time budget. Since #52 every adapter keys
> a Zenodo version DOI on its concept, so the authority's own mapping lands on the
> record the catalogue holds and §4's override has nothing left to do. The "costs"
> line that the backfill is Zenodo-only no longer holds. The route the step
> records is `describe:doi`; `backfill:doi` stays generic for the logs that hold
> it (ADR-0043). §2 stands unchanged.

## Context

ADR-0026 makes change detection a comparison of source keys: if the upstream
record has not changed, the adapter writes no event. That is right, and it is
what keeps a weekly cron from rewriting the whole corpus every Sunday.

It has a consequence nobody had stated. **An adapter mapping change only ever
applies to records harvested after it ships.** Improve `map()` to preserve a
field it used to discard, and every record already in the catalogue keeps the
old, poorer mapping for as long as its upstream sits still — which, for a
finished conference presentation from 2023, is forever. Re-running the harvest
does not help: the adapter fetches, computes the same key, and skips.

This surfaced twice at once, both from the same set of reported issues:

1. **[[adr-0040-vocabulary-is-defined-once-and-shown-at-two-levels]] needed
   Zenodo's resource subtype**, which the Zenodo adapter mapped to
   `resource_kind` and then threw away. Zenodo is the only source in the
   catalogue that publishes a type *and* a subtype, so it is the most
   informative vocabulary there is — and none of it was stored.
2. **DataCite does not carry access conditions for Zenodo deposits.** Checked
   live: DataCite's record for `10.5281/zenodo.21619015` has the CC-BY
   `rightsList` and no access term at all, while Zenodo's own API says
   `access_right: open`. The DataCite adapter refuses — correctly — to infer
   access from a licence, so 92 of the catalogue's 151 "Access unknown" records
   were openly-available Zenodo deposits that the community sweep had never
   seen, because they sit outside the nine configured communities.

## Decision

### 1. The adapter's mapping version is part of its change token

Each adapter may declare a `MAPPING_VERSION`, folded into the source key:

```
"<revision>@<version DOI>~m2"
```

Bump it when `map()` starts preserving something it did not preserve before (or,
since #86, when `harvest()` yields something different for a page it has read), and
the next run re-scrapes every record of that source **exactly once**, then
resumes ordinary change detection. Zenodo is at `2`: preserve
`metadata.resource_type` as `extra.zenodo_resource_type`.

This is the smallest possible answer. It costs one sweep per mapping change, it
needs no new state, it is visible in the event log, and it makes the cost of a
mapping change explicit at the point where somebody decides to make one.

### 2. Adapters are told where the event log is, and never assume

`Adapter.events_dir` is set by `run_adapter()` before `harvest()` runs. It is
`None` for a directly-constructed adapter — a `map()` unit test, a fixture
replay — and an adapter **must** treat `None` as "I have not been told what the
catalogue holds" and skip any backfill entirely, rather than reaching for the
default directory and reading the live repository from inside a test. That is
not hypothetical: the first implementation did exactly that, and four unit tests
started making network-shaped calls against real data.

### 3. Zenodo backfills the records another source found first

A second phase of `ZenodoAdapter.harvest()`, after the community sweep. It reads
the event log for identities whose DOI matches `10.5281/zenodo.<n>` and which no
Zenodo scrape has ever touched, and fetches each one. The numeric suffix of a
Zenodo DOI *is* the record id, so it costs one GET and no search. The queue
empties as it is worked and never re-fetches, because a scrape puts each
identity out of scope.

This closes issue #3 at its root — Zenodo states the access conditions, so the
catalogue goes and asks Zenodo — rather than by inferring open access from an
open licence. That inference was considered and rejected: `AvailabilityBadge`
is explicit that implying a download which is actually gated is the one thing a
catalogue must not get wrong, and a CC-BY licence on the metadata is not a
statement about the files. *(Relitigated 2026-12-15 (#55): the repository's
statement still comes first, but an open licence stated for the work is now
evidence of open access, and the record names it as the basis. See Status.)*
*(Amended 2026-12-15 (#65): "a repository that serves the work's files states
it open". The repository's statement is now read from its files where its own
record lists them, so Zenodo states access by its files as well as by
`access_right`, and arXiv is asked as Zenodo is. A repository that serves no
file states nothing. See Status.)*

**"Unknown" keeps its name.** It would have been easy to relabel it "Access not
stated" and sound more precise. This is a prototype, other gaps in the same area
are entirely plausible, and a word that sounds settled would hide them. The
definition in `vocabulary.yaml` says what it means and says the bucket should
keep shrinking. *(Relitigated 2026-12-15 (#55): the label is now "Not stated",
because #3 asked what "Access unknown" meant, and every record now says, beside
the label, what was looked at. The value is still `unknown`.)*

### 4. A backfill enriches the identity the catalogue already holds

`RawObservation.identity_override`. Zenodo's identity is the **concept** DOI
(`zen-02`), but DataCite indexes **version** DOIs, so the catalogue is usually
already listing the artifact under a version DOI. Re-keying the enrichment to the
concept would mint a *second* record for one artifact instead of enriching the
one that exists — verified on a sample: nine of twelve backfill candidates had a
concept DOI that differed from the identity held.

So the backfill carries the identity it read from the log, and `map()` honours
it. This is the same move `recheck_withdrawn()` already makes: the caller
supplies the identity it holds, because an adapter must not re-key a record it
was asked about. `map()` stays pure.

Collapsing a version DOI onto its concept is a **merge**, not a re-key, and
merges belong to the reconciler — [[adr-0042-the-concept-doi-is-the-record]].

## Consequences

**Good**

- A mapping fix can be shipped and actually take effect, which was not
  previously true.
- The cost is bounded and visible: one re-scrape per record per bump.
- 92 records moved from "Access unknown" to a stated status without a single
  inference; open access went from 177 records to 258.
- `events_dir` being explicit removed a whole class of test that quietly read
  the live repository.

**Costs**

- A bump re-writes an event for every record of that source, so the heartbeat
  commit after one is large. That is honest — the mapping really did change for
  all of them — but it is a diff somebody has to review.
- Forgetting to bump is silent: the improvement ships and reaches nothing. The
  only defence is that this ADR exists and the constant sits at the top of the
  adapter with a changelog comment.
- The backfill is Zenodo-only. The same gap may exist for other DOI registrars,
  and nothing here generalises it; a second one would be a second adapter
  method, deliberately, rather than a framework built for one case.
- The backfill shares `max_records` with the community sweep, so under the CI
  record cap it drains slowly. It drains, and it is idempotent, so this is a
  schedule question rather than a correctness one.
  *(Amended 2026-12-15: it did not drain. The cap counted records read, the
  community sweep spent all of it every week, and the backfill's budget was
  zero. The cap now counts records written (`max_changes`, since ADR-0044 `max_records`), the
  backfill reads its whole queue every run, and a bump's re-writes are spread
  over weekly runs at 50 per source, or written in one dispatch with a larger
  `max_changes`.)*

## Source

`harvest/access.py` (access, strongest evidence first, #55, and what displaces a
curator, #64); fixtures `x-40`, `x-42`;
`harvest/adapters/zenodo.py` (`MAPPING_VERSION`, `describes`);
`harvest/describe.py` (the describe step, since #53); `harvest/adapters/arxiv.py`
(arXiv's files, #65);
`harvest/adapters/base.py` (`Adapter.events_dir`); fixtures `zen-13`, `x-37`;
[GitHub issue #3](https://github.com/weid-ost/iea-wind-data-catalogue/issues).
