# IEA Wind Catalogue — Design System

**Status:** implemented (Rev 3) · **Tokens:** `design-tokens.json` (W3C Design Tokens / DTCG format), compiled by `design/build-css.mjs` to `site/src/styles/tokens.css`
**Anchor:** Farrow & Ball *Teresa's Green* No. 236 ≈ `#BDCCC2` — a screen approximation of a physical paint; treated as canonical for this system, `oklch(0.831 0.021 156.7)`.

---

## 1. Character

Quiet, papery, institutional-but-current. The references are a well-set journal and a field notebook, not a SaaS dashboard. Concretely:

- **Borders over shadows.** Cards are `surface.raised` + a hairline border. The single shadow token exists for popovers only. This is most of what "less naff than old CKAN" means in practice — CKAN's vintage look is mostly gradient buttons, boxed shadows and cramped default type.
- **Colour never fills a surface.** Backgrounds are exclusively neutral, near-white through instrument-black. Semantic colour appears in exactly five places: text, icons, outline badges, the focus ring, and the **left accent bar** — a 3px, square-cornered bar down the left edge of a panel. Status callouts, the withdrawn banner, the freshness warning and selected states are all neutral panels distinguished by their bar colour. Scarcity is what makes a desaturated celadon read as considered rather than washed-out.
- **Barred panels have square corners.** A single-sided bar against a rounded panel mismatches at the joins, and radius-0 callouts are the crisper, instrument-panel look anyway. Plain cards keep 6px and take no bar.
- **Type does the hierarchy.** Size, weight and space — not rules, boxes, or colour blocks.
- **Metadata is typographically distinct.** DOIs, identifiers, version strings and source keys are set with tabular figures (and, on the source pill, a two-tone treatment) so digits align and identifiers read as data. A catalogue is mostly metadata; giving it a distinct voice is the content-appropriate move — done here within Inter rather than with a separate monospace face.

## 2. Colour

### 2.1 How Teresa's Green becomes a system

The paint itself (`green.300`, kept verbatim) is far too light for interactive use — 1.5:1 against white, unusable for text or buttons. So it anchors a **hue-locked ramp** (H = 156.7° throughout, chroma restrained to ≤ 0.055) and the *accessible* steps do the interactive work. Every "solved" value below was computed, not eyeballed, by binary-searching OKLCH lightness for the target WCAG ratio.

| Step | Hex | Role |
|---|---|---|
| green.50–100 | `#F2F9F4` `#E7F2EA` | chart fills and documentation swatches only — never page or panel backgrounds |
| **green.300** | **`#BDCCC2`** | **the paint** — hero band, empty states, decorative accents |
| green.500 | `#7A9C86` | large graphics, charts |
| green.700-ish (solved) | `#587D66` | **light-mode action & links — 4.63:1 on white**; dark mode uses `#5B9070`, solved against `surface.raised` (§2.2.1) |
| green.900 | `#21372A` | deep chart fills |

Neutrals are near-achromatic (C ≈ 0.004): light mode reads paper-white, dark mode reads instrument-black (`#121312` family) rather than green-black. The hue-lock is still present but sits below the threshold of "tinted" — cohesion without a cast. (Rev 2: chroma was halved after review precisely so dark surfaces read black/grey.)

### 2.2 Verified contrast (WCAG 2.2 AA)

| Pair | Light | Dark |
|---|---|---|
| Body text / page | 17.6:1 | 15.2:1 |
| Secondary text / deepest surface it sits on | 4.61:1 | 4.64:1 |
| Action colour / surface.**raised** | 4.63:1 | 4.62:1 |
| Action colour / surface.page | 4.57:1 | 5.03:1 |
| Label on action (white ⁄ near-black) | 4.63:1 | 5.19:1 |
| Focus ring / surface (3:1 non-text) | 3.13:1 | 6.84:1 |
| Input border / surface (3:1 non-text) | 3.35:1 | 8.01:1 |
| Status text (info · warning · danger · violet) / raised | all ≥ 4.63:1 | all ≥ 4.65:1 |
| Status text / panel background | all ≥ 4.57:1 | all ≥ 4.82:1 |

Two deliberate details: **dark-mode buttons carry near-black labels**, because the accessible dark action colour can't reach 4.5:1 under white text — solving for both constraints simultaneously is what fixed the button colour. And `border.subtle` is decorative only; anything whose boundary *means* something (inputs) uses `border.input`, which is held to the 3:1 non-text rule.

### 2.2.1 Rev 3 — solve against the surface a colour actually lands on

Rev 2 solved each colour against *one* surface and shipped two values that fail on another. The a11y gate found both on its first run:

