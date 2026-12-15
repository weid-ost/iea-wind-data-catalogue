---
type: runbook
id: RUN-run-the-a11y-gate
status: current
date: 2026-08-31
related: [adr-0039-design-system, adr-0036-component-architecture-and-the-gallery, run-the-site-locally, release-checklist]
tags: [runbook, accessibility, gate]
last_executed: 2026-09-01
---

# Runbook — run the accessibility gate

**Goal:** prove the built site meets WCAG 2.2 AA, in **both** themes, before it
ships.
**Governed by:** [[adr-0039-design-system]] (*Accessibility is a gate, not
advice*); `design/design-system.md` §7.

---

## 0. Gate, not advice

**CI fails on violations.** Accessibility here is a gate in the same sense
that `validate-ckan-compat` is: not a report someone reads, a step that fails
the run. `npm run gates` runs in `ci.yml` on every push and pull request. It is
not part of `npm run build`, so the deploy in `catalogue.yml`, which only
builds, does not run it, and the harvest's own commits, pushed with
`GITHUB_TOKEN`, start no CI run. What a weekly harvest adds is checked by the
next push's run, or by running the gate locally.

## 1. Run it

```sh
make gates
```

which is `make test`, `make validate`, `make build-tokens`, then
`cd site && npm run gates`.

To run only the accessibility part:

```sh
cd site
npm run build          # dist/ must exist and be current — pa11y runs against the built output
npm run gates          # token grep + x-08 gate proof + URL check + render-safety check + pa11y-ci, both themes, + reflow
npm run a11y           # just the pa11y part and the reflow check
```

`npm run a11y` starts `scripts/serve.mjs` on port 4321 (`A11Y_PORT` overrides
it, `SITE_BASE` the base path), reads the path list from
`site/.pa11yci`, doubles it with `?theme=light` and `?theme=dark`, runs
`pa11y-ci`, then loads each path again in Chrome at 390 px and 1280 px wide
and fails if any scrolls sideways (WCAG 1.4.10 reflow, which axe does not test:
a closed tooltip bubble that took room past the right edge made `/not-included/`
scroll at 1280 px), and stops the server. It fails loudly if a path in `.pa11yci` is not
present in `dist/` — a record fixture that stops standing in for a real record
must be replaced in the list, not silently skipped.

## 2. What the gate must cover

**Tooling**

- **`pa11y-ci`**, the axe-core runner, against the built `dist/` **served
  locally**. Pinned like everything else
  ([[adr-0034-toolchain-pinning-and-no-auto-updates]]); it is the heaviest dev
  dependency accepted, and the justification is that it is a gate.
- Standard: the **WCAG 2.1 AA ruleset**. WCAG 2.2 criteria — focus appearance,
  target size ≥ 24px — are design requirements checked in review, because axe
  does not test them reliably.

**The URL list**

| URL | Why it is on the list |
|---|---|
| `/` | the catalogue: its status card in whatever state the committed report gives it, the search box, the filter sidebar and the whole server-rendered record set on one page. It is the page a screen-reader user lives on, and the no-JavaScript path |
| `/about/` | how it works, the Definitions, and the status section the status card links to (`#status`) |
| `/not-included/` | every record found but not listed: the yield table per route, and the search island over the page's own facets (reason, route), each card with its routes and reason (#39) |
| `/record/doi-10-2172-2447928/` | the rich one (OSTI): seven tags, a task group, a resource, two related identifiers, a 3,200-character abstract, a very long author list — the widest set of surfaces any real record lights up |
| `/record/doi-10-2314-kxp-1790028361/` | the sparse one (DataCite): no abstract, no resources, one tag and one author — and a stated licence (`Open Access`) that is not in the licence table, so it also renders the unrecognised-licence panel. Its title names Task 28, so it now carries that Task's chip and group |
| `/record/doi-10-5281-zenodo-20847799/` | the task-attributed one (Zenodo): task chip, group, resource and related identifier together |
| **`/dev/components`** | **renders every component in every fixture state, so one URL audits the entire component inventory** — the withdrawn banner, the LLM badge, the empty-search state, and the token swatch section |

