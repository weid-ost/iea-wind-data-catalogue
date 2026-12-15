"""Migration for #52 and #63: a version DOI is not a record of its own.

Every adapter keys a version DOI on its concept DOI on entry, wherever its
registry names the concept (:func:`harvest.identity.canonical_doi`): Zenodo's
since #52 (fixture ``x-35``), every other repository's since #63 (``dc-11``).
The event logs written before then hold version records: merged away into
their concepts by dedupe (ADR-0042 before its amendments), keyed on a version
and listed, or the target of a merge pointing the wrong way. This script folds
each into the record keyed on its concept. It ran for #52, which folded
Zenodo's, and again for #63, which folded the rest (DTU Data's and
4TU.ResearchData's ``.v1``, Mendeley Data's ``.1``); a run finds only what the
canonicaliser would key differently today.

* A version's concept is what the canonicaliser makes of its own scrapes,
  read with every other log's: the concept DOI Zenodo mapped
  (``source.doi``), or the concept its relations name where the registry makes
  it one (an ``IsVersionOf`` between Zenodo DOIs, or to the version's own DOI
  less its suffix, or answered by the concept's ``HasVersion``; DTU Data's
  ``IsIdenticalTo``), or, for a version whose own record names none, the
  concept whose log names it (4TU.ResearchData's concept states
  ``IsVersionOf`` its ``.v1``). Exactly one, or the identity is left alone and
  reported.
* **The concept has a log.** The version's evidence that places the work is
  carried into it, re-keyed, and nothing else: a scrape that brought a route
  or a Task the concept lacks is carried as a scrape of the same source,
  reduced to those (routes, ``iea_task``, the citing pages, the Task
  candidates), so the concept keeps its own description; the reconciler's
  Task promotions and every curator annotation the version held are carried
  as they were. The version's description, its generic routes
  (``backfill:doi``) and its merges are not.
* **The concept has no log.** The version's log becomes the concept's, every
  event re-keyed and a scrape that showed the version's DOI showing the
  concept's, because nothing else describes the work.
* A scrape that moves to the concept, either way, takes the concept as its
  ``source_id`` where it named the version: since #52 an observation's source id
  is the record it describes (DataCite and iea-wind.org give the canonical
  DOI), and the record page would otherwise show the version DOI twice.
* Merge annotations and merge proposals naming a version are dropped from
  every log they are in: a merge into a record that no longer exists, a link
  to its page, and the inverted merges that suppressed a concept.
* Every version DOI removed ends up in its concept's ``alias_dois``, in one
  annotation per concept (``actor: migration``). So does every version DOI the
  logs already named for a record without being a record of their own:
  Zenodo's version DOI (``extra.zenodo_version_doi``) and the versions the
  canonicaliser reads in its relations (a Zenodo concept's ``HasVersion``),
  which the re-mapped adapters write as ``alias_dois``, so that a
  search or a citation by one finds the record before the next harvest. Those
  go in an annotation of their own, because the record page's history names
  the DOIs an annotation added and its note says where they came from: pages
  of their own (``FOLDED``), or the record's own sources (``NAMED``). One
  another record also names, or that is a record's key, is left out and
  reported.
* Every note the script writes is shown on the record page, in its history, so
  each says what happened in the page's words, never the pipeline's.
* The version's log is deleted, and so are its record file and its page (the
  records are rebuilt by replay afterwards); a curator's annotation file is
  re-keyed onto the concept, with its ``local`` and ``note`` unchanged, so
  replaying ``data/annotations/`` appends nothing.

Before any log is deleted the script checks that every route that attributes
the work, and every Task, the version held is held by its concept afterwards,
and stops without writing if one would be lost.

Idempotent: a second run finds no version identity and changes nothing.
Deterministic: the migration annotation's time is fixed, and every log it
writes is serialised as :meth:`harvest.models.Event.to_jsonl` does.
Each run's report is in its commit message: ``53d22b2`` and ``64a8e1a`` for
#52, and #63's ``DATA:`` commit.

Usage (from the repository root)::

    uv run python scripts/migrate_concept_dois.py           # say what it would do
    uv run python scripts/migrate_concept_dois.py --apply   # do it
    rm -f data/records/*.json && uv run python -m harvest materialize
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harvest import config  # noqa: E402
from harvest.doi import normalise_doi  # noqa: E402
from harvest.events import resolve  # noqa: E402
from harvest.identity import (  # noqa: E402
    ZENODO_DOI,
    alias_order,
    canonical_doi,
    concepts_stated,
    identity_kind,
    slug_for_identity,
)
from harvest.inclusion import generic_routes  # noqa: E402
from harvest.models import Event  # noqa: E402

#: The migration annotation's time, fixed so the script is reproducible. Every
#: event in the logs it ran on was observed before it. #52's run wrote its
#: annotations at 12:00 on 15 December 2026, after the last harvest; #63's
#: run is this one, after #52's.
MIGRATED_AT = "2026-12-15T18:00:00Z"
ACTOR = "migration"

#: What a carried scrape keeps of ``source.extra``: where the work was cited,
#: how that page was classified, and the Task candidates its metadata names.
PLACING_EXTRA = (
    "cited_on",
    "identifier_source",
    "page_classification",
    "llm_influenced",
    "iea_task_candidates",
)

#: The ``local`` keys a merge writes (harvest.dedupe.apply_merge).
MERGE_KEYS = {"merged_into", "merged_from", "links", "source_urls", "suppressed"}

#: The notes beside the version DOIs an annotation adds, one DOI or several.
#: The record page's history names the DOIs (site/src/components/EventHistory.astro).
FOLDED = ("It had a page of its own until then.", "They had pages of their own until then.")
NAMED = ("This record's sources had already named it.",
         "This record's sources had already named them.")


@dataclass
class Log:
    identity: str
    path: Path
    events: list[Event]
    text: str


@dataclass
class Report:
    versions: int = 0
    by_prefix: Counter = field(default_factory=Counter)
    concepts: int = 0
    concepts_with_log: int = 0
    concepts_from_a_version_log: int = 0
    merged_away: int = 0
    inverted: int = 0
    listed_on_a_version: int = 0
    suppressed_by_a_curator: int = 0
    scrapes_carried: Counter = field(default_factory=Counter)
    scrapes_left: Counter = field(default_factory=Counter)
    annotations_carried: Counter = field(default_factory=Counter)
    merge_events_dropped: int = 0
    proposals_dropped: int = 0
    named_versions: int = 0
    named_records: int = 0
    named_outside: int = 0
    logs_deleted: int = 0
    logs_written: int = 0
    annotation_files_rekeyed: int = 0
    ambiguous: list[str] = field(default_factory=list)
    unclaimed: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        return [
            f"version identities: {self.versions}, folded into {self.concepts} concepts "
            f"({self.concepts_with_log} with a log of their own, "
            f"{self.concepts_from_a_version_log} keyed from a version's log)",
            f"  by DOI prefix: {dict(sorted(self.by_prefix.items()))}",
            f"  merged away into their concept or another of its versions: {self.merged_away}",
            f"  the target of a merge pointing the wrong way: {self.inverted}",
            f"  listed under a version DOI: {self.listed_on_a_version}",
            f"  suppressed by a curator: {self.suppressed_by_a_curator}",
            f"scrapes carried into a concept's log, by source: "
            f"{dict(sorted(self.scrapes_carried.items()))}",
            f"scrapes not carried (nothing the concept lacked), by source: "
            f"{dict(sorted(self.scrapes_left.items()))}",
            f"annotations carried: {dict(sorted(self.annotations_carried.items()))}",
            f"merge annotations dropped: {self.merge_events_dropped}; "
            f"merge proposals dropped: {self.proposals_dropped}",
            f"version DOIs the logs already named (Zenodo's version DOI, a version relation), "
            f"added to alias_dois: {self.named_versions} on {self.named_records} records "
            f"({self.named_outside} of them not folded above)",
            f"logs deleted: {self.logs_deleted}; logs written: {self.logs_written}; "
            f"annotation files re-keyed: {self.annotation_files_rekeyed}",
            f"left alone, naming more than one concept: {self.ambiguous or 'none'}",
            f"version DOIs left out, named by two records or keyed as one: "
            f"{self.unclaimed or 'none'}",
        ]


def load_logs(events_dir: Path) -> dict[str, Log]:
    logs: dict[str, Log] = {}
    for path in sorted(events_dir.glob("*.jsonl")):
        text = path.read_text(encoding="utf-8")
        events = [Event.from_jsonl(line) for line in text.splitlines() if line.strip()]
        if events:
            logs[events[0].identity_key] = Log(events[0].identity_key, path, events, text)
    return logs


def statements(log: Log) -> dict[str, Any]:
    """Every relation this identity's scrapes stated, in the catalogue's shape.

    What :func:`harvest.identity.canonical_doi` reads, for this identity and,
    among the ``others``, for the identities beside it.
    """
    related: list[dict[str, Any]] = []
    for event in log.events:
        if event.event_type != "scraped":
            continue
        for item in (event.source or {}).get("related_identifiers") or []:
            if isinstance(item, dict) and item not in related:
                related.append(item)
    return {"related_identifiers": related}


def concepts_named(log: Log, others: dict[str, dict[str, Any]]) -> set[str]:
    """The concept DOIs this identity's scrapes, read with ``others``, make it a version of."""
    out: set[str] = set()
    for event in log.events:
        if event.event_type == "scraped" and event.source_system == "zenodo":
            doi = normalise_doi((event.source or {}).get("doi"))
            if doi and doi != log.identity and ZENODO_DOI.match(doi):
                out.add(doi)
    stated = statements(log)
    out |= set(concepts_stated(log.identity, stated, others))
    if not out:  # a version whose own record is silent, named by its concept's
        canonical = canonical_doi(log.identity, stated, others).doi
        if canonical and canonical != log.identity:
            out.add(canonical)
    return out