- **Dark action `#558A6A`** was solved against `surface.page` — 4.64:1 there, but **4.27:1 on `surface.raised`**, and links live inside cards, in the header and in source badges. Re-solved against `raised`: **`#5B9070`** (hover `#6A9F7E`).
- **`component.panel.bg-light` was `neutral.50`**, on which every status hue measured 4.37–4.40:1, because the status hues were solved against white. It is now `neutral.0`. The hairline border and the 3px bar are what make a panel read as a panel; a tinted background was never doing that work.

The lesson is general, so it is now enforced rather than remembered: `design/gen.py` prints a **second** verification table — *every colour in `design-tokens.json` against every surface it lands on* — and must end `ALL PAIRS PASS`. The first table checks the values the script derives, each against the one surface it was solved for, which is a different and weaker question.

### 2.3 Semantic colour beyond status

The catalogue's own vocabulary gets colour semantics — expressed only as **outline badges** (1px coloured border + coloured text, transparent background) and **accent bars**, always icon + text label + colour, never colour alone, never a tinted fill:

- **Provenance** — `api` (green), `pattern` (blue), `llm` (violet). Violet is reserved exclusively for machine inference so "the model guessed this" is recognisable at a glance across the whole site (fixture `x-05`).
- **Integrity** — on a record page, the colour of a value's note numbers and of its row's mark (`component.integrity`, aliases of the colours above, so `design/gen.py` verifies them on every surface): stated by its source, green square; a secondary source or a rule, blue circle; AI, violet diamond; AI under 50% confidence, amber triangle; sources that disagree, red cross (reserved). The mark is text-sized and its shape carries the meaning without its colour.
- **Availability** — open (green), restricted (amber), embargoed (neutral).
- **Lifecycle** — withdrawn renders as a danger-tinted banner across the record (fixture `r-04`); archived is neutral.

## 3. Typography

**Inter throughout**, self-hosted as subset woff2 (committed to the repo — a static asset that cannot rot, no CDN, no third-party request). Inter is the single typeface: clean and current rather than institutional-stiff, with the broad Latin coverage the author names need (`Søren`, `Müller` — fixture `r-05`) at weights 300/400/500/600. The light 300 cut is reserved for the quieter description text (the page lead and card summaries), which are also set a step smaller than body. Metadata — DOIs, identifiers, version strings, source keys (§1) — is set in Inter with **tabular figures** so digits still line up; the separate monospace face was retired with the switch. Fallback stacks are metric-compatible; `font-display: swap`. *(Rev 3: the typeface changed from IBM Plex Sans/Mono to Inter throughout after review — lighter and less pedestrian on screen. A serif display face was trialled and dropped — not worth an above-the-fold download for one heading.)*

Scale: 12 / 14 / 16 / 18 / 20 / 24 / 30 / 36 px expressed in rem; body line-height 1.55; prose measure 68ch. Headings are **medium weight with a touch of negative tracking**, not semibold — lighter and more editorial, with size (not weight) carrying the hierarchy (§1). Record titles are big enough for scanning a results list, restrained enough that `r-01`'s 300-character title wraps with dignity.

Links carry the link colour at rest and reveal their **underline on hover and keyboard focus only** — a page of permanently-underlined links reads as cluttered, and the focus-visible underline keeps the affordance from being mouse-only.

## 4. Space, shape, elevation, motion

4px base scale (1–16). Radius 4px controls, 6px cards, pill badges. One shadow token (popovers). Motion 120/200ms, one easing, and **every animation is removed under `prefers-reduced-motion` — no exceptions**.

## 5. Theming mechanism

