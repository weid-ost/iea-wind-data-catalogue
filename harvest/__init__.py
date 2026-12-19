"""IEA Wind Data Catalogue harvester.

A harvest is four stages, each its own command and workflow step (ADR-0044,
:mod:`harvest.pipeline`):

    fetch    ->  .harvest/fetched/    each source's own routes, verbatim
    describe ->  .harvest/described/  every DOI cited or held, by its authority
    infer    ->  .harvest/observations/  what to record, from those files only
    record   ->  data/events/  (append-only, append-on-change, source of truth)
                 data/records/ (derived CKAN package dicts, regenerable)
                 CKAN-compat gate (ADR-0021, fixture x-08)
                 data/state/last-run.json (written every run, even a no-op)

The contract is executable, never prose: the shapes are pydantic models
(:mod:`harvest.models`, :mod:`harvest.schemas`, :mod:`harvest.record_schema`,
:mod:`harvest.report_schema`), and what an adapter must do is asserted by
``tests/test_adapter_conformance.py``.
"""

from __future__ import annotations

# ===========================================================================
# RECORD CAP
# ===========================================================================
# The most changed observations one source may have pending: fetched by this
# run or carried from an earlier one, and not yet recorded. The fetch stage
# stops reading a source once it has this many; an unchanged observation never
# counts. ``sources.yaml -> pipeline.max_records`` sets it; to work through a
# large backlog or a MAPPING_VERSION bump in one go, ``harvest fetch
# --max-records N`` (what CI passes from the workflow's ``max_records`` input)
# overrides it for one run.
# ===========================================================================
DEFAULT_MAX_RECORDS = 50

#: The one address the harvester gives the sites it reads: in the User-Agent of
#: every request, and as the ``mailto`` that puts Crossref requests in its
#: polite pool. A shared project mailbox, not a person's, because it outlives
#: whoever maintains the catalogue and every request publishes it. It is
#: written here and nowhere else.
CONTACT_EMAIL = "iet-weid@ost.ch"

#: HTTP User-Agent for every outbound request. Descriptive, with a contact
#: address, per the harvesting etiquette in CLAUDE.md.
USER_AGENT = (
    "iea-wind-data-catalogue/0.1 "
    f"(+https://github.com/weid-ost/iea-wind-data-catalogue; {CONTACT_EMAIL})"
)

__version__ = "0.1.0"

__all__ = ["CONTACT_EMAIL", "DEFAULT_MAX_RECORDS", "USER_AGENT", "__version__"]
