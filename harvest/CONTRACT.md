# harvest/CONTRACT.md

**The interface document.** If you are building an adapter, the Tier-3
extraction layer, the reconciler or the Astro site, this file plus the ADRs in
`docs/adrs/` is everything you need. You will not be able to ask
anyone a question, so where this document is ambiguous, the code it describes
is authoritative — and if you find an ambiguity, fix it here in the same PR.

Everything described here exists and is tested. `uv run pytest` is green
before you start.

---

## 0. Ten-second orientation

```
sources.yaml ──► Adapter.harvest()  ──►  RawObservation
                        │
                 Adapter.map()      ──►  MappedObservation (identity + source.* + provenance)
                        │
                 run_adapter()      ──►  data/events/<slug>.jsonl        ← SOURCE OF TRUTH
                        │                (append-only, append-on-change)
                 resolve() / replay()
                        │
                 materialize_all()  ──►  data/records/<slug>.json        ← DERIVED, regenerable
                        │                (CKAN package dicts, byte-stable)
                 validate_records() ──►  the CKAN-compat gate
                        │
                 reconcile()        ──►  each Task table's coverage (§9b)
                        │
                 save_fetch_states() ─►  data/state/fetch-state.json     ← only beside its events
                        │
                 RunReport.write()  ──►  data/state/last-run.json        ← WRITTEN EVERY RUN
                        │
                     Astro          ──►  the site
```

Six rules that override anything you might otherwise reason your way into:

1. **`data/events/` is the truth; `data/records/` is derived.** Delete `data/records/` and
   `make materialize` rebuilds it byte-for-byte.
2. **Source metadata is never edited, only annotated** (ADR-0038).
3. **Unchanged source key ⇒ no event at all** (ADR-0026).
4. **No identifier a model produced is ever accepted unresolved.**
5. **Nothing fails the run.** Not an unreachable source, not a missing LLM,
   not a schema change upstream. It degrades and reports.
6. **Read everything; cap only what is written.** Every source is read in
   full every run, and the cap counts records written, never records read. A
   page that answers 304 is read from what was kept with it (§2).

---

## 1. The cap on writes

`harvest.DEFAULT_MAX_CHANGES == 50`, one value for every source: the most new
or changed records one source may **write** in one run. It is the default of
`harvest run --max-changes N`; CI passes the workflow's `max_changes` input
straight through.

