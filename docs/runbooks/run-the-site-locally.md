---
type: runbook
id: RUN-run-the-site-locally
status: current
date: 2026-08-31
related: [adr-0032-site-framework-astro, adr-0040-vocabulary-is-defined-once-and-shown-at-two-levels, adr-0036-component-architecture-and-the-gallery, adr-0034-toolchain-pinning-and-no-auto-updates, run-the-a11y-gate]
tags: [runbook, site, astro]
last_executed: 2026-12-15
---

# Runbook — run the site locally

**Goal:** build and preview the catalogue site, including the `/dev/components`
gallery.
**Governed by:** [[adr-0032-site-framework-astro]],
[[adr-0036-component-architecture-and-the-gallery]],
[[adr-0040-vocabulary-is-defined-once-and-shown-at-two-levels]].

---

## 0. Status

**Implemented.** `site/` exists and every command below was executed on
2026-09-01. Node is pinned to **22.21.1** (`site/.nvmrc`, and `engines` in
`site/package.json`).

## 1. Build

```sh
make site
```

which is exactly:

```sh
cd site && npm ci && npm run build
```

`npm ci`, never `npm install` — the build installs from the committed
`package-lock.json` and nothing else
([[adr-0034-toolchain-pinning-and-no-auto-updates]]). The Node version is
pinned; check `site/.nvmrc` or the `engines` field and match it.

`npm run build` runs, in order: the token compile
(`design/build-css.mjs` + the font sync), `astro build`, the token-discipline
grep, the proof that the Zod gate still refuses fixture `x-08-ckan-invalid`,
the URL check (`scripts/check-urls.mjs`) and the render-safety check
(`scripts/check-render.mjs`). One command produces a complete, checked site.

The URL check exists because the base path is the one thing on a project-site
deployment that nothing else notices when it is wrong: `Astro.site` already
contains `/iea-wind-data-catalogue`, so resolving a pathname against it with the
leading slash stripped emits the prefix **twice**. That shipped once — every
`<link rel="canonical">` pointed at a 404 — and neither the a11y gate nor the
test suite caught it, because nothing on the site follows its
own canonical link. The check now asserts four things: that every record's
`name` is unique and equals its filename stem, that no `<loc>` appears twice in
`sitemap.xml`, that no built URL repeats the base segment, and that every page's
canonical is absolute and matches that page's own path.

Output: `site/dist/`.

## 2. Develop

```sh
cd site
npm run dev        # Astro dev server, hot reload
npm run preview    # serve the built dist/ exactly as Pages will
```

Search and filters behave the same under `dev` and `preview`: the island
filters the record set embedded in the page, with no index. Use `preview` to
see `dist/` exactly as Pages will serve it.

`npm run preview` is `scripts/serve.mjs`, a twenty-line static server, **not**
`astro preview` — Astro 7's preview is a daemon that outlives the process that
started it, which is the wrong lifecycle for the a11y gate to drive.

## 3. What to look at

