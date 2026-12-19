"""Zenodo adapter — **owner: Track A (zenodo)**.

Source
    Zenodo's REST API, read two ways, every page of each (#28):

    1. the IEA Wind communities listed under ``sources.yaml ->
       sources.zenodo.communities`` (route ``community:<slug>``), each from
       ``/api/communities/<slug>/records`` and checked before any of it is used
       (:meth:`ZenodoAdapter._read_community`, #89);
    2. a search of ``/api/records``' subjects field for each phrase under
       ``subjects`` (route ``subject:<phrase>``, #31). The IEA Wind FAIR publishing
       recommendations (``zenodo.org/records/23691369``) ask a Task to give its
       deposits the keywords "IEA Wind TCP" and "IEA Wind Task xx", and a
       deposit outside every Task community is found this way. A hit is kept
       only if one of its own keywords names the phrase
       (:func:`names_subject`), so the route is a filter (ADR-0043 §2).

    A record two listings give is yielded once, under the first route.
    Public metadata needs no authentication.

Source key (ADR-0026) — **VERIFIED LIVE 2026-08-31**
    The field is ``revision`` (a top-level integer on every record; there is no
    ``revision_id`` on this API surface). The key is
    ``"<revision>@<version DOI>"``, exactly as ADR-0026 requires ("record
    revision id (with the version DOI)").

    The version DOI is **not** decoration. The catalogue's identity is the
    *concept* DOI, so a new version arrives as a different record under the same
    identity — and the revision counter restarts per record. Live evidence, from
    the OpenOA concept ``10.5281/zenodo.4549875``:

        record 18424146 (v3.2)   revision 4
        record 18421933 (v3.1.4) revision 4

    A bare-revision key would have compared ``4`` to ``4`` and silently skipped
    the v3.1.4 → v3.2 update, which is precisely the failure ADR-0026 exists to
    prevent. Pairing the revision with the version DOI makes the key change
    whenever *either* the metadata is edited or a new version is released.

    Fallback when a payload carries neither (a tombstone, a schema change):
    :func:`~harvest.adapters.base.payload_hash` over ``metadata``.

Identity
    The **concept DOI**, never the version DOI (fixture ``zen-02``). A record
    with thirteen versions is ONE catalogue record whose files are resources,
    never thirteen records. The latest version's metadata is displayed under the
    concept identity and the first-seen date is kept (``zen-03``), which falls
    out of the event log: ``source.*`` is replaced wholesale per scrape and
    ``first_seen`` comes from the first event.

    The version DOI is not thrown away: it is one of the record's
    ``alias_dois`` (:func:`harvest.identity.canonical_doi`, ADR-0042 as amended
    by #52), which is how a search or a citation by it finds the record.

robots.txt
    ``https://zenodo.org/robots.txt`` carries ``Disallow: /api``. That directive
    is aimed at search-engine crawlers indexing API responses; Zenodo documents,
    publishes and rate-limits this REST API for exactly the programmatic use
    this catalogue makes of it, and we identify ourselves with a contact
    address. ``sources.yaml`` therefore sets ``respect_robots: false`` for the
    Zenodo block **and** slows the client to one request per second, inside
    Zenodo's documented 60 requests/minute anonymous budget and far gentler than
    the crawl-delay of 10 that a crawler would owe. The decision is config, not
    code: flip ``respect_robots`` back to ``true`` and the adapter reports the
    source as unreachable rather than fetching anything.

Fixtures owned
    ``zen-01`` .. ``zen-12`` under ``data/fixtures/zenodo/``. All but ``zen-06``,
    ``zen-07`` and the ``zen-01`` reference are real payloads captured verbatim
    from the live API; the invented ones say so in their ``invented`` field.

Watch for
    * ``access_right`` of ``restricted`` / ``embargoed`` -> ``access_status``,
      never imply the files are downloadable (``zen-05``, ``zen-06``). Zenodo
      returns ``files: []`` for restricted records, so there is nothing to link.
    * A record in two IEA Wind communities resolves to one identity with a
      unioned ``iea_task`` (``zen-11``).
    * Tombstoned records get a ``withdrawn`` event — never a ``scraped`` one
      (``zen-12``, ADR-0027, runbook *handle-a-withdrawn-record*). A Zenodo
      tombstone body carries no metadata at all, so scraping it would blank the
      record; :meth:`ZenodoAdapter.is_tombstone` detects it and
      :meth:`ZenodoAdapter.recheck_withdrawn` appends the withdrawal against the
      identity the caller already knows.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Callable, Generator, Iterable, Iterator
from urllib.parse import quote

from harvest import config as _config
from harvest.adapters.base import Adapter, SourceUnreachable, payload_hash, register, stamp
from harvest.describe import ZENODO_DOI
from harvest.adapters.crossref import title_pattern
from harvest.doi import normalise_doi
from harvest.http import HarvestClient
from harvest.identity import canonical_doi, identity_key
from harvest.licenses import map_license
from harvest.models import (
    Author,
    FieldProvenance,
    MappedObservation,
    RawObservation,
    SourceNamespace,
    normalise_task,
)
from harvest.sanitize import sanitize_html

__all__ = [
    "ZenodoAdapter", "ZENODO_API", "ZENODO_COMMUNITIES_API", "MAX_COMMUNITY_RECORDS",
    "resource_kind_for", "access_status_for",
    "tasks_for_community", "names_subject",
]

log = logging.getLogger(__name__)

#: Bumped whenever :meth:`ZenodoAdapter.map` starts preserving something it did
#: not preserve before. The change token carries it (ADR-0041), so the next run
#: re-scrapes every Zenodo record exactly once and the improvement reaches the
#: records already in the catalogue. Without it, change detection (ADR-0026)
#: compares an unchanged upstream revision, skips, and a mapping fix only ever
#: applies to records harvested after it shipped.
#:
#: 2 — preserve ``metadata.resource_type`` as ``extra.zenodo_resource_type``.
#: 3 — record the discovery route as ``discovered_via`` (ADR-0043).
#: 4 — the version DOI is one of the record's ``alias_dois`` (#52), not an
#:     ``IsVersionOf`` entry naming the record's own DOI, nor ``extra.zenodo_version_doi``.
#: 5 — record the communities Zenodo states (``extra.zenodo_communities``),
#:     not the Tasks ``sources.yaml`` gave them at harvest time (H4).
MAPPING_VERSION = 5

ZENODO_API = "https://zenodo.org/api/records"

#: Where a community's records are listed: ``<this>/<slug>/records`` (#89).
#: Not ``/api/records?communities=<slug>``: when Zenodo cannot resolve the
#: slug, that query drops the filter and answers HTTP 200 with every record on
#: Zenodo (8,110,383 on 18 December 2026). On 17 December 2026 it did so for
#: two configured communities during a Zenodo outage, and 50 unrelated deposits
#: were listed as Task 54 and Task 56 work. This endpoint answers 404 instead,
#: and otherwise serves the same records, in the same order, in the same shape.
ZENODO_COMMUNITIES_API = "https://zenodo.org/api/communities"

#: The most records a community listing may state before it is refused as
#: implausible (#89), unless ``sources.yaml -> zenodo.max_community_records``
#: says otherwise. The largest IEA Wind community held 55 in December 2026.
MAX_COMMUNITY_RECORDS = 2000

#: Zenodo's page size cap on ``/api/records``. Larger values are a 400.
MAX_PAGE_SIZE = 25

#: A guard, not a limit anyone should reach: 400 pages of 25 is 10,000 records,
#: which is as deep as Zenodo lets an anonymous search page. The largest IEA
#: Wind community held 55 records in December 2026.
MAX_PAGES = 400

#: Communities used when ``sources.yaml`` supplies none (all verified live).
FALLBACK_COMMUNITIES: tuple[dict[str, Any], ...] = (
    {"slug": "iea_wind_task_43"},
    {"slug": "ieawindtask32"},
    {"slug": "ieawindtask52"},
)

#: ``metadata.resource_type.type`` -> catalogue ``resource_kind``.
#: Anything absent falls through to ``other`` — never guessed at, never blank.
RESOURCE_KIND_BY_TYPE: dict[str, str] = {
    "dataset": "dataset",
    "software": "software",
    "model": "model",
    "publication": "publication",
    "poster": "other",
    "presentation": "other",
    "image": "other",
    "video": "other",
    "lesson": "other",
    "physicalobject": "other",
    "event": "other",
    "workflow": "other",
    "other": "other",
}

#: ``publication`` subtypes that are reports rather than literature.
REPORT_SUBTYPES = frozenset({"report", "deliverable", "technicalnote", "milestone"})

#: ``metadata.access_right`` -> catalogue ``access_status``.
ACCESS_STATUS_BY_RIGHT: dict[str, str] = {
    "open": "open",
    "restricted": "restricted",
    "embargoed": "embargoed",
    "closed": "metadata-only",
}

#: Community slugs that spell out their task number: ``iea_wind_task_43``,
#: ``ieawindtask32``, ``ieawindtask51_austria``, ``ieawindtask56-oc7-wp22``.
#: Slugs that do not (``wakebench``, ``jam``, ``coldclimatewind``,
#: ``lidar_ontology``) are mapped by ``sources.yaml`` instead.
_TASK_FROM_SLUG_RE = re.compile(r"ieawindtask0*(\d{1,3})")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


# ---------------------------------------------------------------------------
# Pure helpers — shared by map() and by the tests
# ---------------------------------------------------------------------------


def resource_kind_for(resource_type: Any) -> str | None:
    """``metadata.resource_type`` -> one of :data:`~harvest.models.RESOURCE_KINDS`.

    ``publication`` splits on its subtype: a ``report``/``deliverable`` is a
    ``report``, everything else is a ``publication``. Returns ``None`` when the
    source states no type — an unstated type is not guessed.
    """
    if not isinstance(resource_type, dict):
        return None
    kind = str(resource_type.get("type") or "").strip().lower()
    if not kind:
        return None
    subtype = str(resource_type.get("subtype") or "").strip().lower()
    if kind == "publication" and subtype in REPORT_SUBTYPES:
        return "report"
    return RESOURCE_KIND_BY_TYPE.get(kind, "other")


def access_status_for(access_right: Any) -> str:
    """``metadata.access_right`` -> one of :data:`~harvest.models.ACCESS_STATUSES`.

    An unstated or unrecognised access right is ``unknown``, never ``open``.
    """
    return ACCESS_STATUS_BY_RIGHT.get(str(access_right or "").strip().lower(), "unknown")


def _stated_communities(payload: dict[str, Any]) -> list[str]:
    """The community slugs a record names in its own ``metadata.communities``."""
    out: list[str] = []
    for community in (payload.get("metadata") or {}).get("communities") or []:
        slug = community.get("id") if isinstance(community, dict) else community
        if slug and str(slug) not in out:
            out.append(str(slug))
    return out


def tasks_for_community(
    slug: str,
    declared: dict[str, list[str]] | None = None,
    known: set[str] | None = None,
) -> list[str]:
    """IEA Wind task group names for a Zenodo community slug.

    ``declared`` is the ``sources.yaml`` mapping (which covers the slugs whose
    names carry no number — ``wakebench`` is Task 31). Slugs that do spell out a
    number are recognised by pattern, so the adapter still attributes a task
    when it is constructed with no config at all.

    **A task the register does not know is dropped, not emitted** (scrape-02).
    The community slug is attacker- and stranger-controlled: anyone can create
    a Zenodo community called ``ieawindtask777``, and IEA Wind itself will one
    day create a real ``ieawindtask99``. Either way an unknown ``task-N`` would
    become a ``groups[].name`` that is not in ``groups.yaml``, which fails the
    CKAN gate — and since ``data/events/`` is append-only, it would fail it on every
    subsequent run too, blocking the deploy until a human edited the register.
    OSTI's adapter has always filtered this way; this mirrors it.
    """
    slug = str(slug or "").strip()
    if not slug:
        return []
    if declared and slug in declared:
        tasks = [normalise_task(task) for task in declared[slug]]
    else:
        match = _TASK_FROM_SLUG_RE.search(_NON_ALNUM_RE.sub("", slug.lower()))
        tasks = [f"task-{int(match.group(1))}"] if match else []

    register = _config.group_names() if known is None else known
    if not register:  # no register available: emit what we found, gate catches it
        return tasks
    kept: list[str] = []
    for task in tasks:
        canonical = _config.canonical_group(task)
        if canonical in register:
            if canonical not in kept:
                kept.append(canonical)
        else:
            log.warning(
                "zenodo community %r implies %r, which is not in groups.yaml; "
                "dropping the attribution rather than writing a record the CKAN "
                "gate would refuse",
                slug,
                canonical,
            )
    return kept


def names_subject(hit: dict[str, Any], pattern: re.Pattern[str]) -> bool:
    """Does one of the record's own keywords or subjects name the phrase?

    The filter on a subject search (ADR-0043 §2): Zenodo matches the phrase
    within any subject, so this is the record's metadata saying so itself.
    """
    metadata = hit.get("metadata") if isinstance(hit.get("metadata"), dict) else {}
    terms = [str(word) for word in metadata.get("keywords") or []]
    for subject in metadata.get("subjects") or []:
        term = subject.get("subject") or subject.get("term") if isinstance(subject, dict) else subject
        if term:
            terms.append(str(term))
    return any(pattern.search(term) for term in terms)


def _file_format(entry: dict[str, Any]) -> str | None:
    """The resource format: the stated type, else the file extension."""
    stated = entry.get("type")
    if stated:
        return str(stated).lower()
    key = str(entry.get("key") or "")
    _, _, suffix = key.rpartition(".")
    return suffix.lower() if suffix and suffix != key else None


def _authors(creators: Any) -> list[Author]:
    authors: list[Author] = []
    for creator in creators or []:
        if not isinstance(creator, dict):
            continue
        name = creator.get("name")
        if not name:
            continue
        authors.append(
            Author(
                name=str(name),
                orcid=creator.get("orcid") or None,
                affiliation=creator.get("affiliation") or None,
            )
        )
    return authors


def _related_identifiers(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    """What the source states, verbatim. The version DOI is an alias, not a relation (#52)."""
    related: list[dict[str, Any]] = []
    for entry in metadata.get("related_identifiers") or []:
        if not isinstance(entry, dict) or not entry.get("identifier"):
            continue
        mapped: dict[str, Any] = {
            "relation": entry.get("relation"),
            "identifier": entry.get("identifier"),
        }
        scheme = entry.get("scheme")
        if scheme:
            mapped["identifier_type"] = str(scheme).upper()
        related.append({k: v for k, v in mapped.items() if v is not None})
    return related


def _license_raw(metadata: dict[str, Any]) -> str | None:
    licence = metadata.get("license")
    if isinstance(licence, dict):
        value = licence.get("id") or licence.get("identifier")
    else:
        value = licence
    value = str(value).strip() if value else ""
    return value or None


def _container(metadata: dict[str, Any]) -> str | None:
    for key in ("journal", "meeting", "imprint"):
        block = metadata.get(key)
        if isinstance(block, dict) and block.get("title"):
            return str(block["title"])
    return None


# ---------------------------------------------------------------------------
# The adapter
# ---------------------------------------------------------------------------


@register
class ZenodoAdapter(Adapter):
    source_name = "zenodo"
    tier = 1
    source_key_semantics = "InvenioRDM record revision id + version DOI"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._client: HarvestClient | None = None
        self._owns_client = False
        #: The concept DOIs the communities listed this run.
        self._read: set[str] = set()

    # -- configuration -----------------------------------------------------
    @property
    def api(self) -> str:
        return str(self.config.get("api") or ZENODO_API)

    @property
    def communities_api(self) -> str:
        return str(self.config.get("communities_api") or ZENODO_COMMUNITIES_API)

    @property
    def max_community_records(self) -> int:
        return int(self.config.get("max_community_records") or MAX_COMMUNITY_RECORDS)

    def communities(self) -> list[dict[str, Any]]:
        declared = self.config.get("communities")
        if not declared:
            return [dict(entry) for entry in FALLBACK_COMMUNITIES]
        out: list[dict[str, Any]] = []
        for entry in declared:
            out.append(dict(entry) if isinstance(entry, dict) else {"slug": str(entry)})
        return out

    def community_tasks(self) -> dict[str, list[str]]:
        """``{community slug: [task group name, ...]}`` as ``sources.yaml`` states it."""
        mapping: dict[str, list[str]] = {}
        for entry in self.communities():
            slug = entry.get("slug")
            tasks = entry.get("iea_task")
            if slug and tasks:
                mapping[str(slug)] = [str(task) for task in tasks]
        return mapping

    # -- the change token --------------------------------------------------
    @staticmethod
    def source_key_for(payload: dict[str, Any]) -> str:
        """``"<revision>@<version DOI>~m<n>"`` — the docstring says why each part."""
        parts: list[str] = []
        revision = payload.get("revision")
        if revision is None:
            revision = payload.get("revision_id")
        if revision is not None:
            parts.append(str(revision))
        metadata = payload.get("metadata") or {}
        version_doi = normalise_doi(payload.get("doi") or metadata.get("doi"))
        if version_doi:
            parts.append(version_doi)
        key = payload_hash(metadata or payload) if not parts else "@".join(parts)
        return stamp(key, MAPPING_VERSION)

    # -- withdrawal --------------------------------------------------------
    @staticmethod
    def is_tombstone(payload: dict[str, Any]) -> bool:
        """Does this payload say the record was removed?

        Zenodo answers a deleted record with HTTP 410 and a body of exactly
        ``{"status": 410, "message": "Record deleted", "tombstone": {...}}``
        (fixture ``zen-12``, captured live). InvenioRDM's newer shapes
        (``deletion_status``, ``is_deleted``) are recognised too.

        A ``404`` body counts as well, but only because the sole caller that can
        see one — :meth:`recheck_withdrawn` — is asking about a record the
        catalogue already holds, which is the runbook's second withdrawal signal
        ("the upstream API returns 404/410 for a record it previously
        returned"). Absence from a listing is **never** withdrawal.
        """
        if not isinstance(payload, dict):
            return False
        if payload.get("tombstone"):
            return True
        if payload.get("is_deleted") is True:
            return True
        deletion_status = payload.get("deletion_status")
        if isinstance(deletion_status, dict) and deletion_status.get("is_deleted"):
            return True
        if isinstance(deletion_status, str) and deletion_status.upper() in {"D", "P", "X"}:
            return True
        status = payload.get("status")
        if isinstance(status, bool):
            return False
        if isinstance(status, int):
            return status in (404, 410)
        return str(status or "").strip().lower() in {"removed", "deleted"}

    @staticmethod
    def tombstone_note(payload: dict[str, Any]) -> str:
        """A human sentence for the ``withdrawn`` event's ``note``."""
        tombstone = payload.get("tombstone") or {}
        reason = (tombstone.get("removal_reason") or {}).get("id") if isinstance(
            tombstone.get("removal_reason"), dict
        ) else tombstone.get("removal_reason")
        bits = ["record removed at Zenodo"]
        if reason:
            bits.append(f"reason: {reason}")
        if tombstone.get("note"):
            bits.append(str(tombstone["note"]))
        if tombstone.get("removal_date"):
            bits.append(f"removed {tombstone['removal_date']}")
        return "; ".join(bits)

    def recheck_withdrawn(
        self,
        identity: str,
        source_id: str,
        events_dir: Path | None = None,
    ) -> bool:
        """Re-fetch one known record; append a ``withdrawn`` event if it is gone.

        Withdrawal is **not** a scrape (runbook *handle-a-withdrawn-record*): a
        Zenodo tombstone body carries no metadata, so a ``scraped`` event would
        replace the source block with nothing and blank the record. The caller
        supplies the identity it already holds — an adapter must never infer
        withdrawal from a record's absence from a listing it could not fetch.

        Returns ``True`` when a withdrawal was appended.
        """
        from harvest.events import last_event, withdraw

        client = self._ensure_client()
        result = client.get(f"{self.api}/{quote(str(source_id))}")
        if result.status_code not in (404, 410):
            return False
        try:
            payload = result.json() if result.text else {"status": result.status_code}
        except ValueError:
            payload = {"status": result.status_code}
        if not self.is_tombstone(payload):
            return False
        if last_event(identity, events_dir, event_type="withdrawn") is not None:
            return False  # already withdrawn; append-on-change
        withdraw(
            identity,
            source_system=self.source_name,
            note=self.tombstone_note(payload),
            events_dir=events_dir,
        )
        return True

    # -- harvest -----------------------------------------------------------
    def _ensure_client(self) -> HarvestClient:
        if self.client is not None:
            return self.client
        if self._client is None:
            self._client = HarvestClient(
                # Defaults to TRUE, and the documented opt-out must be an
                # explicit `respect_robots: false` in sources.yaml. Defaulting
                # to False meant that deleting the line — the obvious way to
                # restore the safe behaviour — silently ignored robots.txt
                # instead (compliance-05).
                respect_robots=self.config.get("respect_robots", True) is not False,
                min_interval=float(self.config.get("min_request_interval_seconds", 1.0)),
            )
            self._owns_client = True
        return self._client

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            self._client.close()
            self._client = None
            self._owns_client = False

    def _listing_url(self, slug: str, size: int, page: int = 1) -> str:
        """One page of a community's own listing: see :data:`ZENODO_COMMUNITIES_API`."""
        return (
            f"{self.communities_api}/{quote(slug, safe='')}/records"
            f"?size={size}&sort=mostrecent&all_versions=false"
            + (f"&page={page}" if page > 1 else "")
        )

    def subjects(self) -> list[str]:
        """The subject phrases ``sources.yaml`` asks Zenodo about, in order."""
        return [str(s).strip() for s in self.config.get("subjects") or [] if str(s).strip()]

    def _subject_url(self, subject: str, size: int, page: int = 1) -> str:
        """A search of the subjects (keywords) field only, never the full text."""
        query = quote(f'metadata.subjects.subject:"{subject}"', safe="")
        return (
            f"{self.api}?q={query}&size={size}&sort=mostrecent&all_versions=false"
            + (f"&page={page}" if page > 1 else "")
        )

    def harvest(self) -> Iterable[RawObservation]:
        """Yield every record the communities and subject searches list, then describe the rest (#53).

        Communities first, then the subject searches (``subject:<phrase>``),
        each read to its last page (#28). Only the latest version of each
        concept is listed (``all_versions=false``): that is the record whose
        metadata the concept identity displays. A listing that cannot be
        fetched is logged and skipped; the source is only reported unreachable
        when **no** listing could be read at all, so one dead community never
        costs the others. Each page that failed is in :attr:`unread`, so the
        run report says the source was read in part.
        """
        client = self._ensure_client()
        seen_ids: set[str] = set()
        reached = False

        for community in self.communities():
            slug = str(community.get("slug") or "").strip()
            if slug:
                reached = (yield from self._read_community(slug, client, seen_ids)) or reached

        # The keywords the IEA Wind FAIR publishing recommendations ask Tasks
        # to give a deposit (zenodo.org/records/23691369). Zenodo's subject
        # search matches the phrase within a keyword, so each hit is checked
        # against the phrase as well, and only one whose own keywords name it
        # is kept: the route is a filter, not a ranking (ADR-0043 §2, #28).
        for subject in self.subjects():
            pattern = title_pattern(subject)
            reached = (yield from self._read_listing(
                f"subject:{subject}", lambda page, s=subject: self._subject_url(s, MAX_PAGE_SIZE, page),
                client, seen_ids, keep=lambda hit, p=pattern: names_subject(hit, p),
            )) or reached

        if not reached:
            raise SourceUnreachable(
                "; ".join(self.unread) or "no Zenodo listing could be fetched"
            )
        # #53: every Zenodo DOI the catalogue holds that the communities did not
        # list is described in the describe stage (fixture zen-13, ADR-0044).

    # -- the describe stage (#53, ADR-0044) ----------------------------------
    #: DOIs per describe request.
    describe_batch = 1

    def describe_url(self, dois: list[str]) -> str:
        return f"{self.api}/{ZENODO_DOI.match(dois[0]).group(1)}"

    def describe_observe(self, dois: list[str], url: str) -> list[RawObservation]:
        """Zenodo's record of one Zenodo DOI; none if Zenodo does not serve it
        (a failure is noted in :attr:`unread`)."""
        raw = self._record(dois[0], url)
        return [] if raw is None else [raw]

    def _pages(
        self,
        route: str,
        url_of_page: Callable[[int], str],
        client: HarvestClient,
    ) -> Iterator[tuple[int, list[Any], Any]]:
        """Each page of one listing, as ``(page, hits, stated total)``, 25 records a page.

        Ends at a short page, at the stated total, or at a page of records the
        listing already gave, so a server that ignores the page number cannot
        loop the run. A page that cannot be fetched or read is in
        :attr:`unread`, and ends the listing.
        """
        listed: set[str] = set()
        for page in range(1, MAX_PAGES + 1):
            result = client.get(url_of_page(page))
            if not result.ok:
                self.unread.append(
                    f"{route} page {page}: {result.error or f'HTTP {result.status_code}'}"
                )
                log.warning("zenodo %s unreachable: %s", route, self.unread[-1])
                return
            if not result.text:
                yield page, [], 0
                return
            try:
                found = result.json()["hits"]
                hits = found["hits"]
            except (ValueError, KeyError, TypeError) as exc:
                self.unread.append(f"{route} page {page}: unexpected response shape ({exc})")
                log.warning("zenodo %s returned an unreadable body: %s", route, exc)
                return
            total = found.get("total") if isinstance(found, dict) else None
            yield page, hits, total
            ids = {str(hit.get("id")) for hit in hits if isinstance(hit, dict)}
            if (
                len(hits) < MAX_PAGE_SIZE
                or ids <= listed  # a page this listing already gave: stop, never loop
                or (isinstance(total, int) and page * MAX_PAGE_SIZE >= total)
            ):
                return
            listed |= ids

    def _read_listing(
        self,
        route: str,
        url_of_page: Callable[[int], str],
        client: HarvestClient,
        seen_ids: set[str],
        keep: Callable[[dict[str, Any]], bool] | None = None,
    ) -> Generator[RawObservation, None, bool]:
        """Every page of one search, yielded as read; returns whether any page was read.

        ``keep``, when given, is the filter a hit must pass.
        """
        reached = False
        for page, hits, _total in self._pages(route, url_of_page, client):
            reached = True
            kept = hits if keep is None else [
                hit for hit in hits if isinstance(hit, dict) and keep(hit)
            ]
            if len(kept) < len(hits):
                log.info("zenodo %s page %d: %d of %d hits do not name it in their keywords",
                         route, page, len(hits) - len(kept), len(hits))
            yield from self._observations(kept, seen_ids, route)
        return reached

    def _read_community(
        self, slug: str, client: HarvestClient, seen_ids: set[str]
    ) -> Generator[RawObservation, None, bool]:
        """One community's records, used only if the listing is plausible (#89).

        Membership is a claim the catalogue publishes as a direct IEA Wind
        attribution, so it has to be stated both ways before it is believed:
        the community lists the record, and the record names the community.
        Every page is read before any record is used, and the listing is
        refused whole when

        * it states more records than :attr:`max_community_records`, the sign
          of a listing whose community filter was not applied; or
        * any record in it does not name the community in its own
          ``metadata.communities``.

        A refused listing yields nothing, is in :attr:`unread` (so Zenodo is
        read in part), and raises an alarm in :attr:`alarms` (so a human looks).
        The records the community listed on earlier runs are untouched: absence
        from a listing is never withdrawal. Returns whether any page was read.
        """
        route = f"community:{slug}"
        reached = False
        accepted: list[dict[str, Any]] = []
        for page, hits, total in self._pages(
            route, lambda page: self._listing_url(slug, MAX_PAGE_SIZE, page), client
        ):
            reached = True
            if isinstance(total, int) and total > self.max_community_records:
                self._refuse(route, page, (
                    f"Zenodo listed {total:,} records for the community {slug}, over the "
                    f"ceiling of {self.max_community_records:,} "
                    "(sources.yaml -> zenodo.max_community_records). The largest IEA Wind "
                    "community held 55 records in December 2026; a listing this size "
                    "usually means Zenodo did not apply the community filter and served "
                    "records from all of Zenodo, which on 17 December 2026 put 50 "
                    "unrelated deposits in the catalogue (#89)."
                ), (
                    f"Open https://zenodo.org/communities/{slug} and compare its record "
                    "count. If the community really holds this many records, raise "
                    "max_community_records in sources.yaml. If not, nothing needs doing: "
                    "nothing from this listing was used, and the next run reads it again."
                ), total=total)
                return reached
            for hit in hits:
                if not isinstance(hit, dict) or self.is_tombstone(hit):
                    accepted.append(hit)
                    continue
                stated = _stated_communities(hit)
                if slug not in stated:
                    self._refuse(route, page, (
                        f"Zenodo's listing of the community {slug} included record "
                        f"{hit.get('id')} (“{str((hit.get('metadata') or {}).get('title') or '')[:80]}”), "
                        f"whose own metadata names "
                        + (", ".join(stated) if stated else "no community")
                        + f", not {slug}. A record the community lists must name the "
                        "community too, so the listing cannot be trusted (#89)."
                    ), (
                        f"Open https://zenodo.org/records/{hit.get('id')} and check its "
                        f"communities. If it is in {slug} and Zenodo's metadata says "
                        "otherwise, Zenodo's API has changed how it states membership: "
                        "fix ZenodoAdapter._read_community. Otherwise nothing needs doing: "
                        "nothing from this listing was used, and the next run reads it again."
                    ), record=str(hit.get("id")))
                    return reached
                accepted.append(hit)
        yield from self._observations(accepted, seen_ids, route)
        return reached

    def _refuse(self, route: str, page: int, detail: str, action: str, **extra: Any) -> None:
        """Refuse one listing: it is unread, and a human is told why (#89)."""
        self.unread.append(f"{route} page {page}: refused as implausible; see the run's alarms")
        self.alarms.append({
            "type": "implausible_listing", "source": self.source_name, "route": route,
            "detail": detail, "action": action, **extra,
        })
        log.error("zenodo %s refused: %s", route, detail)

    # -- the describe step (#53) -------------------------------------------
    @staticmethod
    def describes(doi: str, described_by: frozenset[str]) -> bool:
        """Zenodo describes every Zenodo DOI the catalogue holds.

        The gap this closes: **DataCite does not carry access conditions for
        Zenodo deposits.** DataCite's copy of a Zenodo record has the licence
        and the title but no ``info:eu-repo/semantics/openAccess`` term. So a
        deposit outside the communities showed "Access unknown" while Zenodo's
        own API said ``access_right: open`` (#3, ADR-0041). Since #55 an open
        licence in DataCite's copy makes the record open, but only as an
        inference; Zenodo, the repository that holds the work, is the stronger
        evidence (``harvest.access``), and the only one that can say restricted
        or embargoed.
        """
        return bool(ZENODO_DOI.match(doi))

    def _record(self, doi: str, url: str) -> RawObservation | None:
        """Zenodo's record of one DOI, one GET: the DOI's suffix is the record id.

        A concept's id answers with its latest version. A record Zenodo does not
        serve (404, 410) is an answer, and a tombstone is a withdrawal, never a
        scrape (``zen-12``). Any other failure is a DOI the run asked about and
        did not read, so it goes in ``self.unread`` and the run reports Zenodo
        read in part (#40, H3).
        """
        result = self._ensure_client().get(url)
        if result.status_code in (404, 410):
            log.info("zenodo describe: %s is not a record Zenodo serves (%s)", doi, result.status_code)
            return None
        where = f"describe: the Zenodo record of {doi}"
        if not result.ok or not result.text:
            self.unread.append(f"{where}: {result.error or f'HTTP {result.status_code}'}")
            log.warning("zenodo %s", self.unread[-1])
            return None
        try:
            payload = result.json()
        except ValueError:
            self.unread.append(f"{where}: an unreadable body")
            log.warning("zenodo %s", self.unread[-1])
            return None
        if not isinstance(payload, dict) or payload.get("id") is None or self.is_tombstone(payload):
            return None
        return RawObservation(
            source_system=self.source_name,
            source_id=str(payload["id"]),
            source_key=self.source_key_for(payload),
            url=(payload.get("links") or {}).get("self_html"),
            payload=payload,
        )

    def _observations(
        self, hits: Iterable[dict[str, Any]], seen_ids: set[str], route: str
    ) -> Iterator[RawObservation]:
        for hit in hits:
            if not isinstance(hit, dict) or hit.get("id") is None:
                continue
            source_id = str(hit["id"])
            if source_id in seen_ids:
                continue          # zen-11: two communities, one record, one event
            seen_ids.add(source_id)
            # What the describe step need not ask about again this run (#53).
            self._read.add(canonical_doi(hit.get("doi"), hit).doi or "")
            if self.is_tombstone(hit):
                log.info("zenodo record %s is tombstoned; not scraping it", source_id)
                continue          # zen-12: withdrawal is an event, never a scrape
            yield RawObservation(
                source_system=self.source_name,
                source_id=source_id,
                source_key=self.source_key_for(hit),
                url=(hit.get("links") or {}).get("self_html"),
                payload=hit,      # VERBATIM
                discovered_via=[route],
            )

    # -- map ---------------------------------------------------------------
    def map(self, raw: RawObservation) -> MappedObservation:
        """Interpret one Zenodo payload. Pure: no network, no clock, no filesystem."""
        payload = raw.payload
        metadata = payload.get("metadata") or {}
        withdrawn = self.is_tombstone(payload)

        # zen-02: the concept DOI, and the version this payload is, as its alias.
        canonical = canonical_doi(payload.get("doi") or metadata.get("doi"), payload)
        doi = canonical.doi

        landing = (payload.get("links") or {}).get("self_html") or raw.url
        title = metadata.get("title") or payload.get("title")

        license_raw = _license_raw(metadata)
        license_id, _ = map_license(license_raw)

        access_status = (
            "metadata-only" if withdrawn else access_status_for(metadata.get("access_right"))
        )

        # The communities the record is in, as Zenodo states them. Which Task
        # a community stands for is sources.yaml's word, read at materialise
        # time (harvest.claims, H4), so editing it needs no re-harvest.
        communities = _stated_communities(payload)

        resources: list[dict[str, Any]] = []
        for entry in payload.get("files") or []:
            if not isinstance(entry, dict) or not entry.get("key") or not landing:
                continue
            key = str(entry["key"])
            resource = {
                # The key is display text and may contain spaces; the URL may not.
                "url": f"{landing}/files/{quote(key, safe='/')}",
                "name": key,
            }
            file_format = _file_format(entry)
            if file_format:
                resource["format"] = file_format
            resources.append(resource)

        extra: dict[str, Any] = {"zenodo_communities": communities}
        if payload.get("id") is not None:
            extra["zenodo_record_id"] = payload["id"]
        if payload.get("conceptrecid") is not None:
            extra["zenodo_concept_recid"] = payload["conceptrecid"]
        resource_type = metadata.get("resource_type")
        if isinstance(resource_type, dict) and resource_type:
            # VERBATIM, and the most specific classification signal any source
            # in this catalogue publishes: Zenodo states a type AND a subtype
            # ("publication" / "deliverable"), where DataCite's copy of the same
            # record flattens both to "Text". Mapping it to `resource_kind` and
            # dropping the rest lost the distinction between a presentation, a
            # poster and a set of meeting minutes — all of which arrived as
            # "other" (ADR-0040).
            extra["zenodo_resource_type"] = {
                key: str(value)
                for key, value in resource_type.items()
                if key in ("type", "subtype", "title") and value
            }
        repository = (metadata.get("custom") or {}).get("code:codeRepository")
        if repository:
            # zen-04: the free join key to the GitHub record. The dedup track
            # merges on this rather than guessing from the title.
            extra["zenodo_code_repository"] = str(repository)

        source = SourceNamespace(
            title=title,
            notes=sanitize_html(metadata.get("description")) or None,
            doi=doi,
            url=landing,
            source_urls=[landing] if landing else [],
            authors=_authors(metadata.get("creators")),
            publisher=metadata.get("imprint_publisher") or "Zenodo",
            published_date=metadata.get("publication_date"),
            version=metadata.get("version"),
            license_raw=license_raw,
            license_id=license_id,
            resource_kind=resource_kind_for(metadata.get("resource_type")),
            access_status=access_status,
            embargo_date=metadata.get("embargo_date"),
            container=_container(metadata),
            keywords=[str(word) for word in metadata.get("keywords") or []],
            resources=resources,
            related_identifiers=_related_identifiers(metadata),
            alias_dois=list(canonical.aliases) or None,
            withdrawn=withdrawn,
            extra=extra,
        )

        provenance: dict[str, FieldProvenance] = {
            "license_id": FieldProvenance(extraction_method="pattern"),
        }
        for field in ("title", "notes", "doi", "authors", "resource_kind"):
            if getattr(source, field):
                provenance[field] = FieldProvenance(extraction_method="api")

        return MappedObservation(
            identity_key=identity_key(doi=doi, source_system=self.source_name, source_id=raw.source_id),
            source_system=self.source_name,
            source_id=raw.source_id,
            source_key=raw.source_key,
            source=source,
            provenance=provenance,
            fetched_at=raw.fetched_at,   # purity: "now" is whatever harvest() stamped
        )
