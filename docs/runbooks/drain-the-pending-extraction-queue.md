---
type: runbook
id: RUN-drain-the-pending-extraction-queue
status: current
date: 2026-08-31
related: [adr-0031-the-harvest-never-fails-on-llm-unavailability, adr-0025-the-extraction-cache-is-committed, adr-0030-llm-access-via-github-models, adr-0024-the-llm-boundary, adr-0035-no-vendor-sdk, correct-a-record]
tags: [runbook, llm, tier-3]
last_executed: 2026-09-01
---

# Runbook — drain the pending-extraction queue

**Goal:** turn queued Tier-3 pages into committed cache entries, on your own
machine, signed in to the catalogue's Claude Console workspace (§2).
**Governed by:** [[adr-0031-the-harvest-never-fails-on-llm-unavailability]],
[[adr-0025-the-extraction-cache-is-committed]],
[[adr-0030-llm-access-via-github-models]].

---

## 0. Why a queue needs draining at all

The delta is roughly fifteen pages a week. CI runs Tier 1 deterministically and
sends each Tier-3 cache miss to Claude through Workload Identity Federation
([[set-up-claude-federation]]), up to `MAX_EXTRACTIONS` calls a run. What it
cannot extract it queues in `data/state/pending-extraction.json`, and the run
succeeds: no credential (a fork, or the four `ANTHROPIC_*` repository variables
unset), a refused token exchange, an outage, or the cap reached. Whenever
someone cares — monthly, quarterly, never — they run this and commit the
resulting cache.

The LLM is therefore **a tool, not a system dependency**. No key is stored; the
project's only account is the Claude Console workspace its federation rule
belongs to. Tier 1 keeps the catalogue current and automatic throughout; only
the microsite records CI could not extract wait for someone to bother.

**An unqueued backlog is not an incident.** It is a number on the homepage.

## 1. Check the backlog

```sh
uv run python -m harvest report | python3 -m json.tool | grep -E 'pending_extraction|"hits"|"misses"|hit_rate'
```

`pending_extraction` is the queue length. The queue itself is
`data/state/pending-extraction.json`: a list of `{url, cache_key, reason, queued_at}`,
deduped on `cache_key`.

A sudden jump of hundreds means either a task site redesigned (invalidating its
content hashes) or `PROMPT_VERSION` was bumped, which invalidates every
unpinned entry deliberately (§7). Both drain over weeks rather than in one pass, because
`harvest.extract.MAX_EXTRACTIONS = 200` caps calls per run.

## 2. Sign in

No key is stored in the repository and none should be, and you need none
either. Sign in to the Claude Console once, with the `ant` CLI, in the
catalogue's workspace (`IEA Wind Data Catalogue`):

```sh
brew install anthropics/tap/ant    # once
ant auth login                     # once; opens a browser
export HARVEST_LLM_TOKEN="$(ant auth print-credentials --access-token)"   # per shell
```

The token is short-lived. If a long drain starts failing with HTTP 401,
export it again. Leave `HARVEST_LLM_MODEL` and `HARVEST_LLM_ENDPOINT` unset.
The defaults are Claude's API and `claude-haiku-5-5`, exactly what CI uses
through Workload Identity Federation ([[set-up-claude-federation]]). The same
model id means the same cache lineage, so CI replays what you drain as cache
hits.

> Running this from Claude Code? If it warns that its own `/login` is
> expiring or has ended, run `/login` first. Otherwise Claude Code can switch
> to the `ant` sign-in without asking, and bill the conversation to the
> catalogue's Console organization.

Do not add a vendor SDK. Inference is one `httpx` POST to Claude's Messages
API, `{endpoint}/v1/messages` ([[adr-0035-no-vendor-sdk]]).

## 3. Drain

```sh
make extract                                 # = uv run python -m harvest extract
uv run python -m harvest extract --limit 25  # a smaller bite
```

Expected output:

```
extract: resolved N pending extraction(s)
extract: M still queued (see data/state/pending-extraction.json)
```

It exits **0** whether or not anything drained. An entry stays queued when the
page cannot be re-fetched or the model is unavailable; an entry with no `url`
at all is dropped rather than kept forever.

Every one of the requirements this runbook used to list as pending is now
implemented and covered by `tests/test_extract.py`:

- `extract()` returns `None` — never raises — on no token, rate limit, outage,
  unparseable JSON or schema-validation failure (fixture `x-07`).
- a cache miss with no model appends `{url, cache_key, reason, queued_at}` to
  `data/state/pending-extraction.json`, deduped on `cache_key` with `queued_at`
  pinned to the first sighting, and the run succeeds.
- cache entries are `data/cache/<key>.json`, byte-stable, where
  `key == sha256(content + prompt_version + model_id)`. `cache_key` is
  unchanged from the foundation: the Tier-3 source key derives from the same
  normalised content, and the adapters and the reconciler have to agree.
- `data/state/last-run.json` carries real `cache.hits`, `cache.misses` and
  `pending_extraction`. They count the pages that needed the model, and every
  such page goes through `extract()`, the one place they are counted: before
  December 2026 the adapter served the cache itself and `cache.hits` read 0
  whatever the cache answered (fixture `iea-17`).