- Tokens compile to CSS custom properties. `:root` carries light; `[data-theme="dark"]` overrides **the semantic tier only** — primitives are never redefined.
- Default follows `prefers-color-scheme`; a `<theme-toggle>` **vanilla custom element** (§3.7's rules apply — progressive enhancement, no framework) cycles auto → light → dark, persists to `localStorage`, and a two-line inline `<head>` script applies the stored choice before first paint to prevent flash.
- `color-scheme: light dark` is declared so native controls, scrollbars and form widgets follow.
- The toggle is a real control: `<button>`, visible label or `aria-label`, state announced via `aria-pressed`/text, fully keyboard operable.

## 6. ARIA requirements by surface

**Global** — every page: one `<main>`, `<nav>` labelled, skip link as first focusable element, unique `<title>`, visible focus everywhere (`:focus-visible`, 2px ring + 2px offset), no keyboard traps, `lang="en"` on the document and `lang` attributes on non-English titles.

**Search (the search island)** — the input is a labelled `role="combobox"` or plain labelled input; the result count announces via a polite `aria-live` region ("214 results for *lidar*"); filters are real `<button>`s or checkboxes with `aria-pressed`/checked state, never clickable `<div>`s; a grouped facet nests its values under a heading checkbox whose mixed state is the native `indeterminate`; results are a list; zero-results state (`r-07`) is announced, not just rendered. This is the page a screen-reader user lives on.

**Record page** — an `<h1>` title; metadata as `<dl>` definition lists (the semantically correct structure for label/value metadata, and screen readers navigate them well); badges carry text, with `aria-hidden` icons; the withdrawn banner is `role="status"` at the top of `<main>`; the event-history list is a real list with meaningful text, not icon soup; each value cites numbered notes, `<a>` links to an ordered list of notes under a heading in the outline, and the tooltip gives a note's text on hover and focus; a row's integrity mark is a shape (square, circle, diamond, triangle, cross) with its words visually hidden, so neither its colour nor its shape is the only signal, and the key under the notes names each mark the record uses; each source is linked once, in the notes, and the work's home once, as the "Open at …" button beside the title; "Cite this", "Catalogue entry" and "Record history" are sections whose headings link to themselves (`Section.astro`). A tooltip's bubble, closed, is visually hidden and takes no room; open, it is never wider than the viewport and slides left to stay inside it, so no page scrolls sideways (WCAG 1.4.10, checked by the a11y gate at 390 px and 1280 px).

**Cards/lists** — the card's title is the link, not the whole card as a click target wrapping nested interactive elements; task chips that filter are buttons, task chips that merely label are text.

## 7. The checker in the loop

**Gate, not advice: the build fails on violations.**

- **`pa11y-ci`** (axe-core runner) against the built `dist/` served locally, on a fixed URL list: home, search, one canonical record, one pathological record (`r-01`/`r-04` fixtures), and — the efficient part — **`/dev/components`, which renders every component in every fixture state, so one URL audits the entire component inventory** including the withdrawn banner, the LLM badge, and the empty-search state.
- **Run the list twice, once per theme**, forced via a `?theme=` query parameter the toggle honours — dark-mode contrast regressions are the most common kind and most pipelines never test them.
- Standard: WCAG 2.1 AA ruleset, treating 2.2 criteria (focus appearance, target size ≥ 24px) as design requirements checked in review.
- Pinned like everything else (§3.5 discipline); it's a dev-only dependency and the heaviest one we accept — the justification is that it's a *gate*.
- **Automated checks catch roughly a third of real issues.** The release checklist keeps three manual passes: a full keyboard-only walk, a screen-reader smoke test (VoiceOver or NVDA) of search → result → record, and a 200% zoom / 320px reflow check.

## 8. Token discipline and build order

Adopted verbatim from the colour-lab chat's closing note, because it's the part that makes a system rather than a pile of pretty pieces:

1. **Tokens first** — this file, compiled to CSS custom properties. Nothing else exists until this is stable.
2. **Primitives with all their states** — button, input, badge, panel, link: default, hover, active, focus-visible, disabled, and (where applicable) loading. A primitive without its states isn't done.
3. **Composites** — record card, search island, metadata `<dl>`, event history, pagination.
4. **The living styleguide** — which we already have: `/dev/components` *is* this layer, rendering every primitive state and every composite against the fixture set.

**Enforced, not aspirational: components consume tokens with zero hardcoded values.** A CI step greps component styles for hex literals, raw `px` colours and off-scale spacing and fails the build on any hit outside the generated `tokens.css` (allow-listed: the font `@font-face` paths). It's a ten-line script, and it's the difference between the system holding for years and eroding one "quick fix" at a time.

## 9. Files and wiring

```
design/
├── design-tokens.json      # DTCG source of truth (this proposal)
├── build-css.mjs           # tokens → custom properties (≈40 lines; no Style Dictionary
│                           #   unless multi-platform output is ever actually needed)
└── fonts/                  # Inter, subset woff2
site/src/styles/tokens.css  # generated — marked as such, never hand-edited
```

The gallery gains a **swatch section** rendering every token from the JSON — which means the a11y gate that audits the gallery is also auditing the palette itself, and a future token change that breaks contrast fails CI before anyone ships it.

---

*ADR-0039 records: DTCG token format; Teresa's Green №236 as anchor with computed accessible derivatives; hue-locked ramp; **colour never fills surfaces — accent bars, outline badges, text, icons and focus only**; near-achromatic neutrals; square-cornered barred panels; token-only components enforced by CI grep; AA as a hard gate via pa11y-ci over the gallery in both themes; Inter self-hosted throughout (tabular figures for metadata); medium-weight headings; hover/focus-only link underlines; violet reserved for machine inference.*
