---
type: adr
id: ADR-0028
title: Provenance display — machine-inferred fields are visibly marked
status: accepted
date: 2026-08-31
deciders: [project author (OST)]
related: [adr-0024-the-llm-boundary, adr-0025-the-extraction-cache-is-committed, adr-0039-design-system, record-format, run-the-a11y-gate, adr-0040-vocabulary-is-defined-once-and-shown-at-two-levels]
tags: [provenance, trust, site]
---

# ADR-0028 — Provenance display: machine-inferred fields are visibly marked

## Status

**Accepted.** Enforced by the data model, not by convention.

> **Amended 2026-12-16 (#60, #10): a value cites its sources as footnotes.**
> This changes how the first amendment below displays origins, not what a
> record records. Its notes linked the same source beside nearly every value
> (the same Zenodo record a dozen times on one page), and an inferred value
> with no evidence to show opened on the definition of "derived". Now:
>
> - **Each place the catalogue read about the work is one numbered note**,
>   linked once, with the date it was read: the record that describes the
>   work, a secondary source, each listing (a community, a Task's page, an
>   organisation). How every other value was inferred is a note of its own,
>   with its evidence ("Type: inferred by rule because it is software with a
>   DOI"; "inferred by AI from the IEA Wind Task 54 page [2]"), and a
>   curator's note on a value is a note too.
> - **Each value cites the notes it rests on.** The number's colour, and a
>   mark at the right of the value's row, give its integrity: a green square,
>   stated by its source; a blue circle, from a secondary source or inferred
>   by rule; a violet diamond, inferred by AI (point 5's reservation of violet
>   stands); an amber triangle, inferred by AI under 50% confidence; a red
>   cross, reserved for sources that disagree, which records do not hold yet.
>   The shape says what the colour says. A key under the notes names the
>   marks the record uses, and each term is defined in `vocabulary.yaml`.
> - **A citation opens its note on hover or focus**, and following it goes to
>   the note.
> - **Below the notes, "Catalogue entry"** says how the work was found, which
>   records describe it and what was inferred, and **"Record history"** says
>   when each source was read and why it was read again.
> - The record page has no "Technical details": the identity key, the
>   source's id and its change token repeated what the notes and the history
>   say (`tests/test_site_registers_match.py` names each extra the page leaves
>   out, and why). `Origin.astro` and `lib/origin.ts` are gone:
>   `lib/provenance.ts` builds the page's model, `lib/footnotes.ts` its notes,
>   and the colours are `component.integrity` tokens, aliases of colours
>   `design/gen.py` already verifies.

> **Amended 2026-12-15 (#60, #10): an origin names the authority as well as the
> method, for every value.** Point 5's badge said *how* a value was known
> ("from API", "pattern-matched") but not *who* said it, gave no link to check
> it, and appeared only where a field had an entry: 24 records' Zenodo
> publication date, publisher and version had none, because `resolve()` left a
> value with no entry when the system that stated it recorded none. Now:
>
> - **Every value a record shows has an origin.** A value a system stated with
>   no entry of its own is `api` from that system; an annotation with none is
>   `pattern` (the catalogue's own rule, such as a migration's version DOIs) or
>   `curator`; `owner_org` is `pattern` with the `basis` it was matched from.
>   This is derived at materialise time, so it reached the corpus by replay.
>   `tests/test_origins.py` holds every committed record to it.
> - **Points 5 and 6, as amended:** every value on the record page has a
>   quiet label naming its origin: the authority (DataCite, Crossref, Zenodo,
>   GitHub, OSTI, Wind Data Hub, IEA Wind), "derived" for a catalogue rule,
>   "AI-inferred" for a model, "curator" for a person. Each section states the
>   origin most of its values share once, beside its heading, and a value
>   names its own only where it differs, so a record whose metadata all came
>   from Zenodo does not say "Zenodo" eleven times. The label is text, muted
>   and small, so it is not an outline badge; violet stays reserved for
>   "AI-inferred". It is the summary of a native `<details>` that opens, inline
>   and covering nothing, on what the label does not say (the read date, "Read
>   7 December 2026"; what a derived value was worked out from) and at most two
>   links: where to see the value, and where to correct it. The note on each
>   inferred or pinned value replaces the page's inferred and pinned panels.
>   `Origin.astro` replaces `ProvenanceBadge.astro` and `SourceBadge.astro`.
>   Fixture `x-60`.

> **Amended 2026-12-15 (#60, review of #62): the title's origin is the
> header's, and a claim is corrected where it was made.** The title, the
> authors and "What it is" each carried the same note, one after another, on
> 386 of 572 pages. Now the title's origin stands once beside it, as the
> header's; the authors and the values below inherit it where theirs is the
> same, and "What it is" names its own beside its heading only where most of
> it shares another. An inferred title scopes nothing. A section's label reads
> "Origin:", like a value's: where it stands says what it covers. A group of
> claims made by several authorities links a correction for each, a listing on
> the page that lists it, so a note may carry more than two links.
>
> **Amended 2026-12-15 (#54): provenance describes the value the record
> shows.** Point 1 said each field carries a `source_system` without saying
> whose. `resolve()` composed each value by `sources.yaml` precedence but kept
> the provenance of the last system to scrape, so a record could show
> DataCite's title and say iea-wind.org had supplied it, which is the lie by
> omission this ADR exists to prevent. Now the composition that picks a value
> picks its provenance: a single-valued field carries the entry the winning
> system recorded, naming that system, and none if it recorded none; a
> set-valued field, whose value every contributor added to, names all of them
> in `source_systems`, best ranked first, with the weakest method any of them
> recorded, so one Task a model inferred keeps the field's violet badge. The
> record-level `source_system` now names the system whose title the record
> shows. [[record-format]] §4.4, fixture `x-36`.

## Context

The audience is FAIR-literate — Task 43's remit is literally cataloguing, data
standards and open tooling. In that audience, being honest about which metadata
is inferred is the difference between a credible catalogue and one that gets
dismissed after someone spots a confidently wrong abstract. Once dismissed, it
does not come back.

The catalogue mixes three epistemic grades in the same record: a title read from
Zenodo's API, a licence mapped through a lookup table, and a resource kind a
model guessed from a task page. Presenting all three identically is a lie by
omission.

## Decision

**Every field carries its own provenance, and `llm` provenance renders visibly.**

1. `harvest.models.FieldProvenance` records `extraction_method` — `api` |
   `pattern` | `llm` — per field, plus `source_system`: the system whose value
   the record shows, or, for a set-valued field, `source_systems`, every system
   that contributed to it (amended, #54).
2. **`llm` requires `model` and `prompt_version`.** The model raises a
   `ValueError` if they are missing; this is not a lint, it is impossible to
   construct an unattributed LLM field. `confidence` is strongly expected too.
3. `pinned: true` appears on a field whose Tier-3 extraction a human has pinned
   ([[adr-0038-source-metadata-is-never-updated-only-annotated]] §4.3).
4. Provenance is carried into the record as `extras.provenance`, a JSON object
   string keyed by field name — [[record-format]] §4.4.
5. **The site must render a visible "machine-inferred" badge on every field
   whose `extraction_method` is `llm`** (fixture `x-05`). The design system
   reserves **violet exclusively for machine inference**, so "the model guessed
   this" is recognisable at a glance across the whole site
   ([[adr-0039-design-system]]).
6. Badges are **outline badges** — 1px coloured border, coloured text,
   transparent background — and always carry an icon **and** a text label:
   never colour alone. Icons are `aria-hidden`; the text is the accessible name.
7. Records surfaced by low-confidence extraction stay visible rather than being
   hidden; the badge is the mitigation, not suppression.

## Consequences

**Good**

- A reader can tell, field by field, what to trust, and the honest answer for
  most fields is "an API said so".
- It makes the LLM boundary auditable from the outside: if violet appears on a
  field of a tier-1 record, [[adr-0024-the-llm-boundary]] has been broken and it
  is visible on the page.
- It converts "we used AI" from a liability into a demonstration of care.

**Costs**

- Every renderer must decode `extras.provenance` and every component that
  displays a field value must be capable of carrying a badge — a real constraint
  on the component API, and the reason the provenance badge is one of the ~10
  components in the gallery.
- Violet is spent. It cannot be reused for anything else in the design system.
- The badge occupies layout in already dense metadata lists. The design system's
  answer is `<dl>` definition lists and typographic hierarchy rather than boxes.

**Checkable**, in two halves, because the claim has two halves.

- *The record side.* `data/fixtures/cross-cutting/x-05-low-confidence.json` holds
  fields the model extracted at 0.42 and 0.38 beside one pattern-extracted
  field, and `tests/test_crosscutting.py` asserts the badge lands on exactly the
  two `llm` fields, that neither is hidden, and that `iea_task` carries no badge
  at all.
- *The rendered side.* `/dev/components` draws
  `data/fixtures/rendering/rep-05-llm-inferred.json` — the same case as a record page
  — so the badge is audited by the a11y gate along with everything else
  ([[run-the-a11y-gate]]).

Until the reconciliation pass, this section named a fixture `x-05` that did not
exist in any directory (site-05, fixture-compliance-04). It does now, and
`tests/test_fixtures.py::TestTheCatalogueMatchesTheTree` fails if a named
fixture goes missing again.

## Source

`design/design-system.md` §2.3; `harvest/models.py::FieldProvenance`;
`harvest/record_schema.py` (`RecordProvenance`); [[decision-history]] §2 turns 3, 13.
