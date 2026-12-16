"""The describe step: every DOI the catalogue holds, described by its authority (#53).

A DOI is described by the registry that minted it, DataCite or Crossref, and a
Zenodo DOI by Zenodo too, which states what DataCite's copy of a deposit does
not (its access conditions, its resource subtype). Whichever source found the
DOI, the description is that registry's own payload, mapped by that adapter's
own ``map()`` and filed under its own ``source_system``, through the same change
detection as everything else. Nobody re-maps another source's payload.

Each describing adapter (``datacite``, ``crossref``, ``zenodo``, ``arxiv``) runs
the step at the end of its ``harvest()``, after its own routes, for the DOIs
those routes did not read this run. arXiv has no routes of its own: it only
describes, and it asks about many DOIs in one request
(:func:`describe_in_batches`). The run reads the describing sources after
every other (``harvest.cli.run_order``), so a DOI found this run is described
this run.

**Which DOIs.** Every record keyed on a DOI, and every DOI a GitHub
repository's README badge names (the repository's record cites it, CONTRACT §4).

**Which authority.** Zenodo describes the ``10.5281/zenodo.<n>`` DOIs, and
arXiv the ``10.48550/arXiv.<id>`` DOIs, each as the repository that holds the
work: it states what the registry's copy does not, such as whether it serves
the work's files (#65). DataCite
and Crossref each describe the DOIs the other has not: a DOI neither has yet
described is asked of DataCite first (it answers 404 for a Crossref DOI) and of
Crossref after, which runs later in the run, so one run settles it.

**When.** Every run, each DOI that lacks this authority's description. The rest
are refreshed on a rotation: a DOI is due once every ``describe_refresh_weeks``
weeks (``sources.yaml``, 4 by default), in the week its hash picks, so a
source's refreshes are spread evenly over the period and need no state. The DOIs
that lack a description are asked first; when a host's time budget for the run
is spent (#46), the rest wait for the next run.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator
from urllib.parse import urlsplit

from harvest.doi import normalise_doi

__all__ = [
    "DESCRIBE_ROUTE",
    "DEFAULT_REFRESH_WEEKS",
    "ZENODO_DOI",
    "held_dois",
    "due",
    "targets",
    "describe",
    "describe_in_batches",
    "badge_dois",
]

log = logging.getLogger(__name__)

#: The discovery route a description records. It says why the authority was
#: asked (the catalogue holds the DOI), not why the work is IEA Wind's, so
#: ``sources.yaml`` declares it a generic route (ADR-0043).
DESCRIBE_ROUTE = "describe:doi"

#: How often a DOI already described is described again, when ``sources.yaml``
#: says nothing.
DEFAULT_REFRESH_WEEKS = 4

#: A Zenodo DOI. The numeric suffix is the record id.
ZENODO_DOI = re.compile(r"^10\.5281/zenodo\.(\d+)$")

#: The relation a GitHub record states to the DOI its README badge names.
BADGE_RELATION = "Cites"


def badge_dois(source: dict) -> list[str]:
    """The DOIs a GitHub scrape says its README badge names."""
    out: list[str] = []
    for item in source.get("related_identifiers") or []:
        if not isinstance(item, dict) or item.get("relation") != BADGE_RELATION:
            continue
        if str(item.get("identifier_type") or "").upper() != "DOI":
            continue
        doi = normalise_doi(item.get("identifier"))
        if doi and doi not in out:
            out.append(doi)
    return out


def held_dois(events_dir: Path | None = None) -> dict[str, frozenset[str]]:
    """``{doi: the sources that have described it}`` for every DOI the catalogue holds.

    A record keyed on a DOI holds it, and so does a GitHub record whose latest
    scrape names a README badge DOI. The sources that have described a DOI are
    the ones with a scrape in its record's log.
    """
    from harvest.events import read_all_events

    described: dict[str, frozenset[str]] = {}
    badges: set[str] = set()
    for identity, events in read_all_events(events_dir).items():
        scrapes = [event for event in events if event.event_type == "scraped"]
        if not scrapes:
            continue
        doi = normalise_doi(identity)
        if doi:
            described[doi] = frozenset(event.source_system for event in scrapes)
        github = [event for event in scrapes if event.source_system == "github"]
        if github:
            badges.update(badge_dois(github[-1].source))
    for doi in badges:
        described.setdefault(doi, frozenset())
    return described


def due(doi: str, weeks: int, today: date) -> bool:
    """Is ``doi`` due a refresh this week? Once every ``weeks`` weeks, in a week its hash picks."""
    weeks = max(1, int(weeks))
    slot = int(hashlib.sha256(doi.encode("utf-8")).hexdigest(), 16) % weeks
    return slot == (today.toordinal() // 7) % weeks


def targets(
    source: str,
    describes: Callable[[str, frozenset[str]], bool],
    events_dir: Path | None,
    read: Iterable[str] = (),
    weeks: int = DEFAULT_REFRESH_WEEKS,
    today: date | None = None,
) -> list[str]:
    """The DOIs ``source`` should describe this run, in the order to ask.

    ``describes(doi, described_by)`` says whether ``source`` is an authority for
    the DOI. ``read`` holds the DOIs the source's own routes read this run,
    which need nothing more. First every DOI the source has not yet described,
    then those due a refresh, each group in DOI order.
    """
    today = today or datetime.now(timezone.utc).date()
    skip = {normalise_doi(doi) or doi for doi in read}
    missing: list[str] = []
    refresh: list[str] = []
    for doi, described_by in sorted(held_dois(events_dir).items()):
        if doi in skip or not describes(doi, described_by):
            continue
        if source not in described_by:
            missing.append(doi)
        elif due(doi, weeks, today):
            refresh.append(doi)
    return missing + refresh


def describe(
    adapter: Any,
    describes: Callable[[str, frozenset[str]], bool],
    read: Iterable[str],
    url_for: Callable[[str], str],
    observe: Callable[[str, str], Any],
) -> Iterator[Any]:
    """Run the describe step for ``adapter``: ask its authority about each target, in order.

    ``observe(doi, url)`` asks for one DOI and returns its raw observation, or
    ``None`` when the authority has no record of it, noting any failure in
    ``adapter.unread`` itself. Each observation carries :data:`DESCRIBE_ROUTE`.
    Nothing runs for an adapter that has not been told where the event log is
    (CONTRACT §3, "The describe step"). When the host's time for the run is
    spent the step stops, and says how many DOIs wait for the next run.
    """
    def observe_one(dois: list[str], url: str) -> list[Any]:
        raw = observe(dois[0], url)
        return [] if raw is None else [raw]

    yield from describe_in_batches(adapter, describes, read, 1,
                                   lambda dois: url_for(dois[0]), observe_one)


def describe_in_batches(
    adapter: Any,
    describes: Callable[[str, frozenset[str]], bool],
    read: Iterable[str],
    size: int,
    url_for: Callable[[list[str]], str],
    observe: Callable[[list[str], str], list[Any]],
) -> Iterator[Any]:
    """:func:`describe`, for an authority that answers about several DOIs in one request.

    The queue is asked ``size`` DOIs at a time: ``url_for(dois)`` is the one
    request, and ``observe(dois, url)`` returns the raw observations it found,
    any number from none to ``len(dois)``, noting any failure in
    ``adapter.unread`` itself. arXiv's API takes a list of ids (#65).
    """
    if adapter.events_dir is None or adapter.config.get("describe", True) is False:
        return
    from harvest import http

    weeks = int(adapter.config.get("describe_refresh_weeks") or DEFAULT_REFRESH_WEEKS)
    queue = targets(adapter.source_name, describes, adapter.events_dir, read, weeks,
                    getattr(adapter, "today", None))
    size = max(1, int(size))
    described = 0
    for start in range(0, len(queue), size):
        dois = queue[start:start + size]
        url = url_for(dois)
        if http.PACER.spent(url):
            adapter.unread.append(
                f"describe: {len(queue) - start} DOI(s) wait for the next run, because "
                f"{urlsplit(url).hostname} has had its time for this run"
            )
            break
        for raw in observe(dois, url):
            described += 1
            yield raw.model_copy(update={"discovered_via": [DESCRIBE_ROUTE]})
    log.info("%s: described %d of the %d DOI(s) it was asked about",
             adapter.source_name, described, len(queue))