def versions_named(log: Log, others: dict[str, dict[str, Any]]) -> set[str]:
    """The version DOIs this identity's own scrapes named for the work.

    Before #52 Zenodo's mapping kept the version it described as
    ``extra.zenodo_version_doi``, and DataCite, GitHub and iea-wind.org kept a
    ``HasVersion`` relation. The re-mapped adapters write both as ``alias_dois``,
    and the canonicaliser reads the rest of the versions a record's relations
    name, whichever repository's (#63).
    """
    out: set[str] = set()
    for event in log.events:
        if event.event_type != "scraped":
            continue
        doi = normalise_doi(((event.source or {}).get("extra") or {}).get("zenodo_version_doi"))
        if doi and doi != log.identity and ZENODO_DOI.match(doi):
            out.add(doi)
    out |= set(canonical_doi(log.identity, statements(log), others).aliases)
    return out - {log.identity}


def mentions(value: Any, dois: set[str]) -> bool:
    """Whether ``value`` names one of ``dois``: ``zenodo.123`` is not ``zenodo.1234``."""
    text = json.dumps(value, ensure_ascii=False).lower()
    return any(re.search(re.escape(doi) + r"(?!\d)", text) for doi in dois)


def without_merges(event: Event, removed: set[str], group: set[str]) -> Event | None:
    """The event, less what it says about a merge with a removed version.

    A merge annotation that absorbed or was absorbed by a member of the group
    goes whole: its links, source URLs and suppression are all about a record
    that no longer exists, or a merge that is now one record. A cumulative
    ``merged_from`` on a later merge with someone else loses the versions.
    """
    if event.event_type == "merge_proposal":
        named = (event.notice or {}).get("other")
        other = normalise_doi(named) or named
        return None if other in group or event.identity_key in removed else event
    if event.event_type != "annotated" or event.actor != "reconcile":
        return event
    local = dict(event.local)
    if not set(local) & {"merged_into", "merged_from"}:
        return event
    into = normalise_doi(local.get("merged_into")) or local.get("merged_into")
    if into in group or mentions(event.note, group - {event.identity_key}):
        if set(local) <= MERGE_KEYS:
            return None
        for key in MERGE_KEYS:
            local.pop(key, None)
        return event.model_copy(update={"local": local})
    if "merged_from" in local:
        kept = [m for m in local["merged_from"] if (normalise_doi(m) or m) not in removed]
        if kept != local["merged_from"]:
            local["merged_from"] = kept
            if not kept:
                local.pop("merged_from")
            local["links"] = [link for link in local.get("links") or []
                              if not mentions(link, removed)]
            if not local["links"]:
                local.pop("links")
            return event.model_copy(update={"local": local}) if local else None
    return event


