"""Replay the event log into ``data/records/*.json``, then run the CKAN gate.

``data/records/`` is a **derived** directory (ADR-0037): delete it and
``make materialize`` reproduces it exactly. "Exactly" is load-bearing —
materialisation is byte-stable (sorted keys, fixed separators, two-space
indent, trailing newline), so a run in which nothing changed produces no diff
in ``data/records/`` and the only churn in the heartbeat commit is
``data/state/last-run.json``.

Withdrawn records are materialised, not deleted (ADR-0027). See
:class:`~harvest.models.CkanPackage` for why withdrawal is not CKAN's
``state: deleted``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from harvest import config
from harvest.access import derive_access
from harvest.claims import collect as collect_claims, tasks_of
from harvest.ckan_compat import Violation, tagify, validate_records
from harvest.events import METHOD_STRENGTH, iter_identity_keys, log_problems, resolve
from harvest.institutions import infer_owner_org
from harvest.licenses import is_known_license, map_license
from harvest.models import ResolvedRecord, json_extra
from harvest.inclusion import (
    placing_edges,
    decide as decide_inclusion,
    generic_routes,
    retired_routes,
)
from harvest.published import published_at
from harvest.resource_types import derive_with_evidence as derive_resource_type

__all__ = [
    "MaterializeResult",
    "to_ckan_package",
    "build_extras",
    "dump_record",
    "write_record",
    "materialize_all",
]

log = logging.getLogger(__name__)

#: The custom fields carried in ``extras``, all as strings. Documented in
#: ``schema/ckan-scheming.json``; each one's shape is ``harvest.record_schema.EXTRA_TYPES``,
#: and ``tests/test_registers.py`` / ``tests/test_record_rules.py`` hold the three together.
EXTRA_KEYS = (
    "access_basis",
    "access_status",
    "alias_dois",
    "authors",
    "claims",
    "container",
    "curator_notes",
    "doi",
    "embargo_date",
    "first_seen",
    "iea_task",
    "identity_key",
    "identity_kind",
    "last_seen",
    "license_raw",
    "license_mapped",
    "lifecycle_state",
    "local_links",
    "merged_into",
    "pinned",
    "provenance",
    "published_at",
    "published_date",
    "publisher",
    "related_identifiers",
    "report_number",
    "inclusion_basis",
    "inclusion_evidence",
    "resource_kind",
    "resource_type",
    "source_id",
    "source_key",
    "source_system",
    "source_systems",
    "source_url",
    "source_urls",
    "suppressed",
    "suppressed_reason",
    "withdrawn",
    "withdrawn_at",
)


@dataclass
class MaterializeResult:
    written: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    pruned: list[str] = field(default_factory=list)
    violations: list[Violation] = field(default_factory=list)
    notices: list[dict] = field(default_factory=list)
    unmapped_licenses: list[dict] = field(default_factory=list)
    #: ``{inclusion_basis: count}`` — how the scope rule decided (ADR-0043).
    #: ``unassessed`` should be **zero**: it means a record has no discovery
    #: route and none could be recovered, so nothing is established about it
    #: either way. A non-zero count is a gap in the harvest, not a property of
    #: the corpus, and it belongs in the run report where somebody sees it.
    inclusion: dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.violations

    @property
    def total(self) -> int:
        return len(self.written) + len(self.unchanged)


def _string(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        return json_extra(value)
    return str(value)


def task_provenance(
    stated: dict[str, Any] | None,
    stated_tasks: Iterable[str],
    claims: Iterable[dict[str, Any]],
) -> dict[str, Any] | None:
    """``iea_task``'s provenance once the claims decide which Tasks are shown (#54, #59).

    ``stated`` is what ``resolve()`` attributed to the sources' union, and it
    stands while every Task shown is one a source or a curator stated. A Task
    only a claim supplies (one the work's own title, keywords or publisher
    names) was stated by nobody, so the field takes the weakest method of the
    stated union and of each such Task's strongest claim, the rule #54 applies
    to any union: one matched Task keeps the field's ``pattern`` badge. No Task
    shown, no provenance.
    """
    def strength(method: Any) -> int:
        return METHOD_STRENGTH.index(method) if method in METHOD_STRENGTH else len(METHOD_STRENGTH)

    claims = list(claims)
    shown = {str(claim["task"]) for claim in claims if claim.get("task")}
    if not shown:
        return None
    stated_tasks = set(stated_tasks)
    methods = [
        min((claim.get("provenance") for claim in claims if claim.get("task") == task), key=strength)
        for task in sorted(shown - stated_tasks)
    ]
    if not methods:
        return stated
    if stated is not None:
        methods.append(stated.get("extraction_method"))
    weakest = max(methods, key=strength)
    if stated is not None and weakest == stated.get("extraction_method"):
        return stated
    # The method changed, so the stated entry's model, prompt and confidence
    # describe a weaker or stronger inference than the one shown; only the
    # systems that contributed to the union are still true.
    out: dict[str, Any] = {"extraction_method": weakest}
    if stated is not None and stated.get("source_systems"):
        out["source_systems"] = list(stated["source_systems"])
    else:
        # No source stated a Task: name the systems whose own statements the
        # claims read (a community's membership, an org's listing), H4.
        systems = list(dict.fromkeys(
            str(claim["system"]) for claim in claims if claim.get("task") and claim.get("system")
        ))
        if systems:
            out["source_systems"] = systems
    return out


def build_extras(
    resolved: ResolvedRecord,
    inclusion: tuple[str, str] | None = None,
    claims: list[dict[str, Any]] | None = None,
    institution: tuple[str, str] | None = None,
) -> list[dict[str, str]]:
    """The custom-field block, as CKAN string extras, sorted by key.

    ``institution`` is ``(owner_org, basis)`` from
    :func:`harvest.institutions.infer_owner_org`: the basis is the provenance
    of a value the catalogue derived (#60).

    Structured values (``iea_task``, ``source_urls``, ``provenance``,
    ``authors``, ``related_identifiers``) are JSON encoded **inside** the
    string, compactly and with sorted keys. Empty values are omitted entirely
    rather than written as ``""`` — an absent extra and an empty one mean
    different things on a record page.
    """
    from harvest.identity import alias_order, identity_kind

    effective = resolved.effective
    license_raw = effective.get("license_raw")
    _, mapped = map_license(license_raw) if license_raw else (None, True)

    # The landing page the best-placed source states leads, so `source_url` is
    # the work's own page, never a Task page that cites it (#53).
    source_urls = list(effective.get("source_urls") or [])
    if effective.get("url"):
        source_urls = [effective["url"], *(url for url in source_urls if url != effective["url"])]

    resource_kind, resource_type, resource_type_method, listing = derive_resource_type(
        effective, resolved.source_systems or [], (inclusion or ("none", ""))[0]
    )

    provenance = {
        key: value.model_dump(mode="json", exclude_none=True)
        for key, value in sorted(resolved.provenance.items())
    }
    # `resource_type` is derived, so its provenance says how the TYPE was known,
    # not how the kind was (ADR-0028). A type DataCite stated is `api` even when
    # a model guessed the kind; a type that is merely the generic child of a
    # model's guess inherits the kind's provenance, badge and all.
    if resource_type:
        if listing:
            # IEA Wind's own listing stated it (#56): `api`, naming the listing.
            provenance["resource_type"] = {
                "extraction_method": "api", "source_system": "ieawind", **listing,
            }
        elif resource_type_method:
            provenance["resource_type"] = {"extraction_method": resource_type_method}
        elif "resource_kind" in provenance:
            provenance["resource_type"] = dict(provenance["resource_kind"])

    # Access is weighed from what each source stated, strongest evidence first,
    # and always says why (harvest.access, #55). Its provenance is the evidence
    # it rests on; "Not stated" rests on none, so it has no provenance.
    access = derive_access(resolved)
    provenance.pop("access_status", None)
    if access.provenance is not None:
        provenance["access_status"] = access.provenance.model_dump(mode="json", exclude_none=True)

    # The institution is matched against organizations.yaml from the strongest
    # signal the metadata carries; its provenance names that signal, so the
    # record page can say what the match was made from (#60). One a source or a
    # curator stated keeps the entry `resolve()` gave it.
    if institution is not None and institution[1] != "stated":
        provenance["owner_org"] = {"extraction_method": "pattern", "basis": institution[1]}

    # The Tasks shown are the ones the claims support (#59), which may include a
    # Task no source stated: one the work's own title names is a `pattern`
    # claim. Its provenance must follow the value shown (#54), so it covers
    # those Tasks too.
    stated_tasks = {config.canonical_group(task) for task in (effective.get("iea_task") or []) if task}
    iea_task = task_provenance(provenance.pop("iea_task", None), stated_tasks, claims or [])
    if iea_task is not None:
        provenance["iea_task"] = iea_task

    candidates: dict[str, Any] = {
        "identity_key": resolved.identity_key,
        "identity_kind": identity_kind(resolved.identity_key),
        "source_system": resolved.source_system,
        "source_systems": resolved.source_systems or None,
        "source_id": resolved.source_id,
        "source_key": resolved.source_key,
        "source_url": source_urls[0] if source_urls else None,
        "source_urls": source_urls or None,
        # Where the work is: each host that holds it or a copy, named and
        # linked, the landing page's first (#61). Not the systems that read it.
        "published_at": published_at(resolved, source_urls[0] if source_urls else None) or None,
        "doi": effective.get("doi"),
        # The record's other DOIs: its versions, when it is keyed on a concept
        # DOI (ADR-0042 as amended by #52 and #63). Oldest first, and never the
        # record's own DOI, so a search by any of them lands here.
        "alias_dois": sorted(
            {doi for doi in effective.get("alias_dois") or []}
            - {resolved.identity_key, effective.get("doi")},
            key=alias_order,
        ) or None,
        # The Tasks the claims support, canonicalised and checked against
        # groups.yaml: one Task is one chip and one facet bucket, whatever
        # spelling (or renumbered alias) each source used, and every Task here
        # has a claim saying why (ADR-0043 §3 as amended, #59).
        "iea_task": tasks_of(claims or []) or None,
        # What places the work: each route, each Task its own metadata names,
        # each annotation and citation, with a link to check it (#59).
        "claims": claims or None,
        # The coarse facet and the specific type, derived together from what
        # the sources already stated (ADR-0040). The specific value may correct
        # the coarse one: a "Project deliverable" the adapter flattened to
        # `publication` is grey literature, and `report` is where a reader
        # looking for grey literature will go.
        "resource_kind": resource_kind,
        "resource_type": resource_type,
        # Why this record is in the catalogue at all, and the receipt for it
        # (ADR-0043). Always present: "we looked and found no grounds" is a
        # finding, not a missing field.
        "inclusion_basis": (inclusion or ("none", ""))[0],
        "inclusion_evidence": (inclusion or ("none", ""))[1] or None,
        # Always present, like the inclusion basis: "nothing states it" is a
        # finding, and the sentence says what was looked at.
        "access_status": access.status,
        "access_basis": access.basis,
        "embargo_date": effective.get("embargo_date"),
        "authors": effective.get("authors") or None,
        "publisher": effective.get("publisher"),
        "published_date": effective.get("published_date"),
        "container": effective.get("container"),
        # A report/laboratory number (NREL/TP-5000-89937). For the large
        # population of grey literature with no DOI it is the only stable
        # human-facing identifier there is, and it is what a reader cites.
        "report_number": effective.get("report_number"),
        "related_identifiers": effective.get("related_identifiers") or None,
        "license_raw": license_raw,
        "license_mapped": None if license_raw is None else mapped,
        # Local-only, never displaced by a source: the curator note rendered
        # beside a known-wrong upstream value (ADR-0038, fixture x-10).
        "curator_notes": resolved.local.get("curator_notes") or None,
        "local_links": resolved.local.get("links") or None,
        "provenance": provenance or None,
        # LIFECYCLE_STATES names three states. Withdrawal wins; "archived" is
        # what a source says about an artifact it still publishes but no longer
        # maintains — an archived GitHub repository (fixture gh-05). Marked and
        # retained, never deleted (ADR-0027).
        "lifecycle_state": (
            "withdrawn"
            if resolved.withdrawn
            else ("archived" if effective.get("archived") else "active")
        ),
        "withdrawn": resolved.withdrawn,
        "withdrawn_at": resolved.withdrawn_at,
        "first_seen": resolved.first_seen,
        "last_seen": resolved.last_seen,
        "suppressed": True if resolved.local.get("suppressed") else None,
        # Why it is not listed, so the page can say so. Two kinds of
        # suppression share the flag: the reconciler's merge, which names the
        # record that absorbed this one, and a curator's, which states a reason.
        # Neither is shown once the record is listed again.
        "merged_into": (
            resolved.local.get("merged_into") if resolved.local.get("suppressed") else None
        ),
        "suppressed_reason": (
            resolved.local.get("suppressed_reason") if resolved.local.get("suppressed") else None
        ),
        "pinned": True if resolved.local.get("pinned") else None,
    }

    extras = [
        {"key": key, "value": _string(value)}
        for key, value in candidates.items()
        if value is not None and value != []
    ]
    return sorted(extras, key=lambda extra: extra["key"])


def to_ckan_package(
    resolved: ResolvedRecord,
    root: Path | None = None,
    notices: list[dict] | None = None,
    inclusion: tuple[str, str] | None = None,
    claims: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Shape a resolved record as a CKAN package dict, ready to POST.

    ``notices`` collects anything dropped on the way (an unknown task group),
    so the run report says what happened rather than the record quietly
    differing from the event log.

    ``inclusion`` is the scope decision (ADR-0043). It is computed by
    :func:`materialize_all`, which is the only caller that can: the citation
    limbs are questions about the whole catalogue, not about one record. When it
    is not supplied — a single-record ``replay()``, a fixture test — the
    **direct** limb is still decided here from this record alone, because that
    much needs no catalogue. What such a caller cannot know is whether a record
    with no attribution is nevertheless cited by one that is, so it may report
    ``none`` where the full pass would report ``cites`` or ``cited-by``.
    The same goes for ``claims``: without the catalogue, no citation claims.
    """
    if claims is None:
        claims = collect_claims(
            resolved.identity_key, resolved, generic=generic_routes(root),
            retired=retired_routes(root), root=root,
        )
    if inclusion is None:
        inclusion = decide_inclusion(
            resolved.identity_key, resolved, {}, {}, generic_routes(root), retired_routes(root),
            claims=claims,
        )
    effective = resolved.effective

    license_id = effective.get("license_id")
    if not is_known_license(license_id):
        license_id, _ = map_license(license_id or effective.get("license_raw"))

    tags: list[str] = []
    for keyword in effective.get("keywords") or []:
        tag = tagify(keyword)
        if tag and tag not in tags:
            tags.append(tag)

    # A group name that is not in groups.yaml fails the CKAN gate, and because
    # data/events/ is append-only it would fail it again on every subsequent run —
    # one hostile or merely new upstream community would block every deploy
    # (scrape-02). So an unknown group is DROPPED with a notice: the raw
    # attribution stays in the event log, and adding the task to groups.yaml
    # brings it back on the next materialise. The groups are the Tasks with a
    # claim, which are known by construction (harvest.claims.known_tasks).
    known_groups = config.group_names(root)
    groups = tasks_of(claims)
    for task in sorted({config.canonical_group(task, root) for task in (effective.get("iea_task") or []) if task}):
        if known_groups and task not in known_groups:
            message = (
                f"iea_task {task!r} is not in groups.yaml; the group was dropped from the "
                "record (the attribution is kept in the event log)"
            )
            log.warning("%s: %s", resolved.identity_key, message)
            if notices is not None:
                notices.append(
                    {
                        "type": "unknown_group",
                        "identity_key": resolved.identity_key,
                        "group": task,
                        "message": message,
                    }
                )

    resources = []
    for resource in effective.get("resources") or []:
        if isinstance(resource, dict) and resource.get("url"):
            resources.append({k: v for k, v in resource.items() if v is not None})

    title = (effective.get("title") or "").strip() or resolved.identity_key

    # ADR-0021: a record CKAN would refuse is not CKAN-compatible, and CKAN
    # refuses an unowned dataset. infer_owner_org always returns a register
    # entry, so owner_org is present on every record (product-e2e-02).
    institution = infer_owner_org(effective, resolved.source_systems, root)

    package: dict[str, Any] = {
        "name": resolved.slug,
        "title": title,
        "notes": effective.get("notes") or "",
        "license_id": license_id,
        "tags": [{"name": tag} for tag in sorted(tags)],
        "extras": build_extras(resolved, inclusion, claims, institution),
        "resources": resources,
        "groups": [{"name": group} for group in groups],
        "state": "active",
        "private": False,
    }
    package["owner_org"] = institution[0]
    if effective.get("url"):
        package["url"] = effective["url"]
    if effective.get("version"):
        package["version"] = str(effective["version"])
    return package


def dump_record(package: dict[str, Any]) -> str:
    """Serialise a record deterministically. Byte-identical across runs."""
    return (
        json.dumps(
            package,
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ": "),
        )
        + "\n"
    )


