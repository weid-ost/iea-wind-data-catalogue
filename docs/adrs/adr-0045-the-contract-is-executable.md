---
type: adr
id: ADR-0045
title: The contract is executable — models, schemas, tests and gates; never prose
status: accepted
date: 2026-12-16
deciders: [project author (OST)]
related: [adr-0021-canonical-record-is-a-ckan-package-dict, adr-0037-events-are-the-source-of-truth, adr-0044-the-harvest-is-a-staged-pipeline, add-a-source-adapter]
tags: [process, contract, testing]
---

# ADR-0045 — The contract is executable

## Status

**Accepted.** Retires `harvest/CONTRACT.md`, which CLAUDE.md named the third
authoritative document ("the interface document the code is written against").

## Context

`harvest/CONTRACT.md` had grown to 1,845 lines of rules about the adapters, the
source key, identities, the event log, the record, the run report and the site.
Nothing failed when it and the code parted. When they were compared on
16 December 2026, while the harvest became a staged pipeline (ADR-0044), the
prose was wrong in a dozen places: slug collisions it said were refused are
disambiguated; it listed source-key formats that are no longer written; it
described the one-pass harvest's time budgets; it said nothing consumed
`schema/ckan-scheming.json`; and append-only, the first rule of ADR-0037, was
checked nowhere. Three bugs it hid were found only by asserting it: the site
read a dead link's `reason` where the link checker writes `error`; the site
typed `dropped_dois` as strings where the harvest writes objects; and OSTI's
`query:no-match` route can never be written.

The owner's words: "If you have a contract, encode it so it can be asserted:
schema, a workflow file, tests, whatever is appropriate." And: "there should
never be a text contract in the first place."

## Decision

**There is no prose contract, and none may be written. A rule that matters is
asserted where breaking it fails.**

- **Shapes are models.** pydantic only (ADR-0033's four dependencies):
  `harvest/models.py` (observations, namespaces, provenance),
  `harvest/schemas.py` (`EventLine`: every line of `data/events/`),
  `harvest/record_schema.py` (each extra's type, claims, provenance,
  `published_at`), `harvest/report_schema.py` (`last-run.json`,
  `link-check.json`), and `schema/ckan-scheming.json`, held equal to
  `EXTRA_KEYS` and `EXTRA_TYPES` both ways.
- **Behaviour is tests.** `tests/test_adapter_conformance.py` runs over every
  registered adapter; `test_pipeline.py` holds the stages and their timing;
  `test_event_log_shape.py`, `test_source_keys.py`, `test_namespaces.py`,
  `test_identity_rules.py` and `test_discovery_routes.py` run over the committed
  log; `test_record_rules.py` and `test_run_report_shape.py` over the committed
  records and report, and the site's TypeScript types; `test_llm_boundary.py`
  and `test_repository_rules.py` over the code and the toolchain.
- **What only CI can see is a gate.** Append-only is checked against the pull
  request's base (`ci.yml`, "the event log only grows").
- **Explanation lives beside what it explains**: why, in the ADRs; how, in the
  module's docstring. Neither is a contract, and a docstring that disagrees with
  its test is a docstring bug.
- A disagreement found between the code and what was intended is a strict
  `xfail` naming it, until it is fixed, so it cannot be fixed silently or
  forgotten.

## Consequences

- An adapter author reads `harvest/adapters/base.py` and runs
  `tests/test_adapter_conformance.py`, which fails on the first rule broken.
- A rule nobody can assert is a rule nobody can rely on: it is either made
  assertable or dropped.
- More tests run over committed data, so a harvest that writes something the
  rules forbid fails CI on the commit that wrote it.

## Source

The files above; the CLAUDE.md "authoritative documents" list (item 3).
