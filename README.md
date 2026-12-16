# IEA Wind Data Catalogue

**Live catalogue: <https://weid-ost.github.io/iea-wind-data-catalogue/>**

A static, self-maintaining catalogue of IEA Wind datasets, publications and
software. It asks nothing of anyone: a weekly GitHub Actions job harvests the
places IEA Wind people already publish (Zenodo, DataCite, Crossref, GitHub,
OSTI, iea-wind.org, Wind Data Hub), records what it sees in an append-only
event log, materialises CKAN-shaped records, and deploys a static site to
GitHub Pages. No servers, no databases, ≈ $0/month.

## Quickstart

Requires [`uv`](https://docs.astral.sh/uv/) — it fetches the pinned CPython, so
you do not need Python 3.12 installed.

```sh
make sync        # install the pinned environment (uv sync --frozen --dev)
make test        # run the test suite
make harvest     # harvest every enabled source (MAX_CHANGES=N to override the cap on writes) → events → records → validate → report
make materialize # replay data/annotations/ + data/events/ into data/records/ (derived; delete it freely)
make validate    # the CKAN-compat gate
make site        # build the static site
make gates       # everything CI enforces: tests, CKAN gate, palette, tokens, a11y
make             # list every command
```

The underlying CLI is `uv run python -m harvest
{run,materialize,validate,annotations,dedupe,linkcheck,extract,report,sources}`.

## Repo layout

| Path | What |
|---|---|
| `sources.yaml` | the source register — the only configuration that matters |
| `organizations.yaml` / `groups.yaml` | CKAN-shaped institutions and IEA Wind Tasks; canonical data, not config |
| `schema/ckan-scheming.json` | the written definition of the custom fields; CKAN needs it on promotion day |
| `harvest/` | adapters, event log, materialiser, CKAN gate. Its contract is executable: the models in `harvest/schemas.py`, `record_schema.py`, `report_schema.py` and the tests that assert them |
| `data/events/` | **the source of truth.** Append-only JSONL, one file per identity |
| `data/records/` | derived CKAN package dicts. Regenerable — `make materialize` rebuilds them byte-for-byte |
| `data/annotations/` | the human-readable record of curatorial intent. Deliberately empty of samples — the worked templates are in `docs/examples/annotations/`, so a pending annotation here always means a curator is waiting on a harvest |
| `data/cache/` | committed LLM extraction cache, content-hash keyed |
| `data/state/last-run.json` | the run report, and the cron heartbeat — written on every run |
| `data/state/fetch-state.json` | conditional-GET validators, committed with the events they stand for, so an unchanged page answers 304 |
| `site/` | the Astro renderer, the gallery and the site gates |
| `design/` | DTCG design tokens, the palette derivation script, the design system |
| `data/fixtures/` | test and gallery fixtures; `fixtures-catalogue.md` is the specification |
| `data/README.md` | what the `data/` subtree is and the two rules that govern it |
| `docs/` | the documentation vault — **the authority** for every decision |

## Documentation

Start at **[`docs/index.md`](docs/index.md)** — the vault map.

- [`docs/architecture.md`](docs/architecture.md) — the system end to end, and the binding invariants
- [`docs/record-format.md`](docs/record-format.md) — the record and event schemas
- [`docs/adrs/`](docs/adrs/) — twenty-six ADRs, 0020–0045. **The authority.** Do not relitigate one without saying so
- [`docs/runbooks/`](docs/runbooks/) — thirteen procedures with exact commands

Background:

- [`docs/motivation.md`](docs/motivation.md) — why this exists, what it deliberately is not, and what it costs
- [`docs/decision-history.md`](docs/decision-history.md) — every requirement verbatim, what it settled, and what was proposed and rejected
- [`docs/ckan-promotion-path.md`](docs/ckan-promotion-path.md) — the CKAN/GCP architecture that was planned first, retained solely as the promotion path

Alongside:

- [`tests/test_adapter_conformance.py`](tests/test_adapter_conformance.py) — what every adapter must do, asserted; with [`harvest/adapters/base.py`](harvest/adapters/base.py) and [`docs/runbooks/add-a-source-adapter.md`](docs/runbooks/add-a-source-adapter.md)
- [`design/design-system.md`](design/design-system.md) — the visual system and the accessibility gate

## Two things to know before changing anything

1. **`data/events/` is the truth; `data/records/` is derived.** Never edit a record file —
   append an event and re-materialise. See
   [`docs/runbooks/correct-a-record.md`](docs/runbooks/correct-a-record.md).
2. **Source metadata is never edited, only annotated.** The catalogue reports
   what a source says, verbatim; local additions live in a separate namespace.
   See [ADR-0038](docs/adrs/adr-0038-source-metadata-is-never-updated-only-annotated.md).

## Licence

MIT for the code. Harvested metadata belongs to its sources; the catalogue holds
metadata and links only and never mirrors a file.