- no more than `MAX_EXTRACTIONS` model calls per invocation.
- content reaching `extract()` is `trafilatura` main content through
  `harvest.sanitize.html_to_text` — never raw HTML. `harvest.extract.main_text`
  is the single definition, so the adapter, the source key and this drain
  cannot disagree about what "the content" is.
- identifiers are supplied as `context["dois"]` from
  `harvest.doi.extract_dois`, **and a DOI the model returns that was not in
  that list is blanked before the result is cached** — so a hallucinated
  identifier cannot even reach `resolve_or_drop`, let alone a record.
- every model-produced field carries
  `FieldProvenance(extraction_method="llm", model=…, prompt_version=…,
  confidence=…)`, which the model layer refuses to construct without a `model`
  and a `prompt_version`.

> **History: from 2026-09-01 GitHub Models answered `410 Gone`**
> (`github_models_retirement_brownout`), and it was then retired. The harvest
> did not care, which is the entire point of
> [[adr-0031-the-harvest-never-fails-on-llm-unavailability]]: the pages
> queued, the run reported `ok: true`, and Tier 1 was untouched. In December
> 2026 Claude replaced it ([[adr-0030-llm-access-via-github-models]] §Status).
> The same holds for any future outage, including a refused token exchange:
> the run succeeds and the pages wait here.

## 4. Commit the cache

```sh
git status --short data/cache data/state
git add data/cache data/state data/records data/events
git commit -m "extract: drain N pending Tier-3 extractions"
```

**The cache is committed on purpose.** A rebuild replays it rather than
re-inferring, which is the only reason "rebuild from the repo" and "AI
harvester" are not in direct conflict, and it is what makes weekly runs nearly
free. In a public repository it is also what makes the extraction auditable.

## 5. The one-off backfill

The expensive pass is the first one: a few thousand pages seen for the first
time. **Run it on your laptop, signed in as in §2**, not in CI:

```sh
export HARVEST_LLM_TOKEN="$(ant auth print-credentials --access-token)"
HARVEST_MAX_EXTRACTIONS=3000 uv run python -m harvest extract --limit 3000
git add data/cache data/state/pending-extraction.json && git commit -m "extract: initial Tier-3 backfill"
```

`--limit` cannot exceed `MAX_EXTRACTIONS` (200): a drain makes at most that
many calls unless `$HARVEST_MAX_EXTRACTIONS` raises it, as above.

Budget **a few dollars once**. On `claude-haiku-5-5` ($0.10 / $0.50 per million
tokens), a page of about 3,500 tokens in and typically under 3,000 out
(thinking included; the ceiling is `MAX_OUTPUT_TOKENS`, 16,000) costs well
under a cent. Three thousand pages come to roughly $5. Running it locally keeps
it out of the weekly run, not out of the bill.

After that, CI only ever handles a handful of pages a week.

## 6. Pinning a wrong extraction

If the model got something wrong, do not re-run it and hope. Pin the correction:
[[correct-a-record]] §3.6. The corrected object replaces the cache entry and is
marked `pinned`, recording both `pin_source_key` — the content hash it was made
against — and `pin_url`, the page it is for.

`pin_url` is what makes the pin survive. Cache entries are keyed on content, so
a page rewrite mints a new key; a pin found only by content would be reverted
by the next site refresh without anybody noticing. `find_pin` looks it up by
URL, `lookup_cache(..., url=…)` serves it whatever the page says today, and when
the content hash no longer matches `pin_source_key` **the pin holds and a
`pin_notice` fires** into `data/state/last-run.json` so a human revisits it.

Check for held pins in the monthly read:

```sh
uv run python -m harvest report | python3 -c 'import json, sys; [print(json.dumps(n, indent=2)) for n in json.load(sys.stdin)["notices"] if n.get("type") == "pin_notice"]'
```

## 7. Bumping the prompt

`harvest.extract.PROMPT_VERSION` is part of the cache key. **Bump it on any
prompt change** — that is what makes the invalidation deliberate and visible.
Expect every entry that is not pinned to miss (a pin is found by its URL and
still served, §6), expect `pending_extraction` to jump, and expect
the backlog to drain over several weeks at 200 calls per run. Say so in the
commit message.

---

**Last executed:** 2026-09-01. `uv run python -m harvest run --source ieawind
--max-records 5` (a flag removed in December 2026; `--max-changes` now caps
writes, and every source is read in full) harvested five records live from `iea-wind.org/task43/
t43-publications/` (every DOI resolved against DataCite; nothing came from the
page), queued seven ambiguous pages, and reported `ok: true`. A second run was a
clean no-op — `seen: 5, skipped_unchanged: 5, changed: 0`. `uv run python -m
harvest extract --limit 2` then exited 0 with
`extract: resolved 0 pending extraction(s)` / `extract: 7 still queued`,
because GitHub Models is in its retirement brownout and answered `410 Gone` to
every call. §1, §3 and §6 are verified output; §5's budget is still an
estimate.
