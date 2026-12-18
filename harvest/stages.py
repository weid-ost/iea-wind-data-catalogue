"""The stages of a harvest, source by source (ADR-0044; :mod:`harvest.pipeline`).

Each stage is one function per source and one driver over every source:

=========  ======================  ==================  ====================
stage      per source              driver              writes
=========  ======================  ==================  ====================
fetch      :func:`fetch_source`    :func:`fetch_stage` ``fetched/``
describe   —                       ``harvest.describe.describe_stage``  ``described/``, ``titles/``
infer      :func:`infer_source`    :func:`infer_stage` ``observations/``
record     :func:`record_source`   :func:`record_stage` ``data/events/``, ``data/records/``
=========  ======================  ==================  ====================

:func:`run_one` runs fetch, infer and record for one source in memory, with a
registry that asks DOI registries directly; it is what
:func:`harvest.adapters.base.run_adapter` is, for the tests.
"""

from __future__ import annotations

import logging
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harvest import config as _config
from harvest import http as _http
from harvest.adapters.base import (
    ADAPTERS,
    Adapter,
    Deferral,
    SourceConfig,
    SourceResult,
    fetch_state_scope,
    get_adapter,
    is_unchanged,
    load_adapters,
)
from harvest.doi import normalise_doi
from harvest.events import read_all_events, record_scrape
from harvest.http import FetchState
from harvest.models import MappedObservation, RawObservation
from harvest.pipeline import Carried, Deadline, Settings, WorkDir, load_settings, reconcile
from harvest.registry import AUTHORITIES, LiveRegistry

__all__ = [
    "FetchOutcome",
    "InferOutcome",
    "RecordOutcome",
    "authority_described",
    "fetch_source",
    "infer_source",
    "record_source",
    "run_one",
    "fetch_stage",
    "infer_stage",
    "record_stage",
    "describe_observations",
    "source_order",
]

log = logging.getLogger(__name__)

#: Why a fetch stopped before its routes ended.
MAX_RECORDS = "max_records"
DEADLINE = "deadline"


# ---------------------------------------------------------------------------
# Outcomes
# ---------------------------------------------------------------------------


@dataclass
class FetchOutcome:
    """What one source's fetch read, wrote and could not reach."""

    source: str
    enabled: bool = True
    reachable: bool = True
    implemented: bool = True
    seen: int = 0
    fetched: int = 0
    unchanged: int = 0
    already_pending: int = 0
    not_modified: int = 0
    #: ``""`` when the routes ran to their end; else :data:`MAX_RECORDS` or :data:`DEADLINE`.
    stopped: str = ""
    errors: list[str] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)
    notices: list[dict] = field(default_factory=list)
    #: The adapter's :attr:`~harvest.adapters.base.Adapter.alarms` (#89).
    alarms: list[dict] = field(default_factory=list)
    carried: dict[str, int] = field(default_factory=dict)

    @property
    def complete(self) -> bool:
        """Did the source read every route, with nothing failing? Only then may
        its fetch state be kept (#29)."""
        return (self.enabled and self.reachable and self.implemented and not self.stopped
                and not self.errors)

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled, "reachable": self.reachable, "implemented": self.implemented,
            "seen": self.seen, "fetched": self.fetched, "unchanged": self.unchanged,
            "already_pending": self.already_pending, "not_modified": self.not_modified,
            "stopped": self.stopped, "complete": self.complete, "errors": self.errors,
            "unread": self.unread, "carried": self.carried,
        }


@dataclass
class InferOutcome:
    """What one source's infer stage made of what it fetched."""

    source: str
    assembled: int = 0
    observations: int = 0
    unchanged: int = 0
    deferred: list[Deferral] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)
    notices: list[dict] = field(default_factory=list)
    dropped_dois: list[dict] = field(default_factory=list)
    tables: list[dict] = field(default_factory=list)
    identity_keys: list[str] = field(default_factory=list)
    deferred_keys: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "assembled": self.assembled, "observations": self.observations,
            "unchanged": self.unchanged, "deferred": [d.as_dict() for d in self.deferred],
            "errors": self.errors, "unread": self.unread,
            "identity_keys": self.identity_keys, "deferred_keys": self.deferred_keys,
        }