def rekeyed_id(event: Event, version: str, concept: str) -> str | None:
    """The scrape's source id, on the concept where it named the version."""
    named = normalise_doi(event.source_id) or event.source_id
    return concept if named == version else event.source_id


def rekeyed_scrape(event: Event, version: str, concept: str) -> Event:
    source = dict(event.source)
    if (normalise_doi(source.get("doi")) or source.get("doi")) == version:
        source["doi"] = concept
    return event.model_copy(update={
        "identity_key": concept,
        "source_id": rekeyed_id(event, version, concept),
        "source": source,
    })


def placing_scrape(event: Event, version: str, concept: str) -> Event:
    """A version's scrape reduced to what places the work, keyed on the concept."""
    source = event.source or {}
    placed: dict[str, Any] = {"doi": concept}
    if source.get("iea_task"):
        placed["iea_task"] = list(source["iea_task"])
    extra = {key: source["extra"][key] for key in PLACING_EXTRA
             if key in (source.get("extra") or {})}
    if extra.get("cited_on"):
        placed["source_urls"] = list(extra["cited_on"])
    if extra:
        placed["extra"] = extra
    provenance = {key: value for key, value in event.provenance.items() if key in placed}
    return event.model_copy(update={
        "identity_key": concept,
        "source_id": rekeyed_id(event, version, concept),
        "source": placed,
        "provenance": provenance,
        "note": f"Seen under version DOI {version}: only where it was found and its Tasks are kept.",
    })


