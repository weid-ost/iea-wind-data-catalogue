# IEA Wind Data Catalogue.
#
# Everything Python goes through `uv run` so it uses the pinned interpreter in
# .python-version and the pinned lockfile — never whatever `python` happens to
# be on PATH (ADR-0034). CI uses `uv sync --locked`; `make sync` here uses
# --locked too, so a lockfile that no longer matches pyproject.toml fails
# loudly instead of being rewritten or installed as it stands.

.DEFAULT_GOAL := help
.PHONY: help sync harvest materialize validate annotations dedupe linkcheck test extract \
        build-tokens site gates clean

# Most changed records one source may have pending in `make harvest`
# (sources.yaml -> pipeline.max_records, ADR-0044). Blank = that default.
#   make harvest MAX_RECORDS=500
MAX_RECORDS ?=

UV ?= uv
NPM ?= npm

help:  ## show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

sync:  ## install the pinned Python environment (uv sync --locked)
	$(UV) sync --locked --dev

harvest:  ## run the four harvest stages over every enabled source (MAX_RECORDS=N overrides the cap per source) and materialize
	$(UV) run python -m harvest run $(if $(MAX_RECORDS),--max-records $(MAX_RECORDS))

materialize:  ## replay data/events/ into data/records/ (derived; safe to delete and rebuild)
	$(UV) run python -m harvest materialize

validate:  ## CKAN-compat gate over data/records/ — exits non-zero listing every violation
	$(UV) run python -m harvest validate

annotations:  ## replay data/annotations/*.yaml into annotated events (idempotent)
	$(UV) run python -m harvest annotations

dedupe:  ## find cross-source duplicates; propose merges (add APPLY=1 to record them)
	$(UV) run python -m harvest dedupe $(if $(APPLY),--apply,)

linkcheck:  ## check every record's outbound links; dead links are reported, never deleted
	$(UV) run python -m harvest linkcheck

test:  ## run the test suite
	$(UV) run pytest

extract:  ## drain data/state/pending-extraction.json through the LLM (human-operated)
	$(UV) run python -m harvest extract

build-tokens:  ## regenerate the palette and re-verify WCAG contrast
	$(UV) run python design/gen.py

site:  ## build the static site
	cd site && $(NPM) ci && $(NPM) run build

gates:  ## everything CI enforces: tests, CKAN compat, tokens, a11y
	$(MAKE) test
	$(MAKE) validate
	$(MAKE) build-tokens
	cd site && $(NPM) run gates

clean:  ## remove derived artifacts (NEVER touches data/events/, which is the truth)
	rm -rf data/records/*.json .pytest_cache site/dist site/.astro
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