@dataclass
class RecordOutcome:
    """What one source's record stage appended."""

    source: str
    changed: int = 0
    unchanged: int = 0
    errors: list[str] = field(default_factory=list)
    identity_keys: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"changed": self.changed, "unchanged": self.unchanged, "errors": self.errors}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def authority_described(events_dir: Path | None) -> set[str]:
    """The DOI records an authority (:data:`harvest.registry.AUTHORITIES`) has described."""
    out: set[str] = set()
    for identity, events in read_all_events(events_dir).items():
        doi = normalise_doi(identity)
        if doi and any(e.event_type == "scraped" and e.source_system in AUTHORITIES for e in events):
            out.add(doi)
    return out


def source_order(sources: dict, asked: list[str] | None = None) -> list[str]:
    """The sources a stage takes in turn: ``sources.yaml`` order, narrowed by ``--source``."""
    names = [name for name in sources if not asked or name in asked]
    names += [name for name in asked or [] if name not in sources]
    return names


def _adapter(name: str, sources: dict, events_dir: Path | None) -> Adapter:
    adapter = get_adapter(name)(config=SourceConfig.from_mapping(name, sources.get(name)))
    adapter.events_dir = events_dir
    return adapter


def _deadline_lines(skipped_before: dict[str, int]) -> list[str]:
    lines = []
    for host, pace in sorted(_http.PACER.hosts.items()):
        skipped = pace.skipped - skipped_before.get(host, 0)
        if skipped:
            lines.append(f"{host}: {skipped} request(s) not sent, because the deadline passed")
    return lines


# ---------------------------------------------------------------------------
# Fetch
# ---------------------------------------------------------------------------


def fetch_source(
    adapter: Adapter,
    work: WorkDir,
    deadline: Deadline,
    max_records: int,
    events_dir: Path,
    fetch_states: dict[str, Any] | None = None,
    pending: int = 0,
) -> FetchOutcome:
    """Read one source's routes into ``work``, until they end, ``max_records``
    changed observations are pending, or ``deadline`` passes. Never raises.

    Only a changed observation is written and counted (ADR-0026): one the
    event log already holds, routes and all (``x-30``), is skipped, and so is
    one already pending with the same change token. ``pending`` is how many
    the source carried in; they count against ``max_records`` too, so the
    source fetches only ``max_records - pending`` more. A source whose records
    are built from a whole crawl (``fetch_unit == "crawl"``) is not capped
    here: its records are counted when the infer stage assembles them.
    """
    out = FetchOutcome(source=adapter.source_name, enabled=adapter.config.enabled)
    if not adapter.config.enabled:
        log.info("source %s disabled in sources.yaml; skipping", adapter.source_name)
        return out

    adapter.events_dir = events_dir
    adapter.unread = []
    adapter.alarms = []
    capped = adapter.fetch_unit == "record"
    budget = max(0, max_records - pending) if capped else None
    if capped and budget == 0:
        out.stopped = MAX_RECORDS
        log.info("source %s has %d observation(s) pending, its max_records; fetching no more",
                 adapter.source_name, pending)
        return out

    scope = fetch_state_scope(adapter)
    if fetch_states is not None:
        saved = fetch_states.get(adapter.source_name)
        current = isinstance(saved, dict) and all(saved.get(k) == v for k, v in scope.items())
        adapter.fetch_state = FetchState(previous=dict(saved.get("urls") or {}) if current else {})
    held = {(raw.source_id, raw.source_key) for _, raw in work.fetched(adapter.source_name)}
    skipped_before = {host: pace.skipped for host, pace in _http.PACER.hosts.items()}

    with _http.PACER.until(deadline.ends):
        observations = None
        try:
            observations = iter(adapter.harvest())
            for raw in observations:
                out.seen += 1
                if capped:
                    if adapter.recorded(raw, events_dir):
                        out.unchanged += 1
                        continue
                    if (raw.source_id, raw.source_key) in held:
                        out.already_pending += 1
                        continue
                work.put_fetched(raw)
                held.add((raw.source_id, raw.source_key))
                out.fetched += 1
                if capped and out.fetched >= budget:
                    out.stopped = MAX_RECORDS
                    break
                if deadline.expired():
                    out.stopped = DEADLINE
                    break
        except NotImplementedError as exc:
            out.implemented = False
            out.errors.append(f"not implemented: {exc}")
            log.warning("adapter %s is a stub: %s", adapter.source_name, exc)
        except Exception as exc:  # the stage must survive anything an adapter does
            from harvest.adapters.base import SourceUnreachable

            out.reachable = False
            out.errors.append(str(exc) if isinstance(exc, SourceUnreachable)
                              else f"{type(exc).__name__}: {exc}")
            log.warning("source %s unreachable: %s", adapter.source_name, out.errors[-1],
                        exc_info=not isinstance(exc, SourceUnreachable))
        finally:
            if observations is not None and hasattr(observations, "close"):
                try:
                    observations.close()
                except Exception:  # pragma: no cover - defensive
                    log.debug("closing %s's harvest failed", adapter.source_name, exc_info=True)
            try:
                adapter.close()
            except Exception:  # pragma: no cover - defensive
                log.debug("adapter %s close() failed", adapter.source_name, exc_info=True)

    out.not_modified = adapter.fetch_state.not_modified
    out.seen += out.not_modified
    out.unchanged += out.not_modified
    out.unread = list(adapter.unread)
    stopped_requests = _deadline_lines(skipped_before)
    if stopped_requests:
        out.unread.extend(stopped_requests)
        out.stopped = out.stopped or DEADLINE
    out.notices = list(getattr(adapter, "notices", []) or [])
    out.alarms = list(adapter.alarms)
    if out.complete and fetch_states is not None:
        work.put_fetch_state(adapter.source_name, {**scope, "urls": adapter.fetch_state.kept})
    if out.stopped == MAX_RECORDS:
        log.info("source %s: stopped at max_records=%d (%d carried, %d fetched); the rest "
                 "waits for the next run", adapter.source_name, max_records, pending, out.fetched)
    elif out.stopped == DEADLINE:
        log.warning("source %s: its turn's deadline passed; what it did not read waits for "
                    "the next run", adapter.source_name)
    return out