def alias_annotation(identity: str, dois: list[str], notes: tuple[str, str]) -> Event:
    """The version DOIs given to a record, with the note that says where they came from."""
    return Event(
        observed_at=MIGRATED_AT,
        event_type="annotated",
        identity_key=identity,
        local={"alias_dois": dois},
        actor=ACTOR,
        note=notes[len(dois) > 1],
    )


def attributing(event: Event, generic: set[str]) -> set[str]:
    return {route for route in event.discovered_via if route not in generic}


def tasks_of(event: Event) -> set[str]:
    values = (event.source or {}).get("iea_task") if event.event_type == "scraped" else (
        event.local or {}).get("iea_task")
    return {str(task) for task in values or []}


def migrate(events_dir: Path, annotations_dir: Path, apply: bool) -> Report:
    report = Report()
    logs = load_logs(events_dir)
    generic = set(generic_routes())

    # What each log states, which the canonicaliser reads beside each identity:
    # a 4TU.ResearchData version is named only by its concept's record.
    others = {identity: statements(log) for identity, log in logs.items()}
    concept_of: dict[str, str] = {}
    for identity, log in logs.items():
        if identity_kind(identity) != "doi":
            continue
        named = concepts_named(log, others)
        if len(named) == 1:
            concept_of[identity] = next(iter(named))
        elif len(named) > 1:
            report.ambiguous.append(identity)
    chained = sorted(c for c in concept_of.values() if c in concept_of)
    if chained:
        raise SystemExit(f"a concept is itself a version: {chained}")

    groups: dict[str, list[str]] = defaultdict(list)
    for version, concept in concept_of.items():
        groups[concept].append(version)
    removed = set(concept_of)
    report.versions, report.concepts = len(removed), len(groups)
    report.by_prefix = Counter(version.split("/", 1)[0] for version in removed)

    # The version DOIs each record's logs already name: its own, and those of
    # the versions folded into it. One another record also claims, or that is
    # another record's key, is left out and reported.
    named: dict[str, set[str]] = defaultdict(set)
    for identity, log in logs.items():
        if identity_kind(identity) == "doi":
            named[concept_of.get(identity, identity)] |= versions_named(log, others)
    claimants: dict[str, set[str]] = defaultdict(set)
    for owner, dois in named.items():
        for doi in dois:
            claimants[doi].add(owner)
    for owner, dois in sorted(named.items()):
        clash = {doi for doi in dois
                 if (doi in concept_of and concept_of[doi] != owner)
                 or (doi not in concept_of and claimants[doi] != {owner})
                 or (doi in logs and doi not in removed)}
        report.unclaimed += [f"{doi} (named by {owner})" for doi in sorted(clash)]
        dois -= clash | {owner}

    def new_named(identity: str) -> list[str]:
        """What ``identity``'s logs name that its alias_dois do not hold yet."""
        held = set()
        if identity in logs:
            held = set(resolve(identity, events_dir=events_dir).effective.get("alias_dois") or [])
        return sorted(named.get(identity, set()) - held - removed, key=alias_order)

    new_logs: dict[str, list[Event]] = {}
    for concept, versions in sorted(groups.items()):
        versions.sort(key=alias_order)
        group = {concept, *versions}
        for version in versions:
            local: dict[str, Any] = {}
            for event in logs[version].events:
                if event.event_type == "annotated":
                    local.update(event.local)
            if (normalise_doi(local.get("merged_into")) or local.get("merged_into")) in group:
                report.merged_away += 1
            elif local.get("suppressed"):
                report.suppressed_by_a_curator += 1
            else:
                report.listed_on_a_version += 1
        if concept in logs:
            for event in logs[concept].events:
                if event.event_type == "annotated" and event.local.get("merged_into") in removed:
                    report.inverted += 1
                    break

        own = logs.get(concept)
        events: list[Event] = []
        for event in own.events if own else []:
            kept = without_merges(event, removed, group)
            if kept is None:
                report.merge_events_dropped += event.event_type == "annotated"
                report.proposals_dropped += event.event_type == "merge_proposal"
            else:
                events.append(kept)

        if own:
            report.concepts_with_log += 1
            routes: dict[str, set[str]] = defaultdict(set)
            tasks: set[str] = set()
            curated: set[str] = set()
            for event in events:
                if event.event_type == "scraped":
                    routes[event.source_system or ""] |= set(event.discovered_via)
                tasks |= tasks_of(event)
                if event.event_type == "annotated":
                    curated.add(json.dumps([event.actor, event.note, event.local], sort_keys=True))
            for version in versions:
                # Newest first, so the scrape carried for a route is the latest
                # one that found it: the concept's block for that source is then
                # the version's latest account of where the work was cited.
                for event in sorted(logs[version].events, key=lambda e: e.observed_at,
                                    reverse=True):
                    if event.event_type == "scraped":
                        system = event.source_system or ""
                        new_routes = attributing(event, generic) - routes[system]
                        new_tasks = tasks_of(event) - tasks
                        if new_routes or new_tasks:
                            events.append(placing_scrape(event, version, concept))
                            routes[system] |= set(event.discovered_via)
                            tasks |= tasks_of(event)
                            report.scrapes_carried[system] += 1
                        else:
                            report.scrapes_left[system] += 1
                    elif event.event_type == "annotated":
                        if without_merges(event, removed, group) is None:
                            report.merge_events_dropped += 1
                            continue
                        if event.actor == "reconcile":
                            new_tasks = tasks_of(event) - tasks
                            if not new_tasks or set(event.local) != {"iea_task"}:
                                continue
                            events.append(event.model_copy(update={
                                "identity_key": concept,
                                "local": {"iea_task": sorted(new_tasks)},
                                "note": f"{event.note} (from version DOI {version})",
                            }))
                            tasks |= new_tasks
                            report.annotations_carried["reconcile"] += 1
                        else:
                            if event.local.get("suppressed"):
                                raise SystemExit(f"{version}: a curator suppressed this version "
                                                 f"and {concept} has a log; decide by hand")
                            signature = json.dumps([event.actor, event.note, event.local],
                                                   sort_keys=True)
                            if signature not in curated:
                                events.append(event.model_copy(update={"identity_key": concept}))
                                curated.add(signature)
                                report.annotations_carried[event.actor or ""] += 1
                    elif event.event_type == "merge_proposal":
                        report.proposals_dropped += 1
                    else:
                        raise SystemExit(f"{version}: no rule for a {event.event_type} event")
        else:
            report.concepts_from_a_version_log += 1
            for version in versions:
                for event in logs[version].events:
                    kept = without_merges(event, removed, group)
                    if kept is None:
                        report.merge_events_dropped += event.event_type == "annotated"
                        report.proposals_dropped += event.event_type == "merge_proposal"
                        continue
                    if kept.event_type == "scraped":
                        events.append(rekeyed_scrape(kept, version, concept))
                    else:
                        events.append(kept.model_copy(update={"identity_key": concept}))
                        if kept.event_type == "annotated":
                            report.annotations_carried[kept.actor or ""] += 1

        latest = max(event.observed_at for event in events)
        if latest > MIGRATED_AT:
            raise SystemExit(f"{concept}: an event postdates the migration ({latest})")
        events.sort(key=lambda event: event.observed_at)
        events.append(alias_annotation(concept, versions, FOLDED))
        also = new_named(concept)
        if also:
            report.named_versions += len(also)
            report.named_records += 1
            events.append(alias_annotation(concept, also, NAMED))
        new_logs[concept] = events

    # Records outside the groups that a merge annotation ties to a removed version.
    for identity, log in logs.items():
        if identity in removed or identity in groups:
            continue
        if any(without_merges(e, removed, removed) is not e for e in log.events):
            raise SystemExit(f"{identity} refers to a removed version outside its group")

    # Records with no version folded in whose scrapes named versions all the same.
    appended: dict[str, Event] = {}
    for identity, log in sorted(logs.items()):
        if identity in removed or identity in groups:
            continue
        also = new_named(identity)
        if not also:
            continue
        latest = max(event.observed_at for event in log.events)
        if latest > MIGRATED_AT:
            raise SystemExit(f"{identity}: an event postdates the migration ({latest})")
        appended[identity] = alias_annotation(identity, also, NAMED)
        report.named_versions += len(also)
        report.named_records += 1
        report.named_outside += 1

    check(groups, logs, new_logs, appended, named, generic, events_dir)

    if apply:
        for version in sorted(removed):
            logs[version].path.unlink()
            report.logs_deleted += 1
        for concept, events in sorted(new_logs.items()):
            target = logs[concept].path if concept in logs else events_dir / (
                f"{slug_for_identity(concept)}.jsonl")
            if target.exists() and concept not in logs:
                raise SystemExit(f"{target} belongs to another identity")
            target.write_text("".join(f"{event.to_jsonl()}\n" for event in events),
                              encoding="utf-8")
            report.logs_written += 1
        for identity, event in sorted(appended.items()):
            # Appended, so every line already in the log stays byte for byte.
            logs[identity].path.write_text(appended_text(logs[identity], event), encoding="utf-8")
            report.logs_written += 1
        report.annotation_files_rekeyed = rekey_annotation_files(annotations_dir, concept_of)
    return report