`Adapter.harvest()` takes no cap. It yields **everything** its configured
routes list, unchanged records included, and never stops early to save a
budget. A listing is read to its **last page** (#28; GitHub's since #44): a
short page, the total the source states (`hits.total`, `meta.totalPages`,
GitHub's `total_count`) or a page whose records the listing already returned
ends it, the last so that a server ignoring the page number cannot loop the
run. A failed later page keeps the pages already read, and the source is
reported as read in part (§2, Failing).
Crossref is the exception that proves the rule: `query.title` ranks every work
Crossref holds rather than filtering them, so a query is read down its ranking
until a page holds no title naming its phrase (`title_names`), and keeps only
the works whose title names it (fixture `x-32`). `run_adapter` reads all of it, skips the unchanged (ADR-0026), writes
the first `max_changes` changed records, and counts the rest as `deferred`: in
the source's entry in `last-run.json`, and in a `changes_deferred` notice.
An unchanged record never counts against the cap, so the records one run writes
are unchanged for the next, which therefore starts on what was deferred.
Nothing has to remember where a run stopped (fixture `x-26`). A source that
deferred anything keeps its last committed conditional-GET state, so the pages
it deferred from are read in full next run, never answered 304 (§2, "A page
that answers 304").

A cap on reads does not work, and this one was one until December 2026: it was
spent before change detection, so the same first rows of every listing used it
up every week and nothing past them was read again (iea-wind.org stopped at
Task 49; Zenodo at its second community).

Override it per run, to write a backlog or a `MAPPING_VERSION` bump in one go:

```sh
uv run python -m harvest run --max-changes 500     # one run
make harvest MAX_CHANGES=500                       # same thing
```

There is no per-source cap in `sources.yaml`; do not add one.

### Reading GitHub within its limits (fixtures `gh-12`, `gh-13`, `gh-15`)

GitHub is the one source whose limits a full read comes near. Measured live and
read-only on 15 December 2026, its routes listed 403 repositories: 375 for
`topic:wind-energy` (four pages), 29 in the four orgs that answer and 2 for
`topic:iea-wind`, less 3 listed twice. (`org:IEA-Task-43` answered 404: the
org was renamed `iea-wind-digitalisation`, which #31 reads instead.) A listing
returns whole repository objects, so a repository cost two
requests of its own, its README and its latest release (four before #30), and
one the listing excludes (fork, template, under `min_content_bytes`) costs
none. A full read was **802 requests**: 11 listing pages, 395 READMEs (7 none),
395 latest releases (300 none) and `robots.txt`. **795** of them count against
the hour: the search has its own allowance of 30 a minute, and `robots.txt` is
not the API.

#31 added five Task orgs and the renamed Task 66 org. On 15 December 2026 the
routes then listed **425** repositories, and a read from a laptop spent its
300 s on 742 requests (0.40 s each) and stopped after 374 of them, the
attributed ones all read. A full read was then about **850** requests.

**Since #67 a repository asks conditionally** (fixture `gh-15`; §2, "A page
that answers 304"): its README, and its one-item release list rather than
`/releases/latest`, each with the `ETag` the last committed run kept. GitHub
does not charge a `304` to an authenticated request, so an unchanged
repository costs nothing against the hour. Measured live on 15 December 2026,
two full reads in a row from a laptop, 412 repositories read each time:

| Read | Counted requests (`X-RateLimit-Remaining`) | Requests in all | Time | Events written |
|---|---|---|---|---|
| First, with no fetch state (after a change to the adapter's code, §2) | **934** (4,989 → 4,055): 10 listing pages, 412 READMEs (11 none), 412 release lists, 100 latest releases (3 none: pre-releases only) | 941, none a 304 | 344 s | 412 (the trunk's GitHub events were all keyed before #30) |
| Second, straight after | **22**: 10 listing pages, 11 READMEs that are not there (a `404` has no validator) and one README whose badge did not resolve | 841, 812 of them `304`s | 267 s | 1: `rvanguita/wind-farm` had been given an MIT licence in between, a change the listing showed while its README and releases answered 304 |

Counted requests are the first read's `X-RateLimit-Remaining` before and
after, and for the second the requests that did not answer 304 (the hour
reset during it). A 304 still takes its turn, so a read saves requests, not
time.

| Limit | Allows | A full read |
|---|---|---|
| The Actions `GITHUB_TOKEN`'s hour, shared with the deploy job | 1,000 requests; the harvest stops with `rate_limit_reserve` (100) left | a few dozen counted requests when the fetch state holds; about **935** when it does not, which passes the 900 the reserve leaves: that run stops cleanly about 35 short, keeps the validators of what it read, and the next run, those answering 304, finishes the rest |
| The host's time per run (`x-28`) | 480 s of request time, `sources.yaml -> hosts -> api.github.com` (300 s before #31) | 336 s of request time from a laptop with no fetch state, 264 s with it; about 250 s in Actions before #67 (0.29 s a request, run 49530871125) |

So one scheduled run reads every repository the routes list, unless the
fetch state was just discarded. When a limit runs
out all the same (the topic outgrows the hour, the fetch state was
discarded, another run spent it, GitHub
refuses with a secondary rate limit, a slow connection spends the time), the
read **stops cleanly**: it keeps what it read, stays reachable, and lists in
`unread` why it stopped, so the source is read in part (§2, Failing), as it is
when a configured org answers 404. A `source_read_incomplete` notice says the
same for the curator, with how many of the listed repositories it read. The
next run starts with what this one did not reach:
attributed repositories first, every run, then `topic:wind-energy`'s in
repository-id order from alternating ends, week by week. A repository updated
while the search is being paged can move onto a page already read; the next
run reads it.

---

## 2. The adapter interface

```python
from typing import Iterable
from harvest.adapters.base import Adapter, register, payload_hash
from harvest.models import MappedObservation, RawObservation, SourceNamespace, FieldProvenance

@register                                   # ← adds it to the registry
class ZenodoAdapter(Adapter):
    source_name = "zenodo"                  # ← == module name == sources.yaml key
    tier = 1                                # 1 API · 2 structured-ish · 3 HTML+LLM
    source_key_semantics = "InvenioRDM record revision id + version DOI"

    def harvest(self) -> Iterable[RawObservation]: ...
    def map(self, raw: RawObservation) -> MappedObservation: ...
```

You get `self.config` (a `SourceConfig` built from that source's
`sources.yaml` entry) and `self.client` (whatever the caller injected, or
`None`). You may open your own client in `harvest()`; implement `close()` if
you do — `run_adapter` always calls it, including on failure.

### `harvest()` — talk to the source

Yields `RawObservation`s. **Verbatim.** No cleaning, no interpretation, no
mapping. What you yield here is what `data/fixtures/<source>/raw/<id>.json` holds.
Yield everything the configured routes list, every run (§1). The one
exception is a body a 304 stood in for: what the memo kept of it takes its
place, and `map()` must make the same record of either (GitHub's README and
release, fixture `gh-15`).

```python
class RawObservation(BaseModel):
    source_system: str      # == self.source_name
    source_id: str          # the upstream's own id, as a string
    source_key: str         # the change token — see §3
    fetched_at: str         # ISO 8601 UTC, defaults to now
    url: str | None         # landing page, if cheap to know
    payload: dict           # the upstream response, VERBATIM
```

Network etiquette is not yours to reinvent — use `harvest.http`:

```python
from harvest.http import HarvestClient        # robots-aware, throttled, conditional GET
with HarvestClient() as client:
    result = client.get("https://zenodo.org/api/communities/iea_wind_task_43/records")
    if not result.ok:
        raise SourceUnreachable(result.error or f"HTTP {result.status_code}")
```

`HarvestClient` sends the project User-Agent (`harvest.USER_AGENT`, which
names the repository and the shared contact mailbox `harvest.CONTACT_EMAIL`),
honours `robots.txt` per host, throttles to 5 req/s, asks conditionally only
for a URL its source kept in the last committed run (below), and **never
raises** on a transport error — it returns a `FetchResult` with `error` set.

An API whose rate limit is per harvester rather than per source is named in
`sources.yaml -> hosts` (fixture `x-27`). Every client `harvest.http.build_client()`
makes, `HarvestClient`'s included, sends its requests through one process-wide
pacer: a request to a named host waits its turn whichever source sends it, and
a 429 is waited out and retried at most twice, within 60 s of waiting per host
per run. A 429 that survives the retries still reaches you — check
`status_code` before reading a body, because a refusal is not JSON.
`data/state/last-run.json -> hosts` reports each named host's requests,
refusals, retries and give-ups, and the limit it advertised. Two are paced:
`api.crossref.org` at one request a second, and `export.arxiv.org` at one
every 3 s, as arXiv's API terms ask. Crossref's answers name the pool that
served each request and its limit (`x-api-pool`, `x-rate-limit-*`); on 15
December 2026 they named its public pool as well as the polite one, at 1
request a second for lists and searches, and at one request every 0.5 s it
refused about 8% of the harvest's requests. One a second keeps every limit it
advertised.

Every host, named or not, also has a time budget per run: 300 s of request
time, unless its `sources.yaml -> hosts` entry sets `max_seconds_per_run`
(fixture `x-28`). A host that has spent its budget is not asked again in that
run. The request raises `harvest.http.HostBudgetSpent`, a transport error, so
`HarvestClient.get` returns a failed `FetchResult` exactly as it does for a
timeout, and your adapter must already degrade on that. It is what stops one
slow or silent host from holding the job past its time limit, which costs the
whole run.

The harvest job has 50 minutes (`timeout-minutes` in
`.github/workflows/catalogue.yml`). The budgets of the hosts the harvest asks
add up to 30 minutes of request time (`api.github.com` 480 s, `www.osti.gov`
and `export.arxiv.org` 60 s each, DataCite, Crossref, Zenodo and iea-wind.org
300 s each), and pacing and throttle sleeps are charged to none of them: a
cold read on 15 December 2026 spent 233 s outside its request time, with
Crossref paced at one request every 0.5 s (at one a second, its 245 requests
can wait up to 2 minutes longer), and 429 waits can add 60 s on each host
`sources.yaml -> hosts` names. So the run also has a deadline: 40
minutes of wall-clock time from the moment the pacer is configured
(`harvest.http.MAX_SECONDS_PER_RUN`, H8). Past it every host counts as spent:
`PACER.spent(url)` is true and every request raises `HostBudgetSpent`, so each
source still to run stops cleanly and is read in part, and the job has at
least 8 minutes left to materialise, pass the gate and commit. That cold read
took 13 minutes from a laptop, the next one 10. The host's entry in
`last-run.json -> hosts` counts those requests in `skipped_after_run_deadline`,
and the `host_time_budget_spent` notice says the run reached its deadline. A
test holds the deadline to the workflow's `timeout-minutes`.

#### A page that answers 304 (#29)

`data/state/fetch-state.json` carries conditional-GET validators from one run
to the next, per source, so an unchanged page costs a 304 and no body. A 304
has no body, so a call site may only be sent one if it kept what it needs to act
on it; each rule below closes a way to lose records without a trace (fixture
`x-34`).

1. **Only a URL a call site kept is asked conditionally.** Pass
   `fetch_state=self.fetch_state` to your `HarvestClient`. Once everything a
   response yielded has been dealt with (after the last `yield` from its page),
   call `self.fetch_state.keep(result, memo)`: the response's `ETag`, else its
   `Last-Modified`, is kept with `memo`, whatever you need to act on a 304 for
   that URL. Next run, a 304 comes back as `FetchResult(status_code=304,
   memo=…)`. A URL nobody kept is asked in full, and a 304 to a request that
   was not conditional is a failed fetch.
2. **A 304 is served, not skipped.** The page still lists what it listed. Count
   each record the memo says it yielded, and this run has not yet met, in
   `self.fetch_state.not_modified` (`run_adapter` adds them to `seen` and
   `skipped_unchanged`), and do whatever else the body would have made you do:
   add its records to your dedupe set, decide whether another page follows. If
   the memo cannot stand in for the body, call `get(url, conditional=False)`
   and read the page in full: when it is missing or malformed, and when it
   records leaving a record to an earlier query that this run has not seen,
   because the page would now yield that record under a route not yet recorded
   for it (`x-30`).
3. **Validators are kept only beside the events they stand for.** `run_adapter`
   replaces a source's entry with what the run kept only if the run wrote every
   change it found (`SourceResult.wrote_everything`: enabled, implemented,
   reachable, no error, nothing deferred) and was not a dry run. Otherwise the
   last committed entry stays: its older validators answer 304 only for pages
   unchanged since a run that wrote everything on them, so each page whose
   change is still unwritten (deferred by the cap, §1, or lost to an error) is
   read in full. The CLI writes the file only after a run that passed the CKAN
   gate, with `harvest.events.fingerprint(data/events)`, and ignores it beside
   any other event log: events put back, deleted or edited since cost a full
   read, never a record. The workflow puts the file back with the events when
   the Harvest step fails (#48).
4. **A change to how pages are read discards it.** A page that answers 304
   yields nothing, so a change to what `harvest()` yields for a page (a route,
   a DOI's spelling) or to what `map()` makes of it (a `MAPPING_VERSION` bump,
   §3) would reach only the pages that moved. Each entry records a hash of
   the adapter's own module and every `harvest/` module it imports,
   transitively (read statically with `ast`, an import inside a function
   included, `harvest.adapters.base.imported_modules`), and of the source's
   `sources.yaml` entry; if either differs, the source reads every page in
   full. Nobody has to remember to. The materialiser and what only it imports
   (claims, inclusion, the record's derivations) are not followed: what they
   derive is derived again at every materialise (ADR-0040), and a change to
   them that discarded GitHub's validators would cost a cold read of about
   935 requests, more than the Actions token's hour leaves.
5. **A 304 is still a request.** It is paced and charged to its host's time
   budget like any other (`x-28`); `last-run.json -> hosts.<host>.not_modified`
   counts them, and `sources.<name>.not_modified` the records they served.

Keep a memo to what a 304 needs, because the file is committed every week.

| Call site | Validators upstream sends (checked 15 December 2026) | Conditional? |
|---|---|---|
| DataCite listing pages | a weak `ETag`, honoured, but only on an uncompressed page: a gzipped one has none | **yes**, asked with `Accept-Encoding: identity` (a changed page of 100 is 383 KB rather than 56 KB; an unchanged one is a 304 with no body). The memo lists the DOIs the page yielded, those it left to an earlier query or row, and those it withheld as not findable, and whether it was the last page. Sorted `name` (DOI order) so the same request returns the same page: sorted `-updated`, tied records swapped places and three identical requests had three ETags |
| Zenodo listings and records | none on listings, compressed or not; a record's `ETag` is never answered with 304 | no |
| Crossref, OSTI, iea-wind.org pages | none, compressed or not | no |
| DOI resolution (`harvest.doi`) | DataCite's `ETag` | **never**: the resolver reads a 304 as "did not resolve", so it keeps nothing |
| GitHub READMEs and release lists | a strong `ETag` on every 200, and a 304 costs an authenticated request no rate limit; a 404 has no validator | **yes** (#67). The README's memo is its blob SHA, whether it has text and what its badge resolved to (none is kept for a badge that did not resolve, so it is tried again, and the resolved DOI is in the source key, so what the retry finds reaches the record; when no registry answers at all, the DOI the last scrape cited stands, H1); the release list's (`/releases?per_page=1`, asked instead of `/releases/latest`, which answers a repository with no release with a 404) is the newest release on it and the latest release's tag, date and page. A repository whose README and release list both answer 304 is built from the memos, and served (`not_modified`) only if its key has not moved and its routes are recorded; otherwise it is yielded. Fixture `gh-15` |
| GitHub listings, `/releases/latest`, a repository named by path | as above | no: a listing's repository objects move with every push, and `/releases/latest` is asked only when the release list moved |

**Metadata and links only. The catalogue never mirrors a file.** If you are
writing bytes from a resource URL to disk, stop.

### `map(raw)` — interpret one payload

**Pure.** No network, no clock, no filesystem, no globals. This is what the
fixture tests call, and purity is the only reason they run offline. If you
need "now", it is already on `raw.fetched_at`.

```python
def map(self, raw: RawObservation) -> MappedObservation:
    metadata = raw.payload["metadata"]
    return MappedObservation(
        identity_key=identity_key(doi=raw.payload["conceptdoi"]),
        source_system="zenodo",
        source_id=raw.source_id,
        source_key=raw.source_key,
        source=SourceNamespace(
            title=metadata["title"],
            notes=sanitize_html(metadata.get("description")),
            doi=normalise_doi(raw.payload["conceptdoi"]),
            url=raw.payload["links"]["self_html"],
            source_urls=[raw.payload["links"]["self_html"]],
            license_raw=(metadata.get("license") or {}).get("id"),
            license_id=map_license((metadata.get("license") or {}).get("id"))[0],
            ...
        ),
        provenance={
            "title": FieldProvenance(extraction_method="api"),
            "license_id": FieldProvenance(extraction_method="pattern"),
        },
    )
```

### What `map()` must *not* do

* Write an event. `run_adapter` does that, once, for everyone.
* Check whether something changed. `run_adapter` does that too.
* Resolve a DOI over the network. Purity. Resolve in `harvest()`, or hand
  candidates to the reconciler.
* Invent a value the source did not state. An absent licence is
  `notspecified`, and the record carries no `license_mapped`; one the register
  does not recognise is `notspecified` + `license_mapped: false`. Never a guess.
* Match Task names in free text. A Task a title, keyword or publisher names
  is read at materialise time, for every source alike (§7, "Claims"). Nor
  freeze into the block which Task `sources.yaml` says a route stands for: an
  org's or a community's Task is read from the register at materialise time
  (H4), so editing it needs no re-harvest. Zenodo records the communities it
  states (`extra.zenodo_communities`), GitHub the route that found the
  repository, and neither states `iea_task`. Only iea-wind.org's Task page,
  which names its Task itself, states `iea_task`.

### Failing

```python
from harvest.adapters.base import SourceUnreachable
raise SourceUnreachable("listing endpoint requires a token (Spike 4)")
```

`run_adapter` catches `SourceUnreachable` (→ `reachable: false`),
`NotImplementedError` (→ `implemented: false`) and **every other exception**
(→ `reachable: false` with the exception text), records it in the
`SourceResult`, and lets the other six sources finish. An exception escaping
`run_adapter` is a bug in `run_adapter`, not in your adapter — but a `map()`
that throws on one record only loses that record, not the source.

Raise `SourceUnreachable` only when nothing could be read. A page, query or
community that fails while the source otherwise answers is not a reason to
stop: append a line saying which and why to `self.unread` (`"query:x page 3:
HTTP 503"`) and go on to the next. `run_adapter` empties `unread` before the
run and reports it after as `SourceResult.unread`, adding a line for every
request a host's spent time budget stopped while the source was read (x-28).
A source that lists anything there was **read in part** (#40):

| `sources.<name>.read` in `last-run.json` | when |
|---|---|
| `read-in-full` | reachable, and nothing in `unread` |
| `read-in-part` | reachable, with something in `unread` |
| `not-read` | `SourceUnreachable`, any other exception, or not implemented |
| `null` | disabled in `sources.yaml`, so not asked |

Each value is a term in `vocabulary.yaml`, because the site names it.
`last_read` (`{source: ISO time}`) is when a run last read each source, in full
or in part. It carries forward from the report it replaces, so a source that
cannot be read keeps its date and the site says how long it has gone unread. A
run that does not end `ok` moves no date, because the workflow keeps none of its
events, and nor does `--dry-run`, which appends none. A source no run has read
is absent from it. `run_url` is the GitHub Actions run that wrote the report,
from the environment GitHub sets (`null` locally).

A link followed from a page is content, not a route: one that fails is a
`page_unreachable` notice (iea-wind.org's link rot), not an `unread` line.

**An answer the adapter refuses to believe is an alarm** (#89). A source that
answers, but answers something implausible, is neither unreachable nor merely
read in part: a human has to look. The case today is a Zenodo community listing
that states more records than `sources.yaml -> zenodo.max_community_records`,
or serves a record whose own `metadata.communities` does not name the
community (fixtures `zen-15`, `zen-16`): on 17 December 2026 two listings served
records from all of Zenodo. Use nothing from what you refuse; add a line to
`self.unread`, so the source is read in part; and append to `self.alarms` a
dict with `type`, `source`, `detail` (what was seen, and why it was refused)
and `action` (what a human should do, including when the fix is to raise a
threshold). `run_adapter` empties `alarms` before the run; the CLI collects them
into `last-run.json -> alarms` and `harvest run` exits 3. The workflow commits
and deploys that run like any other, because what was refused is not in it,
and then fails its `alarm` job (ADR-0031 as amended). An unreachable source is
never an alarm.

### Registering

1. Create `harvest/adapters/<name>.py` — the file name is the source name.
2. Decorate the class with `@register`.
3. Ensure `<name>` is a key under `sources:` in `sources.yaml`.

That is all. `load_adapters()` imports `harvest.adapters.<name>` for every key
in `sources.yaml`; `get_adapter(name)` returns the class. A module that fails
to import is logged and skipped, so a broken adapter cannot take down the run.

---

## 3. The source key (ADR-0026)

One record-level change token per source, whose semantics the adapter owns.
`run_adapter` compares it to the last `scraped` event **for that same source
system** and, if unchanged, **skips the record and writes no event** — unless
the record arrived through a route the same source has never recorded for it.
Why a record was found is part of what the log records (ADR-0043), and the
source key cannot see it, so a new route writes an event of its own, with the
unchanged key (amends ADR-0026; fixture `x-30`). Without it, retiring a query
would take the grounds away from every record it once reached, however many
current routes find them now.

| Source | Key | Note |
|---|---|---|
| `zenodo` | `"<revision>@<version DOI>~m<MAPPING_VERSION>"` | **Verified live 2026-08-31**: the field is `revision` (top-level int); there is no `revision_id` on this API surface. The version DOI is load-bearing, not decoration — the identity is the *concept* DOI, so a new version is a different record whose revision counter restarts, and OpenOA's v3.1.4 and v3.2 are both `revision 4`. See the `harvest/adapters/zenodo.py` docstring. The `~m<n>` suffix is the adapter's **mapping version** (ADR-0041) |
| `datacite` | `attributes.updated` | reflects client metadata pushes |
| `crossref` | `"<deposited>~m<MAPPING_VERSION>"` | **not** `indexed`, which churns without content change. Mapping version 3 keeps the `license` array, so each record is re-scraped once (#55) |
| `github` | `"<latest release tag>:<README blob SHA>:<hash(description, topics, licence, name, archived, and the badge's resolved DOI where there is one)>~m<MAPPING_VERSION>"` | What the record shows (ADR-0026 as amended, #30). Not the default-branch head, which moved on every push and wrote an event each time although the record shows nothing a push changes (fixture `gh-11`). See the `harvest/adapters/github.py` docstring |
| `osti` | metadata-updated field if provided, else fallback | |
| `wdh` | dataset-updated field if provided, else fallback | |
| `ieawind` | normalised main-content hash | **the same value as the LLM cache key input**. A record the iea-wind.org/publications library also lists hashes the page hashes with the library's section, which no page holds (#56). A publication with no DOI (#38, §9c) is keyed on the hash of what the WordPress API says about it |

Universal fallback:

```python
from harvest.adapters.base import payload_hash
source_key = payload_hash({"description": repo["description"], "topics": repo["topics"]})
```

`payload_hash` is sorted-key JSON → SHA-256 → 16 hex. Deterministic across
runs and interpreters. **Hash only the fields that mean something.** Including
`pushed_at`, a star count or a `retrieved_at` timestamp makes every run a
change event, which turns append-on-change into append-always and defeats the
entire design.

A noisy key costs a redundant re-scrape and a no-op event. It cannot clobber a
human edit, because of §5.

### The mapping version (ADR-0041)

Change detection has a consequence that has to be stated: **a change to `map()`
only ever applies to records harvested after it ships.** Improve an adapter to
preserve a field it used to discard and every record already in the catalogue
keeps the old mapping for as long as its upstream sits still — which, for a
finished 2023 conference presentation, is forever. Re-running the harvest does
not help; it computes the same key and skips.

So an adapter may declare `MAPPING_VERSION` and fold it into its source key.
**Bump it whenever `map()` starts preserving something it did not preserve
before.** The next run re-scrapes every record of that source exactly once, then
resumes ordinary change detection. Keep a one-line changelog beside the constant
saying what each version added.

Forgetting to bump is silent: the improvement ships and reaches nothing.

Any code change, a bump included, also discards the conditional-GET state
(§2, "A page that answers 304"), so the run that re-scrapes every record reads
every page in full, rather than serving unchanged pages from what the old code
kept.

### The describe step (#53, ADR-0041 as amended)

Every DOI the catalogue holds is described by its authority: the registry that
minted it, DataCite or Crossref, and a Zenodo or arXiv DOI by the repository
that holds the work as well, which states what the registry's copy does not
(access, resource subtype, whether it serves the work's files).
Whichever source found the DOI, the description is that authority's own
payload, mapped by that adapter's own `map()` and filed under its own
`source_system`, through the same change detection as everything else. Nobody
re-maps another source's payload. `harvest/describe.py`; fixture `x-37`.

* **Which DOIs.** Every record keyed on a DOI, and every DOI a GitHub record's
  latest scrape cites from its README badge (§4).
* **Which authority.** Zenodo describes `10.5281/zenodo.<n>` DOIs
  (`/api/records/<n>`, which answers for a concept with its latest version).
  arXiv describes `10.48550/arXiv.<id>` DOIs (`export.arxiv.org/api/query?id_list=…`,
  which answers in Atom, many ids a request, `batch` in `sources.yaml`; #65):
  it has no route of its own, only this step, and is paced at one request
  every 3 s as arXiv's API terms ask (`hosts`).
  DataCite and Crossref each describe the DOIs the other has not described: a
  DOI neither has is asked of DataCite first, which answers 404 for a Crossref
  DOI and says nothing, then of Crossref. Each adapter's `describes(doi,
  described_by)` states its rule.
* **Where and when in a run.** At the end of each describing adapter's
  `harvest()`, after its own routes, for the DOIs those routes did not read this
  run. `harvest.cli.run_order` runs the describing sources (DataCite, Crossref,
  Zenodo, arXiv, in that order) after every other, so a DOI a source that
  describes nothing found this run (an iea-wind.org page, a README badge, an
  OSTI record) is described this run. A DOI a describing source's own routes
  found (a Zenodo community or subject listing) is described by the sources
  before it in that order at the next run.
* **How often.** A DOI that lacks this authority's description is asked every
  run, first. One already described is **refreshed once every four weeks**
  (`describe_refresh_weeks` in `sources.yaml`, default 4), in the week its hash
  picks, so each source's refreshes spread evenly over the period with no state
  to keep. Before each request the step checks the host's time budget (§2,
  #46); when it is spent the step stops, notes in `unread` how many DOIs wait,
  and the next run takes them first. A request that fails (a timeout, a 5xx,
  an unreadable body) is a line in `unread` too, so the source is read in
  part; a registry's 404 or 410 is an answer, not a failure (H3).
* **Under the DOI asked about.** The description is filed on the record that
  holds the DOI. Crossref's `map()` keys every work on its own DOI, a preprint
  too: its published version is an `IsPreprintOf` relation, which dedupe's
  preprint pair reads once both are held (H2).
* **One Crossref payload a record, a run.** A preprint a Crossref query lists
  stands for its published version (`cr-04`): the query's route goes to the
  published version, and what is filed is the published version's own Crossref
  record, the one a query listed too or else the one fetched by its DOI. That
  DOI counts as read and is not asked again; the preprint's does not, so a
  preprint the catalogue holds is still described, under its own DOI. Until
  December 2026 the query filed the preprint's payload under the published
  DOI, and this step the article's own: the two took turns on one record, and
  each run wrote events with nothing changed upstream.
* **The route** is `describe:doi`, declared generic (ADR-0043): asking a
  registry about a DOI says nothing about why the work is IEA Wind's. Logs
  written before #53 hold its old name, `backfill:doi`, generic too.

`run_adapter` sets `adapter.events_dir` before calling `harvest()`, and it is
**`None` for a directly-constructed adapter** — a `map()` unit test, a fixture
replay. The step treats `None` as "I have not been told what the catalogue
holds" and does nothing, rather than reaching for the default directory and
reading the live repository from inside a test.

### The discovery route (ADR-0043)

Every observation an adapter yields carries `discovered_via`: why this record
was fetched, as `"<kind>:<value>"` — `community:iea_wind_task_43`,
`subject:IEA Wind`, `org:IEAWindSystems`, `topic:wind-energy`,
`query:iea-wind-task-by-title`, `task-page:task-43`,
`publications:technical-reports`, `describe:doi`.

It is set on the **raw** observation, in `harvest()`, which is the only place
that knows it; `run_adapter` carries it onto the event, so `map()` stays pure
and no adapter has to remember to copy it across. (The version that relied on
`map()` copying it wrote 574 routeless events before anyone noticed.)

The catalogue's scope rule runs on it. Most routes ARE an IEA Wind
attribution — an IEA Wind community, organisation, Task page, or a query that
names IEA Wind, or a Zenodo search of the keywords for "IEA Wind" whose hits
are kept only if a keyword names it (#31) — and a record reached through one is in scope by that fact
alone. `sources.yaml` lists the exceptions per source under `generic_routes`:
today `topic:wind-energy` (GitHub), `query:no-match` (OSTI's answer when asked
about one record) and `describe:doi` (an authority asked about a DOI the
catalogue already holds; `backfill:doi`, its name before #53, fixture `x-33`). A record found only those ways has to earn its
place by citing, or being cited by, something already in the catalogue.

**A new discovery route needs a decision, not just code.** If it is not an IEA
Wind attribution, add it to `generic_routes` in the same change.

**So does a route that stops.** The log is append-only, so a route stays on
every record it ever reached. When a source stops running a query, list its
route under that source's `retired_routes` in `sources.yaml`; it then stops
counting as an attribution. Retirement is per source: a route counts as retired
only if every source that reported it has retired it, because two sources can
run searches of the same name (DataCite's `"IEA Wind Task"` searches metadata;
OSTI's searched full text, and is retired). A record whose only routes are
retired keeps its page, is not listed unless a citation qualifies it, and its
evidence names the retired route (fixture `x-29`).

**Every route is a claim** (§7, "Claims"): it is shown to the reader in their
words, with a link, and a route that names a Task (a community, an organisation,
a Task page) is evidence for that Task.

**A source with a rolling query window owes a route backfill.** If a record can
fall out of every listing — OSTI's queries do exactly that — then a record
harvested before routes existed can never recover one, and the scope rule cannot
assess it. The adapter must go back and ask: `OstiAdapter.confirm_routes()`
scopes each configured query to one record and reports which ones match, which
is evidence rather than inference. A record matching none is recorded as
`query:no-match`, declared generic. `unassessed` must be zero in a healthy
catalogue, and a test asserts it.

A description needs no identity of its own to land on the right record: since
#52 every adapter keys a DOI on its canonical form (§4), so the authority's own
`map()` gives the identity the catalogue already holds. (Until #53 a Zenodo-only
backfill carried that identity in `RawObservation.identity_override`; the field
is gone.) Collapsing two identities is a **merge**, and merges belong to the
reconciler (§9a, ADR-0042). Fixture `zen-13`.

---

## 4. Identity and slugs

```python
from harvest.identity import identity_key, slug_for_identity, slugify
```

`identity_key(...)` prefers, strictly in order:

1. **The DOI**, lowercase-normalised. `10.5281/ZENODO.123`,
   `https://doi.org/10.5281/zenodo.123`, `doi:10.5281/zenodo.123.` and
   `info:doi/10.5281/zenodo.123` all yield `10.5281/zenodo.123` (fixture
   `dc-05`). Normalisation strips `https://doi.org/`, `http://dx.doi.org/`,
   `doi:`, `info:doi/`, angle brackets, embedded whitespace and trailing
   prose punctuation, and lowercases.
2. **`source_system|source_id`**, e.g. `zenodo|1234567`, `osti|1854723`.
3. **`hash|<16 hex>`** of normalised title + first-author surname + year.
   **Fragile and documented as such**: a corrected upstream title produces a
   different key and therefore a second record (fixture `x-06`). Use only when
   1 and 2 are genuinely unavailable, and expect the reconciler to merge.

`identity_kind(key)` → `"doi"` | `"source"` | `"fragile"`.

### One key per artifact: the canonical DOI (#52, #63, ADR-0042 as amended)

```python
from harvest.identity import canonical_doi, alias_order
canonical = canonical_doi(doi, payload, others)   # -> CanonicalDoi(doi, aliases)
```

A repository mints a DOI per deposited version and a concept DOI that resolves
to the latest: Zenodo's are two record numbers, DTU Data's and
4TU.ResearchData's are `<concept>.v1`, Mendeley Data's `<concept>.1`. Every
adapter that keys on a DOI runs it through `canonical_doi()` **before**
`identity_key()`, so a version DOI is keyed on its concept whichever source
found it — Zenodo, a DataCite query, an iea-wind.org page —
wherever the registry names the concept:

* Zenodo's `conceptdoi`;
* a DataCite `IsVersionOf` naming a DOI that is the concept: both are Zenodo
  DOIs and the record declares no `HasVersion` (one that does is a concept,
  and its `IsVersionOf` is its depositor's, of another deposit, `dc-12`), or
  the version is that DOI with a version suffix (`.v1`, `.1`), or that DOI's
  own record declares `HasVersion` back;
* an `IsIdenticalTo` naming the version's own DOI less its suffix (DTU Data,
  after figshare);
* for a version whose own record names no concept (4TU's `.v1`), the record
  of its DOI less the suffix relating the two, by `IsVersionOf`, `HasVersion`
  or `IsIdenticalTo`, whichever way round (`dc-11`).

`IsNewVersionOf` and `IsPreviousVersionOf` relate one version to another and are
never read as a concept, and a suffix with no relation is no evidence. The
evidence is the payload the observation carries and `others`, the registry
records the caller already holds, by DOI; nothing else. **No network call**, so
`map()` stays pure. The registry's statements are read in DataCite's shape (a
listing item, a `/dois/<doi>` response) or the catalogue's own
(`related_identifiers` in a scraped `source` block). A DOI whose registry says
nothing about versions is its own identity, and so is a version naming two
concepts, unless exactly one of them is held and declares `HasVersion` back:
that one is its concept (HM-2).

`canonical.aliases` are the version DOIs the observation names: its own DOI when
that was a version; a Zenodo concept's `HasVersion` targets; a DOI the record
relates to its own with a version suffix; a `HasVersion` the version answers;
and each version in `others` that names the record as its concept (Mendeley
Data's and DTU Data's concepts name no version, their versions name them).
Sorted by `alias_order`: Zenodo's by record id, another repository's by concept
and version number, oldest first. They go in `source.alias_dois` (§5). **One
observation per canonical identity per run**: an adapter that meets a concept
and its version, or two versions, folds them into one, or the two would take
turns replacing that source's block. DataCite reads each DOI listed with every
other record its pages listed, and with the last DataCite observation the
catalogue holds of the DOI less its suffix when the run did not list it; it
fetches the concept's own record when its queries list only versions (`dc-10`),
and passes the folded versions' records to `map()` as `RawObservation.folded`.
iea-wind.org reads each cited DOI with the other cited DOIs' records, and
describes the record by the concept's resolution when a page cites it, else the
newest version's (`iea-19`). Fixtures `x-35`, `dc-11`.

A version whose own record names no concept, met where its concept's record
was not (no listing, no observation, no citation beside it), is its own record
until dedupe's safety net joins it (§9a, `x-41`).

### A repository and the DOI its README badge names (#53)

A GitHub repository is always keyed `github|<owner>/<repo>`, whatever its README
shows. A Zenodo badge names a deposited snapshot of the repository: another
artifact, with its own DOI, its own landing page, its own licence and access,
and its own registry record. They are **two records joined by a relation**: the
repository's record states `Cites` the badge's concept DOI (a badge says "cite
this as"), and the deposit's own registry record usually states
`IsSupplementTo` the repository. "One artifact, one record" holds both ways:
keyed on the badge, two repositories showing one badge were one record that took
turns as its GitHub block, and a repository that gained a badge left its earlier
log behind (#44). `Cites` is not a sameness relation, so dedupe never merges the
two (§9a), and the deposit is in scope by being cited by the repository
(ADR-0043). The describe step holds every badge DOI, so its registry and Zenodo
describe the deposit. Fixtures `gh-02`, `gh-03`; the existing logs were moved by
`scripts/migrate_badge_dois.py`.

### What an iea-wind.org page contributes (#53)

Only what the page states: the Task (`iea_task`), the page link
(`source_urls`), and, from the Task table row beside the DOI, the row's title
and year, when the row's title is the same work as the DOI's registered title
(`harvest.tasktables.same_work`; a row can sit beside another work's DOI,
`iea-18`), and, by the same test, IEA Wind's own word for the work's type,
from that row's "Publication Type" cell or the iea-wind.org/publications
section that lists it (`extra.iea_listing`, #56, §9c). Its precedence is the
lowest, so the registry's and the repository's
values win wherever they also speak; its Task always counts, because `iea_task`
is set-valued. Everything else on the record comes from the DOI's authority, in
the describe step. Fixtures `iea-01`, `x-37`.

### Slugs

`slug_for_identity(key)` renders the key filesystem- and CKAN-safe. It is
**the same string** for all four of these, which is the point:

* the CKAN `package.name`
* `data/records/<slug>.json`
* `data/events/<slug>.jsonl`
* the site URL `/record/<slug>/`

| identity key | slug |
|---|---|
| `10.5072/zenodo.1234566` | `doi-10-5072-zenodo-1234566` |
| `zenodo|1234567` | `zenodo-1234567` |
| `github|IEA-Task-43/digital-wra-data-standard` | `github-iea-task-43-digital-wra-data-standard` |
| `hash|ab12cd34ef567890` | `hash-ab12cd34ef567890` |

Over-long keys truncate to 91 characters plus `-<8 hex of the full key>`, so
the mapping stays injective within CKAN's 100-character limit.

**The slug depends on the identity key and nothing else** — never on the
title. A retitled dataset keeps its citable URL. This is why ADR-0023 can
promise stable, citable record URLs.

**Collisions.** The slug is short and lossy; the identity key is not. Two
identities that would render to one slug (`zenodo|a.b` and `zenodo|a-b`) are
refused at `append_event` — the incumbent identity owns the file — and caught
again in `materialize_all` for hand-written logs. `run_adapter` turns the
refusal into one logged, skipped record, not a failed run. If you hit this,
your `source_id` needs disambiguating, not the slugifier loosening.

> **Note for anyone reading ADR-0037 literally.** It says
> `data/events/<identity-key>.jsonl`. An identity key contains `/` and `|`, so the
> file *stem* is the slug and the unabbreviated `identity_key` is a field on
> every line. Same thing, spelled so it can exist on a filesystem.

`slugify(text)` is the general transliterating slugifier — `Søren Ø. Müller` →
`soren-o-muller`, `Ægir & Þór` → `aegir-and-thor` (fixture `zen-10`).
Diacritics are **preserved in display and transliterated in slugs**, never
dropped.

---

## 5. The two namespaces, and the rules (ADR-0038)

### `source.*` — what upstream says

`SourceNamespace`, all fields optional, `extra="allow"`. Verbatim in content,
mapped only in field *names*.

| field | type | notes |
|---|---|---|
| `title` | `str` | verbatim, typos and all |
| `notes` | `str` | description; **run it through `sanitize_html` first** |
| `doi` | `str` | normalised, and **resolved**, before it lands here |
| `url` | `str` | canonical landing page |
| `source_urls` | `list[str]` | **set-valued** |
| `authors` | `list[Author]` | `Author` needs only `name` (fixture `cr-06`) |
| `publisher` | `str` | |
| `published_date` | `str` | ISO 8601; may be year-only. **Never fabricate a month** (`cr-02`) |
| `version` | `str` | |
| `license_raw` | `str` | exactly what the source said |
| `license_id` | `str` | mapped through `harvest.licenses.map_license` |
| `resource_kind` | `str` | `dataset` `publication` `software` `report` `model` `other`. The **coarse** facet, fixed by the CKAN promotion contract |
| `access_status` | `str` | `open` `restricted` `embargoed` `registration-required` `metadata-only` `unknown`. Stated only by a repository that holds the work: Zenodo (`access_right`), OSTI (`open` when it links a full text, else `metadata-only`), the Wind Data Hub. arXiv states none: its files are its statement, read from `resources` (§7, "Access", #65). DataCite, Crossref and GitHub state none; what they say about access stays in `extra` (`rights_list`, `crossref_license`) or in `license_id`, and the record's access is derived from it (§7, "Access") |
| `embargo_date` | `str` | |
| `container` | `str` | journal / series / community title |
| `keywords` | `list[str]` | **set-valued**; become CKAN tags via `tagify` |
| `resources` | `list[dict]` | CKAN resource dicts. **Links, never mirrors** |
| `related_identifiers` | `list[dict]` | **set-valued**; `{relation, identifier, identifier_type}` |
| `iea_task` | `list[str]` | **set-valued**; group names, when the source itself names the Task (an iea-wind.org Task page). Never matched from free text, and never a register's mapping of a community or an org: both are §7's claims (H4) |
| `alias_dois` | `list[str]` | **set-valued**; the record's version DOIs, from `canonical_doi()` (§4): every one observed for it or declared by it (`HasVersion`, or any version relation to its DOI with a suffix), whichever repository minted it |
| `withdrawn` | `bool` | |
| `extra` | `dict` | anything else, verbatim; never rendered unless a curator opts in |

**Replaced wholesale** on a source-key change. There is no field-level merge of
successive scrapes: a field the source stops sending disappears from the
record, because that is what the source now says. **Except `alias_dois`**, which
accumulates from every scrape, like the discovery routes: Zenodo names only the
latest version, and the one before it does not stop being a version of the
record when a newer one is released. Each system's accumulated version DOIs
then compose like any other set-valued field, in precedence order, so the order
the systems scraped in changes nothing, and the field's provenance names every
system that named one, even if its latest scrape did not (#52, #54).

When several systems describe one identity (fixture `x-01`), each system's
block is replaced independently and the blocks compose by the `precedence`
declared in `sources.yaml` — lower wins for scalars, set-valued fields union
across all of them. DataCite (10) outranks Crossref (20) outranks Zenodo (30)
… outranks `ieawind` (90). **A licence is one statement**: `license_id` and
`license_raw` both come from the best-placed system that states a licence,
an id other than `notspecified` or any raw text. An adapter writes
`notspecified` where its system states none, and that never hides a licence
another system states, nor leaves one system's raw text beside another's id
(`events._compose_licence`, `tests/test_events.py`).

**Provenance follows the value shown** (#54, fixture `x-36`). The composition
that picks each field's value also says which systems supplied it, and the
field's provenance is read from those systems' own `provenance` blocks, never
from whichever system scraped last:

* a **scalar** shows one system's value, so its provenance is the entry that
  system recorded for the field, with `source_system` naming it. If that system
  recorded none, it stated the value: the entry is `api`, naming it (#60).
  Another system's entry is never borrowed: it describes a value that is not
  shown;
* a **set-valued field** (and the `extra` bag) shows every contributor's
  members, so its provenance names all of them, best ranked first, in
  `source_systems`, and has no `source_system`. Its method is the weakest any
  contributor recorded (`llm` below `curator` below `pattern` below `api`),
  carrying that entry's model, prompt and confidence: one Task a model
  inferred keeps the field's AI-inferred origin (ADR-0028). A contributor that
  recorded nothing counts as `api`;
* `extra`, `withdrawn` and `archived` get no `api` entry by default: `extra` is
  each source's own keys, and the lifecycle flags are stated by the record. They
  keep only the entries their systems recorded;
* a field no system gives a value has no provenance, whatever an adapter
  recorded for it;
* an **annotation** whose event carries no entry for a field it sets is the
  catalogue's own rule at work (`pattern`: a migration's version DOIs, the
  reconciler's merge), or a curator's (`curator`) when a curator wrote it. Like
  any local provenance, it fills only the gaps the sources left.

So every value a record shows has an origin, and the suite holds every
committed record to that (`tests/test_origins.py`). It is derived at
materialise time, so it reaches the corpus by replay, with no
`MAPPING_VERSION` round (ADR-0041).

The label is stamped by `resolve()`, which knows which system supplied the
value: an adapter need not set `source_system` on its entries, and one it sets
is replaced.

The record-level `source_system`, `source_id` and `source_key` name **the
system that describes the record**: the one whose title it shows, or, if no
system states a title, the best-ranked system that scraped it. Until #54 they
named the last system to scrape. `harvest.annotations.check_pins` compares a
pin against the latest scrape, which it reads from the log itself.

### `local.*` — what we add

`LocalNamespace`, `extra="allow"`. Additive only.

| field | type | notes |
|---|---|---|
| `iea_task` | `list[str]` | **set-valued** — the one ADR-0038 names explicitly |
| `resource_kind` | `str` | where the source does not type it |
| `access_status` | `str` | shown only where no source says anything: the repository's statement, the DOI registry's or an open licence published for the work displaces it, with a notice (§7, "Access") |
| `curator_notes` | `list[dict]` | `{field?, note, added_at?}` — rendered beside the value |
| `links` | `list[dict]` | `{url, label}` |
| `source_urls` | `list[str]` | |
| `suppressed` | `bool` | noise; retained but not listed |
| `suppressed_reason` | `str` | why, shown on the record page; a curator's `suppressed: true` is refused without one |
| `pinned` | `bool` | a pinned Tier-3 extraction (ADR-0038) |
| `pin_source_key` | `str` | the content hash the pin was made against |
| `alias_dois` | `list[str]` | **set-valued**; written by `scripts/migrate_concept_dois.py` (`actor: migration`), once for Zenodo's versions (#52) and once for every other repository's (#63): the version DOIs that were records until then, and, in an annotation of their own, those the logs named without a record (Zenodo's `extra.zenodo_version_doi`, a version relation the canonicaliser reads). The record page's history names the DOIs each annotation added, and its note says which of the two they were |

**Latest local event wins, per field** — except set-valued fields, which union
across every annotation.

### Resolution, in one table

| situation | result |
|---|---|
| only `source` has the field | source value |
| only `local` has the field | local value |
| both, **scalar** | **source displaces local**; local retained in the log; a `displacement` notice appears in `resolved.notices` and the run report (`x-03`) |
| both, **set-valued** | **union** — a Zenodo community adding Task 43 never erases a hand-added Task 49 (`x-04`) |
| `local.access_status` | weighed, not composed (§7, "Access"): rungs 1 to 3 displace it, and the `displacement` notice adds `source_system` (who gave the value shown) and `basis` (the record's `access_basis`) to the usual fields. An `access_status` no rung reads (GitHub's or DataCite's in older events, iea-wind.org's, a repository's `unknown`) displaces nothing and raises nothing (`x-42`) |
| two source systems both fill `extra` | **merged key by key.** `extra` is a bag of fields, not one value, and each source fills it with keys only that source has. Precedence decides only where two systems use the *same* key. Under the old wholesale replacement, DataCite's bag deleted Zenodo's and the catalogue lost `zenodo_resource_type`, the most specific classification signal it has (`x-11`, ADR-0040) |
| provenance, value from a source | the entry the system(s) that supplied the value recorded, as above (`x-36`) |
| provenance, value from `local` | the annotation's entry (`curator`, or `pattern` for a Task the reconciler promoted before #59, which no longer reaches `iea_task`: only a claim does). It fills only a field no source's entry attributes: a local scalar a source displaced is not shown, so its entry is dropped, and a union whose source contributors recorded an entry keeps theirs (`x-04`) |
| a `withdrawn` event exists | `withdrawn: true`, metadata retained, record still materialised (`zen-12`, ADR-0027) |

`resolve()` raises implicit displacement notices itself, so the behaviour is
correct even if nobody remembered to append a `displacement_notice` event.

---

## 6. The event log

`data/events/<slug>.jsonl`, one JSON object per line, append-only, ordered by *our*
observation time. Written **only** through `harvest.events.append_event` and
the convenience writers `record_scrape` / `annotate` / `withdraw` /
`raise_notice`.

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

Serialisation is `sort_keys=True, separators=(",", ":"), ensure_ascii=False`,
`exclude_none=True`, one line, `\n`-terminated.

### A full `scraped` line

Written as one line; shown pretty here. This is real output from
`data/fixtures/zenodo/zen-01-canonical.json`.

> `zen-01` is a hand-built reference payload, and its `source_key` of `"3"` is
> the bare revision. A payload harvested from the live API produces
> `"3@10.5072/zenodo.1234567"` — §3. The shape of the event is what this example
> is for; `map()` copies whatever key `harvest()` handed it, so both are valid
> lines.

```json
{
  "actor": "harvest/zenodo",
  "event_type": "scraped",
  "identity_key": "10.5072/zenodo.1234566",
  "local": {},
  "observed_at": "2026-08-24T03:11:07Z",
  "provenance": {
    "authors":       { "extraction_method": "api" },
    "doi":           { "extraction_method": "api" },
    "iea_task":      { "extraction_method": "pattern" },
    "license_id":    { "extraction_method": "pattern" },
    "notes":         { "extraction_method": "api" },
    "resource_kind": { "extraction_method": "api" },
    "title":         { "extraction_method": "api" }
  },
  "source": {
    "access_status": "open",
    "authors": [
      { "affiliation": "Technical University of Denmark",
        "name": "Müller, Søren Ø.", "orcid": "0000-0002-1825-0097" },
      { "affiliation": "National Renewable Energy Laboratory",
        "name": "Okafor, Chidi", "orcid": "0000-0001-5109-3700" }
    ],
    "alias_dois": ["10.5072/zenodo.1234567"],
    "doi": "10.5072/zenodo.1234566",
    "extra": {
      "zenodo_concept_recid": "1234566",
      "zenodo_record_id": 1234567
    },
    "iea_task": ["task-43"],
    "keywords": ["lidar", "wind energy", "Østerild", "remote sensing"],
    "license_id": "cc-by",
    "license_raw": "cc-by-4.0",
    "notes": "<p>Ten-minute statistics from a scanning lidar deployed at the Østerild National Test Centre during 2021.</p>",
    "published_date": "2024-06-01",
    "publisher": "Zenodo",
    "resource_kind": "dataset",
    "resources": [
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
  "source_key": "3",
  "source_system": "zenodo"
}
```

### A full `annotated` line, exactly as written

```json
{"actor":"curator:tom","event_type":"annotated","identity_key":"10.5072/zenodo.1234566","local":{"curator_notes":[{"added_at":"2026-08-28T09:00:00Z","field":"license_id","note":"OST note: the licence stated at source appears incorrect; see the LICENCE file in the archive."}],"iea_task":["task-49"]},"note":"Task 49 attribution from the IDEA workshop list","observed_at":"2026-08-28T09:00:00Z","provenance":{},"source":{}}
```

### Reading it

```python
from harvest.events import read_events, resolve, replay, has_changed, last_source_key

has_changed(key, "zenodo", "rev-4")   # False ⇒ skip, write NOTHING
resolve(key)                          # -> ResolvedRecord (source, local, effective, notices)
replay(key)                           # -> the CKAN package dict
```

`resolve()` also accepts an in-memory `events=[...]` list, which is how the
reconciliation tests avoid the filesystem entirely.

---

## 7. The record

A CKAN `package` dict, one JSON file per record, **directly POSTable to
`package_create` with no transformation**. That is the promotion contract
(ADR-0021) and the CKAN-compat gate enforces it on every run.

Written by `harvest.materialize.dump_record`:
`indent=2, sort_keys=True, ensure_ascii=False, separators=(",", ": ")`, one
trailing newline. **Byte-stable**: materialise twice, get identical bytes; a
run in which nothing changed produces no diff in `data/records/`.

### A full record

`data/records/doi-10-5072-zenodo-1234566.json`, from the scrape and annotation above:

```json
{
  "extras": [
    { "key": "access_basis", "value": "Stated by Zenodo, the repository that holds the work, which serves its file “osterild-lidar-2021.csv”." },
    { "key": "access_status", "value": "open" },                   // derived (§7, "Access")
    { "key": "alias_dois", "value": "[\"10.5072/zenodo.1234567\"]" },       // its version DOIs (#52)
    { "key": "claims", "value": "[{\"basis\":\"direct\",\"first_seen\":\"2026-09-01T23:28:59Z\",\"label\":\"In the Task 43 Zenodo community\",\"provenance\":\"api\",\"route\":\"community:iea_wind_task_43\",\"system\":\"zenodo\",\"task\":\"task-43\",\"url\":\"https://zenodo.org/communities/iea_wind_task_43\"},{\"basis\":\"direct\",\"label\":\"A curator attributes it to Task 49\",\"provenance\":\"curator\",\"task\":\"task-49\",\"url\":\"https://github.com/weid-ost/iea-wind-data-catalogue/blob/main/data/annotations/doi-10-5072-zenodo-1234566.yaml\"}]" },   // what places it (#59)
    { "key": "authors", "value": "[{\"affiliation\":\"Technical University of Denmark\",\"name\":\"Müller, Søren Ø.\",\"orcid\":\"0000-0002-1825-0097\"},{\"affiliation\":\"National Renewable Energy Laboratory\",\"name\":\"Okafor, Chidi\",\"orcid\":\"0000-0001-5109-3700\"}]" },
    { "key": "curator_notes", "value": "[{\"added_at\":\"2026-08-28T09:00:00Z\",\"field\":\"license_id\",\"note\":\"OST note: the licence stated at source appears incorrect; see the LICENCE file in the archive.\"}]" },
    { "key": "doi", "value": "10.5072/zenodo.1234566" },
    { "key": "first_seen", "value": "2026-08-24T03:11:07Z" },
    { "key": "identity_key", "value": "10.5072/zenodo.1234566" },
    { "key": "identity_kind", "value": "doi" },
    { "key": "iea_task", "value": "[\"task-43\",\"task-49\"]" },
    { "key": "last_seen", "value": "2026-08-28T09:00:00Z" },
    { "key": "license_mapped", "value": "true" },
    { "key": "license_raw", "value": "cc-by-4.0" },
    { "key": "lifecycle_state", "value": "active" },
    { "key": "provenance", "value": "{\"access_status\":{\"extraction_method\":\"api\",\"source_system\":\"zenodo\"},\"authors\":{\"extraction_method\":\"api\",\"source_system\":\"zenodo\"},\"doi\":{\"extraction_method\":\"api\",\"source_system\":\"zenodo\"},\"iea_task\":{\"extraction_method\":\"pattern\",\"source_systems\":[\"zenodo\"]},\"license_id\":{\"extraction_method\":\"pattern\",\"source_system\":\"zenodo\"},\"notes\":{\"extraction_method\":\"api\",\"source_system\":\"zenodo\"},\"resource_kind\":{\"extraction_method\":\"api\",\"source_system\":\"zenodo\"},\"title\":{\"extraction_method\":\"api\",\"source_system\":\"zenodo\"}}" },
    { "key": "published_at", "value": "[{\"host\":\"zenodo\",\"label\":\"Zenodo\",\"url\":\"https://sandbox.zenodo.org/records/1234567\"}]" },   // where it is (#61)
    { "key": "published_date", "value": "2024-06-01" },
    { "key": "publisher", "value": "Zenodo" },
    { "key": "resource_kind", "value": "dataset" },              // the coarse facet
    { "key": "resource_type", "value": "dataset" },              // the specific type (ADR-0040)
    { "key": "inclusion_basis", "value": "direct" },             // why it is here (ADR-0043)
    { "key": "inclusion_evidence", "value": "In the Task 43 Zenodo community; a curator attributes it to Task 49." },
    { "key": "source_id", "value": "1234567" },
    { "key": "source_key", "value": "3" },
    { "key": "source_system", "value": "zenodo" },
    { "key": "source_systems", "value": "[\"zenodo\"]" },
    { "key": "source_url", "value": "https://sandbox.zenodo.org/records/1234567" },
    { "key": "source_urls", "value": "[\"https://sandbox.zenodo.org/records/1234567\"]" },
    { "key": "withdrawn", "value": "false" }
  ],
  "groups": [ { "name": "task-43" }, { "name": "task-49" } ],
  "license_id": "cc-by",
  "name": "doi-10-5072-zenodo-1234566",
  "notes": "<p>Ten-minute statistics from a scanning lidar deployed at the Østerild National Test Centre during 2021.</p>",
  "private": false,
  "resources": [
    { "format": "csv", "name": "osterild-lidar-2021.csv",
      "url": "https://sandbox.zenodo.org/records/1234567/files/osterild-lidar-2021.csv" }
  ],
  "state": "active",
  "tags": [
    { "name": "lidar" }, { "name": "osterild" },
    { "name": "remote-sensing" }, { "name": "wind-energy" }
  ],
  "title": "Lidar measurements from the Østerild campaign, 2021",
  "url": "https://sandbox.zenodo.org/records/1234567",
  "version": "2.0"
}
```

### Why `state` is `"active"` on a withdrawn record

CKAN's `state` is its own row lifecycle: `deleted` means "hidden and
purgeable", which is exactly what ADR-0027 forbids. So `state` stays `active`
for every record the catalogue retains, and withdrawal lives in
`extras.lifecycle_state` (`active` | `archived` | `withdrawn`),
`extras.withdrawn` and `extras.withdrawn_at`. The site renders the withdrawal
banner from those; CKAN still ingests the record on promotion day; the URL and
the citation survive.

### Extras encoding — the rules

* **Every `extras` value is a string.** CKAN accepts nothing else.
* Lists and objects are JSON **inside** that string:
  `json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`.
* Booleans are the strings `"true"` / `"false"`.
* An empty value is **omitted entirely**, not written as `""`. On a record
  page, "absent" and "empty" say different things.
* `extras` is sorted by key; so are `tags` and `groups`. Determinism.

The full key list is `harvest.materialize.EXTRA_KEYS`, and every key in it is
documented in `schema/ckan-scheming.json` — a test enforces that those two
agree. Add a key to one, add it to the other.

### Access — derived, strongest evidence first (#55)

`extras.access_status` is derived when the record is materialised, by
`harvest.access.derive_access`, from what each system's block stated
(`ResolvedRecord.by_system`, read from `ResolvedRecord.systems`, the one copy of
each system's latest account), not from the composed `source`: precedence would
put DataCite's word above Zenodo's, and the repository's comes first. The first
rung that answers decides (ADR-0041 §3, as amended):

| rung | evidence | provenance |
|---|---|---|
| 1 | stated by the repository that holds the work: Zenodo, then OSTI, then arXiv, then the Wind Data Hub. `open` where it serves the work's files: Zenodo's files, OSTI's full text or arXiv's PDF, in the repository's own `resources` (`harvest.access.SERVES_FILES`). Otherwise its `source.access_status`, anything but `unknown`, except OSTI's `metadata-only` (`HOLDS_NO_COPY`) | `api`, that system |
| 2 | stated by the DOI registry: an `info:eu-repo/semantics` or COAR access term, or the words ("Open Access"), in DataCite's `extra.rights_list` | `api`, `datacite` |
| 3 | `open`, from an open licence (`harvest.licenses`, `is_open`) that DataCite gives (`license_id`), that Crossref gives for the version of record or an unspecified version with `delay-in-days` 0 (`extra.crossref_license`), or that GitHub gives for a repository (`license_id`) | `pattern`, that system |
| 4 | `open`, served by IEA Wind's own library: an iea-wind.org library entry's block (`extra.wordpress_type`) whose `resources` hold its file at `iea-wind.org/wp-content/uploads/`, as the site's public WordPress API lists it (`harvest.access.iea_wind_statement`). A link a Task page makes is not one | `api`, `ieawind` |
| 5 | set by a curator (`local.access_status`), where no rung above answers | `curator` |
| 6 | `unknown`, which a reader sees as "Not stated" | none |

Restricted is never inferred. A GitHub repository takes its access from its
licence only, never from being public, and the GitHub and DataCite adapters'
own `access_status` in older events is not read. A licence only iea-wind.org's
adapter read is not evidence (#53 describes those DOIs by their registry).

**A repository that serves the work's files states it open** (#65): access is
decided case by case, from whether the repository holding the work actually
serves its files, never from which repository it is. The harvesters find that
out: each repository adapter keeps the files its source lists, with their
links, as `resources`, and arXiv is asked about every arXiv DOI the catalogue
holds (§3, "The describe step"). The basis names the file: "Stated by arXiv,
the repository that holds the work, which serves its full text as a PDF."
A repository that serves no file of the work states nothing by it, and the next
rung decides: arXiv for a withdrawn paper, whose PDF its API still links but no
longer serves, and OSTI for a journal article it indexes but holds no copy of,
whose `metadata-only` says only that. A restriction, an embargo or a closed
deposit a repository states stands over its files, and Zenodo's `access_right`
and the Wind Data Hub's access level are statements of their own. The rule
applies only where a repository's own payload lists its files: DataCite's
`contentUrl`, which would be the registry's, is kept as a resource but held by
no record today, and the Wind Data Hub's one resource is the dataset's page,
not a file. Fixtures `arx-01`, `arx-02`.

Rungs 1 to 3 are the sources' evidence (`harvest.access.source_evidence`), and
each displaces a curator's `local.access_status` that it differs from, with a
`displacement` notice (ADR-0038, #64). `resolve()` raises it from
`harvest.access.displacing_evidence`, which reads the rungs that pick the value
shown, so the notice and the value cannot disagree. A curator's `unknown`
states nothing and is never displaced. Fixture `x-42`.

`extras.access_basis` is always written beside it: one sentence for a reader
saying which rung answered, naming the source and, for rung 3, the licence; for
rungs 4 and 5, what was looked at. The record page shows it in the
availability's note: a note of its own, citing the source, where a statement
says what the repository serves or quotes the registry's words ("OSTI serves
its full text"), and the rule's reason otherwise. Its terms ("repository", "DOI registry",
"curator", "open licence") are defined in `vocabulary.yaml`. Fixture `x-40`.

### Claims — what places the work (ADR-0043 §3 as amended, #59)

`extras.claims` is a JSON list string, one entry per piece of evidence that
places the work, derived at materialise time by `harvest/claims.py` from what
the log already holds:

| key | value |
|---|---|
| `label` | in the reader's words: "In the Task 43 Zenodo community", "On the Task 43 publications page", "Its keywords name Task 43", "Its description says “as part of IEA Wind Task 43”", "Its DataCite record mentions “IEA Wind Task”", "A curator attributes it to Task 49", "Cites 10.5281/zenodo.1", "Cited by the GitHub repository o/r". A query or route is named by its `sources.yaml` `route_labels` entry, never by its code or query string (#60); every query and retired route has one, and a test holds `sources.yaml` to it |
| `url` | where to check it: the community, the organisation, the Task page that lists it (that Task's own, when several Tasks' pages cite the work), the record at its registry (DataCite Commons, `api.crossref.org/works/…`, `osti.gov/biblio/…`), the curator's annotation file, the cited record |
| `task` | the Task it supports, when it supports one |
| `provenance` | `api` (a source stated it: a community's membership, a search's match, a Task page's listing), `pattern` (the catalogue matched it in the work's own metadata), `curator` |
| `basis` | the inclusion limb it counts towards: `direct`, `cites`, `cited-by`; or `none` for a generic or retired route |
| `route`, `system` | on a claim a discovery route made: the route as the log records it (`topic:wind-energy`) and the source that reported it, since two sources can run the same query and only one may have retired it (#39) |
| `first_seen` | on a route's claim: when that source first reported the route for this work (`resolve()`'s `route_first_seen`) |
| `discounted` | on a route that does not count: `generic` (`sources.yaml -> generic_routes`) or `retired` (`retired_routes`) |

They come from: **each route** each source recorded (judged per source, so a
retired route is a claim with basis `none`; a renamed org's former login, its
`renamed_from` in `sources.yaml`, still claims its own Tasks, named by both
logins and linked to the org's current page, `gh-14`); **the work's own metadata**, every
source's title, keywords and publisher read by `harvest.claims.named_tasks`,
the one Task-name matcher (a bare "Task 25" in a title counts when the work's
own metadata names IEA Wind; a Roman numeral in capitals is a Task number,
"Task XXIII" being Task 23, up to LXXXIX; a subtask's "Task 2.1" is not, #66;
a second Task joined by "/", "&", ", Task" or "and" is read too, "IEA Wind
Tasks 51 and 63", unless a unit follows it, "Task 37 and 15 MW"); **the work's
description**, every source's, only where it says the work was done in or for
the Task (`harvest.claims.contributed_tasks`, #66): the words right before the
Task's name are "a contribution to", "as part of", "within", "under" after
another word, "in the framework of", "in the context of", "in support of",
"deliverable for", "carried out in", "prepared within Work Package 1 of" or a
close variant, and the label quotes them briefly ("Its description says “in the
context … IEA TCP Wind Task 53”"). A bare mention ("uses the IEA Wind Task 37
reference turbine") is no claim: a description names the Tasks whose results a
work uses as often as the Task it came from (fixture `x-46`); **a Task a source stated** with no route to
explain it, except OSTI's and GitHub's: OSTI's adapter wrote description
matches as `iea_task` until #59, and today's rule re-reads the same block;
GitHub's adapter wrote the Tasks its routes' orgs stood for at harvest time,
and the routes' claims read the register as it stands now (H4); **the Zenodo
communities a record is in**, as Zenodo states them in
`extra.zenodo_communities` (MAPPING_VERSION 5), each community's Task by
`sources.yaml` as it stands now, so a record in a Task community found by a
search gets that community; Zenodo scrapes older than that stated the Tasks
themselves, and those are read as stated; **a repository the register names
(`github.repos`)** with its Tasks; **a curator's
annotation**; and **citations** to and from records the catalogue holds
directly, that is with a `direct` claim of their own
(`harvest.inclusion.placing_edges`): two records nothing attributes do not
place each other by citing each other (ADR-0043 as amended). The
reconciler's Task promotions written before #59 are no claims: they were
description matches, and a Task they name that today's rule finds in the
work's own metadata has that claim instead (HM-1, #66).
A Task `groups.yaml` does not know is never a claim (scrape-02); it knows every
completed Task iea-wind.org's Task directory lists, `state: completed`, so a
work from Task 14, 18, 23 or 24 keeps its Task (#66). Claims that support a
Task come first; two with the same label and Task are one.

`iea_task` and `groups` are the Tasks the claims support, so **every Task on a
record has a claim**, and a test holds the shipped catalogue to it. Their
provenance follows the Tasks shown (#54): `resolve()`'s entry for the sources'
union stands while every Task shown was stated by a source or a curator; a Task
only a claim supplies (a community route, or the work's own title) brings its
strongest claim's method, and the field takes the weakest, so a Task matched in
a title keeps the `pattern` badge (`materialize.task_provenance`, fixture `x-38`).
`inclusion_basis` is the strongest limb any claim counts towards, and
`inclusion_evidence` is those claims' labels as one sentence of clauses ("In the
Task 43 Zenodo community; on the Task 43 publications page.").

### Provenance encoding — read this before rendering anything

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

* Each entry describes **the value the record shows** (§5): a scalar's names
  the one system whose value won in `source_system`; a set-valued field's
  names every system that contributed to the union in `source_systems`, best
  ranked first, and has no `source_system`.
* `extraction_method` is `api` | `pattern` | `llm` | `curator`. `curator` is a
  value a curator set where no source states one, such as an access status
  (§7, "Access"); it renders as a neutral badge, never violet. A union carries
  the weakest method any contributor recorded.
* `llm` **requires** `model` and `prompt_version` — the model raises otherwise
  — and should carry `confidence`.
* Absent keys are omitted. An adapter's entry in an event is exactly
  `{"extraction_method": "api"}`; `resolve()` adds the system.
* `pinned: true` appears only on a pinned Tier-3 extraction.
* A value its winning system stated with no entry is `api`, naming that
  system (#60): Zenodo states `published_date` and `publisher` without saying
  how, and a record whose date is Zenodo's carries `{"extraction_method":
  "api", "source_system": "zenodo"}` for it. Only `extra`, `withdrawn` and
  `archived` keep just the entries their systems recorded.
* `resource_type` is derived (ADR-0040), and its provenance says how the
  *type* was known. When IEA Wind's own listing stated it (#56, §9c) it is
  `{"extraction_method": "api", "source_system": "ieawind", "listing": <the
  listing's URL>, "listed_as": <IEA Wind's words>}`: the listing is named.

`extras.source_system` names the system that describes the record ("Described
by"): the one whose title it shows, and `extras.source_id` and
`extras.source_key` are that system's own id and change token (§5), so the
three name one system's account, which a CKAN harvester can fetch again.
`extras.source_systems` lists every system that has read it ("Read from").
The record page shows none of them: its notes name and link the record each
system holds, and its Record history says when each was read and why it was
read again. None
of them says where the work is: that is `extras.published_at` (below, #61).

### Published at (#61, ADR-0040 §6 as amended)

`extras.published_at` is a JSON list of `{host, label, url}`, one per place
that holds the work or a copy of it: the repository, or the journal's site for
an article. `harvest/published.py` derives it at materialise time from what
each system states, best first: every system's `url` and `source_urls`, the
work's landing page (`source_url`) leading, then in `sources.yaml` precedence.
Not hosts: doi.org (a resolver), and the pages a system records as listing the
work (`extra.cited_on`, `extra.listed_on`, and every page of an iea-wind.org
DOI block written before `cited_on`), which are claims, not places. `host` is
the name of the `hosts` entry in `vocabulary.yaml` whose `hostnames` the URL's
hostname is, or is a subdomain of (the longest match), and `label` its name. A
host the register does not name has its bare hostname as `host`, and as
`label` the publisher the record states when a DOI registry gave the URL (the
journal's site), else the hostname. Name such a host in the register when a
record shows its hostname. Fixture `x-61`.

`owner_org`, which `harvest/institutions.py` matches against
`organizations.yaml`, has `{"extraction_method": "pattern", "basis": <what it
was matched from>}`: `publisher`, `container`, `first-author-affiliation`,
`author-affiliation`, `github-owner`, `extra.<research-org key>`, or `fallback`
when nothing matched (#60). One a source or a curator stated keeps the entry
`resolve()` gave it.

Every field whose `extraction_method` is `llm` **must render with a visible
"AI-inferred" origin** (ADR-0028, fixture `x-05`). The design system reserves
violet for exactly this. Being honest about which metadata is inferred is the
difference between a credible catalogue and one that gets dismissed the first
time someone spots a confidently wrong abstract.

---

## 8. The CKAN-compat gate

`uv run python -m harvest validate` — exits non-zero and prints **every**
violation, not the first.

| field | rule |
|---|---|
| `name` | `^[a-z0-9_-]{2,100}$`, unique, matches the filename stem |
| `title` | non-empty |
| `tags[].name` | `^[A-Za-z0-9._-]{2,100}$`, no duplicates. Use `tagify()` |
| `license_id` | present in `harvest.licenses.LICENSE_REGISTER` |
| `extras[].value` | **string**; keys non-empty and unique |
| `resources[].url` | present |
| `owner_org` | exists in `organizations.yaml` |
| `groups[].name` | exists in `groups.yaml` |
| `state` | `active` \| `deleted` \| `draft` |

Licences map through `harvest.licenses.map_license(raw) -> (license_id, mapped)`.
`mapped is False` means the source said something the table did not recognise:
`license_id` becomes `notspecified` **and the run report flags it** (fixtures
`zen-08`, `dc-09`). An *absent* licence also yields `notspecified` but with
`mapped=True` — nothing went wrong, the source simply said nothing. **Never
infer an open licence.**

---

## 9. Fixtures

Layout and capture instructions: `data/fixtures/README.md`. Inventory:
`data/fixtures/fixtures-catalogue.md` (specification — do not edit).

```
data/fixtures/<source>/raw/<id>.json     the upstream payload, VERBATIM
data/fixtures/<source>/<id>.json         the expectation
```

The expectation declares `"fixture_kind": "source_namespace"` (what `map()`
should produce: `identity_key`, `source_key`, `source`, `provenance`) or
`"record"` (a whole CKAN package). Reference implementations:
`data/fixtures/zenodo/zen-01-canonical.json` and
`data/fixtures/cross-cutting/x-08-ckan-invalid.json`.

`tests/test_fixtures.py` already walks the whole tree and validates every
fixture generically, so a malformed fixture fails immediately. Parametrize your
adapter test over your directory:

```python
@pytest.mark.parametrize("fixture", load_fixtures("zenodo"), ids=lambda f: f["fixture_id"])
def test_map(fixture):
    raw = RawObservation(
        source_system="zenodo", source_id=fixture["source_id"],
        source_key=fixture["source_key"],
        payload=json.loads((FIXTURES / "zenodo" / fixture["raw"]).read_text()),
    )
    mapped = ZenodoAdapter().map(raw)
    assert mapped.identity_key == fixture["identity_key"]
    assert mapped.source.model_dump(exclude_none=True) == fixture["source"]
```

**Every harvest change ships with its fixture.** New behaviour without one is
not finished.

---

## 9a. Reconciliation, annotations and link checking (track I)

Three modules sit on top of the event log and never bypass it.

**`harvest/annotations.py`** replays `data/annotations/*.yaml` into `annotated`
events, **idempotently** — the fingerprint is a hash of
`identity_key + actor + note + local`, deliberately excluding `observed_at`, so
a replay never depends on the clock. It refuses a file that sets `source:`,
validates `local` against `LocalNamespace`, and refuses an `iea_task` that is
not in `groups.yaml`. An annotation for an identity with no events is
**pending**, not applied (it would materialise a record with no source);
`allow_new: true` overrides. `check_pins()` fires one `pin_notice` per observed
source key when a pinned page's content hash moves (ADR-0038 §4.3, `x-09`);
the notice is stamped with the triggering scrape's `observed_at`, so replay is
reproducible.

**`harvest/dedupe.py`** merges identities that identity alone cannot. A merge is
two `annotated` events with `actor: "reconcile"` — the primary gains the other's
`source_urls` and a `local.links` entry, the secondary gains
`local.suppressed: true`. **Nothing is deleted and no identity key is
rewritten.** Automatic kinds need an explicit join key (`shared-doi`,
`related-identifier`, `preprint-pair`, `version-pair`), and a relation's
target is found by the inclusion rule's index (`inclusion.alias_index`: each
record's key, its DOI and its `alias_dois`), so a statement about a version
DOI is about the record that holds it (HM-10); the fuzzy kind
(`fuzzy-title`, `dc-08`) is **proposed only**, into
`data/state/merge-proposals.json` and the run report, and `--apply` will not
touch it. A version whose registry names its concept never reaches dedupe: it
is keyed on its concept on entry (§4). `version-pair` is the safety net for the
pairs `canonical_doi()` could not see: a version whose own record names no
concept, met where its concept's record was not, and a log written before the
canonicaliser read it (`x-12`, `x-41`). (The version records written before #52
and #63 were removed by `scripts/migrate_concept_dois.py`; nothing else in the
harvest deletes a log.)

**Which record is the primary is one rule's**, `harvest.dedupe.direction`, for
every candidate whatever joined it and whichever side stated the relation
(#63, ADR-0042 as amended, `x-41`). The first test that tells the two apart
decides:

1. **the concept beats a version**: the version's DOI is the concept's with a
   version suffix (`.v1`, `.1`); else the concept holds the version's DOI in
   its `alias_dois`; else a `HasVersion` / `IsVersionOf` says which, and no
   statement says the opposite. The suffix comes first because a registry can
   state the relation backwards: 4TU.ResearchData's concept states
   `IsVersionOf` its own `.v1`;
2. **the published version beats its preprint**, and a newer version an older,
   by `IsPreprintOf`, `IsPreviousVersionOf`, `IsObsoletedBy`, `IsSupersededBy`
   and their inverses;
3. **the publishing site beats a listing of it**: a record with a DOI of its own
   (the repository holding the work) beats one keyed on a source's id, which
   beats one keyed on a title hash;
4. **the original beats a copy**: the record declaring itself `IsIdenticalTo`
   or `IsVariantFormOf` the other is the copy, and so is the other of one
   declaring `IsOriginalFormOf` or `IsSourceOf`. `IsDerivedFrom`,
   `IsCompiledBy` and `Compiles` are no sameness at all: a derived work is
   another artifact, and stays its own record (HM-3);
5. otherwise the identity keys in order, so the same pair always comes out the
   same way. That is no judgement, and a person confirming a pair it decided
   may turn it round. Two DOI records no statement relates meet only as a fuzzy
   proposal, which is never applied.

`sources.yaml` precedence decides which source's value a record shows (§5), not
which of two records is the work: it is not a test. A merge decided by the
first two tests ends its evidence with what decided it ("…; the concept DOI is
listed and the version DOI is linked from it"). A candidate whose primary is
already merged into its secondary, which a rule change can leave behind, is
reported as a `dedupe_error` and not applied: applying it too would suppress
both records. Reversing the old merge is a person's decision
([[correct-a-record]] §6).

**`harvest/linkcheck.py`** checks every record's outbound URLs with the usual
etiquette and writes `data/state/link-check.json`. It never edits, withdraws or
deletes a record: a 404 means the page moved, and HTTP status in a byte-stable
record would churn `data/records/` every run.

---

## 9b. Task-table coverage (#41)

Some Tasks list their work in a table on iea-wind.org (Task 43: 37 rows, 32 with
a DOI). Every run reconciles each such table against the records it has just
materialised, so a publication that drops out of the catalogue shows up in that
week's report (fixture `iea-18`).

**No second scraper.** `IeaWindAdapter._read()` takes the table from the main
text its DOI sweep reads (`harvest.tasktables.read_tables`) and keeps it in
`adapter.tables` as `{url, iea_task, rows}`, each row `{title, doi?, year?, type?}`
(`type` is the row's "Publication Type" cell, §9c). A table is a
citation table when its header names a title or a DOI column. Only
record-bearing pages are read. Prose lists are not reconciled: their rows cannot
be told apart without the model.

**Matching is never a guess.** After materialise, `reconcile()` matches each row
against the records the site lists (not suppressed, `inclusion_basis` not
`none`):

1. **By DOI**: the record with that identity, the record it was merged into
   (ADR-0042, `matched_by: merge`), or the record holding the DOI among its
   `alias_dois` (#52, `matched_by: version`). A DOI whose record shares
   under half the words of the row's title (words of two letters or more, counted
   against the shorter title) is another work's DOI, and is not trusted.
2. **By normalised title**, when exactly one listed record carries it
   (`matched_by: title`).

`last-run.json → task_tables` holds one entry per table, in crawl order:

| field | holds |
|---|---|
| `rows`, `rows_with_doi` | the table's size |
| `rows_with_doi_held` | the table's figure: rows with a DOI that a listed record holds |
| `held` | the number of rows held under their own DOI |
| `held_under_another_doi` | each row held by another record: `held_as` and `matched_by` |
| `missing` | each row whose DOI no listed record holds, with its `cause`: dropped this run, deferred by the cap, suppressed by a curator, merged into an unlisted record, out of scope, or not in the catalogue |
| `unmatched` | each row nothing places, with the `reason`: no DOI and no listed title, a title two listed records share, or a DOI the catalogue lists under another title |

A table holding fewer than all of its DOI rows raises one
`task_table_rows_not_held` notice, naming those DOIs. Rows without a DOI never
raise it: they are mostly videos and talks the catalogue has no record of.

## 9c. IEA Wind's own words: its listing type, and its publications with no DOI (#56, #38)

**IEA Wind's listing type comes first** (ADR-0040 §3 as amended). Where
iea-wind.org lists a work, what it calls the work there is the best evidence of
its type, and the iea-wind.org adapter records it as
`source.extra.iea_listing`, `[{"type": <IEA Wind's words>, "listing": <URL>}]`,
library first, then Task tables:

* **a Task table's "Publication Type" cell** (`tasktables.read_tables`), given
  to the DOI's record only when the row's title is the work the DOI resolves to
  (`tasktables.same_work`), because a table's DOI is not trusted against its
  title (§9b, fixture `iea-20`);
* **the iea-wind.org/publications section** that lists it: Annual Reports,
  Recommended Practices, Technical Reports, Topical Expert Meeting (TEM),
  Datasheets.

`resource_types.listing_type` maps the words onto the vocabulary
(`_IEA_LISTING`, every value the listings used on 2026-12-15). A word it does
not know falls through to the next evidence; a library section it does not know
raises `iea_listing_type_unmapped`. The evidence order is then: the listing (`api`,
naming it); the registry's vocabulary (`api`); the title regex (`pattern`), which
refines a generic registry type but never a specific one; for a publication with
no DOI, its title and file name (`pattern`, `resource_types.document_name_type`),
then the kind Tier 3 read for it (`llm`); and the generic type.

**Publications with no DOI** (`harvest/wordpress.py`, fixture `iea-21`).
`sources.yaml → ieawind.wordpress.api` names the site's WordPress API. Each run
reads, a hundred at a time and all or nothing:

| endpoint | what it gives |
|---|---|
| `/doc_categories`, `/doc_tags` | the library's sections, and its tags ("Task 49") |
| `/dlp_document` | the library: one entry per publication, its sections, tags and file |
| `/media?mime_type=application/pdf` | every PDF the site holds, for a PDF a Task page links that the library does not list |

* **One record per publication**, `ieawind|wp-<id>`: the library entry's
  WordPress id, or the PDF's (media) id when only a Task page links it. Both are
  WordPress post ids and never collide. One file listed twice is one record. The
  record links to its file (`resources`) and never mirrors it.
* **A library entry whose file is a DOI** is not a record of its own. Its
  section, Task tags and route go to the DOI's record. If a publication the
  route already holds gains a DOI, it is observed once more carrying the DOI,
  and `dedupe`'s shared-DOI join folds it into the DOI's record (ADR-0042).
* **A PDF a Task page links** is a record when its title or file name states a
  type, or when Tier 3 read a kind for it from that page (committed cache only).
  One that states nothing — an agenda, a newsletter, a webinar's slides — is not,
  and raises `pdf_not_a_publication`.
* **Inclusion**: the route is `publications:<section slug>` for a library entry
  and `task-page:<task>` for a PDF a Task page links, whether or not the
  library lists it too; both are IEA Wind attributions (ADR-0043). A library
  tag "Task N" attributes the Task. Routes accumulate across a source's
  events, so a Task page that fails in a run read in part does not take its
  Task off a record it links (H5); the page drops out of `listed_on` until it
  is read again.
* **A listing that cannot be read in full** leaves the route out for the run: a
  `source_read_in_part` notice, and the source counts as read in part (#40).

---

## 10. Tier 3 and the LLM boundary

`harvest/extract.py` documents the interface precisely; the implementation is
Track H's. The boundary, restated because it is the easiest thing to erode:

* **Never where a structured API exists.** Zenodo, DataCite, Crossref, GitHub
  and OSTI return clean JSON. Tier 1 is deterministic, always.
* **Identifiers never come from the model.** Regex them out with
  `harvest.doi.extract_dois`, pass the list in as context, ask the model to
  *assign* them, then `resolve_or_drop` every one. Combined, hallucinated
  identifiers become structurally impossible rather than merely unlikely.
* **Extraction, not generation.** Copy titles and abstracts; never summarise.
* **Sanitise before the model sees anything** — `sanitize.html_to_text` after
  `trafilatura`. Prompt injection through a harvested page is a live attack
  surface for a system that then writes records.
* **The run never fails on LLM unavailability** (ADR-0031). `extract()`
  returns `None`; the page goes on `data/state/pending-extraction.json`; the run
  succeeds (fixture `x-07`). Somebody runs `make extract` later, or never.
* **The queue holds one entry per URL** (#37, fixture `iea-22`). A page queued
  again keeps its place and its first `queued_at`, and takes the latest
  `cache_key` and `reason`; a queue written before the rule collapses the same
  way the next time anything is queued. A page the iea-wind.org/publications
  route reads as JSON (§9c) is dropped from the queue
  (`harvest.extract.drop_pending`), with an `extraction_dequeued` notice.
* Cache key is `sha256(content + prompt_version + model_id)`, entries live in
  `data/cache/` and are **committed** — a rebuild replays the cache instead of
  re-inferring, which is the only reason a reproducible rebuild and an AI
  harvester can coexist.

---

## 11. What the site reads

Astro is a **renderer**. It never writes into `data/records/`, and no
framework-specific field ever enters the record format (ADR-0032). The record
you glob is the record CKAN will receive.

```js
// site/src/content.config.ts
import { defineCollection } from 'astro:content';
import { glob } from 'astro/loaders';

const records = defineCollection({
  loader: glob({ pattern: '*.json', base: '../records' }),
  // The Zod schema here IS the validate-ckan-compat gate, per ADR-0021:
  // slug rules, tag charset, licence register. Fail the build on a bad record.
});
```

| what | where | for |
|---|---|---|
| records | `data/records/*.json` via glob | list, record pages, JSON-LD, the search island's embedded listing |
| freshness | `data/state/last-run.json` → `finished_at` | the home page's status card ("last updated"); **warning state past 45 days** (fixture `r-08`), counted in UTC calendar days by the reader's browser, because the page is rebuilt only after a harvest |
| backlog | `data/state/last-run.json` → `pending_extraction` | the same card |
| sources not read in full | `data/state/last-run.json` → `sources.*.read`, `last_read`, `run_url` | the same card names each source a run had read and the latest could not, with the date it was last read, and each read in part; the phrase links to its definition on the Definitions page. Warning state when it names one that was not read (fixtures `r-10` … `r-13`, #40). A source no run has read is not named: the About page's status table says "never", and its status sentence links `run_url` |
| notices | `data/state/last-run.json` → `notices` | the curator's short monthly read |
| tasks | `groups.yaml` | task chips, task pages, facet labels |
| institutions | `organizations.yaml` | the record page's Institution row, and the names a search finds it by |
| hosts | `extras.published_at`, named in the harvest by `vocabulary.yaml` → `hosts` | the Published at facet and row; the site names no host itself |
| dead links | `data/state/link-check.json` → `dead_by_record` | optional "source link unreachable" note. **Never** in the record: HTTP status would churn byte-stable records |
| merge proposals | `data/state/merge-proposals.json` | curator review queue; not rendered publicly |

`extras.suppressed == "true"` means **retained but not listed** — the record
page and its URL still exist, and the record is excluded from listings, facets
and the homepage. It is what a merge does to the losing identity (§14, track I)
and what a curator does to a noise record. It is never deletion. A merged-away
record's page names the record it is listed as, in a "Listed as" row
(`extras.merged_into`), not a banner, and that record's page names it back in
an "Also catalogued as" row (found by following `merged_into` the other way;
`merged_from` is not exported). Each side shows the other by its DOI, linked to
its page here, so neither repeats it as a same-work related identifier
(`IsIdenticalTo`, a version relation), nor lists the link the merge wrote to the
other's landing page ("Catalogued as …", "Also catalogued as …" in
`extras.local_links`) under "Links" (check-render B.10).

Per-record rendering notes:

* `extras.provenance` → the **notes** every value cites (ADR-0028 as amended,
  #60; `site/src/lib/provenance.ts` builds the page's model,
  `site/src/lib/footnotes.ts` its notes). Each place the catalogue read about
  the work is one numbered note, linked once, with the date it was read: the
  record that describes it, a secondary source, each listing. How every other
  value was inferred is a note of its own with its evidence, and a curator's
  note on a value is a note too. A value cites the notes it rests on; the
  number's colour and a mark at the right of its row give its integrity
  (stated; a secondary source or a rule; AI; AI under 50% confidence; a red
  cross reserved for sources that disagree). A statement that says more than
  who made it is a note citing its source: a mapped licence's wording ("Zenodo
  writes it “BSD-3-Clause”"), quoted only when the system that stated the
  shown licence wrote it; the type IEA Wind lists it as. A software type's
  note gives the research-software rule's reason (a DOI, a Task, an IEA Wind
  route, a research repository), never the title. `site/src/lib/provenance.ts`
  lists the fields (`ORIGIN_FIELDS`).
* `extras.claims` → the Task row: each Task, citing the notes of the claims
  that put the work in it (its community, its Task's page, its own metadata),
  and for a work in no Task the "Included because" row, its other grounds
  (#10). "Catalogue entry" names the routes that found the work, each once:
  those that count, or all of them when none does. Claims with `basis: none`
  are not on the record page; the Not included page names them.
* Corrections go where a fix sticks: a value a system stated, at the record
  its note links (the Zenodo deposit, the GitHub repository, the OSTI record,
  the DOI's landing page); a listing, at the community, organisation or Task
  page its note links; what the catalogue inferred or a model guessed, through
  the catalogue's issue form ("Report a value the catalogue inferred wrongly",
  `.github/ISSUE_TEMPLATE/classification.yml`).
* The identity key and each system's id and change token are not on the page
  (`tests/test_site_registers_match.py` `NOT_SHOWN` says why). The Record
  history names each read of a source in words: the first, a read again after
  a catalogue update (the source key's `~mN` changed), the source's own
  update, a route that found it again.
* `resources` → "Files": each resource that is a file of the work's own. One
  whose URL a `published_at` host already links, or that is the DOI resolver
  (`harvest/published.py` `RESOLVERS`) for the record's own DOI, is left out,
  and with none left there is no "Files" row.
* `inclusion_basis: none` → the out-of-scope banner: the term, linked to the
  Not included page under that reason, the `inclusion_evidence` once, and a
  link to the rule on About; such a record has no "Included because" row. A
  curator's suppression → the banner headed by its term, linked likewise, with
  the curator's `suppressed_reason`. A merged-away record whose `merged_into`
  names no record here still has its "Listed as" row: "Not listed", linked to
  the Not included page under the merged-record reason (fixture `r-19`).
* A `cites` or `cited-by` claim naming a DOI a record here holds links to that
  record's page, and its DOI is not repeated under "Related".
* `extras.lifecycle_state == "withdrawn"` → the withdrawal banner,
  `role="status"`, at the top of `<main>`. **Keep the page and the URL.**
* `extras.curator_notes` → a note on a value is a note that value cites, with
  the upstream value still shown verbatim; a note on the record stands below
  the values, linked to its annotation file. Both truths on the page (`x-10`).
* `extras.access_status` → the Availability row, labelled from
  `vocabulary.yaml` (`unknown` reads "Not stated"), with `extras.access_basis`
  in its note and in the availability badge's tooltip on a card. Never imply a
  download that requires an account or is embargoed.
* `extras.published_at` → the catalogue's "Published at" facet, which counts a
  record under each of its hosts, the record page's "Open at …" button (its
  first host, where the work lives) and "Also at" row (the others), and the
  host a card's link names when the record has no DOI.
* `extras.iea_task` → task chips; resolve display names from `groups.yaml`.
* `extras.alias_dois` → the record's Version DOIs, under its DOI, once: in
  full up to ten, folded behind "Show all N" past that, searchable, and not
  repeated as `HasVersion` or `IsVersionOf` related identifiers (#52, fixture
  `r-14`).
* An `annotated` event whose `local` holds only `alias_dois` → its history line
  names the version DOIs it added ("Version DOIs added: …"); its note says
  where they came from.
* `extras.resource_type` and `extras.resource_kind` → **one** classification
  (#57, ADR-0040 as amended): one chip (the type), one "Type" row reading
  "Journal article (Publication)", and one Type facet whose headings are the
  kinds. A kind's generic type ("Dataset", "Report (unspecified)") stands
  without the bracket. A type the vocabulary does not define shows its raw
  value under its stored kind (fixture `r-15`).
* The facets are, in this order, task, availability, type (grouped by kind),
  year and Published at (`host`) (#75). The search island filters the
  embedded listing client-side from `data-*` attributes on each listed record;
  the query parameters are `task`, `availability`, `kind`, `type`, `year`,
  `host`, `q` and `page`, and `kind` and `type` filter as one (a record
  matches when either is checked). Licence and institution are not facets:
  the search text holds every name `organizations.yaml` gives the record's
  institution, and its licence's id, title and source wording. There is no
  search index.
* `/not-included/` (#39, linked from About) lists every record `allEntries()`
  holds and `catalogue()` does not: each with its routes (`routeLabel()` of a
  route claim's label, in `sources.yaml`'s `route_labels` words; linked to its
  `url`, with its `first_seen`, and tagged `generic-route` or `retired-route`
  from the claim's `discounted`) and its reason: `out-of-scope` by rule, by a
  curator (`suppressed_reason`, verbatim) or by a merge ("Merged into" the
  record listed instead). The same search island filters it on its own facets, `reason` and
  `route`. Its yield table counts, per route, the records found, listed and not
  listed; a record several routes found counts under each, and the last row
  counts every record once, which is the catalogue's own total. Its intro names
  only the reasons its records have, and each card labels its reason
  "Reason". Each unlisted record's page links to it. Fixture `r-16`. The
  sitemap, like the listing, holds the listed records only (`catalogue()`).
* `/dev/components` is `noindex`.

---

## 12. Commands

```sh
uv sync --frozen --dev                       # the pinned environment (ADR-0034)
uv run pytest                                # tests
uv run python -m harvest run                 # harvest → events → records → validate → report
uv run python -m harvest run --source zenodo # one source
uv run python -m harvest materialize         # replay data/annotations/ + data/events/ into data/records/
uv run python -m harvest validate            # the CKAN gate alone
uv run python -m harvest annotations         # replay data/annotations/*.yaml (idempotent)
uv run python -m harvest dedupe [--apply]    # propose / record cross-source merges
uv run python -m harvest linkcheck           # check every record's outbound links
uv run python -m harvest extract             # drain the Tier-3 pending queue
uv run python -m harvest report              # print data/state/last-run.json
uv run python -m harvest sources             # what is configured, and its adapter
```

`make harvest | materialize | validate | test | extract | build-tokens | site | gates`
wrap the same things.

`$HARVEST_ROOT` overrides the repository root everywhere, which is how the
tests keep out of the real `data/events/`.

---

## 13. Dependency discipline

Direct runtime dependencies are capped at **four**: `httpx`, `trafilatura`,
`pydantic`, `pyyaml`. Dev adds `pytest`. All pinned exactly; `.python-version`
pins CPython 3.12.8; `uv.lock` is committed; CI runs `uv sync --frozen`.

**No fifth dependency.** Not `beautifulsoup4` (the sanitiser is stdlib
`html.parser`), not `requests`, not `python-dateutil`, and above all **no LLM
SDK** — inference is one `httpx` POST to Claude's Messages API (ADR-0035).
If you are certain you need a fifth, that is an ADR, not a commit.

---

## 14. Track ownership

| Track | Owns | Stub |
|---|---|---|
| A | Zenodo | `harvest/adapters/zenodo.py` |
| B | DataCite | `harvest/adapters/datacite.py` |
| C | Crossref | `harvest/adapters/crossref.py` |
| D | GitHub | `harvest/adapters/github.py` |
| E | OSTI | `harvest/adapters/osti.py` |
| F | iea-wind.org (Tier 3) | `harvest/adapters/ieawind.py` |
| G | Wind Data Hub | `harvest/adapters/wdh.py` |
| #65 | arXiv (describes arXiv DOIs only) | `harvest/adapters/arxiv.py` |
| H | LLM extraction, cache, pending queue | `harvest/extract.py` |
| I | Reconciliation, merges, notices, link checking, `data/annotations/` replay, Task-table coverage | `harvest/dedupe.py`, `harvest/annotations.py`, `harvest/linkcheck.py`, `harvest/tasktables.py` |
| J | The Astro site | `site/` |

Each stub's docstring names its source key, its identity rule, its fixtures and
the traps specific to it. Read yours first.

**Shared files.** `harvest/models.py`, `identity.py`, `doi.py`, `licenses.py`,
`events.py`, `materialize.py`, `ckan_compat.py`, `sanitize.py`, `http.py` and
this document are the foundation. If your track needs a change to one of them,
make it additive and ship it with a test — another nine tracks are reading the
same file at the same time.
