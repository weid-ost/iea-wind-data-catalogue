# Rendering fixtures

The gallery's data, and the site's fallback content before the first harvest.
The inventory these implement is `data/fixtures/fixtures-catalogue.md` §"Rendering-only
fixtures" — `r-01 … r-14` and the whole `rep-NN` family, each with its own row.
That file is the specification and is not edited here.

```
data/fixtures/rendering/
├── <id>.json           a CKAN package inside the standard fixture wrapper
├── raw/<id>.json       the upstream-shaped payload it corresponds to
└── ui/<id>.json        fixtures that are NOT records (r-07 … r-13)
```

## `<id>.json` — records

`fixture_kind: "record"`, so `tests/test_fixtures.py` validates every one of
them against the CKAN-compat gate, and `site/src/content.config.ts` validates
them again through the same Zod schema the real records go through. A rendering
fixture that CKAN would refuse is a broken fixture, not an interesting one.

Two families:

- **`r-NN-…`** — the pathological cases from the catalogue: a 300-character
  title, a record with nothing but a title and a DOI, five tasks at once, a
  withdrawn record, mixed scripts, and the single search result.
- **`rep-NN-…`** — representative, *ordinary* records, one per source system and
  one per interesting-but-not-broken state (LLM-inferred fields, a retraction, a
  curator note, an embargo, restricted access). They exist so the site builds
  and looks like itself before `data/records/` is populated, and so the gallery shows
  what normal looks like next to what awkward looks like.

Some carry an `events` array: a hand-written event log for the record-history
component, used only when `data/events/<slug>.jsonl` does not yet exist.

## Everything here is invented — including the identifiers

**These payloads are hand-built.** There is no upstream artifact with a
fabricated 300-character title, so there is nothing to capture. They are shaped
like the API responses they imitate and they are consistent with the expectation
beside them, but they are *not* verbatim captures and they are **not** a
reference for what a real Zenodo, OSTI or Crossref response looks like — the
adapter tracks capture their own, per `data/fixtures/README.md`.

**The identifiers are invented too, and that took a correction.** These records
were originally bound to live third-party DOIs, which meant the gallery
published a retraction flag over a real, unretracted *Wind Energy* paper, a
"withdrawn upstream" banner over a live Zenodo dataset, and a handful of
invented papers attributed to named, identifiable researchers
(fixture-compliance-01). Every DOI here now sits on the reserved DataCite test
prefix **`10.5072`**, which does not resolve; every Zenodo record URL points at
`sandbox.zenodo.org`; the OSTI and GitHub identities are out-of-range or
`example-org`; and no author name belongs to a real person.

`tests/test_fixtures.py::test_rendering_fixtures_only_cite_reserved_identifiers`
keeps it that way: it fails on any DOI in this directory outside `10.5072/`, and
on any `https://zenodo.org/` URL. If you add a fixture here, mint its identifier
inside that space.

## `ui/` — fixtures that are not records

`r-07-empty-search` is a search that returns nothing, `r-08-stale-banner` is a
`data/state/last-run.json` older than 45 days, and `r-09-dead-link` is a
`data/state/link-check.json` in which one record's source link no longer responds.
`r-10` to `r-13` are run reports for each way the latest harvest can have read
its sources (#40): every one in full, one it had read before and could not,
one no run has read, and one read in part. Each also holds the `last_read` map
the run before it carried, the moment the gallery renders it at, and the
sources its status card names then (`expected_named`; r-08 has `expected_age`,
the line its card shows). `tests/test_runreport_and_cli.py` builds each report
from that map through `harvest.runreport.RunReport`, so the gallery shows what
the harvest writes, and `site/scripts/check-render.mjs` holds the gallery's
cards to what the fixtures expect.
None is a CKAN package, so they live one directory down, where the generic
record validation — which globs `data/fixtures/rendering/*.json` and validates each
as a package — does not claim them. They declare `fixture_kind: "ui_state"`,
which is a recognised kind in `tests/test_fixtures.py`, and they are read by
`site/src/lib/state.ts` (`uiFixture`). The rest of the fixture contract does
apply to them: id, kind, `case`, and the invented-payload disclosure.