The three record pages are **real harvested records, not fixtures** — that is
deliberate (commit `cccfbe0`). Fixture-shaped record pages are already audited
through `/dev/components`, so the record rows here exist to prove the gate holds
over what the pipeline actually produced. They were fixture slugs once, and
those slugs did not exist in the built site, so the documented scope named three
pages that could not have been tested (compliance-05). No record in this harvest
is withdrawn or retracted; the withdrawn banner and the retraction flag are
audited on fixtures `r-04` and `rep-06` in the gallery.

The list lives in `site/.pa11yci` as site-relative paths, each with its own
`why`; `scripts/a11y.mjs` adds the base path and the theme parameter. If you
change the list, change it there — this table is the narrative, `.pa11yci` is
the gate.

The gallery is the efficient part of this design: because it also renders every
token as a swatch, **the a11y gate is auditing the palette itself**, and a
future token change that breaks contrast fails CI before anyone ships it.

**Both themes**

**Run the whole list twice, once per theme**, forced via a `?theme=` query
parameter that the `<theme-toggle>` honours. Dark-mode contrast regressions are
the most common kind and most pipelines never test them.

**Token discipline, in the same step**

A ten-line grep (`scripts/check-tokens.mjs`) over `site/src/` that fails on
hex colours, colour functions, named colours and any raw `px` length anywhere
outside the generated `tokens.css` and `fonts.css` (its `@font-face`
declarations). Spacing in `rem` passes, so an off-scale `rem` is caught in
review, not here. **Components consume tokens with
zero hardcoded values.** This is the difference between the system holding for
years and eroding one "quick fix" at a time.

## 3. The specific things that fail

Drawn from `design/design-system.md` §6. If the gate is green but one of these
is wrong, the gate is under-specified, not the page correct.

**Global, every page**

- one `<main>`; `<nav>` labelled; **skip link as the first focusable element**;
  unique `<title>`; visible focus everywhere (`:focus-visible`, 2px ring + 2px
  offset); no keyboard traps; `lang="en"` on the document and `lang` attributes
  on non-English titles.

**Search — the catalogue island on `/`** (`SearchIsland.astro`)