def fetch_stage(
    work: WorkDir,
    root: Path | None = None,
    asked: list[str] | None = None,
    max_records: int | None = None,
    deadline_seconds: float | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """The fetch stage over every enabled source, each in its weighted turn."""
    from harvest import events as event_log

    settings = settings or load_settings(root)
    max_records = settings.max_records if max_records is None else max_records
    if deadline_seconds is None:
        deadline_seconds = settings.deadline_seconds("fetch")
    sources = _config.load_sources(root)
    load_adapters(list(sources), root)
    events = _config.events_dir(root)
    _http.PACER.configure(_config.load_hosts(root))
    fetch_states = _http.load_fetch_states(
        _config.fetch_state_path(root), beside=event_log.fingerprint(events)
    )

    def recorded(source: str, raw: RawObservation) -> bool:
        if source not in sources or source not in ADAPTERS:
            return True  # a source that has gone: nothing to record it with
        adapter = _adapter(source, sources, events)
        if adapter.fetch_unit != "record":
            return False  # a crawl is superseded by the next one, never "recorded"
        return adapter.recorded(raw, events)

    # A new run: the stage reports a carried work directory holds are the
    # last run's, and must never be read as this run's (a later stage
    # whose step timed out leaves no report, and is reported as such).
    work.clear("reports")
    carried = reconcile(work, recorded, settings.carry_over_days)
    names = [n for n in source_order(sources, asked) if n in ADAPTERS or n not in sources]
    deadline = Deadline(deadline_seconds)
    report: dict[str, Any] = {"max_records": max_records, "sources": {}, "notices": [],
                              "alarms": [], "events_fingerprint": event_log.fingerprint(events)}
    for index, name in enumerate(names):
        rest = names[index:]
        weight = settings.fetch_weights.get(name, 1.0)
        turn = deadline.share(weight, sum(settings.fetch_weights.get(n, 1.0) for n in rest))
        try:
            adapter = _adapter(name, sources, events)
        except Exception as exc:
            log.error("source %s has no adapter: %s", name, exc)
            report["sources"][name] = {"enabled": True, "reachable": False, "implemented": False,
                                       "errors": [str(exc)]}
            continue
        counts = carried.get(name, Carried())
        outcome = fetch_source(adapter, work, turn, max_records, events, fetch_states,
                               pending=counts.pending)
        outcome.carried = counts.as_dict()
        report["sources"][name] = outcome.as_dict()
        report["notices"].extend(outcome.notices)
        report["alarms"].extend(outcome.alarms)
    report["hosts"] = _http.PACER.report()
    work.write_report("fetch", report)
    return report


# ---------------------------------------------------------------------------
# Infer
# ---------------------------------------------------------------------------


def infer_source(
    adapter: Adapter,
    work: WorkDir,
    registry: Any,
    events_dir: Path,
    described: set[str],
    max_records: int | None = None,
    deadline: Deadline | None = None,
) -> InferOutcome:
    """Turn one source's fetched observations into the observations to record.

    Three things keep a record from being written half-built (#78):

    * the adapter's :meth:`~harvest.adapters.base.Adapter.assemble` defers an
      observation that needs a DOI the describe stage did not reach;
    * a record keyed on a DOI is written by a source whose observation only
      cites the work (``describes_work = False``: iea-wind.org) only once an
      authority has described it, earlier (``described``) or this run
      (``registry.described``). Otherwise it waits, so a page that only cites
      a work can never be all a record says about it;
    * nothing here asks the network, except Claude, for a page only a model
      can classify.

    A crawl's records count against ``max_records`` here, changed ones only.
    """
    out = InferOutcome(source=adapter.source_name)
    raws = [raw for _, raw in work.fetched(adapter.source_name)]
    adapter.events_dir = events_dir
    unread_before = len(adapter.unread)
    adapter.fetch_state = FetchState()
    adapter.described_before = described
    crawl = adapter.fetch_unit != "record"
    with _http.PACER.until(deadline.ends if deadline is not None else None):
        try:
            for item in adapter.assemble(raws, registry):
                if isinstance(item, Deferral):
                    out.deferred.append(item)
                    continue
                out.assembled += 1
                try:
                    mapped = adapter.map(item)
                except Exception as exc:
                    log.exception("map() failed for %s:%s", item.source_system, item.source_id)
                    out.errors.append(f"map failed for {item.source_system}:{item.source_id}: {exc}")
                    continue
                doi = normalise_doi(mapped.identity_key)
                if (doi and not adapter.describes_work and doi not in described
                        and not registry.described(doi)):
                    out.deferred.append(Deferral(item.source_id, "awaiting description", [doi]))
                    out.deferred_keys.append(mapped.identity_key)
                    continue
                routes = list(mapped.discovered_via or item.discovered_via)
                if is_unchanged(mapped.identity_key, mapped.source_system, mapped.source_key,
                                routes, events_dir):
                    out.unchanged += 1
                    continue
                if crawl and max_records is not None and out.observations >= max_records:
                    out.deferred.append(Deferral(item.source_id, MAX_RECORDS))
                    out.deferred_keys.append(mapped.identity_key)
                    continue
                work.put_observation(adapter.source_name, {
                    "mapped": mapped.model_dump(mode="json"),
                    "discovered_via": routes,
                    "fetched_at": item.fetched_at,
                })
                out.observations += 1
                out.identity_keys.append(mapped.identity_key)
        except Exception as exc:  # one source's failure is that source's
            log.exception("assembling %s failed", adapter.source_name)
            out.errors.append(f"{type(exc).__name__}: {exc}")
        finally:
            try:
                adapter.close()
            except Exception:  # pragma: no cover - defensive
                log.debug("adapter %s close() failed", adapter.source_name, exc_info=True)
    out.unread = list(adapter.unread[unread_before:])
    out.notices = list(getattr(adapter, "notices", []) or [])
    drop_log = getattr(adapter, "drop_log", None)
    out.dropped_dois = drop_log.as_notices() if drop_log is not None and len(drop_log) else []
    out.tables = list(getattr(adapter, "tables", []) or [])
    for deferral in out.deferred:
        if deferral.reason != MAX_RECORDS:
            log.info("%s: %s deferred (%s%s)", adapter.source_name, deferral.source_id,
                     deferral.reason, f": {', '.join(deferral.dois)}" if deferral.dois else "")
    return out


def describe_observations(
    work: WorkDir,
    sources: dict,
    events_dir: Path,
    identities: set[str],
) -> dict[str, InferOutcome]:
    """Each authority's description of a DOI record the catalogue holds or now holds.

    The describe stage asked about more DOIs than become records (a page's
    DOIs before the page was classified, a version's concept); only a
    description of a record, held already or written this run, is recorded,
    so a description never mints a record by itself. A DOI an authority's own
    routes fetched this run is described by that observation, not twice.

    A record is described by the authority's answer **for the DOI it is keyed
    on**. An answer for a version DOI, asked to find its concept, folds into
    the concept's record by :func:`harvest.identity.canonical_doi`, but it is
    the version's description, not the work's (ADR-0042): DataCite's record of
    a Zenodo version has its own date and none of the concept's keywords, and
    filing it would make the two take turns on one record. So it is used to
    resolve, never filed; the concept's own answer is.
    """
    from harvest.events import iter_identity_keys

    held = set(iter_identity_keys(events_dir)) | set(identities)
    outcomes: dict[str, InferOutcome] = {}
    for authority in AUTHORITIES:
        if authority not in sources or authority not in ADAPTERS:
            continue
        adapter = _adapter(authority, sources, events_dir)
        out = outcomes.setdefault(authority, InferOutcome(source=authority))
        own = set()
        for entry in work.observations(authority):
            own.add(entry["mapped"]["identity_key"])
        for entry in work.described_entries(authority):
            if entry.get("outcome") != "described" or not entry.get("raw"):
                continue
            raw = RawObservation.model_validate(entry["raw"])
            try:
                mapped = adapter.map(raw)
            except Exception as exc:
                out.errors.append(f"map failed for {authority}:{raw.source_id}: {exc}")
                continue
            if mapped.identity_key not in held or mapped.identity_key in own:
                continue
            if normalise_doi(entry["doi"]) != normalise_doi(mapped.identity_key):
                continue  # a version's answer: it resolved the concept; the concept's is filed
            routes = list(mapped.discovered_via or raw.discovered_via)
            if is_unchanged(mapped.identity_key, authority, mapped.source_key, routes, events_dir):
                out.unchanged += 1
                continue
            own.add(mapped.identity_key)
            work.put_observation(authority, {"mapped": mapped.model_dump(mode="json"),
                                             "discovered_via": routes,
                                             "fetched_at": raw.fetched_at})
            out.observations += 1
            out.identity_keys.append(mapped.identity_key)
    return outcomes


def infer_stage(
    work: WorkDir,
    root: Path | None = None,
    deadline_seconds: float | None = None,
    settings: Settings | None = None,
    max_records: int | None = None,
    asked: list[str] | None = None,
) -> dict[str, Any]:
    """The infer stage over every source with something fetched, then the descriptions.

    ``asked`` (``--source``) narrows it to those sources, as it narrowed the fetch.
    """
    from harvest import extract as extraction
    from harvest.registry import FileRegistry

    settings = settings or load_settings(root)
    max_records = settings.max_records if max_records is None else max_records
    if deadline_seconds is None:
        deadline_seconds = settings.deadline_seconds("infer")
    sources = _config.load_sources(root)
    load_adapters(list(sources), root)
    events = _config.events_dir(root)
    registry = FileRegistry(work)
    described = authority_described(events)
    work.clear("observations")
    deadline = Deadline(deadline_seconds)
    report: dict[str, Any] = {"sources": {}, "notices": [], "dropped_dois": [], "tables": []}
    identities: set[str] = set()
    names = [n for n in source_order(sources, asked) if n in ADAPTERS
             and (work.fetched(n) or n not in AUTHORITIES)]
    for name in names:
        if not SourceConfig.from_mapping(name, sources.get(name)).enabled:
            continue
        adapter = _adapter(name, sources, events)
        outcome = infer_source(adapter, work, registry, events, described,
                               max_records=max_records, deadline=deadline)
        identities.update(outcome.identity_keys)
        report["sources"][name] = outcome.as_dict()
        report["notices"].extend(outcome.notices)
        report["dropped_dois"].extend(outcome.dropped_dois)
        report["tables"].extend(outcome.tables)
    for authority, outcome in describe_observations(work, sources, events, identities).items():
        if not (outcome.observations or outcome.errors or authority in report["sources"]):
            continue
        entry = report["sources"].setdefault(authority, InferOutcome(source=authority).as_dict())
        entry["described"] = outcome.observations
        entry["described_unchanged"] = outcome.unchanged
        entry["errors"] = [*entry.get("errors", []), *outcome.errors]
    report["cache_hits"] = extraction.STATS.hits
    report["cache_misses"] = extraction.STATS.misses
    work.write_report("infer", report)
    return report


# ---------------------------------------------------------------------------
# Record
# ---------------------------------------------------------------------------


def record_source(source: str, work: WorkDir, events_dir: Path, dry_run: bool = False) -> RecordOutcome:
    """Append one source's inferred observations to the event log. Nothing else writes there."""
    out = RecordOutcome(source=source)
    for entry in work.observations(source):
        try:
            mapped = MappedObservation.model_validate(entry["mapped"])
        except Exception as exc:
            out.errors.append(f"unreadable observation: {exc}")
            continue
        routes = list(entry.get("discovered_via") or mapped.discovered_via or [])
        if is_unchanged(mapped.identity_key, mapped.source_system, mapped.source_key, routes,
                        events_dir):
            out.unchanged += 1
            continue
        if not dry_run:
            try:
                record_scrape(
                    identity_key=mapped.identity_key,
                    source_system=mapped.source_system,
                    source_id=mapped.source_id,
                    source_key=mapped.source_key,
                    source=mapped.source.model_dump(mode="json", exclude_none=True),
                    provenance=mapped.provenance,
                    discovered_via=routes,
                    events_dir=events_dir,
                    observed_at=entry.get("fetched_at") or None,
                )
            except ValueError as exc:
                # e.g. a slug collision. One record's problem, not the run's.
                log.error("could not record %s: %s", mapped.identity_key, exc)
                out.errors.append(f"{mapped.identity_key}: {exc}")
                continue
        out.changed += 1
        out.identity_keys.append(mapped.identity_key)
    return out


def tidy_fetched(work: WorkDir, sources: dict, events_dir: Path, infer: dict[str, Any],
                 recorded: dict[str, RecordOutcome] | None = None,
                 adapters: dict[str, Adapter] | None = None) -> None:
    """Remove the fetched observations this run has carried through every stage.

    One goes once the infer stage processed its source without deferring it
    and the record stage appended what infer made of it: whether that was a
    new event, nothing (unchanged), or a drop (its DOI is registered nowhere).
    Everything else stays pending, counted against ``max_records`` next run:
    a source the infer stage did not reach (no report: its step timed out),
    one with errors in either stage, and every observation it deferred.
    Superseded ones go regardless. ``adapters`` gives the adapter to use for
    a source, in place of the registered one (as :func:`run_one` does).
    """
    recorded, adapters = recorded or {}, adapters or {}
    for source in work.sources("fetched"):
        for path in work.superseded(source):
            path.unlink()
        if source not in adapters and (source not in sources or source not in ADAPTERS):
            continue
        entry = (infer.get("sources") or {}).get(source)
        if entry is None or entry.get("errors"):
            continue
        if source in recorded and recorded[source].errors:
            continue
        held = {d.get("source_id") for d in entry.get("deferred") or []}
        adapter = adapters.get(source) or _adapter(source, sources, events_dir)
        if adapter.fetch_unit != "record":
            if not held:  # a crawl goes whole, or waits whole
                for path, _raw in work.fetched(source):
                    path.unlink()
            continue
        for path, raw in work.fetched(source):
            if raw.source_id not in held:
                path.unlink()


def run_one(
    adapter: Adapter,
    max_records: int,
    events_dir: Path | None = None,
    dry_run: bool = False,
    fetch_states: dict[str, Any] | None = None,
    registry: Any = None,
) -> SourceResult:
    """Fetch, infer and record one source, in memory. Never raises."""
    events = events_dir if events_dir is not None else _config.events_dir()
    result = SourceResult(source=adapter.source_name, enabled=adapter.config.enabled)
    with tempfile.TemporaryDirectory(prefix="harvest-") as tmp:
        work = WorkDir(Path(tmp))
        fetched = fetch_source(adapter, work, Deadline(None), max_records, events,
                               fetch_states=fetch_states)
        result.reachable, result.implemented = fetched.reachable, fetched.implemented
        result.seen, result.not_modified = fetched.seen, fetched.not_modified
        result.errors.extend(fetched.errors)
        if fetched.stopped == MAX_RECORDS:
            result.deferred += 1  # at least one more changed observation was waiting
        owned = None
        if registry is None:
            owned = adapter.registry_client()
            registry = LiveRegistry(owned)
        try:
            inferred = infer_source(adapter, work, registry, events, authority_described(events),
                                    max_records=max_records)
        finally:
            if owned is not None and hasattr(owned, "close"):
                owned.close()
        recorded = record_source(adapter.source_name, work, events, dry_run)
        result.changed = recorded.changed
        result.identity_keys = recorded.identity_keys
        result.skipped_unchanged = fetched.unchanged + inferred.unchanged + recorded.unchanged
        result.deferred += len(inferred.deferred)
        result.deferred_keys = inferred.deferred_keys
        result.errors.extend([*inferred.errors, *recorded.errors])
        result.unread = [*fetched.unread, *inferred.unread]
        if (fetch_states is not None and not dry_run and fetched.complete
                and not inferred.deferred and not inferred.errors and not recorded.errors):
            state = work.fetch_state(adapter.source_name)
            if state is not None:
                fetch_states[adapter.source_name] = state
    return result


def record_stage(work: WorkDir, root: Path | None = None, dry_run: bool = False,
                 annotations: bool = True, materialize: bool = True,
                 linkcheck: bool = False, previous: dict[str, Any] | None = None) -> Any:
    """Append, materialise, validate, reconcile, keep the fetch state, and report.

    Returns the :class:`harvest.runreport.RunReport` it wrote to
    ``data/state/last-run.json``.
    """
    from harvest import events as event_log
    from harvest.runreport import compose

    sources = _config.load_sources(root)
    load_adapters(list(sources), root)
    events = _config.events_dir(root)
    recorded: dict[str, RecordOutcome] = {}
    for source in work.sources("observations"):
        recorded[source] = record_source(source, work, events, dry_run)
    infer = work.report("infer") or {}

    report = compose(work, recorded, previous=previous, dry_run=dry_run, root=root)

    if annotations:
        from harvest.annotations import apply_annotations, check_pins

        outcome = apply_annotations(root=root, events_dir=events)
        report.add_notices(outcome.as_notices())
        report.add_notices(check_pins(root=root, events_dir=events))
        log.info("%s", outcome.summary())

    if materialize:
        from harvest.materialize import materialize_all

        outcome = materialize_all(root=root)
        report.records_total = outcome.total
        report.records_written = len(outcome.written)
        report.records_unchanged = len(outcome.unchanged)
        report.records_pruned = len(outcome.pruned)
        report.add_notices(outcome.notices)
        report.unmapped_licenses = outcome.unmapped_licenses
        report.inclusion = outcome.inclusion
        report.validation_violations = [str(v) for v in outcome.violations]
        report.ok = report.ok and outcome.ok

    tables = infer.get("tables") or []
    if tables:
        from harvest.tasktables import load_records, reconcile as reconcile_tables

        deferred = [key for entry in (infer.get("sources") or {}).values()
                    for key in entry.get("deferred_keys") or []]
        report.add_task_tables(reconcile_tables(
            tables, load_records(_config.records_dir(root)),
            dropped=report.dropped_dois, deferred=deferred,
        ))

    if linkcheck:
        from harvest.linkcheck import check_records, write_link_report

        link_report = check_records(root=root)
        write_link_report(link_report, root=root)
        report.add_notices(link_report.as_notices())

    report.add_notices(event_log.log_problems())

    if not dry_run and not report.validation_violations:
        # Only now, past the gate: a run the gate fails has its events put
        # back by the workflow, so what it fetched must stay pending.
        tidy_fetched(work, sources, events, infer, recorded)
        fetch_states = _http.load_fetch_states(_config.fetch_state_path(root),
                                               beside=_kept_beside(work))
        for source in sources:
            state = work.fetch_state(source)
            infer_entry = (infer.get("sources") or {}).get(source) or {}
            done = recorded.get(source)
            if (state is not None and not infer_entry.get("deferred")
                    and not infer_entry.get("errors") and not (done and done.errors)):
                fetch_states[source] = state
        _http.save_fetch_states(fetch_states, _config.fetch_state_path(root),
                                beside=event_log.fingerprint(events))
    report.finished_at = None
    report.write(root=root)
    return report


def _kept_beside(work: WorkDir) -> str:
    """The event-log fingerprint the fetch stage read the fetch state beside."""
    fetch = work.report("fetch") or {}
    return str(fetch.get("events_fingerprint") or "")
