"""The event log — the source of truth (ADR-0037).

``data/events/<slug>.jsonl``, one file per identity, append-only, **append-on-change
only**. A scrape whose source key matches the last one for that source writes
nothing at all; the fact that the run happened is recorded in
``data/state/last-run.json`` instead (ADR-0026).

``data/records/`` is a materialised view of this directory and can be deleted and
regenerated at any time. This directory cannot.

Note on filenames: ADR-0037 speaks of ``data/events/<identity-key>.jsonl``, but an
identity key contains ``/`` and ``|``. The file stem is therefore the
:func:`~harvest.identity.slug_for_identity` rendering of the key — the same
slug used for ``data/records/<slug>.json``, the CKAN ``package.name`` and the site
URL — and every line carries the unabbreviated ``identity_key`` inside it.

**Resolution (ADR-0038), implemented in :func:`resolve`:**

1. ``scraped`` replaces that *source system's* contribution wholesale. When
   several systems describe one identity (fixture ``x-01``), each system's
   block is replaced independently and the blocks are composed in the
   precedence order declared in ``sources.yaml``. Two things accumulate from
   every scrape instead: the discovery routes (ADR-0043) and the record's
   ``alias_dois`` (#52), because neither stops being true when a later scrape
   does not repeat it. Each system's accumulated ``alias_dois`` then compose
   like any other union, so the order the systems scraped in changes nothing.
2. ``annotated`` sets ``local`` fields, latest event wins per field — except
   for :data:`~harvest.models.SET_VALUED_FIELDS`, which union.
3. Effective value = source if the source provides one, else local; set-valued
   fields union both. A scalar the source has taken over is a **displacement**:
   the local value is still in the log, and a notice is raised. Access is
   weighed rather than composed (:mod:`harvest.access`), so a curator's
   ``access_status`` is displaced, with the notice, exactly when the
   repository's statement, the DOI registry's or an open licence published
   for the work gives a different one (#64).
4. ``withdrawn`` marks the record withdrawn. It is never deleted (ADR-0027).
5. **Provenance follows the value shown** (#54). A scalar's provenance is the
   entry the winning system recorded for it, naming that system; a
   set-valued field's names every system that contributed to the union. The
   composition that picks the value is the one that picks its provenance, so
   the two cannot disagree. A value a system's block states with no entry of
   its own was stated by that system: ``api``, naming it (#60).
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from harvest import config
from harvest.access import displacing_evidence
from harvest.identity import disambiguated_slug, slug_for_identity
from harvest.licenses import UNMAPPED_LICENSE_ID
from harvest.models import (
    SET_VALUED_FIELDS,
    sanitise_payload,
    Event,
    FieldProvenance,
    ResolvedRecord,
    utcnow,
)

__all__ = [
    "DEFAULT_SOURCE_PRECEDENCE",
    "event_path",
    "append_event",
    "read_events",
    "read_all_events",
    "fingerprint",
    "iter_identity_keys",
    "last_event",
    "last_source_key",
    "has_changed",
    "recorded_routes",
    "resolve",
    "replay",
    "record_scrape",
    "annotate",
    "withdraw",
    "raise_notice",
    "NOTICE_EVENT_TYPES",
]

log = logging.getLogger(__name__)

#: Fallback precedence when ``sources.yaml`` declares none. Lower wins.
#: Rationale: DOI registries state the authoritative bibliographic record;
#: repositories state the artifact; HTML pages are inference and rank last.
DEFAULT_SOURCE_PRECEDENCE: dict[str, int] = {
    "datacite": 10,
    "crossref": 20,
    "zenodo": 30,
    "osti": 40,
    "arxiv": 45,
    "wdh": 50,
    "github": 60,
    "ieawind": 90,
}

_EMPTY = (None, "", [], {})

#: Event types that carry a ``notice`` rather than metadata. All three end
#: up in ``ResolvedRecord.notices`` and therefore on the record page and in
#: the run report. ``merge_proposal`` is here because a proposal that lives
#: only in ``data/state/merge-proposals.json`` is not durable: that file is
#: rewritten wholesale on every pass, while ADR-0037 makes ``data/events/`` the
#: source of truth, and the spec requires a proposal to be recorded rather
#: than applied silently (compliance-10).
NOTICE_EVENT_TYPES = ("displacement_notice", "pin_notice", "merge_proposal")


# ---------------------------------------------------------------------------
# Reading and writing
# ---------------------------------------------------------------------------


def event_path(identity_key: str, events_dir: Path | None = None) -> Path:
    """``data/events/<slug>.jsonl`` for an identity key.

    Usually just :func:`~harvest.identity.slug_for_identity`. When the plain
    slug is already owned by a *different* identity — the slug is lossy, two
    DOIs can render to one (site-07) — this returns the
    :func:`~harvest.identity.disambiguated_slug` file instead. First writer
    keeps the plain name, so no existing record ever moves; the late arrival
    gets a distinct log rather than being refused a place in the catalogue.

    Read and write agree because both go through here.
    """
    directory = events_dir or config.events_dir()
    plain = directory / f"{slug_for_identity(identity_key)}.jsonl"
    incumbent = _identity_in_file(plain)
    if incumbent is None or incumbent == identity_key:
        return plain

    fallback = directory / f"{disambiguated_slug(identity_key)}.jsonl"
    if _identity_in_file(fallback) == identity_key:
        return fallback

    # Neither canonical name holds this identity, but a hand-written or
    # hand-renamed file still might. Losing an existing log because its name is
    # unexpected would be the worse failure by far, so look before writing a
    # new one. Reached only by an identity whose plain slug is taken, which is
    # the collision case and therefore vanishingly rare.
    for path in sorted(directory.glob("*.jsonl")):
        if _identity_in_file(path) == identity_key:
            return path
    return fallback


def _identity_in_file(path: Path) -> str | None:
    """The identity key already claiming this file, or ``None`` if it is new.

    A corrupt first line is skipped rather than raised on: the file's owner is
    whichever identity the first *readable* line names.
    """
    if not path.exists():
        return None
    with path.open("r", encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                return json.loads(line).get("identity_key")
            except json.JSONDecodeError as exc:
                _log_problem(path, number, "malformed event line", str(exc))
    return None


def append_event(identity_key: str, event: Event, events_dir: Path | None = None) -> Path:
    """Append one event. Creates the file and directory as needed.

    The only write path into ``data/events/``. Never rewrites or reorders a line.

    Two identities whose slugs collide must never interleave into one log —
    the slug is short and lossy, the identity key is not — so
    :func:`event_path` routes the late arrival to its
    :func:`~harvest.identity.disambiguated_slug`. The guard below therefore
    fires only if *that* file is somehow owned by a third identity, which a
    sha256 cannot produce by accident; it stays as an assertion. Callers get a
    ``ValueError``; ``run_adapter`` turns it into one logged, skipped record
    rather than a failed run.
    """
    if event.identity_key != identity_key:
        raise ValueError(
            f"event.identity_key {event.identity_key!r} does not match {identity_key!r}"
        )
    path = event_path(identity_key, events_dir)
    incumbent = _identity_in_file(path)
    if incumbent is not None and incumbent != identity_key:
        raise ValueError(
            f"slug collision: {path.name} is already owned by identity "
            f"{incumbent!r}; refusing to append events for {identity_key!r}"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(event.to_jsonl() + "\n")
    return path


#: Every event line this process refused to read, as ``{path, line, reason}``.
#: Collected rather than raised: one truncated line — the residue of a killed
#: append — must not stop the other 29 identities materialising, and must not
#: stop ``data/state/last-run.json`` being written (CONTRACT rule 5, ADR-0029).
#: ``cmd_run`` drains this into the run report so a skipped line is loud.
LOG_PROBLEMS: list[dict[str, Any]] = []


def _log_problem(path: Path, number: int, reason: str, detail: str) -> None:
    problem = {
        "type": "event_log_problem",
        "path": path.name,
        "line": number,
        "reason": reason,
        "message": detail,
    }
    if problem not in LOG_PROBLEMS:
        LOG_PROBLEMS.append(problem)
    log.error("%s:%s: %s (%s) — line skipped", path, number, reason, detail)


def log_problems() -> list[dict[str, Any]]:
    """The skipped-line notices collected so far, for the run report."""
    return list(LOG_PROBLEMS)


def reset_log_problems() -> None:
    """Clear the collected notices. Tests and long-lived processes call this."""
    LOG_PROBLEMS.clear()


def read_events(identity_key: str, events_dir: Path | None = None) -> list[Event]:
    """Every event for one identity, in observation order (stable on ties).

    **Skip-and-report, never raise.** Two lines are refused and reported:

    * one that is not a valid :class:`~harvest.models.Event` — truncated,
      corrupt, or carrying a field this version does not know;
    * one whose ``identity_key`` is not this identity's. A stranger's events
      sitting in this file would otherwise be folded straight into this
      record, which is exactly the corruption
      :func:`append_event`'s collision guard exists to prevent (eventlog-03).
      The guard covers the write path; this covers a hand-written log.
    """
    path = event_path(identity_key, events_dir)
    if not path.exists():
        return []
    events: list[Event] = []
    with path.open("r", encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                event = Event.from_jsonl(line)
            except Exception as exc:  # json, pydantic, anything a bad byte does
                _log_problem(path, number, "malformed event line", str(exc))
                continue
            if event.identity_key != identity_key:
                _log_problem(
                    path,
                    number,
                    "event belongs to another identity",
                    f"{event.identity_key!r} in the log of {identity_key!r}",
                )
                continue
            events.append(event)
    return _in_order(events)


def _in_order(events: Sequence[Event]) -> list[Event]:
    """Sort by ``observed_at``, keeping file order as the tie-break."""
    ordered = sorted(enumerate(events), key=lambda pair: (pair[1].observed_at, pair[0]))
    return [event for _, event in ordered]


def iter_identity_keys(events_dir: Path | None = None) -> Iterator[str]:
    """Every identity key with at least one event, in slug order."""
    directory = events_dir or config.events_dir()
    if not directory.exists():
        return
    for path in sorted(directory.glob("*.jsonl")):
        identity_key = _identity_in_file(path)
        if identity_key is None:
            continue
        if path.stem not in (slug_for_identity(identity_key), disambiguated_slug(identity_key)):
            # A hand-written log whose filename renders neither the identity's
            # plain slug nor its collision-disambiguated one. Left readable —
            # the events are not lost — but reported, because a mismatch means
            # the file the record materialises to is not the file the harvest
            # would append to, and the two would silently diverge.
            _log_problem(
                path,
                1,
                "file name does not match its identity",
                f"{identity_key!r} renders to {slug_for_identity(identity_key)!r}",
            )
        yield identity_key


def read_all_events(events_dir: Path | None = None) -> dict[str, list[Event]]:
    """``{identity_key: [Event, ...]}`` for the whole log."""
    return {key: read_events(key, events_dir) for key in iter_identity_keys(events_dir)}


def fingerprint(events_dir: Path | None = None) -> str:
    """A hash of every event file, names and bytes: which log this is.

    The fetch state is saved with it and used only beside the same log (#29),
    so putting events back, deleting them or editing one by hand makes the
    next run read every page in full rather than answer 304 for changes the
    log no longer holds.
    """
    directory = events_dir or config.events_dir()
    digest = hashlib.sha256()
    for path in sorted(directory.glob("*.jsonl")) if directory.exists() else []:
        digest.update(path.name.encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()[:16]


def last_event(
    identity_key: str,
    events_dir: Path | None = None,
    event_type: str | None = None,
    source_system: str | None = None,
) -> Event | None:
    """The most recent matching event, or ``None``.

    ``source_system`` is matched case-insensitively, to the same rule
    :class:`~harvest.models.Event` normalises writes by (eventlog-08). A
    caller asking about ``"Zenodo"`` must not miss ``zenodo``'s events and
    conclude the source key has moved — that would re-emit every record.
    """
    wanted = source_system.strip().lower() if isinstance(source_system, str) else source_system
    for event in reversed(read_events(identity_key, events_dir)):
        if event_type and event.event_type != event_type:
            continue
        if wanted and event.source_system != wanted:
            continue
        return event
    return None


def last_source_key(
    identity_key: str,
    source_system: str | None = None,
    events_dir: Path | None = None,
) -> str | None:
    """The source key of the last ``scraped`` event, optionally per system."""
    event = last_event(
        identity_key, events_dir, event_type="scraped", source_system=source_system
    )
    return event.source_key if event else None


def recorded_routes(
    identity_key: str,
    source_system: str,
    events_dir: Path | None = None,
) -> set[str]:
    """Every discovery route ``source_system``'s scrapes have recorded for this identity."""
    wanted = source_system.strip().lower()
    return {
        str(route)
        for event in read_events(identity_key, events_dir)
        if event.event_type == "scraped" and event.source_system == wanted
        for route in event.discovered_via
    }


def has_changed(
    identity_key: str,
    source_system: str,
    source_key: str,
    events_dir: Path | None = None,
) -> bool:
    """ADR-0026 change detection: has this source's change token moved?

    ``False`` means **skip the record and write no event**. The run report
    still counts it as seen.
    """
    return last_source_key(identity_key, source_system, events_dir) != source_key


# ---------------------------------------------------------------------------
# Convenience writers
# ---------------------------------------------------------------------------


def record_scrape(
    identity_key: str,
    source_system: str,
    source_id: str,
    source_key: str,
    source: dict[str, Any],
    provenance: dict[str, FieldProvenance] | None = None,
    events_dir: Path | None = None,
    observed_at: str | None = None,
    actor: str | None = None,
    discovered_via: list[str] | None = None,
) -> Event:
    """Append a ``scraped`` event. Caller must already have checked
    :func:`has_changed` — this function does not check for you.

    ``source`` is sanitised here, not only in ``SourceNamespace``: this is
    the write path, and it accepts a plain dict, so the URL-scheme
    allow-list and the length caps have to live where every caller passes
    through rather than where a well-behaved adapter happens to.
    """
    event = Event(
        observed_at=observed_at or utcnow(),
        event_type="scraped",
        identity_key=identity_key,
        source_key=source_key,
        source_system=source_system,
        source_id=source_id,
        source=sanitise_payload(source),
        provenance=provenance or {},
        discovered_via=list(discovered_via or []),
        actor=actor or f"harvest/{source_system}",
    )
    append_event(identity_key, event, events_dir)
    return event


def annotate(
    identity_key: str,
    local: dict[str, Any],
    actor: str = "curator",
    note: str | None = None,
    provenance: dict[str, FieldProvenance] | None = None,
    events_dir: Path | None = None,
    observed_at: str | None = None,
    allow_new: bool = False,
) -> Event:
    """Append an ``annotated`` event — an additive local change.

    Sanitised on the same terms as a scrape: a curator pastes URLs too.

    Refuses to annotate an identity nothing has harvested unless ``allow_new``
    is set, so the runbook's own snippet cannot silently mint a contentless
    phantom record (compliance-02). This mirrors the ``allow_new`` guard the
    YAML replay path already enforces.
    """
    if not allow_new and not event_path(identity_key, events_dir).exists():
        raise ValueError(
            f"no harvested record for {identity_key!r}; pass allow_new=True to "
            "create a local-only record deliberately"
        )
    event = Event(
        observed_at=observed_at or utcnow(),
        event_type="annotated",
        identity_key=identity_key,
        local=sanitise_payload(local),
        provenance=provenance or {},
        actor=actor,
        note=note,
    )
    append_event(identity_key, event, events_dir)
    return event


def withdraw(
    identity_key: str,
    source_system: str | None = None,
    note: str | None = None,
    events_dir: Path | None = None,
    observed_at: str | None = None,
) -> Event:
    """Append a ``withdrawn`` event. The record is retained, never deleted."""
    event = Event(
        observed_at=observed_at or utcnow(),
        event_type="withdrawn",
        identity_key=identity_key,
        source_system=source_system,
        actor=f"harvest/{source_system}" if source_system else "harvest",
        note=note,
    )
    append_event(identity_key, event, events_dir)
    return event


def raise_notice(
    identity_key: str,
    event_type: str,
    notice: dict[str, Any],
    events_dir: Path | None = None,
    observed_at: str | None = None,
    note: str | None = None,
) -> Event:
    """Append a ``displacement_notice``, ``pin_notice`` or ``merge_proposal``."""
    if event_type not in NOTICE_EVENT_TYPES:
        raise ValueError(f"not a notice event type: {event_type!r}")
    event = Event(
        observed_at=observed_at or utcnow(),
        event_type=event_type,  # type: ignore[arg-type]
        identity_key=identity_key,
        notice=notice,
        actor="reconcile",
        note=note,
    )
    append_event(identity_key, event, events_dir)
    return event


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


def _union(*values: Iterable[Any] | None) -> list[Any]:
    """Order-preserving union, tolerant of unhashable members (dicts)."""
    out: list[Any] = []
    seen: set[str] = set()
    for group in values:
        if not group:
            continue
        if isinstance(group, (str, bytes)):
            group = [group]
        for item in group:
            token = json.dumps(item, sort_keys=True, default=str)
            if token in seen:
                continue
            seen.add(token)
            out.append(item)
    return out


def _is_empty(value: Any) -> bool:
    return any(value is empty or value == empty for empty in _EMPTY) and not isinstance(value, bool)


def _load_precedence(precedence: dict[str, int] | None) -> dict[str, int]:
    if precedence is not None:
        return precedence
    declared: dict[str, int] = {}
    for name, cfg in config.load_sources().items():
        if isinstance(cfg, dict) and cfg.get("precedence") is not None:
            declared[name] = int(cfg["precedence"])
    return declared or DEFAULT_SOURCE_PRECEDENCE


def _ranked(systems: Iterable[str], precedence: dict[str, int]) -> list[str]:
    """Systems best first: the lowest precedence number, then by name."""
    return sorted(systems, key=lambda system: (precedence.get(system, 500), system))


def _compose_source(
    by_system: dict[str, dict[str, Any]],
    precedence: dict[str, int],
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Compose several systems' source blocks into one ``source`` view.

    Higher-precedence systems (lower number) win scalars; set-valued fields
    union across all of them, so a four-way merge keeps four source URLs
    (fixture ``x-01``).

    ``extra`` is the exception to "the winner replaces": it is a **bag of
    fields**, not one value, and each source fills it with keys only that source
    has — ``datacite_types``, ``crossref_type``, ``zenodo_resource_type``. Under
    wholesale replacement the highest-precedence system's bag simply deleted
    every other system's, so a record scraped by both DataCite and Zenodo lost
    Zenodo's resource type — the single most specific classification signal in
    the catalogue (ADR-0040, fixture ``x-11``). It is therefore merged key by
    key, with precedence deciding only where two systems use the *same* key.

    Returns ``(composed, supplied_by)``. ``supplied_by[field]`` names the
    systems whose value the composed field shows, best first: the one winner of
    a scalar, and every system that put something in a set-valued field or in
    ``extra``. A field no system states a value for has no entry. Provenance is
    read from this (#54), so it follows the value by construction.
    """
    composed: dict[str, Any] = {}
    supplied_by: dict[str, list[str]] = {}
    # Apply worst first so the best overwrites last.
    for system in reversed(_ranked(by_system, precedence)):
        block = by_system[system]["source"]
        for key, value in block.items():
            if key in SET_VALUED_FIELDS:
                composed[key] = _union(composed.get(key), value)
                if not _is_empty(value):
                    supplied_by.setdefault(key, []).insert(0, system)
            elif key == "extra" and isinstance(value, dict):
                merged = dict(composed.get("extra") or {})
                stated = {k: v for k, v in value.items() if not _is_empty(v)}
                merged.update(stated)
                composed["extra"] = merged
                if stated:
                    supplied_by.setdefault(key, []).insert(0, system)
            elif not _is_empty(value):
                composed[key] = value
                supplied_by[key] = [system]
            else:
                composed.setdefault(key, value)
    _compose_licence(composed, supplied_by, by_system, precedence)
    return composed, supplied_by


def _states_a_licence(block: dict[str, Any]) -> bool:
    """A licence the system stated: an id other than ``notspecified``, or any raw text."""
    license_id = block.get("license_id")
    return not _is_empty(block.get("license_raw")) or (
        not _is_empty(license_id) and license_id != UNMAPPED_LICENSE_ID
    )


def _compose_licence(
    composed: dict[str, Any],
    supplied_by: dict[str, list[str]],
    by_system: dict[str, dict[str, Any]],
    precedence: dict[str, int],
) -> None:
    """``license_id`` and ``license_raw`` from one system: the best placed that states one.

    An adapter writes ``notspecified`` where its system states no licence, and
    that is not a statement to rank: DataCite's ``notspecified`` displaced
    OSTI's ``bsd-3-clause`` while OSTI's raw text stayed beside it
    (doi-10-11578-dc-20260708-1). The pair is one statement, so the raw text
    always describes the licence shown.
    """
    stating = [system for system in _ranked(by_system, precedence)
               if _states_a_licence(by_system[system]["source"])]
    if not stating:
        return
    winner = stating[0]
    block = by_system[winner]["source"]
    for key in ("license_id", "license_raw"):
        if _is_empty(block.get(key)):
            composed.pop(key, None)
            supplied_by.pop(key, None)
        else:
            composed[key] = block[key]
            supplied_by[key] = [winner]


#: Source fields given no ``api`` entry by default: ``extra`` is each source's
#: own keys, and the lifecycle flags are stated by the record itself.
_UNATTRIBUTED_FIELDS = frozenset({"extra", "withdrawn", "archived"})

#: Strongest first: stated by an API, derived by a rule, asserted by a person,
#: inferred by a model. A union is only as certain as its least certain member.
METHOD_STRENGTH = ("api", "pattern", "curator", "llm")


def _attribute(
    supplied_by: dict[str, list[str]],
    by_system: dict[str, dict[str, Any]],
) -> dict[str, FieldProvenance]:
    """Each composed field's provenance, taken from the systems that supplied it (#54).

    * **A scalar** shows one system's value, so its provenance is the entry that
      system recorded for the field, with ``source_system`` naming it.
    * **A set-valued field** shows every contributor's members, so its
      provenance names them all in ``source_systems``, best first, and has no
      single ``source_system``. Its method is the weakest any contributor
      recorded, with that entry's model, prompt and confidence: one member a
      model inferred keeps the field's machine-inferred badge (ADR-0028).

    **A value stated with no entry is ``api`` from the system that stated it**
    (#60). An adapter records an entry where it pattern-matched or a model
    read the value; a field it copied from the structured response it was
    given (Zenodo's publication date, publisher and version) often has none,
    and the record page must still say who said it. Another system's entry is
    never borrowed: it describes a value that is not shown. ``extra`` is a bag
    of each source's own keys, not a value anyone reads, and the lifecycle
    flags are stated by the record in other words: they keep only the entries
    their systems recorded.

    The label is stamped here rather than trusted from the event: ``resolve()``
    knows which system supplied the value, and that is what the label claims.
    """
    attributed: dict[str, FieldProvenance] = {}
    for field_name, systems in supplied_by.items():
        stated = FieldProvenance(extraction_method="api")
        recorded = [
            by_system[system]["provenance"].get(field_name)
            or (None if field_name in _UNATTRIBUTED_FIELDS else stated)
            for system in systems
        ]
        recorded = [entry for entry in recorded if entry is not None]
        if not recorded:
            continue
        if field_name in SET_VALUED_FIELDS or field_name == "extra":
            weakest = max(recorded, key=lambda entry: METHOD_STRENGTH.index(entry.extraction_method))
            attributed[field_name] = weakest.model_copy(
                update={"source_system": None, "source_systems": list(systems)}
            )
        else:
            [winner] = systems
            attributed[field_name] = recorded[0].model_copy(update={"source_system": winner})
    return attributed


def resolve(
    identity_key: str,
    events: Sequence[Event] | None = None,
    events_dir: Path | None = None,
    precedence: dict[str, int] | None = None,
) -> ResolvedRecord:
    """Fold an identity's events into its resolved state (ADR-0038)."""
    log_events = list(events) if events is not None else read_events(identity_key, events_dir)
    ranks = _load_precedence(precedence)

    by_system: dict[str, dict[str, Any]] = {}
    local: dict[str, Any] = {}
    local_provenance: dict[str, FieldProvenance] = {}
    notices: list[dict] = []
    # Withdrawal is a *positive assertion by one source system*, and only that
    # system can take it back (ADR-0027, eventlog-01). ``{system: observed_at}``
    # — a manual ``withdraw()`` with no system is filed under "" and no scrape
    # can clear it, because no scrape observed what the human observed.
    withdrawn_by: dict[str, str] = {}
    first_seen: str | None = None
    last_seen: str | None = None
    # Union across every scrape: a record reachable through an IEA Wind org AND
    # a generic topic search was, in fact, reachable both ways, and the scope
    # rule should see the strongest claim available (ADR-0043).
    discovered_via: list[str] = []
    routes_by_source: dict[str, list[str]] = {}
    route_first_seen: dict[str, dict[str, str]] = {}
    # Every version DOI any scrape named for this record, not only the latest
    # scrape's: Zenodo names the latest version, and the one before it does not
    # stop being a version of this record when a newer one is released (#52).
    # Kept per system, so the record's union composes in precedence order and
    # names every system that named one, as any other union does (#54).
    alias_dois_by_system: dict[str, list[str]] = {}
    task_annotations: list[dict[str, Any]] = []

    for event in log_events:
        # "Seen" means seen UPSTREAM. A scrape is an observation of the
        # artifact; so is a withdrawal, which is an observation of its absence.
        # An annotation, a displacement notice or a merge proposal is the
        # catalogue talking to itself, and letting one of those advance
        # `last_seen` puts a date on the record page that no source vouched for
        # — the reconciler noting a probable duplicate would read as "we
        # checked upstream today".
        if event.event_type in ("scraped", "withdrawn"):
            first_seen = first_seen or event.observed_at
            last_seen = event.observed_at

        if event.event_type == "scraped":
            system = event.source_system or "unknown"
            for route in event.discovered_via:
                if route not in discovered_via:
                    discovered_via.append(route)
                reported = routes_by_source.setdefault(system, [])
                if route not in reported:
                    reported.append(route)
                    route_first_seen.setdefault(system, {})[route] = event.observed_at
            alias_dois_by_system[system] = _union(
                alias_dois_by_system.get(system), event.source.get("alias_dois")
            )
            # A scrape replaces that system's block wholesale, provenance and all.
            by_system[system] = {
                "source": dict(event.source),
                "provenance": dict(event.provenance),
                "source_key": event.source_key,
                "source_id": event.source_id,
                "observed_at": event.observed_at,
            }
            claim = event.source.get("withdrawn")
            if claim is True:
                withdrawn_by[system] = event.observed_at
            elif claim is False:
                # An explicit "I looked, and it is still there" from the system
                # that withdrew it. An *absent* flag says nothing and clears
                # nothing: an ordinary scrape from another source system must
                # never resurrect a tombstoned record.
                withdrawn_by.pop(system, None)

        elif event.event_type == "annotated":
            if event.local.get("iea_task"):
                method = event.provenance.get("iea_task")
                task_annotations.append(
                    {
                        "actor": event.actor or "",
                        "iea_task": list(event.local["iea_task"]),
                        "method": method.extraction_method if method else None,
                    }
                )
            for key, value in event.local.items():
                if key in SET_VALUED_FIELDS:
                    local[key] = _union(local.get(key), value)
                else:
                    local[key] = value
            local_provenance.update(event.provenance)
            # An annotation with no entry of its own is a curator's when a
            # curator wrote it, and otherwise the catalogue's own rule at work:
            # the reconciler's merge, a migration's version DOIs (#60).
            unstated = "curator" if (event.actor or "").startswith("curator") else "pattern"
            for key in event.local:
                if key not in event.provenance:
                    local_provenance[key] = FieldProvenance(extraction_method=unstated)

        elif event.event_type == "withdrawn":
            withdrawn_by[event.source_system or ""] = event.observed_at

        elif event.event_type in NOTICE_EVENT_TYPES:
            notices.append(
                {
                    "type": event.event_type,
                    "observed_at": event.observed_at,
                    "identity_key": identity_key,
                    **(event.notice or {}),
                }
            )

    withdrawn = bool(withdrawn_by)
    #: The earliest still-standing withdrawal: when this record stopped being
    #: available, not when the last system noticed.
    withdrawn_at = min(withdrawn_by.values()) if withdrawn_by else None

    source, supplied_by = _compose_source(by_system, ranks)
    # The latest blocks hold only each system's latest version DOIs. The record
    # shows every one any scrape named, composed by the same rule from what each
    # system named across all its scrapes: in precedence order, whatever order
    # they scraped in, and naming each system that named one (#52, #54).
    aliases, aliases_from = _compose_source(
        {system: {"source": {"alias_dois": dois}} for system, dois in alias_dois_by_system.items()},
        ranks,
    )
    if aliases.get("alias_dois"):
        source["alias_dois"] = aliases["alias_dois"]
        supplied_by["alias_dois"] = aliases_from["alias_dois"]

    # --- effective view, and the displacement notices it implies -----------
    effective: dict[str, Any] = {}
    for key in sorted(set(source) | set(local)):
        source_value = source.get(key)
        local_value = local.get(key)
        if key in SET_VALUED_FIELDS:
            effective[key] = _union(source_value, local_value)
            continue
        if key == "access_status":
            # Access is weighed when the record is materialised, not composed
            # here (harvest.access, #55), so the composed source value is not
            # what displaces a curator. The evidence the record shows does: the
            # repository's statement, the DOI registry's, or an open licence
            # published for the work, whichever system gave it. An
            # access_status no rung reads is not evidence, so it leaves the
            # curator's value standing and raises nothing (ADR-0038, #64).
            displacing = displacing_evidence(
                {system: block["source"] for system, block in by_system.items()}, local_value
            )
            if displacing is not None and displacing.provenance is not None:
                notices.append(
                    {
                        "type": "displacement",
                        "identity_key": identity_key,
                        "field": key,
                        "displaced_local_value": local_value,
                        "source_value": displacing.status,
                        "source_system": displacing.provenance.source_system,
                        "basis": displacing.basis,
                        "implicit": True,
                    }
                )
        if not _is_empty(source_value):
            effective[key] = source_value
            if key != "access_status" and not _is_empty(local_value) and local_value != source_value:
                notices.append(
                    {
                        "type": "displacement",
                        "identity_key": identity_key,
                        "field": key,
                        "displaced_local_value": local_value,
                        "source_value": source_value,
                        "implicit": True,
                    }
                )
        elif local_value is not None:
            effective[key] = local_value

    # Local provenance fills the gaps the sources left; it never overwrites a
    # source's account of where a value came from. That matters most on the
    # set-valued fields: ``iea_task`` is a UNION, so when Zenodo's community
    # slug contributed ``task-43`` and a curator added ``task-49``, stamping
    # the whole field ``curator`` would erase the fact that a source stated
    # part of it — the exact inversion of the honesty this provenance exists
    # for. The source's claim is the stronger one and stays. A local scalar a
    # source displaced is not shown, so its entry describes nothing shown.
    provenance = _attribute(supplied_by, by_system)
    for key, value in local_provenance.items():
        displaced = key in supplied_by and key not in SET_VALUED_FIELDS
        if key not in provenance and not displaced:
            provenance[key] = value

    # The system that describes the record: the one whose title it shows,
    # else the best-ranked system that scraped it. Its id and change token go
    # with it, so the three extras name one system's account (#54).
    described_by = (supplied_by.get("title") or _ranked(by_system, ranks) or [None])[0]
    describing = by_system.get(described_by, {}) if described_by else {}

    return ResolvedRecord(
        identity_key=identity_key,
        # From the event log, not from the key alone: if this identity lost a
        # slug collision its record, its URL and its log file must all agree on
        # the disambiguated name (site-07).
        slug=event_path(identity_key, events_dir).stem,
        source=source,
        local=local,
        effective=effective,
        provenance=provenance,
        source_key=describing.get("source_key"),
        source_system=described_by,
        source_id=describing.get("source_id"),
        source_systems=sorted(by_system),
        by_system={system: dict(by_system[system]["source"]) for system in sorted(by_system)},
        first_seen=first_seen,
        last_seen=last_seen,
        withdrawn=withdrawn,
        withdrawn_at=withdrawn_at,
        notices=notices,
        event_count=len(log_events),
        discovered_via=discovered_via,
        routes_by_source=routes_by_source,
        route_first_seen=route_first_seen,
        systems={
            system: {"source": block["source"], "source_id": block["source_id"]}
            for system, block in sorted(by_system.items())
        },
        task_annotations=task_annotations,
    )


def replay(
    identity_key: str,
    events: Sequence[Event] | None = None,
    events_dir: Path | None = None,
    precedence: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Replay an identity's events into its CKAN package dict.

    This is the function ``data/records/*.json`` is generated by. Import cycle is
    avoided by importing the shaper lazily.
    """
    from harvest.materialize import to_ckan_package

    resolved = resolve(identity_key, events, events_dir, precedence)
    return to_ckan_package(resolved)