| URL | Why |
|---|---|
| `/` | the status card from `data/state/last-run.json`: `finished_at`, the pending backlog, each source a run had read and the latest could not, with the date it was last read, and each read in part. Past 45 days the card says how many, by your browser's clock. Below it, the catalogue itself: the search box, the filters and every listed record, newest first (filtering and pagination need JavaScript; without it the whole list shows) |
| `/record/<slug>/` | a canonical record: its values, each citing the numbered notes that name its sources, how to cite it, how the catalogue found it, its history, JSON-LD |
| `/about/` | what the catalogue is, how records are added, the criteria for inclusion, and the status table the card links to (`#status`) |
| `/definitions/` | every term from `vocabulary.yaml`, in tables: the types by kind, availability, other record metadata, and the catalogue's own terms |
| `/not-included/` | every record the harvest found and does not list, how it was found and why it is not listed, with a yield table per route (#39) |
| `/dev/components` | **the gallery** — every component in every fixture state |
| `/catalog.jsonld`, `/sitemap.xml` | the machine-readable exports |

Note the base path: the site deploys to a GitHub Pages *project* site, so the
local URLs are `http://localhost:4321/iea-wind-data-catalogue/…`. A custom
domain is `SITE_BASE=/ SITE_URL=https://your.domain/ npm run build`.

Records are loaded by **glob from `../data/records/*.json`**, so if the home
page says *Showing sample records*, run `make materialize` first
([[materialize-and-validate]]).

**Before the first harvest** `data/records/` is empty, and rather than build an empty
site the catalogue falls back to `data/fixtures/rendering/` and says so on the
homepage. One real record and the fixtures disappear.

## 4. Requirements the site build must satisfy

These are not preferences; they are the contract between the site and the rest
of the system.

**The record boundary**

- Records load via `glob({ pattern: '*.json', base: '../data/records' })` in
  `site/src/content.config.ts`.
- **The Zod collection schema *is* the `validate-ckan-compat` gate**: slug
  rules, tag charset, licence register. A malformed record **fails the build**.
  Fixture `x-08-ckan-invalid` exists to prove it does.
- Astro never writes into `data/records/`, and **no framework-specific field ever
  enters the record format**.

**Per-record rendering**

- `extras.provenance` → the numbered notes every value cites: each source
  the catalogue read, linked once, and how each other value was inferred; a
  value's citation is coloured, and its row marked, by its integrity, violet
  for every `llm` field ([[adr-0028-provenance-is-displayed]], fixture
  `x-05`).
- `extras.lifecycle_state == "withdrawn"` → the withdrawal banner,
  `role="status"`, at the top of `<main>`. **Keep the page and the URL.**
- `extras.curator_notes` → a note the value they annotate cites, with the
  upstream value still shown verbatim. Both truths on the page (`x-10`).
- `extras.access_status` → the Availability row, labelled from
  `vocabulary.yaml` (`unknown` reads "Not stated"), with `extras.access_basis`
  as its note, and the availability badge on a card (#55). Never imply a
  download that requires an account or is embargoed.
- `extras.published_at` → the "Open at …" button beside the title, where the
  work lives, and an "Also at" row naming its other hosts (#61).
- `extras.iea_task` → the Task row: each Task, display names resolved from
  `groups.yaml`, citing the notes of the claims that put the work in it (#10).
- Record URLs are `/record/<slug>/` where `<slug>` is `package.name` — stable
  across a retitle.
- schema.org JSON-LD on every record page, present in the **built HTML**, not
  injected by script: `Dataset` for `dataset` and `model` records (the build
  fails otherwise), the precise type for the rest (`src/schema-types.mjs`).

**Search**

- The filters on `/` are built by `src/lib/facets.ts`: **task, availability,
  type (grouped by kind), year and Published at (`host=`)**, in that order
  ([[adr-0040-vocabulary-is-defined-once-and-shown-at-two-levels]] as amended by
  #57, #61 and #75). `<search-island>` applies them in the browser to the record
  set embedded in the page, from `data-*` attributes on each listed record;
  there is no index. A facet with no values is not rendered. A record's
  institution and licence are not facets: the search box finds them, by any name
  `organizations.yaml` gives the institution and by the licence's id, title or
  source wording. A record shows one Type chip and one Type row.
- `/not-included/` uses the same island with facets of its own, "Why not
  listed" (`reason=`) and "Route" (`route=`), which the page passes in
  (`data-facets`, `data-multi`; #39).

**The gallery**

- `/dev/components` imports every component and renders it against **real
  records from `data/records/` plus the pathological `data/fixtures/` set**.
- It is `noindex`.
- Every component appears in it. A component that does not is not finished.

**Zero JS by default**

- Content is plain HTML. Vanilla custom elements only for genuine interactivity
  — the search island, `<theme-toggle>`, a copy-citation button — applied as
  progressive enhancement over content already in the HTML.

**Theming**

- Tokens compile to `site/src/styles/tokens.css`, generated and never
  hand-edited.
- A `?theme=light` / `?theme=dark` query parameter must force the theme, because
  the a11y gate runs the URL list twice ([[run-the-a11y-gate]]).

## 5. Gates before you push

```sh
make gates
```

which runs `make test`, `make validate`, `make build-tokens`, and then
`cd site && npm run gates`. `npm run gates` is the token-discipline grep, the
`x-08` gate proof, the URL check, the render-safety check, and `pa11y-ci` over
the URL list in both themes ([[adr-0039-design-system]], *Accessibility is a
gate, not advice* and *Token discipline and build order*). It audits `dist/`,
so **build first**.

---

**Last executed:** 2026-12-16 (#75, #76) — `npm run build` green:
**742 page(s) built** (737 record pages, the catalogue, About, Definitions,
Not included and the gallery), and every build gate OK: `check-tokens`,
`check-ckan-gate`, `check-urls` (737 unique record slugs, canonicals correct)
and `check-render` (5 facets rendered, in the order task, availability, type,
year, Published at; the Type facet grouped by kind; no Kind facet or Kind row
on any page; `r-15` shown as "board-briefing (Report)"). The a11y gate green:
18/18 URLs, both themes, 0 errors, and no page scrolls sideways at 390 or
1280 px.

Verified in a headless browser against the built site (2026-12-15, #57): `?kind=report` checks
the Report heading and its types and lists 72 records; unchecking one type
leaves the heading mixed and writes the remaining types to the URL; checking
the heading again writes `kind=report` alone; a type and a Task filter
together recount every kind under the Task; the Type facet collapses to its
kinds and "Show all" lists their types.

Those numbers move with `data/records/`, so read them as a shape rather than a
constant.
