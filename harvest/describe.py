"""The describe stage: every DOI cited or held, described by its authority (#53, ADR-0044).

The second stage of a harvest, and the only part of it that asks a DOI
registry anything. It runs after the fetch stage and before the infer stage,
and talks to them only through the work directory (:mod:`harvest.pipeline`).

**Which DOIs, in which order.** First the DOIs the fetched observations need
resolved (:meth:`harvest.adapters.base.Adapter.cites`), and the DOIs Crossref's
title search finds for the citations they name by title alone
(:meth:`~harvest.adapters.base.Adapter.title_queries`). Then every DOI the
catalogue holds that no authority has described yet: the records a page only
cites, which this stage exists to describe (#78). Then the refresh rotation:
a DOI already described is due again once every ``describe_refresh_weeks``
weeks (``sources.yaml``, 4 by default), in the week its hash picks, so the
refreshes spread evenly and need no state. Every DOI a registry names as the
concept of one asked about is asked about too, so a record keyed on a concept
has its own description (#52, #63). A record is a DOI record the catalogue
holds (:func:`held_dois`), including every DOI a GitHub repository's README
badge names (the repository's record cites it, ADR-0043).

**Which authority.** Zenodo describes the ``10.5281/zenodo.<n>`` DOIs, and
arXiv the ``10.48550/arXiv.<id>`` DOIs, each as the repository that holds the
work: it states what the registry's copy does not, such as whether it serves
the work's files (#65). DataCite and Crossref each describe the DOIs the other
has not: a DOI neither has described is asked of DataCite first (it answers
404 for a Crossref DOI), and of Crossref after, in the same stage.

**Turns and deadlines.** The title searches, DataCite, Crossref, Zenodo and
arXiv take turns, each with a weighted share of the stage's deadline
(``sources.yaml -> pipeline.describe_weights``): a fast authority leaves its
time to the next, and a slow one cannot take the others'. What a turn does not
reach is **not reached**, never "not found": the infer stage defers whatever
needed it, and the next run asks again.

**One file per answer**, written whole (``described/<authority>/``,
``titles/``), kept for ``carry_over_days``, and asked again after that or
after a failure.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from harvest.doi import normalise_doi

__all__ = [
    "DESCRIBE_ROUTE",
    "DEFAULT_REFRESH_WEEKS",
    "TURNS",
    "ZENODO_DOI",
    "ask",
    "badge_dois",
    "describe_stage",
    "due",
    "held_dois",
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


#: The order the describe stage's turns are taken in. DataCite before
#: Crossref, which describes what DataCite answered 404 for.
TURNS = ("title-search", "datacite", "crossref", "zenodo", "arxiv")


@dataclass
class TurnReport:
    """What one authority's turn asked, and what it could not reach."""

    asked: int = 0
    described: int = 0
    not_found: int = 0
    failed: int = 0
    reused: int = 0
    not_reached: int = 0
    unread: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"asked": self.asked, "described": self.described, "not_found": self.not_found,
                "failed": self.failed, "reused": self.reused, "not_reached": self.not_reached,
                "unread": self.unread}


class _Queue:
    """DOIs in the order to ask, each once; it may grow while it is read."""

    def __init__(self) -> None:
        self.items: list[str] = []
        self._seen: set[str] = set()

    def add(self, doi: str | None) -> None:
        doi = normalise_doi(doi) if doi else None
        if doi and doi not in self._seen:
            self._seen.add(doi)
            self.items.append(doi)

    def __iter__(self) -> Iterator[str]:
        index = 0
        while index < len(self.items):
            yield self.items[index]
            index += 1


def ask(adapter: Any, authority: str, dois: list[str]) -> dict[str, tuple[str, Any, str]]:
    """Ask ``authority`` about ``dois`` in one request: ``{doi: (outcome, raw, detail)}``.

    A DOI the answer describes is ``described``; one it does not is
    ``not-found``, unless the request failed (the adapter noted it in
    ``unread``), which makes every DOI in it ``failed``: not reached.
    """
    from harvest.registry import DESCRIBED, FAILED, NOT_FOUND

    before = len(adapter.unread)
    try:
        found = list(adapter.describe_observe(dois, adapter.describe_url(dois)))
    except Exception as exc:  # an adapter's failure is a failed request, never the stage's
        log.warning("describe: %s failed for %s: %s", authority, dois[0], exc)
        adapter.unread.append(f"describe: {authority}, {dois[0]}: {type(exc).__name__}: {exc}")
        found = []
    failed = adapter.unread[before:]
    by_doi: dict[str, Any] = {}
    for raw in found:
        if raw is None:
            continue
        doi = dois[0] if len(dois) == 1 else normalise_doi(raw.source_id)
        if doi:
            by_doi[doi] = raw.model_copy(update={"discovered_via": [DESCRIBE_ROUTE]})
    out: dict[str, tuple[str, Any, str]] = {}
    for doi in dois:
        if doi in by_doi:
            out[doi] = (DESCRIBED, by_doi[doi], "")
        elif failed:
            out[doi] = (FAILED, None, "; ".join(failed))
        else:
            out[doi] = (NOT_FOUND, None, "")
    return out