def appended_text(log: Log, event: Event) -> str:
    return log.text + ("" if log.text.endswith("\n") else "\n") + f"{event.to_jsonl()}\n"


def check(groups, logs, new_logs, appended, named, generic, events_dir: Path) -> None:
    """Stop before writing anything if a version's attribution, Task or DOI would be lost."""
    import tempfile

    with tempfile.TemporaryDirectory() as scratch:
        directory = Path(scratch)
        for concept, events in new_logs.items():
            (directory / f"{slug_for_identity(concept)}.jsonl").write_text(
                "".join(f"{event.to_jsonl()}\n" for event in events), encoding="utf-8")
        for identity, event in appended.items():
            (directory / f"{slug_for_identity(identity)}.jsonl").write_text(
                appended_text(logs[identity], event), encoding="utf-8")
        for concept, versions in groups.items():
            after = resolve(concept, events_dir=directory)
            routes = set(after.discovered_via)
            tasks = set(after.effective.get("iea_task") or [])
            aliases = set(after.effective.get("alias_dois") or [])
            for version in versions:
                before = resolve(version, events_dir=events_dir)
                lost_routes = (set(before.discovered_via) - generic) - routes
                lost_tasks = set(before.effective.get("iea_task") or []) - tasks
                if lost_routes or lost_tasks or version not in aliases:
                    raise SystemExit(
                        f"{version} -> {concept} would lose routes {sorted(lost_routes)}, "
                        f"Tasks {sorted(lost_tasks)}, or its alias"
                    )
        for identity in {*groups, *appended}:
            aliases = set(resolve(identity, events_dir=directory).effective.get("alias_dois")
                          or [])
            if named.get(identity, set()) - aliases:
                raise SystemExit(f"{identity} would not hold the versions its logs name")


