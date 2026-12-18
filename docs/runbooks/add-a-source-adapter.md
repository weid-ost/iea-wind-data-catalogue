---
type: runbook
id: RUN-add-a-source-adapter
status: current
date: 2026-08-31
related: [adr-0026-change-detection-by-source-key, adr-0024-the-llm-boundary, adr-0031-the-harvest-never-fails-on-llm-unavailability, adr-0044-the-harvest-is-a-staged-pipeline, run-a-harvest-locally, record-format]
tags: [runbook, harvest, adapters]
last_executed: 2026-12-15
---

# Runbook — add a source adapter

**Goal:** a new source harvested, mapped, fixtured and reported, without
breaking the other seven.
**Prerequisites:** [[local-dev-setup]] done; read `harvest/adapters/base.py`, `tests/test_adapter_conformance.py` (what every adapter must do, asserted) and [[adr-0044-the-harvest-is-a-staged-pipeline]]
first — it is the interface document and it wins over this page.
**Governed by:** [[adr-0026-change-detection-by-source-key]],
[[adr-0024-the-llm-boundary]],
[[adr-0031-the-harvest-never-fails-on-llm-unavailability]],
[[adr-0044-the-harvest-is-a-staged-pipeline]].

---

## 1. Decide five things before writing code

1. **The source name.** One string that is simultaneously the module name
   (`harvest/adapters/<name>.py`), the class's `source_name`, the key under
   `sources:` in `sources.yaml`, and the `source_system` on every event. Those
   four must agree.
2. **The tier.** 1 = structured API (never a model), 2 = structured-ish, 3 =
   heterogeneous HTML (the only tier allowed a model). **If a structured API
   exists, the tier is 1** — see [[adr-0024-the-llm-boundary]].
3. **The source key.** One record-level change token whose semantics you own.
   Prefer a revision id or a metadata-updated field; verify it against a live
   payload rather than assuming. If nothing trustworthy exists, use
   `harvest.adapters.base.payload_hash` over **only the fields that mean
   something** — including `pushed_at`, a star count or a `retrieved_at`
   timestamp turns append-on-change into append-always and defeats the design.