def write_record(package: dict[str, Any], records_directory: Path) -> tuple[Path, bool]:
    """Write one record. Returns ``(path, changed)``; no write when unchanged."""
    records_directory.mkdir(parents=True, exist_ok=True)
    path = records_directory / f"{package['name']}.json"
    payload = dump_record(package)
    if path.exists() and path.read_text(encoding="utf-8") == payload:
        return path, False
    path.write_text(payload, encoding="utf-8")
    return path, True


def materialize_all(
    events_directory: Path | None = None,
    records_directory: Path | None = None,
    root: Path | None = None,
    prune: bool = True,
    validate: bool = True,
    identity_keys: Iterable[str] | None = None,
) -> MaterializeResult:
    """Replay every identity into ``data/records/``, then run the CKAN-compat gate.

    ``prune`` removes record files with no backing events — the only sanctioned
    deletion, and it can only ever fire for an identity whose events were
    removed by hand. Withdrawn identities keep their events and so keep their
    records.
    """
    events_directory = events_directory or config.events_dir(root)
    records_directory = records_directory or config.records_dir(root)
    result = MaterializeResult()

    seen_keys = list(identity_keys) if identity_keys is not None else list(
        iter_identity_keys(events_directory)
    )
    keys = list(dict.fromkeys(seen_keys))   # a key yielded twice is one record

    # TWO PASSES, because the scope rule is not a fact about one record.
    # "Does this cite something in the catalogue?" can only be answered once
    # every identity has been resolved, so resolution and shaping are separate
    # (ADR-0043). 344 resolved records is a few megabytes; this is not the
    # place to be clever about memory.
    resolved_by_key = {
        identity_key: resolve(identity_key, events_dir=events_directory)
        for identity_key in sorted(keys)
    }
    generic = generic_routes(root)
    retired = retired_routes(root)
    # A citation counts only towards a record placed by an attribution
    # (ADR-0043 as amended).
    cites, cited_by = placing_edges(resolved_by_key, generic, retired, root)

    expected: set[str] = set()
    claimed: dict[str, str] = {}   # slug -> identity key, to catch collisions
    for identity_key, resolved in resolved_by_key.items():
        claims = collect_claims(
            identity_key, resolved, cites, cited_by, generic, retired, resolved_by_key, root
        )
        inclusion = decide_inclusion(
            identity_key, resolved, cites, cited_by, generic, retired, claims=claims
        )
        result.inclusion[inclusion[0]] = result.inclusion.get(inclusion[0], 0) + 1
        package = to_ckan_package(
            resolved, root=root, notices=result.notices, inclusion=inclusion, claims=claims
        )
        slug = package["name"]
        if slug in claimed and claimed[slug] != identity_key:
            # Two identities rendering to one slug would silently overwrite each
            # other's record file, and the per-file validator could never see it.
            result.violations.append(
                Violation(
                    record=slug,
                    field="name",
                    message=(
                        f"slug collision: identities {claimed[slug]!r} and "
                        f"{identity_key!r} both render to {slug!r}"
                    ),
                    path=str(records_directory / f"{slug}.json"),
                )
            )
            continue
        claimed[slug] = identity_key
        expected.add(slug)
        _, changed = write_record(package, records_directory)
        (result.written if changed else result.unchanged).append(package["name"])
        result.notices.extend(resolved.notices)
        extras = {extra["key"]: extra["value"] for extra in package["extras"]}
        if extras.get("license_mapped") == "false":
            result.unmapped_licenses.append(
                {
                    "identity_key": identity_key,
                    "name": package["name"],
                    "license_raw": extras.get("license_raw", ""),
                }
            )

    if prune and records_directory.exists():
        for path in sorted(records_directory.glob("*.json")):
            if path.stem not in expected:
                log.warning("pruning orphaned record with no events: %s", path.name)
                path.unlink()
                result.pruned.append(path.stem)

    # A line the event log could not read is a fact about this run, not a
    # reason to abort it (eventlog-02): it is reported here and in the run
    # report, and every other identity still materialises.
    result.notices.extend(log_problems())

    if validate:
        result.violations.extend(validate_records(records_directory, root=root))
    return result
