---
type: adr
id: ADR-0043
title: What belongs in the catalogue — attribution, or a citation link, recorded either way
status: accepted
date: 2026-09-08
deciders: [project author (OST)]
related: [adr-0020-aggregation-only, adr-0026-change-detection-by-source-key, adr-0027-withdrawn-records-are-retained, adr-0037-events-are-the-source-of-truth, adr-0040-vocabulary-is-defined-once-and-shown-at-two-levels, adr-0041-a-mapping-improvement-must-reach-the-existing-corpus, adr-0042-the-concept-doi-is-the-record, correct-a-record]
tags: [scope, inclusion, provenance, harvest]
---

# ADR-0043 — What belongs in the catalogue

## Status

> **Amended 2026-12-18 (#89): a Zenodo community's membership is stated
> both ways, or it attributes nothing.** On 17 December 2026 Zenodo, during an
> outage, answered two community listings (`ieawindtask56-oc7-wp22`,
> `coldclimatewind`) with records from all of Zenodo: `?communities=<slug>`
> drops the filter when the slug cannot be resolved, and still answers 200. The
> route was all a `direct` claim rested on, so 50 unrelated deposits (d-SEAMS,
> `10.5281/zenodo.3874291`, among them) were listed as Task 56 and Task 54
> work. A listing is now the community's word, and the record's
> `metadata.communities` is the record's: the adapter refuses a listing that
> states more records than `max_community_records`, or that serves a record
> not naming the community, and raises an alarm (ADR-0031 as amended); and a
> `community:` route that the record's own stated communities contradict is
> discounted as `contradicted` (`vocabulary.yaml`, `harvest.claims`), places
> the work in no Task, and is shown on the Not included page beside the
> generic and retired routes. On the committed corpus the 50 records left the
> listings. Fixtures `zen-15`, `zen-16`.

> **Amended 2026-12-15 (#17, #39): a citation places a work only when the
> other end is attributed.** §3 had a record `cites` when it cites "an
> identity the catalogue holds", and the catalogue holds what it does not
> list. So two records nothing attributes could each be listed because the
> other cites it. The live harvest of 15 December listed 32 such records,
> most of them a repository found only by `topic:wind-energy` paired with its
> own Zenodo deposit or paper, which the describe step fetched from its README
> badge (`kwwaleszczynski-del/res-asset-kpi` with `zenodo.23742958`, among
> them): the generic route that this ADR keeps out of the listings was letting
> them in by the back door. The owner's words are "cited by work which is in
> the catalogue, or cite things which are in the catalogue", and a record is
> in the catalogue by an attribution. So a citation edge counts only where its
> other end has a `direct` claim (`harvest.inclusion.placing_edges`), decided
> first and alone, one citation away, never by a chain. A record's claims show
> the same edges. On the committed corpus 2 records left the listings (that
> pair) and 14 direct records lost a citation claim to a record nothing
> attributes.

> **Amended 2026-12-15 (#66): a description that says where the work was done
> is a claim, and the completed Tasks are known.** §3 as amended by #59 read a
> Task only from a work's title, keywords and publisher, because a description
> names the Tasks whose results a work uses as often as the Task it came from.
> That left works whose description alone says so ("developed in the context of
> the IEA TCP Wind Task 53") with no Task. A description now counts where the
> words right before the Task's name say the work was done in or for it ("a
> contribution to", "as part of", "within", "in the framework of", "carried out
> in" and close variants); a bare mention ("uses the IEA Wind Task 37 reference
> turbine") still does not. The matcher reads Roman numerals ("Task XXIII"), and
> `groups.yaml` holds every completed Task iea-wind.org lists, so a claim for
> Task 14, 18, 23 or 24 is no longer dropped as unknown. On 15 December 2026, 57
> of 371 listed records have no Task, against 63 before. See §3.

> **Amended 2026-12-15 (#60, #10): the claims are shown, linked, under each
> Task, and every route is named in the reader's words.** §3's claims reached
> the page as one sentence and one "Check it" link. The record page's "Why
> it's here" now shows one chip per Task, each followed by the claims that
> support it as links to where each was made, worded so as not to repeat the
> chip beside them (OpenOA: "In its Zenodo community ↗", "On its publications
> page ↗"; the record keeps the full label, "In the Task 43 Zenodo
> community"), then the other grounds. The routes that do not count are not a
> reason the work is here, so they stand in Technical details (since
> 2026-12-16, ADR-0028 as amended: they are not on the record page, whose
> "Catalogue entry" names the routes that count, and the Not included page
> names every route that found an unlisted record). A claim no
> longer names a route by its code or query string ("Found by the DataCite
> search creators.affiliation.name:…"): `sources.yaml` gives each query and
> retired route a `route_labels` entry ("Its DataCite record names IEA
> Wind"), a test holds every query to having one, and the iea-wind.org
> library, Zenodo keyword and describe routes have labels of their own. A citation of a record with no DOI names it ("Cited by
> the GitHub repository o/r").
>
> **Amended 2026-12-15 (#53): `describe:doi` is a generic route, and a README
> badge is a citation.** The describe step asks each DOI's authority about every
> DOI the catalogue holds and records `describe:doi`, which `sources.yaml`
> declares generic (the list is a union across sources): being asked about says
> nothing about why a work is IEA Wind's. A GitHub repository's record now
> `Cites` the DOI its README badge names instead of taking it as its own
> identity, so the deposit is in scope by the citation limb (§2) when the
> repository is, and is otherwise kept but not listed.
>
> **Amended 2026-12-15 (#59): the grounds are recorded as claims, and a Task
> named in the work's own metadata is one.** §3 recorded the grounds as one
> sentence that named routes by their codes ("Found through
> community:iea_wind_task_43, which is an IEA Wind attribution") and named no
> Task's evidence at all, so OpenOA's Task 43 chip could not say why it was there
> (#10). Each record now carries a `claims` extra: one entry per route, per Task
> its own title, keywords or publisher names, per annotation and per citation,
> each with a label in the reader's words, a link to check it, the Task it
> supports and its provenance (`api` stated, `pattern` matched, `curator`).
> `inclusion_evidence` is rendered from the claims that count towards the basis,
> `inclusion_basis` keeps its meaning, and `iea_task` is the Tasks the claims
> support, so every Task on a record has evidence. The Task-name matching that
> DataCite, Crossref and OSTI each did their own way, and that a reconciler
> pass promoted into the log, is one matcher run at materialise time for every
> source. On 15 December 2026 it gave 10 listed records a Task their own
> metadata named, and listed an eleventh for the Task 47 its subjects name; 60
> of 360 listed records have no Task, against 70 of 359. See §3.

> **Amended 2026-12-15 (#28): a route can be retired, per source, and a query
> route must be a filter.** Reading every listing to its end showed that three
> query routes were not filters. OSTI's `"IEA Wind"` and `"IEA Wind Task"` were
> full-text searches, matching 775 and 409 reports, most of which only mention
> IEA Wind somewhere in their text. Crossref's Wind Energy Science query ranked
> the whole journal, 1,054 articles, and of the 23 listed records it alone had
> reached, 2 named IEA Wind. OSTI now runs one search of the metadata fields
> (108 records, 96 naming IEA Wind in their title, description or subjects),
> and Crossref keeps only works whose title names IEA Wind.
>
> Since routes stay in the log, `sources.yaml` lists the routes a source no
> longer runs under `retired_routes`, and §2 gains a rule: a route retired by
> every source that reported it is not an attribution. DataCite's
> `"IEA Wind Task"` is a metadata search and still counts. A record whose only
> routes are retired is kept with its page (§5), is listed again if a citation
> qualifies it (§3), and its evidence names the retired route. Fixture `x-29`;
> the companion change to change detection is ADR-0026 as amended.

**Accepted, then amended (above).**

## Context

The catalogue casts a wide net on purpose (ADR-0020: it asks nothing of anyone,
so it has to go and look). One of the ways it looks for software is a GitHub
topic search, and `wind-energy` is a label anyone can apply to anything. The
result, visible in the live catalogue:

- `api-evangelist/sunedison`, `…/makani`, `…/radia` and six more — a
  third-party directory of company API surfaces;
- `DiogoRibeiro7/nuclear_vs_wind_solar_cleanliness`;
- `dofliu/windFarm-Go`, an educational offshore-O&M video game;
- `Bruno-Mascarenhas/site-labmim`, a laboratory's website build.

None has an IEA Wind Task attribution, a DOI, or any connection to the
programme. They are in an IEA Wind catalogue because they carry a topic.

Asked what the rule should be, the project owner stated it:

> "Things that belong in the catalogue must either be **directly attributed to
> IEA Wind** (ie be tagged, or published in our communities or websites in some
> way), or **cited by work which is in the catalogue**, or **cite things which
> are in the catalogue**. And ideally we should record which of those is the
> case."

Testing that against the corpus exposed the real problem. Sixty-two listed
records had no recoverable IEA Wind signal — but many plainly belonged: OSTI's
"OC7 Project Phase II: Code Comparison and Experimental Validation" is Task 56;
"An international benchmark for wind plant wakes" is Task 31 Wakebench; a dozen
Wind Energy Science papers characterise the IEA 15 MW reference turbine.

They matched OSTI's `"IEA Wind"` free-text query, or Crossref's
`query.bibliographic: "IEA Wind"`, against text the adapters never stored.
**The catalogue knew exactly why it fetched each record and threw the reason
away.** Text-matching the stored metadata cannot recover it, and guessing would
be worse than the topic sweep it is meant to fix.

## Decision

### 1. Every scrape records the route that found it

`discovered_via` on the observation, the mapped observation and the event:
`community:iea_wind_task_43`, `org:IEAWindSystems`, `topic:wind-energy`,
`query:iea-wind-task-by-title`, `task-page:task-43`, `backfill:doi`. All seven
adapters set it, and `resolve()` unions it across every scrape of an identity.

It reaches the existing corpus through the mechanism ADR-0041 established: each
adapter's `MAPPING_VERSION` moves, so every record is re-scraped exactly once.
`harvest.adapters.base.stamp()` is the one spelling of that, so a reader can
tell at a glance which adapters version their mapping — all of them.

### 2. `sources.yaml` says which routes are *not* an attribution

Default: a route **is** an IEA Wind attribution. A route exists because somebody
put it in the register deliberately, and almost all of them are attributions by
construction — an IEA Wind community, an IEA Wind organisation, a Task page, a
query naming IEA Wind.

The exceptions are listed per source under `generic_routes`. Today there is one:

```yaml
generic_routes:
  - "topic:wind-energy"
```

`topic:iea-wind` and `topic:iea-task-43` stay attributions: applying one of
those topics is a claim about the work, made by whoever published it.

Putting the judgement in the register rather than in code means a human can see
it, argue with it, and change it without a commit to `harvest/`.

A route a source stops running is listed under that source's `retired_routes`
(amended above): the log keeps it, and it stops counting. A query route is an
attribution only if the query is a filter, so a search of full text, or a
ranking, is retired rather than kept.

### 3. Three limbs, decided at materialise time, recorded per record

`harvest/inclusion.py` writes two extras on every record:

| `inclusion_basis` | Meaning |
|---|---|
| `direct` | an attributing discovery route, or an IEA Wind Task attribution |
| `cites` | it cites an identity the catalogue holds directly (amended, see Status) |
| `cited-by` | an identity the catalogue holds directly cites it |
| `unassessed` | no route was ever recorded, so nothing is established either way. **Must be zero**; see §5 |
| `none` | out of scope |

…and `inclusion_evidence`, one sentence naming the *specific* grounds
("In the Task 43 Zenodo community; on the Task 43 publications page", "Cites
10.5281/zenodo.…, which the catalogue holds"). That is the "record which of
those is the case" half of the request, and it is rendered on the record page
for every record, not only the excluded ones. **A catalogue that can say why it
holds something is a different proposition from one that cannot.**

**The grounds are claims (amended, #59).** The sentence is rendered from a
third extra, `claims`, which `harvest/claims.py` derives at materialise time
from what the log already holds. Each claim is `{label, url, task?, provenance,
basis}`: a label in the reader's words ("In the Task 43 Zenodo community", "Its
keywords name Task 43"), a link a reader can open (the community, the Task page,
the record at its registry), the Task it supports, how it is known (`api` when a
source stated it, `pattern` when the catalogue matched it in the work's own
metadata, `curator`), and the limb it counts towards (`none` for a generic or
retired route). There is one claim per route, judged per source; one per Task
the work's own title, keywords or publisher names, whichever source described
it, read by one matcher and checked against `groups.yaml`; one for a Task a
source stated with no route to explain it; one per annotation that adds a Task;
and one per citation. `direct` now reads "an attributing route, or a claim for
an IEA Wind Task". `iea_task` and the groups are the Tasks with a claim, so a
Task chip can always show its evidence. A Task named in a description is a
claim only where the description says the work was done in or for it ("a
contribution to", "as part of", "within", "in the framework of" IEA Wind Task
N, amended by #66): descriptions name the Tasks whose results a work uses as
often as the Task it came from, so a bare mention is not one.

Citation edges come from Crossref reference lists — `reference` is now in
`SELECT_FIELDS`, having been deliberately excluded as bulky and useless right up
until the catalogue acquired a rule that needs it — and from
`related_identifiers` relations. Only the DOIs are kept from each reference
entry. Every stated edge fills **both** directions: if A's reference list names
B then A `cites` B and B is `cited-by` A, which matters because Crossref
publishes reference lists but not citing-work lists.

This is necessarily a **catalogue-wide** derivation: "does this cite something in
the catalogue" is not a fact about one record. `materialize_all` therefore
resolves every identity first, builds the citation index, and only then shapes
packages.

### 4. A lost route is recovered, not guessed at

`unassessed` is a gap in the harvest, not a property of the corpus, and it is
not allowed to persist. OSTI's queries return a **rolling window**, so a record
harvested before routes existed may never appear in a listing again — and two
did not. Their stored metadata mentions IEA Wind nowhere, so no amount of
text-matching could have recovered why they were here.

So the adapter goes back and asks. `?q=<query>&osti_id=<id>` scopes a search to
one record, and the filter is genuinely applied: a nonsense query returns
nothing where a real one returns the record. That makes it **evidence** — OSTI's
own index saying whether it associates the record with "IEA Wind" — rather than
an inference from what we happened to store. Both records came back matching,
and both are `direct` on that basis.

A record matching none of the configured queries is recorded as
`query:no-match`, which `sources.yaml` lists as a generic route: we asked, and
the answer was no. That is an assessment on evidence, and a different thing from
never having looked.

The tally is in `data/state/last-run.json` under `inclusion`, and a test asserts
the shipped catalogue holds no `unassessed` record. If one appears, the answer is
to run the harvest — the adapters backfill routes — not to accept the state.

### 5. Out of scope is not deleted

An out-of-scope record keeps its page, its URL and its citation, and is excluded
from the listings, the sitemap and the DCAT catalogue — exactly the treatment a
merged-away duplicate gets (ADR-0042), and for the same reason (ADR-0027).

The decision is **re-made from scratch on every materialise**. A repository that
only ever matched a topic search, and is later cited by a Task report, walks
back into the listings with no intervention. That reversibility is what makes an
automatic rule acceptable: nothing is destroyed, and nothing needs a human to
undo.

## Consequences

**Good**

- The question "why is this in an IEA Wind catalogue?" has an answer on every
  record, in a sentence, that a reader can check.
- The topic sweep can stay wide. Its output is now filtered on evidence rather
  than curated by hand, which is the only version of this that survives contact
  with a weekly cron and no maintainer.
- Recording the route fixed a second problem for free: records that matched a
  free-text `"IEA Wind"` query against text we never stored are now provably in
  scope rather than unexplainable.
- The rule is stated on the About page in the owner's own words, so the
  catalogue is answerable to the sentence rather than to our paraphrase of it.

**Costs**

- A full re-harvest, once, to land the routes on the existing corpus. Every
  adapter's mapping version moved at the same time, so the heartbeat commit that
  follows rewrites an event for nearly every record.
- Records harvested before this ADR have no route in their log. They fall back
  to their Task attribution, and where they have none they are `unassessed` —
  **listed, and marked** — rather than excluded, because the rule is meant to
  act on evidence of non-attribution and not on the absence of evidence. The
  re-harvest that ships with this ADR, plus the OSTI route backfill above,
  settles every one of them: the catalogue holds no `unassessed` record and a
  test keeps it that way.
- Citation coverage is only as good as Crossref's reference lists. DataCite
  deposits rarely state citations, OSTI states none, and GitHub has no notion of
  one. A conference presentation on Zenodo that cites a Task report will not be
  rescued by limb 2 or 3 unless somebody deposits the reference list — so limb 1
  is doing nearly all the work, and that is worth knowing.
- The rule can exclude something that belongs. That is what
  `data/annotations/` is for (ADR-0038): a curator can attribute a Task by hand,
  which makes it `direct` on the next materialise. The reverse — a record that
  should be excluded but is not — is the quieter risk, and only shows up by
  reading the listings.
- `topic:wind-energy` now costs API calls for records that will not be listed.
  If it never produces an in-scope record, the honest next step is to delete the
  topic from `sources.yaml` rather than keep paying for it.

## Source

`harvest/inclusion.py`; `harvest/models.py` (`discovered_via`);
`sources.yaml` (`generic_routes`); `harvest/adapters/osti.py`
(`confirm_routes`); `site/src/components/OutOfScopeBanner.astro`;
the About page's "What belongs in this catalogue"; fixtures `x-13`, `x-14`.
