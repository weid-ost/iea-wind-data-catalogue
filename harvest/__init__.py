"""IEA Wind Data Catalogue harvester.

The harvest is a pipeline of four deterministic stages:

    harvest  ->  data/events/     (append-only, append-on-change, source of truth)
    replay   ->  data/records/     (derived CKAN package dicts, regenerable)
    validate ->  CKAN-compat gate (ADR-0021, fixture x-08)
    report   ->  data/state/last-run.json (written every run, even a no-op)

Read ``harvest/CONTRACT.md`` before writing an adapter. It is the interface
document the parallel tracks build against.
"""

from __future__ import annotations

# ===========================================================================
# CHANGE CAP
# ===========================================================================
# The most new or changed records one source may write in one run. Every
# source is read in full every run; this caps writes, never reads, and an
# unchanged record never counts against it. Changed records over the cap are
# reported as deferred and written by the next run. It keeps the unattended
# weekly commit reviewable; to write a large backlog or a MAPPING_VERSION bump
# in one go, ``harvest run --max-changes N`` (what CI passes from the
# workflow's ``max_changes`` input) overrides it for one run.
# ===========================================================================
DEFAULT_MAX_CHANGES = 50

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

__all__ = ["CONTACT_EMAIL", "DEFAULT_MAX_CHANGES", "USER_AGENT", "__version__"]