def _concept(authority: str, doi: str, raw: Any) -> str | None:
    """The concept DOI a registry's record names for ``doi``, if it is not ``doi`` itself."""
    from harvest.identity import canonical_doi

    if raw is None or authority not in ("datacite", "crossref"):
        return None
    wrapped = {"data": raw.payload} if authority == "datacite" else {"message": raw.payload}
    concept = canonical_doi(doi, wrapped).doi
    return concept if concept and concept != doi else None


def describe_stage(
    work: Any,
    root: Path | None = None,
    deadline_seconds: float | None = None,
    settings: Any = None,
    today: date | None = None,
    events_dir: Path | None = None,
    adapters: dict[str, Any] | None = None,
    title_client: Any = None,
) -> dict[str, Any]:
    """Ask every authority about the DOIs the run needs and the catalogue holds.

    Writes one file per answer to ``work`` and its report to
    ``work/reports/describe.json``, and returns the report. ``events_dir``,
    ``adapters`` (by source name) and ``title_client`` stand in for the
    repository's, for the tests.
    """
    from harvest import config as _config
    from harvest import http
    from harvest.adapters.base import ADAPTERS, SourceConfig, get_adapter, load_adapters
    from harvest.pipeline import Deadline, load_settings
    from harvest.registry import AUTHORITIES, DESCRIBED, NOT_FOUND, search_title

    settings = settings or load_settings(root)
    if deadline_seconds is None:
        deadline_seconds = settings.deadline_seconds("describe")
    today = today or datetime.now(timezone.utc).date()
    sources = _config.load_sources(root)
    load_adapters(list(sources), root)
    events = events_dir if events_dir is not None else _config.events_dir(root)
    http.PACER.configure(_config.load_hosts(root))
    held = held_dois(events)

    def enabled(name: str) -> bool:
        if adapters is not None:
            return name in adapters
        return name in sources and name in ADAPTERS and SourceConfig.from_mapping(
            name, sources.get(name)).enabled

    def adapter_for(name: str) -> Any:
        if adapters and name in adapters:
            adapters[name].events_dir = events
            return adapters[name]
        adapter = get_adapter(name)(config=SourceConfig.from_mapping(name, sources.get(name)))
        adapter.events_dir = events
        return adapter

    # -- what the fetched observations need ---------------------------------
    needs, titles = _Queue(), []
    read_by: dict[str, set[str]] = {name: set() for name in AUTHORITIES}
    for name in work.sources("fetched"):
        if name not in sources or name not in ADAPTERS:
            continue
        adapter = adapter_for(name)
        for _path, raw in work.fetched(name):
            for doi in adapter.cites(raw):
                needs.add(doi)
            for title in adapter.title_queries(raw):
                if title not in titles:
                    titles.append(title)
            if name in read_by:
                try:
                    read_by[name].add(normalise_doi(adapter.map(raw).identity_key) or "")
                except Exception:
                    pass

    weeks = {name: int(SourceConfig.from_mapping(name, sources.get(name)).get(
        "describe_refresh_weeks") or DEFAULT_REFRESH_WEEKS) for name in AUTHORITIES}

    def fresh(authority: str, doi: str) -> str | None:
        entry = work.described_entry(authority, doi)
        return entry.get("outcome") if entry and entry.get("outcome") in (DESCRIBED, NOT_FOUND) else None

    def known_crossref(doi: str) -> bool:
        by = held.get(doi, frozenset())
        return "crossref" in by and "datacite" not in by

    def queue_for(authority: str) -> _Queue:
        queue = _Queue()
        def wanted(doi: str) -> bool:
            if authority == "datacite":
                return not known_crossref(doi)
            if authority == "crossref":
                return not ZENODO_DOI.match(doi) and (
                    known_crossref(doi) or fresh("datacite", doi) == NOT_FOUND)
            # A repository describes the DOIs of the works it holds.
            return bool(ADAPTERS[authority].describes(doi, frozenset()))
        for doi in needs:
            if wanted(doi):
                queue.add(doi)
        registries = {"datacite", "crossref"}
        for doi, by in sorted(held.items()):
            missing = not (by & registries) if authority in registries else authority not in by
            if missing and wanted(doi):
                queue.add(doi)
        for doi, by in sorted(held.items()):
            if authority in by and wanted(doi) and due(doi, weeks[authority], today):
                queue.add(doi)
        return queue

    turns = [t for t in TURNS if (t == "title-search" and titles) or (t != "title-search" and enabled(t))]
    deadline = Deadline(deadline_seconds)
    report: dict[str, Any] = {"needs": len(needs.items), "titles": len(titles),
                              "authorities": {}, "notices": []}
    for index, turn_name in enumerate(turns):
        rest = turns[index:]
        weight = settings.describe_weights.get(turn_name, 1.0)
        turn = deadline.share(weight, sum(settings.describe_weights.get(t, 1.0) for t in rest))
        counts = TurnReport()
        report["authorities"][turn_name] = counts
        with http.PACER.until(turn.ends):
            if turn_name == "title-search":
                crossref_options = SourceConfig.from_mapping("crossref", sources.get("crossref"))
                mailto = str(crossref_options.get("mailto") or "") or None
                client = title_client or http.build_client()
                try:
                    for position, title in enumerate(titles):
                        kept = work.title_entry(title)
                        if kept is not None and kept.outcome != "failed":
                            counts.reused += 1
                            if kept.outcome == "match":
                                needs.add(kept.doi)
                            continue
                        if turn.expired():
                            counts.not_reached = len(titles) - position
                            break
                        found = search_title(client, title, mailto)
                        work.put_title(found)
                        counts.asked += 1
                        if found.outcome == "match":
                            counts.described += 1
                            needs.add(found.doi)
                        elif found.outcome == "no-match":
                            counts.not_found += 1  # the infer stage flags it, by its page
                        else:
                            counts.failed += 1  # the infer stage notes it, by its page
                finally:
                    if title_client is None:
                        client.close()
                continue

            adapter = adapter_for(turn_name)
            adapter.unread = []
            queue = queue_for(turn_name)
            size = max(1, int(getattr(adapter, "describe_batch", 1) or 1))
            batch: list[str] = []
            asked: set[str] = set()

            def flush(dois: list[str]) -> None:
                answers = ask(adapter, turn_name, dois)
                counts.asked += len(dois)
                for doi, (outcome, raw, detail) in answers.items():
                    work.put_described(turn_name, doi, outcome, raw, detail)
                    if outcome == DESCRIBED:
                        counts.described += 1
                        concept = _concept(turn_name, doi, raw)
                        if concept:
                            needs.add(concept)
                            queue.add(concept)
                    elif outcome == NOT_FOUND:
                        counts.not_found += 1
                    else:
                        counts.failed += 1

            for doi in queue:
                if doi in asked:
                    continue
                asked.add(doi)
                if doi in read_by.get(turn_name, ()):
                    continue  # its own routes read it this run
                kept = fresh(turn_name, doi)
                if kept is not None:
                    counts.reused += 1
                    entry = work.described_entry(turn_name, doi)
                    if kept == DESCRIBED and entry and entry.get("raw"):
                        from harvest.models import RawObservation

                        concept = _concept(turn_name, doi, RawObservation.model_validate(entry["raw"]))
                        if concept:
                            needs.add(concept)
                            queue.add(concept)
                    continue
                if turn.expired():
                    counts.not_reached += 1
                    continue
                batch.append(doi)
                if len(batch) >= size:
                    flush(batch)
                    batch = []
            if batch:
                if turn.expired():
                    counts.not_reached += len(batch)
                else:
                    flush(batch)
            counts.unread = list(adapter.unread)
            try:
                adapter.close()
            except Exception:  # pragma: no cover - defensive
                pass
        if counts.not_reached:
            report["notices"].append({
                "type": "describe_not_reached",
                "authority": turn_name,
                "detail": (f"{counts.not_reached} DOI(s) were not asked of {turn_name} before its "
                           "turn's deadline; what needs them waits for the next run"),
            })
        log.info("describe: %s asked %d, described %d, not found %d, failed %d, reused %d, "
                 "not reached %d", turn_name, counts.asked, counts.described, counts.not_found,
                 counts.failed, counts.reused, counts.not_reached)
    report["authorities"] = {name: counts.as_dict() for name, counts in report["authorities"].items()}
    report["hosts"] = http.PACER.report()
    work.write_report("describe", report)
    return report