4. **The identity rule.** DOI if there is one, put through
   `harvest.identity.canonical_doi(doi, payload)` first, so that a version DOI
   is keyed on its concept DOI wherever its registry names the concept,
   whichever repository minted it (`harvest.identity.canonical_doi`, #52, #63); else
   `source_system|source_id`; else the fragile title-hash, used knowingly. See
   [[record-format]] §1.
5. **The discovery routes, and whether each one is an IEA Wind attribution.**
   Every observation carries `discovered_via` — why this record was fetched, as
   `"<kind>:<value>"`. Most routes are an attribution by construction: an IEA
   Wind community, organisation or Task page, or a query that names IEA Wind.
   Any route that is **not** goes in `generic_routes` in `sources.yaml`, in the
   same change, because a record reached only that way has to earn its place by
   citing or being cited by something already in the catalogue
   ([[adr-0043-what-belongs-in-the-catalogue]]). Getting this wrong is how a
   company API directory and a wind-farm video game ended up in the catalogue.
   Every query route also needs a `route_labels` entry in `sources.yaml`, the
   reader's words for it ("Its DataCite record names IEA Wind"), which the
   record page and the Not included page show; `tests/test_claims.py` holds
   every query and retired route to having one (#60).

## 2. Register the source

Add a block to `sources.yaml`:

```yaml
  mysource:
    enabled: true
    tier: 1
    precedence: 45          # lower wins for scalars when several systems describe one identity
    source_key: "revision_id — bumped on metadata edit; verified 2026-08-31"
    api: "https://example.org/api/records"
    # anything else reaches the adapter as SourceConfig.options
```

`precedence` places the source in the composition order: DataCite 10, Crossref
20, Zenodo 30, OSTI 40, arXiv 45, WDH 50, GitHub 60, `ieawind` 90.
`DEFAULT_SOURCE_PRECEDENCE` in `harvest/events.py` is the fallback when a
caller passes no `sources.yaml`, and must name every source
(`tests/test_registers.py`). Lower wins for scalars;
set-valued fields union across all of them regardless.

## 3. Write the adapter

`harvest/adapters/mysource.py`:

```python
from typing import Iterable

from harvest.adapters.base import Adapter, SourceUnreachable, register, stamp
from harvest.http import HarvestClient
from harvest.identity import canonical_doi, identity_key
from harvest.models import FieldProvenance, MappedObservation, RawObservation, SourceNamespace
from harvest.sanitize import sanitize_html
from harvest.licenses import map_license

#: Folded into every source key, and bumped whenever map() starts keeping
#: something new, so the change reaches the records already harvested (ADR-0041).
#: 1 — first mapping.
MAPPING_VERSION = 1
PAGE_SIZE = 100
MAX_PAGES = 1000                              # a guard, never a budget


@register                                     # adds it to the registry
class MySourceAdapter(Adapter):
    source_name = "mysource"                  # == module name == sources.yaml key
    tier = 1
    source_key_semantics = "revision_id, bumped on metadata edit"

    def harvest(self) -> Iterable[RawObservation]:
        # Yield EVERYTHING the route lists, to its last page, unchanged records
        # included. Never count or time yourself: the fetch stage stops this
        # generator at max_records changed observations or at its deadline, and
        # an unchanged record costs nothing (fixtures x-26, x-64).
        # WHY these records were fetched. Set here, in harvest(), which is the
        # only place that knows; the stages carry it onto the event so map()
        # stays pure (ADR-0043).
        route = "query:iea-wind"
        listed: set[str] = set()
        with HarvestClient(fetch_state=self.fetch_state) as client:
            for page in range(1, MAX_PAGES + 1):
                result = client.get(self.config.get("api"),
                                    params={"q": "IEA Wind", "page": page, "size": PAGE_SIZE})
                if not result.ok:
                    why = result.error or f"HTTP {result.status_code}"
                    if page == 1:
                        raise SourceUnreachable(why)        # nothing could be read
                    self.unread.append(f"{route} page {page}: {why}")   # read in part
                    break
                items = result.json()["records"]
                ids = {str(item["id"]) for item in items}
                for item in items:
                    yield RawObservation(
                        source_system=self.source_name,
                        source_id=str(item["id"]),
                        source_key=stamp(str(item["revision_id"]), MAPPING_VERSION),
                        url=item.get("links", {}).get("html"),
                        payload=item,                      # VERBATIM. No cleaning.
                        discovered_via=[route],
                    )
                # The last page: a short one, or one the listing already
                # returned, so a server that ignores `page` cannot loop the run.
                if len(items) < PAGE_SIZE or ids <= listed:
                    break
                listed |= ids

    def map(self, raw: RawObservation) -> MappedObservation:
        metadata = raw.payload["metadata"]
        canonical = canonical_doi(metadata.get("doi"), raw.payload)
        license_id, _ = map_license(metadata.get("license"))   # the record re-derives "mapped"
        return MappedObservation(
            identity_key=identity_key(doi=canonical.doi,
                                      source_system=self.source_name,
                                      source_id=raw.source_id),
            source_system=self.source_name,
            source_id=raw.source_id,
            source_key=raw.source_key,
            source=SourceNamespace(
                title=metadata["title"],
                notes=sanitize_html(metadata.get("description")),
                doi=canonical.doi,
                alias_dois=list(canonical.aliases) or None,
                url=raw.url,
                source_urls=[raw.url] if raw.url else [],
                license_raw=metadata.get("license"),
                license_id=license_id,
            ),
            provenance={
                "title": FieldProvenance(extraction_method="api"),
                "license_id": FieldProvenance(extraction_method="pattern"),
            },
        )
```

### `harvest()` — talk to the source

- Takes no cap and keeps no clock. Yields every observation the configured
  routes list, unchanged records included, each listing read to its **last
  page**: a short page, the total the source states, or a page whose records
  the listing already returned ends it (`harvest/adapters/base.py`, "Reading a listing"). The fetch
  stage (`harvest fetch`, `harvest/stages.py`) writes what it yields to
  `.harvest/fetched/<source>/`, skips what the event log already records, and
  stops the generator once `max_records` changed observations are pending or
  its turn of the deadline passes; what it did not read waits for the next run
  (fixtures `x-26`, `x-64`; [[adr-0044-the-harvest-is-a-staged-pipeline]]).
  Unchanged records cost nothing.
- Past the deadline a request is not sent: it comes back as a failed
  `FetchResult` (`harvest.http.DeadlinePassed`), exactly like a timeout. Your
  adapter must already degrade on a failed fetch (Failing, below), so it
  needs no code for the deadline.
- `payload` is the upstream response **verbatim**. No cleaning, no
  interpretation, no mapping — what you yield here is what
  `data/fixtures/<source>/raw/<id>.json` holds.
- Use `harvest.http.HarvestClient`. It sends the project User-Agent, honours
  `robots.txt` per host, throttles to 5 req/s, and **never raises** on a
  transport error. Network etiquette is not yours to reinvent.
- A page is asked conditionally only if you pass `fetch_state=self.fetch_state`
  to your `HarvestClient`, as the sample does, and kept the page with
  `self.fetch_state.keep(result, memo)`; a 304 for it hands `memo` back
  instead of a body. Read `harvest.http.FetchState` and the `harvest/http.py` module docstring,
  before you keep one: a 304 you cannot serve loses records without a trace.
- **Don't believe an implausible listing.** If a route can answer something
  that cannot be true (a community listing the size of all of Zenodo, a
  member that does not name its community), check it before using any of it.
  Refuse it whole: add a line to `self.unread` and a dict to `self.alarms`
  saying what was seen, why it was refused, and what to do. `harvest record`
  exits 3, and CI fails its `alarm` job after committing and deploying the run
  (`Adapter.alarms`; `harvest.report_schema.Alarm`; fixtures `zen-15`,
  `zen-16`, #89).
- **Metadata and links only. Never mirror a file.**
- If you open your own client, implement `close()` — the stages always call
  it, including on failure.
- **Never resolve a DOI over the network yourself.** Name the DOIs an
  observation needs resolved in `cites(raw)`; the describe stage asks their
  registries, once each a run, and the infer stage reads the answers
  (`tests/test_adapter_conformance.py`).
- **If the source is an authority for some DOIs** (it minted them, or it holds
  the work and states what the registry's copy does not), it is asked in its
  own turn of the describe stage (`harvest describe`, `harvest/describe.py`).
  Give the adapter a static `describes(doi, described_by) -> bool`, and
  `describe_batch`, `describe_url(dois)` and `describe_observe(dois, url)`:
  one request for a batch of DOIs (arXiv's API takes many; DataCite,
  Crossref and Zenodo take one), and the observations its answer holds. A
  request that fails goes in `self.unread`, and its DOIs count as not
  reached, never as not found.
  The authorities are named in `harvest.registry.AUTHORITIES`, their turns in
  `harvest.describe.TURNS`, and each turn's share of the deadline in
  `sources.yaml -> pipeline -> describe_weights`. Read `harvest/describe.py`
  and `harvest/describe.py` (the describe stage) first; an adapter with
  no route of its own, like arXiv, only describes, and its `harvest()`
  yields nothing.

### The other hooks the stages call

Each has a default that suits a source that describes the works it lists, so
most adapters override none of them (`harvest/adapters/base.py`, asserted by `tests/test_adapter_conformance.py`;
`harvest/adapters/base.py`):

- `fetch_unit` — `"record"` (one observation a work, counted against
  `max_records` in the fetch stage; the default) or `"crawl"` (one observation
  for the whole read, its records counted where `assemble()` builds them, as
  iea-wind.org).
- `describes_work` — `True` by default. `False` for a source whose
  observation of a DOI only says a page cites it (iea-wind.org): the infer
  stage then writes that DOI's record only once an authority has described
  it, so a record is never all page and no description (#78).
- `cites(raw)` — the DOIs an observation needs described before it can be
  recorded. Default: none.
- `title_queries(raw)` — titles to search Crossref for, for citations named by
  title alone (iea-wind.org's table rows with no DOI). Default: none.
- `assemble(raws, registry)` — the infer stage's half: turn what was fetched,
  and what the describe stage found (`registry`), into observations to record,
  or a `Deferral` naming what one waits for. Default: each through
  `complete()`.
- `complete(raw, registry)` — `raw` if every DOI it cites resolves; nothing,
  logged as a dropped DOI, if one is "not found" (both DataCite and Crossref
  said so); a `Deferral` if the describe stage did not reach one.
- `recorded(raw, events_dir)` — would recording `raw` write nothing? The fetch
  stage asks, so an unchanged observation is neither written nor counted.
- `registry_client()` — the client `run_adapter` asks the registries with when
  it is given no registry. The scheduled harvest never uses it.

`harvest.adapters.base.run_adapter(adapter, …)` composes the fetch, infer and
record stages for one source in memory, over a work directory that lasts as
long as the call, with its `registry` argument (or, failing that, a live one on
`registry_client()`) standing in for the describe stage. The tests use it;
the scheduled harvest runs the stages as separate steps instead.

### `map(raw)` — interpret one payload

**Pure.** No network, no clock, no filesystem, no globals. This is what the
fixture tests call, and purity is the only reason they run offline. If you need
"now", it is already on `raw.fetched_at`.

`map()` must **not**:

- write an event — the record stage does that, once, for everyone;
- check whether something changed — the stages do that too;
- resolve a DOI over the network — name it in `cites()`; the describe stage
  asks, and `assemble()`/`complete()` read the answer;
- invent a value the source did not state. **An absent licence is
  `notspecified`, and the record carries no `license_mapped`; a licence the
  register does not recognise is `notspecified` + `license_mapped: false`,
  listed in the run report's `unmapped_licenses`. Never a guess. Never infer
  an open licence.**
- match Task names in free text. A Task a title, keyword, publisher or
  description names is read at materialise time by `harvest.claims`, for every
  source alike (#59, #66). Nor write the Task `sources.yaml` says a route
  stands for into the block: record what the source states (the communities
  a Zenodo record is in, the route that found it) and let `harvest.claims`
  read the register at materialise time, so editing it needs no re-harvest
  (H4). `map()` states `iea_task` only where the source names the Task
  itself, as an iea-wind.org Task page does.

### Failing

```python
raise SourceUnreachable("listing endpoint requires a token (Spike 4)")
```

Raise `SourceUnreachable` only when nothing could be read. A page, query or
community that fails while the source otherwise answers is not a reason to
stop: append a line saying which and why to `self.unread`
(`"query:x page 3: HTTP 503"`) and go on, as the sample does. The run report
then shows the source as read in part (#40), and the pages already read are
kept.

The fetch stage (`harvest.stages.fetch_source`) catches `SourceUnreachable`
(→ `reachable: false`), `NotImplementedError` (→ `implemented: false`) and
**every other exception** (→ `reachable: false` with the exception text),
records it in the source's report, and lets the other sources finish. What it
fetched before the failure is kept, but the source's fetch state is not, so
the next run reads it in full. A `map()` that throws on one record loses that
record, not the source.

## 4. Ship the fixtures — this is not optional

**Every harvest change ships with its fixture. New behaviour without one is not
finished.**

`data/fixtures/README.md` describes the layout; `data/fixtures/fixtures-catalogue.md` is
the inventory and the specification: **every fixture has a row there**, added
in the same commit (below). Capture the real
payload rather than inventing one:

```sh
mkdir -p data/fixtures/mysource/raw
curl -sS -H 'Accept: application/json' \
  -A "$(uv run python -c 'import harvest; print(harvest.USER_AGENT)')" \
  https://example.org/api/records/123 \
  | python -m json.tool > data/fixtures/mysource/raw/mys-01-canonical.json
```

Then write the expectation, `data/fixtures/mysource/mys-01-canonical.json`:

```jsonc
{
  "fixture_id": "mys-01-canonical",
  "fixture_kind": "source_namespace",
  "case": "Published dataset, DOI, licence, files",
  "identity_key": "10.5072/zenodo.1234567",
  "source_id": "123",
  "source_key": "3",
  "raw": "raw/mys-01-canonical.json",
  "source": { "…": "the SourceNamespace fields map() should produce" },
  "provenance": { "title": { "extraction_method": "api" } }
}
```

The suite names the sources, so add yours to its lists in the same change:

- `SOURCE_DIRS` in `tests/test_fixtures.py`, which walks only the directories
  it names and validates every fixture in them generically, so a malformed one
  fails immediately. Until your source is there, its fixtures are not walked,
  and their catalogue rows fail as rows without a fixture;
- `EVERY_SOURCE` in `tests/test_registers.py` and in `tests/conftest.py`,
  which `sources.yaml`, `DEFAULT_SOURCE_PRECEDENCE` and the run report are
  checked against.

And the registers that name a source, each in the same change.
`tests/test_registers.py::TestANewSourceJoinsEveryRegister` fails until the
source is in every one that each source joins (precedence, the labels, the
scheming choices, and a host pattern unless it is a DOI registry); the last
three depend on what the source is:

- `DEFAULT_SOURCE_PRECEDENCE` in `harvest/events.py` (§2);
- the `source_system` choices in `schema/ckan-scheming.json`, or the CKAN
  promotion refuses the records;
- `SOURCE_LABELS` in `harvest/access.py` and in `site/src/lib/record.ts`, the
  name a reader sees in the access basis and in every claim (a name of several
  words takes "the" there: "Listed by the Wind Data Hub"), which
  `tests/test_site_registers_match.py` keeps equal;
- `AUTHORITY_LABELS` and `SYSTEM_HOSTS` in `site/src/lib/record.ts`, which a
  record's notes use to name the source and link it (#60);
- `vocabulary.yaml` → `hosts`, if the source holds works, so that "Published
  at" names it rather than showing its hostname (#61);
- `REPOSITORIES` in `harvest/access.py`, only if the source holds works and
  states their access conditions: otherwise its statement is never read
  ([[record-format]] §4.6); and `SERVES_FILES` there if its records list the
  work's files with links, which then state the work open (#65), and
  `HOLDS_NO_COPY` if it writes a status only because it holds no copy.

Then add your own parametrised test:

```python
from conftest import load_fixtures   # tests/conftest.py; pytest puts tests/ on sys.path


@pytest.mark.parametrize("fixture", load_fixtures("mysource"), ids=lambda f: f["fixture_id"])
def test_map(fixture):
    raw = RawObservation(
        source_system="mysource", source_id=fixture["source_id"],
        source_key=fixture["source_key"],
        payload=json.loads((FIXTURES / "mysource" / fixture["raw"]).read_text()),
    )
    mapped = MySourceAdapter().map(raw)
    assert mapped.identity_key == fixture["identity_key"]
    assert mapped.source.model_dump(exclude_none=True) == fixture["source"]
```

Cover the canonical case **and** the edge cases the catalogue names for your
source — for an existing source, the rows in `data/fixtures/fixtures-catalogue.md`
are the required set, not a menu. The catalogue is checked in both directions
(`tests/test_fixtures.py::TestTheCatalogueMatchesTheTree`), so a new fixture
without a row fails the suite just as a row without a fixture does. **Add the
row in the same commit as the fixture.**

If your fixture is invented rather than captured, say so in the expectation
*and* in the raw payload — the word `INVENTED`, plus why — and put its
identifiers on the reserved DataCite test prefix `10.5072`, which does not
resolve. `tests/test_fixtures.py` enforces the first; the reason for the second
is that a fixture bound to a live DOI makes a claim about somebody's real work.

## 5. Verify

```sh
make test
uv run python -m harvest sources                             # your adapter appears
uv run python -m harvest run --source mysource --dry-run --no-annotations --no-materialize
                                                             # runs every stage over your source, appends no events
uv run python -m harvest report                              # seen / changed / errors for your source
uv run python -m harvest run --source mysource               # for real
make materialize && make validate
```

`--dry-run` alone appends no `scraped` events, but the run still replays
`data/annotations/` and checks pins, which can append events, and still
rewrites `data/records/`; the two other flags stop both
([[run-a-harvest-locally]] §3). A dry run leaves what it fetched pending in
`.harvest/`, where the next run picks it up; that directory holds no catalogue
data, so deleting it for a clean start is always safe.

Then run it until it reports `pending: 0` and `deferred: 0` (a first run
fetches at most `--max-records`, 50 by default, changed observations a source,
and the rest wait), and once more: that run must report `changed: 0` and leave
`data/events/` untouched. If it does not,
your source key includes something that churns — go back to §1.3.

## 6. Checklist

- [ ] `sources.yaml` entry, with a `source_key:` string that describes the real
      semantics and a `precedence:`
- [ ] `MAPPING_VERSION` at the top of the module, folded into the source key
      with `harvest.adapters.base.stamp`, and **bumped whenever the adapter
      starts recording something new, or yields something different for a
      page it has already read** — otherwise the change never reaches the
      records already harvested, and pages that answer 304 keep yielding the
      old result ([[adr-0041-a-mapping-improvement-must-reach-the-existing-corpus]]).
      Nothing else discards the source's fetch state: a comment or a refactor
      costs no full read
- [ ] every observation carries `discovered_via`, and any route that is not an
      IEA Wind attribution is listed in `generic_routes`
      ([[adr-0043-what-belongs-in-the-catalogue]])
- [ ] `harvest/adapters/<name>.py`, `@register`, `source_name` matching in four
      places
- [ ] `harvest()` reads every route to its last page, uses `HarvestClient`
      with `fetch_state=self.fetch_state`, yields verbatim payloads, raises
      `SourceUnreachable` only when nothing could be read, and lists any
      other failure in `self.unread`
- [ ] DOIs through `canonical_doi()` before `identity_key()`
- [ ] the source added to `SOURCE_DIRS`, both `EVERY_SOURCE`s and every
      register §4 lists, and to `REPOSITORIES` (and `SERVES_FILES`) if it
      states access
- [ ] a `route_labels` entry in `sources.yaml` for every query route
- [ ] a `describes` rule, `describe_url` and `describe_observe`, and a place
      in `AUTHORITIES`, `TURNS` and `describe_weights`, if it is an authority
      for some DOIs
- [ ] every DOI an observation needs resolved named in `cites()`, never
      resolved over the network by the adapter
- [ ] `map()` is pure — no network, no clock, no filesystem
- [ ] identity rule documented in the class docstring
- [ ] fixtures for the canonical case and every edge case listed for the source
- [ ] a parametrised test over your fixture directory
- [ ] once a run reports `pending: 0` and `deferred: 0`, the next reports `changed: 0`
- [ ] `make validate` green
- [ ] `harvest()` yields everything its routes list and neither counts nor times itself: the fetch stage may stop it at `max_records` or its deadline, and a request the deadline stops is a failed fetch it already degrades on; no per-source cap in `sources.yaml` — the only cap is `max_records` (`sources.yaml -> pipeline`, `--max-records`)

---

**Last executed:** 2026-12-15 — checked against the code: `harvest()` takes no
cap, the suite's source lists, `canonical_doi()`, the licence rule, the
`unread` rule and the `--dry-run` caveat are as described. Checked again after
wave C merged: the registers arXiv had to join (#65), the describe step (#53),
route labels (#60), hosts (#61) and the Task rule (#59, #66) are listed. The sample adapter
was run against a fake listing whose third page fails: 200 observations,
`unread: ['query:iea-wind page 3: HTTP 503']`, source key `3~m1`, a DOI'd
record keyed on its DOI and one without keyed `mysource|150`. No new adapter
shipped by this runbook's author. First verified 2026-08-31.