def rekey_annotation_files(annotations_dir: Path, concept_of: dict[str, str]) -> int:
    """A curator's file for a version is the concept's now: same entries, new key."""
    count = 0
    for version, concept in sorted(concept_of.items()):
        old = annotations_dir / f"{slug_for_identity(version)}.yaml"
        if not old.exists():
            continue
        new = annotations_dir / f"{slug_for_identity(concept)}.yaml"
        if new.exists():
            raise SystemExit(f"{new} exists: merge {old.name} into it by hand")
        text = old.read_text(encoding="utf-8")
        key = f'identity_key: "{version}"'
        if text.count(key) != 1:
            raise SystemExit(f"{old.name}: expected one {key}")
        header = (f"# Re-keyed from {version}, the version the page cited, to its concept\n"
                  f"# {concept} by scripts/migrate_concept_dois.py (#52, #63).\n#\n")
        new.write_text(header + text.replace(key, f'identity_key: "{concept}"'), encoding="utf-8")
        old.unlink()
        count += 1
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--apply", action="store_true", help="rewrite the logs (default: report)")
    parser.add_argument("--events", type=Path, default=config.events_dir())
    parser.add_argument("--annotations", type=Path, default=config.annotations_dir())
    args = parser.parse_args()
    report = migrate(args.events, args.annotations, apply=args.apply)
    for line in report.lines():
        print(line)
    if not args.apply:
        print("(dry run: nothing written; --apply to migrate)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