- input is a labelled `role="combobox"` or a plain labelled input;
- result count announces via a **polite `aria-live` region** ("214 results for
  *lidar*");
- filters are real `<button>`s or checkboxes with `aria-pressed`/checked state —
  **never clickable `<div>`s**; a grouped facet's kind heading is a checkbox
  whose mixed state is the native `indeterminate`;
- results are a list;
- the zero-results state (fixture `r-07`) is **announced**, not merely rendered.

The island is our own markup over the record set embedded in the page, so the
gate and the manual passes audit it directly.

**Record page**

- an `<h1>` title; metadata as `<dl>` definition lists; badges carry **text**,
  with `aria-hidden` icons; the withdrawn banner is `role="status"` at the top
  of `<main>`; the event-history list is a real list with meaningful text, not
  icon soup; every origin note is a native `<details>` whose summary is
  announced as "Origin:" and the origin, beside a value or beside a heading
  alike (where it stands says what it covers), and "Correct it at …" is a link
  that says where it goes; each "Published at"
  link is named for where it goes. "Technical details" is an `<h2>` in the
  outline, with its rows behind a native disclosure after it, never inside the
  `<summary>`, whose children are presentational.

**Cards and lists**

- the card's **title** is the link, not the whole card wrapping nested
  interactive elements; task chips that filter are links to the catalogue
  filtered to their Task (`?task=…`), task chips that merely label are text.
  (`design/design-system.md` §6 says *buttons*; a chip that navigates is a
  link, `TaskChip.astro`.)

**Motion**

- every animation removed under `prefers-reduced-motion`. **No exceptions.**

## 4. The three manual passes

**Automated checks catch roughly a third of real issues.** These are part of the
release, not optional extras ([[release-checklist]]):

1. **Keyboard-only walk** — unplug the mouse. Skip link first, tab through home
   → search → filter → result → record → theme toggle → back. No traps, focus
   always visible, focus order matching reading order.
2. **Screen-reader smoke test** — VoiceOver or NVDA, following search → result →
   record. Listen specifically for: the live result count, the zero-results
   announcement, the withdrawn banner, and whether each origin note is announced
   as a collapsed or expanded disclosure named by its origin.
3. **200% zoom / 320px reflow** — no horizontal scrolling (the gate measures
   it at 390 px and 1280 px, below, but not at 320 px or under zoom), no clipped content,
   the 300-character title (`r-01`) still wrapping with dignity, task chips
   (`r-03`) overflowing gracefully.

Record the date each was last done in [[release-checklist]].

## 5. When it fails

- **Contrast** — do not hand-pick a colour. Change the token, re-run
  `make build-tokens` (`uv run python design/gen.py`), and read its two contrast
  tables. The second one, *"every colour against every surface it lands on"*, is
  the one that matters: it checks the **shipped** `design-tokens.json`, not the
  values the script derives, because a colour solved against white will happily
  be rendered on a card, a panel or a sunken block. It must end `ALL PAIRS PASS`.
- **A hardcoded value** — add a token, do not add an allow-list entry.
- **A missing state** — a primitive without default, hover, active,
  focus-visible and disabled is not done. Add it to the gallery, which is how
  the gate found it.
- **`aria-hidden` glyph flagged for contrast** — axe returns *incomplete* for an
  element whose only content is a symbol character ("contains only non-text
  characters"), and pa11y reports incomplete as an error. Decorative glyphs
  therefore go in `data-icon` and are drawn by the `.icon::before` rule; they
  never sit in the text layer.
- **"Failed to run" / `Protocol error (Target.closeTarget)`** — concurrency.
  `.pa11yci` pins `concurrency: 1` for this reason; a gate that silently skips a
  page is worse than a slow one.

## 6. What the first run found

Worth recording, because two of the four were defects in the design system
rather than in the markup:

1. **The dark action colour was solved against the wrong surface.** `#558A6A`
   measures 4.64:1 on `surface.page` but **4.27:1 on `surface.raised`** — and
   links live inside cards, in the header and in source badges. Re-solved
   against `raised`: `#5B9070` (4.62:1 there, 5.03:1 on page, 5.19:1 under the
   near-black button label).
2. **The panel background was darker than the surface the status hues were
   solved against.** Every status colour measured 4.37–4.40:1 on
   `{color.neutral.50}`. `component.panel.bg-light` is now `{color.neutral.0}`;
   the hairline border and the 3px bar are what make a panel read as a panel.
3. Duplicate `id`s on the gallery, which renders fourteen record bodies on one
   page — section heading ids are now scoped to the record slug.
4. Decorative glyphs in the text layer (see §5).

`design/gen.py` grew the shipped-token verification table so that (1) and (2)
fail in the generator, before pa11y ever runs.

---

**Last executed:** 2026-09-01 — `npm run gates` green: **14/14 URLs**
(7 pages × 2 themes), 0 errors. `design/gen.py` reports `ALL PAIRS PASS`.

Re-run after the gallery gained the **real** `<SearchIsland>` (it had been
hand-reproducing the island's empty state, which is precisely the drift the
gallery exists to catch): still 14/14, still 0 errors, and a headless check
confirms the gallery has no duplicate `id`s — the failure mode that §6.3 records
from the first run.

The `?theme=` parameter was verified to actually *do* something rather than
merely be accepted: light and dark render different computed backgrounds
(`rgb(252,254,253)` vs `rgb(18,19,18)`). A gate that runs the list twice against
an identical page is worse than not running it twice.

The three manual passes in §4 have **not** been done and are outstanding for
[[release-checklist]].
