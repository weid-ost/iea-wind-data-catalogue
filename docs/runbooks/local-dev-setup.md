---
type: runbook
id: RUN-local-dev-setup
status: current
date: 2026-08-31
related: [adr-0033-harvester-language-python, adr-0034-toolchain-pinning-and-no-auto-updates, run-a-harvest-locally, run-the-site-locally]
tags: [runbook, setup]
last_executed: 2026-08-31
---

# Runbook — local development setup

**Goal:** a clean clone to a green test suite in under five minutes.
**Prerequisites:** `git`, `uv`, and (for the site only) Node.
**Governed by:** [[adr-0033-harvester-language-python]],
[[adr-0034-toolchain-pinning-and-no-auto-updates]].

---

## 1. Install `uv`

`uv` fetches a standalone CPython build, so you do **not** need Python 3.12.8
installed already. That is the whole point of pinning the interpreter.

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh    # macOS / Linux
```

Verify:

```sh
uv --version
```

## 2. Clone and install the pinned environment

```sh
git clone https://github.com/weid-ost/iea-wind-data-catalogue.git
cd iea-wind-data-catalogue
make sync
```

`make sync` runs `uv sync --locked --dev`. **`--locked` is deliberate**: a
`uv.lock` that no longer matches `pyproject.toml` fails loudly, instead of
being silently rewritten (plain `uv sync`) or installed as it stands
(`--frozen`, which never checks it). If it fails, the lockfile and
`pyproject.toml` genuinely disagree, and that is a change someone must make on
purpose with `uv lock` — do not "fix" it by dropping `--locked`.

This creates `.venv/` with CPython 3.12.8 and exactly five packages' worth of
direct dependencies: `httpx`, `trafilatura`, `pydantic`, `pyyaml`, plus `pytest`
for development.

## 3. Verify

```sh
make test
```

Expect a green run — `2080 passed, 476 skipped` at the time of writing. (The
skips are the fixture-kind parametrisations stepping over fixtures of the other
kinds; nothing is being avoided.)

Then confirm the CLI is wired up:

```sh
uv run python -m harvest --version
uv run python -m harvest sources
```

`sources` prints one line per configured source. On a foundation-only checkout:

```
arxiv      tier 1  enabled  harvest.adapters.arxiv.ArxivAdapter
crossref   tier 1  enabled  harvest.adapters.crossref.CrossrefAdapter
datacite   tier 1  enabled  harvest.adapters.datacite.DataCiteAdapter
github     tier 1  enabled  harvest.adapters.github.GitHubAdapter
ieawind    tier 3  enabled  harvest.adapters.ieawind.IeaWindAdapter
osti       tier 1  enabled  harvest.adapters.osti.OstiAdapter
wdh        tier 2  enabled  harvest.adapters.wdh.WindDataHubAdapter
zenodo     tier 1  enabled  harvest.adapters.zenodo.ZenodoAdapter
```

Eight sources. The only cap is `max_records`, the changed observations one
source may have pending (`sources.yaml -> pipeline`, `--max-records`), one
value for every source; there is no per-source setting
([[run-a-harvest-locally]] §2). arXiv has no listing of its own: it only
describes, in the describe stage, the arXiv DOIs the catalogue holds or a
fetched observation cites (#65), so on a clone with no events it asks
nothing.

Finally, confirm the gate runs:

```sh
uv run python -m harvest validate
# validate-ckan-compat: OK — 30 record(s)
```

Thirty on a fresh clone, because `data/records/` is committed: it is *derived* from
`data/events/` — delete it and `make materialize` rebuilds it byte-for-byte — but the
2026-09-01 harvest is in the tree, so a clone has a catalogue in it and the site
builds without harvesting anything. On a foundation-only checkout, before any
adapter had run, the same command printed `OK — 0 record(s)`, and that was
correct too.

## 4. Everything you can run

```sh
make            # the help target — lists every command with its description
```

| Command | Does |
|---|---|
| `make sync` | install the pinned environment (`uv sync --locked --dev`) |
| `make harvest` | run the four harvest stages over every enabled source (`MAX_RECORDS=N` overrides the cap per source) and materialise |
| `make materialize` | replay `data/events/` into `data/records/` |
| `make validate` | the CKAN-compat gate alone |
| `make test` | `uv run pytest` |
| `make extract` | drain `data/state/pending-extraction.json` |
| `make build-tokens` | regenerate the palette and re-verify WCAG contrast |
| `make site` | `cd site && npm ci && npm run build` |
| `make gates` | everything CI enforces: tests, CKAN compat, tokens, a11y |
| `make clean` | remove derived artifacts — **never touches `data/events/`** |

The underlying CLI, if you prefer it:

```sh
uv run python -m harvest run [--source X] [--max-records N] [--dry-run] [--no-materialize]
uv run python -m harvest fetch | describe | infer | record    # one stage at a time (run-a-harvest-locally §1)
uv run python -m harvest materialize [--no-prune]
uv run python -m harvest validate
uv run python -m harvest extract [--limit N]
uv run python -m harvest report
uv run python -m harvest sources
```

Global flags: `--root PATH` (repository root), `-v` / `--verbose` (debug logging).

## 5. Node, for the site only

Skip this unless you are working on `site/`. See [[run-the-site-locally]] for the
pinned version and the commands.

## 6. Useful environment variables

| Variable | Effect |
|---|---|
| `HARVEST_ROOT` | overrides the repository root everywhere — how the tests keep out of the real `data/events/` |
| `HARVEST_LLM_TOKEN` | your short-lived Claude token for a local backfill or queue drain: `$(ant auth print-credentials --access-token)` after `ant auth login` ([[drain-the-pending-extraction-queue]] §2). Unset, Tier-3 pages queue |
| `HARVEST_LLM_MODEL` | model id; leave unset for `claude-haiku-5-5`, the one CI uses, so the cache keeps one lineage |
| `HARVEST_LLM_ENDPOINT` | Claude's API base URL; leave unset (`https://api.anthropic.com`) |

`HARVEST_ROOT` is the safest way to experiment. Point it at a scratch directory
containing copies of `sources.yaml`, `groups.yaml`, `organizations.yaml` and
`schema/` and you can append events, materialise and validate without touching
the real repository:

```sh
mkdir -p /tmp/drill/schema
cp sources.yaml groups.yaml organizations.yaml /tmp/drill/
cp schema/ckan-scheming.json /tmp/drill/schema/
HARVEST_ROOT=/tmp/drill uv run python -m harvest materialize
```

## 7. Before you commit

```sh
make test
make validate
```

And read [[release-checklist]] if you are about to ship rather than iterate.

---

**Last executed:** 2026-08-31 — clean install, `make test` green,
`harvest sources` and `harvest validate` as shown above.
