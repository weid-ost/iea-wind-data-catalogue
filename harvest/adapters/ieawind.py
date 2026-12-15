"""iea-wind.org task-site adapter — **owner: Track F (ieawind)**. Tier 3.

This is where most extraction bugs will live, and the only adapter that is
allowed anywhere near a model.

Source
    ``https://iea-wind.org`` task microsites and their publication pages,
    enumerated from ``sources.yaml -> sources.ieawind.task_pages``. **Never
    construct a task URL from a task number** — ``/task11/`` serves Task 65 and
    Task 25 lives at ``/task25-63/``. Fetch via
    :class:`harvest.http.HarvestClient` (robots respected — ``iea-wind.org``
    serves ``User-agent: * / Disallow:``, verified 2026-08-31 — conditional
    GETs, throttled), then reduce to main content with
    :func:`harvest.extract.main_text` before anything else looks at it
    (fixture ``iea-10``).

Source key (ADR-0026)
    The **normalised content hash** of the extracted main text
    (:func:`harvest.extract.content_hash`). Its input is byte-identical to the
    LLM cache key's first component, so an unchanged page is both a no-op event
    and a cache hit. A record cited on several pages keys on the hash of all
    its contributing pages' hashes, so it re-emits when any of them moves.

Identity
    Never the page. A task page is a *citation list*: sweep it for DOIs with
    :func:`harvest.doi.extract_dois`, resolve each with
    :func:`harvest.doi.resolve_or_drop`, and build records **from the
    resolver's metadata, not from the page** (``iea-01``). The page's lasting
    contribution is the ``iea_task`` attribution.

    A cited Zenodo version DOI is keyed on its concept DOI, which the record
    the resolver returned names (``IsVersionOf``), by the one rule every
    adapter follows (:func:`harvest.identity.canonical_doi`, #52). Every DOI
    cited for one record folds into one observation per run, as ``iea-06``'s
    two pages do (``iea-19``): its tasks and pages union, and each cited
    version DOI is one of the record's ``alias_dois``. The record is described
    by the record's own DOI when a page cites it, and otherwise by the newest
    version cited; describing it by its own registry record whatever was
    cited is the describe step (#53).

Order of operations — this is the boundary ADR-0024 draws
    1. Classify the page deterministically. A news post or event announcement
       never contributes records, however many DOIs it quotes (``iea-09``).
       Only a genuinely ambiguous page reaches :func:`harvest.extract.extract`,
       and if no model is available the page is queued and skipped — which
       fails safe, because "unclassified" means "no records".
    2. Regex the page for DOIs. Deterministic, and the only source of
       identifiers.
    3. Resolve every DOI. Non-resolving → dropped **and logged** (``iea-05``).
    4. Build the record from the DataCite or Crossref payload.

Fixtures owned
    ``iea-01`` .. ``iea-12``. The DOI edge cases (``iea-02`` trailing full
    stop, ``iea-03`` four prefix spellings, ``iea-04`` line-wrapped) are
    already handled by :mod:`harvest.doi` and tested there — use it, do not
    write a second regex.

Watch for
    * ``iea-06`` — the same DOI cited on two task pages is one record with both
      tasks. The union happens **inside one harvest run**: every configured
      task page is crawled before anything is yielded, and the observation
      carries the union. Ordering the crawl any other way would let the second
      page's scrape replace the first page's attribution, because ``source.*``
      is replaced wholesale per source system (ADR-0038).
    * ``iea-08`` — renumbered tasks (19 → 54, 34 → 59) appear beside their new
      numbers on the same page. Every task string goes through
      :func:`harvest.config.canonical_group`. Task numbers mentioned in prose
      are used only to *confirm or alias* the page's own task, never to
      attribute a record to a different one: a false task chip is worse than a
      missing one.
    * ``iea-10`` — the classifier's citation-table markers are split in two on
      purpose. The *headings* (``Publication Type``) match anywhere, because
      nobody writes them in prose. The *cell values* (``Journal paper``) match
      only inside a table cell or on a line of their own: the Task 43 overview
      says "our published journal papers, conference papers, posters and videos
      are listed here" and is a task overview, not a publication list. Widening
      the value markers back out re-breaks ``iea-10``.
    * ``iea-11`` — publication lists inside linked PDFs are out of scope for
      v1 and the gap is **recorded** in :attr:`IeaWindAdapter.notices`, not
      silently skipped.
    * ``iea-12`` — a 404 or redirected task page is recorded and skipped;
      existing records are untouched. Only when *every* page fails does the
      source declare itself unreachable.
    * ``iea-18`` — a citation table on a record-bearing page is kept in
      :attr:`IeaWindAdapter.tables`, row by row, for the run report to reconcile
      against the catalogue (:mod:`harvest.tasktables`). It is read from the
      same text as the DOI sweep; nothing is fetched twice.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterable
from urllib.parse import urljoin, urlsplit

from harvest import config as _config
from harvest.adapters.base import Adapter, SourceUnreachable, payload_hash, register, stamp
from harvest.doi import DoiDropLog, extract_dois, normalise_doi, resolve_or_drop
from harvest import wordpress as _wordpress
from harvest.extract import (
    PROMPT_VERSION,
    RECORD_BEARING_PAGE_KINDS,
    cache_key,
    content_hash,
    document_type,
    drop_pending,
    extract as llm_extract,
    lookup_cache,
    main_text,
    pin_held,
    queue_pending,
    resolve_model,
)
from harvest.http import HarvestClient, build_client
from harvest.identity import alias_order, canonical_doi, identity_key, normalise_title
from harvest.licenses import map_license
from harvest.models import (
    Author,
    FieldProvenance,
    MappedObservation,
    RawObservation,
    SourceNamespace,
    normalise_dois,
)
from harvest.sanitize import sanitize_html
from harvest.tasktables import read_tables, same_work

__all__ = [
    "IeaWindAdapter",
    "PageClassification",
    "classify_page",
    "page_tasks",
    "map_datacite",
    "map_crossref",
]

log = logging.getLogger(__name__)

#: URL segments that mark a page as news or an announcement outright.
_NEWS_URL_RE = re.compile(
    r"/(news|newsletter|events?|webinars?|blog|press[-_]releases?|category|tag|author)(/|$)",
    re.IGNORECASE,
)

#: Slug shapes only a news post has: a sentence, in the URL, in the past tense.
_NEWS_SLUG_RE = re.compile(
    r"(^|/)[a-z0-9-]*"
    r"(has-published|now-available|out-now|joins?-the|kickoff|kick-off|is-new-|"
    r"-webinar|webinar-|-recording|announc|-award|save-the-date|call-for-|"
    r"registration-open|summary-report-has|newsletter)"
    r"[a-z0-9-]*/?$",
    re.IGNORECASE,
)

#: Link shapes worth following one level from a task page.
_PUBLICATION_LINK_RE = re.compile(
    r"(publication|publications|open-data|outputs?|reports?|deliverables|resources)",
    re.IGNORECASE,
)

#: A publication list announces itself with citation-table *headings*. These are
#: phrases nobody writes in running prose, so any occurrence is a signal.
_PUBLICATION_LIST_MARKERS = (
    "publication title",
    "publication type",
    "date of publication",
)

#: Citation-table *cell values*. Unlike the headings these do occur in prose —
#: the Task 43 overview says "Our published journal papers, conference papers,
#: posters and videos are listed here" and is emphatically not a publication
#: list (fixture ``iea-10``). So they only count inside a table cell or on a
#: line of their own, never mid-sentence.
_PUBLICATION_CELL_MARKERS = (
    "journal paper",
    "conference paper",
    "conference proceedings",
)

_TASK_MENTION_RE = re.compile(r"\btask[\s–—-]*(\d{1,3})\b", re.IGNORECASE)
_HREF_RE = re.compile(r"""href\s*=\s*["']([^"'#]+)["']""", re.IGNORECASE)
_PDF_LINK_RE = re.compile(r"""href\s*=\s*["']([^"'#]+\.pdf)["']""", re.IGNORECASE)

#: Link targets that are documents, not pages. Never followed (F7, iea-15): a
#: page that lists only these records them as a coverage gap (iea-11), and
#: fetching one only to discard it, or worse to parse it, helped nobody.
_DOCUMENT_SUFFIXES = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip")

#: Crossref title search: accept only a normalised-title identity match. A
#: near-match is flagged for a human, never accepted (fixture ``iea-07``).
TITLE_SEARCH_ENDPOINT = "https://api.crossref.org/works"


def _has_citation_table_markers(content: str) -> bool:
    """True when the text carries citation-table headings or type cells.

    The headings match anywhere. The cell values (``Journal paper``) match only
    where they *are* a cell — the whole of a pipe-delimited field, or the whole
    of a short standalone line — because they are also ordinary English.
    """
    lowered = (content or "").lower()
    if any(marker in lowered for marker in _PUBLICATION_LIST_MARKERS):
        return True
    for line in lowered.splitlines():
        cells = [cell.strip(" -*\t") for cell in line.split("|")] if "|" in line else [line.strip(" -*\t")]
        for cell in cells:
            if not cell or len(cell) > 60:
                continue
            for marker in _PUBLICATION_CELL_MARKERS:
                if cell == marker or cell == marker + "s" or cell.startswith(marker + ","):
                    return True
    return False


class PageClassification:
    """What a page is, how we decided, and how sure we are."""

    __slots__ = ("kind", "method", "confidence", "reason")

    def __init__(self, kind: str, method: str, confidence: float, reason: str = "") -> None:
        self.kind = kind
        self.method = method            # "pattern" | "llm" | "config"
        self.confidence = confidence
        self.reason = reason

    @property
    def record_bearing(self) -> bool:
        return self.kind in RECORD_BEARING_PAGE_KINDS

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<PageClassification {self.kind} via {self.method} ({self.confidence})>"


def classify_page(
    url: str,
    content: str,
    trusted: bool = False,
) -> PageClassification | None:
    """Deterministic classification. ``None`` means "ambiguous — ask the model".

    ``trusted`` marks a page reached from ``sources.yaml`` (a configured task
    page, or one link down from it). Order matters: the news signals are
    checked **before** the trusted shortcut, because a task microsite happily
    links its own announcements under the same path prefix, and a page that is
    reachable is not thereby a publication list.
    """
    path = urlsplit(url).path or "/"
    if _NEWS_URL_RE.search(path):
        return PageClassification("news", "pattern", 1.0, "news/event URL segment")
    if _NEWS_SLUG_RE.search(path):
        return PageClassification("news", "pattern", 0.9, "announcement-shaped slug")

    if _has_citation_table_markers(content):
        return PageClassification(
            "publication-list", "pattern", 1.0, "citation-table headings present"
        )
    if trusted and _PUBLICATION_LINK_RE.search(path):
        return PageClassification("publication-list", "config", 0.9, "configured publications page")
    if trusted:
        return PageClassification("task-overview", "config", 1.0, "configured task page")

    # A page with no citation-table markers, no news markers and no place in
    # sources.yaml is exactly the case ADR-0024 lets a model classify.
    return None


def page_tasks(configured_task: str | None, content: str) -> list[str]:
    """The task attribution for one page, through the renumbering aliases.

    Task numbers written in prose are canonicalised and kept **only when they
    resolve to the page's own task** — that is the whole of fixture ``iea-08``
    (a Task 59 page that says "Task 34 (WREN)"). Attributing a record to a
    different task because its number was mentioned in a sentence is how a
    catalogue's task facet becomes untrustworthy, so it is not done.
    """
    if not configured_task:
        return []
    canonical = _config.canonical_group(configured_task)
    tasks = {canonical}
    for number in _TASK_MENTION_RE.findall(content or ""):
        mention = _config.canonical_group(f"task-{number}")
        if mention == canonical:
            tasks.add(mention)
    return sorted(tasks)


# ---------------------------------------------------------------------------
# Resolver payload -> source namespace. Pure; used by map().
# ---------------------------------------------------------------------------


def _first(values: Any, key: str | None = None) -> Any:
    for value in values or []:
        if key is None:
            return value
        if isinstance(value, dict) and value.get(key):
            return value[key]
    return None


def map_datacite(payload: dict[str, Any]) -> dict[str, Any]:
    """The bits of a DataCite ``/dois/<doi>`` response the catalogue keeps."""
    attributes = ((payload or {}).get("data") or {}).get("attributes") or {}

    authors: list[Author] = []
    for creator in attributes.get("creators") or []:
        name = str(creator.get("name") or "").strip()
        if not name:
            continue
        orcid = None
        for identifier in creator.get("nameIdentifiers") or []:
            if str(identifier.get("nameIdentifierScheme", "")).upper() == "ORCID":
                orcid = str(identifier.get("nameIdentifier") or "").strip() or None
        affiliation = creator.get("affiliation")
        if isinstance(affiliation, list):
            affiliation = _first(affiliation, "name") or (
                affiliation[0] if affiliation and isinstance(affiliation[0], str) else None
            )
        authors.append(
            Author(
                name=name,
                given=creator.get("givenName") or None,
                family=creator.get("familyName") or None,
                orcid=orcid,
                affiliation=str(affiliation) if affiliation else None,
            )
        )

    abstract = None
    for description in attributes.get("descriptions") or []:
        if str(description.get("descriptionType", "")).lower() == "abstract":
            abstract = description.get("description")
            break

    issued = None
    for date in attributes.get("dates") or []:
        if str(date.get("dateType", "")).lower() in ("issued", "available", "created"):
            issued = str(date.get("date") or "").strip() or None
            if str(date.get("dateType", "")).lower() == "issued":
                break
    if not issued and attributes.get("publicationYear"):
        issued = str(attributes["publicationYear"])

    rights = _first(attributes.get("rightsList"), "rightsIdentifier") or _first(
        attributes.get("rightsList"), "rights"
    )
    kinds = {
        "dataset": "dataset",
        "software": "software",
        "text": "publication",
        "journalarticle": "publication",
        "conferencepaper": "publication",
        "report": "report",
        "model": "model",
        "preprint": "publication",
    }
    general = str((attributes.get("types") or {}).get("resourceTypeGeneral") or "").lower()
    container = attributes.get("container")
    container_title = None
    if isinstance(container, dict):
        container_title = str(container.get("title") or "").strip() or None

    related = []
    for item in attributes.get("relatedIdentifiers") or []:
        if not isinstance(item, dict):
            continue
        identifier = str(item.get("relatedIdentifier") or "").strip()
        if not identifier:
            continue
        related.append(
            {
                "relation": str(item.get("relationType") or ""),
                "identifier": identifier,
                "identifier_type": str(item.get("relatedIdentifierType") or ""),
            }
        )

    return {
        "title": str(_first(attributes.get("titles"), "title") or "").strip() or None,
        "notes": sanitize_html(abstract),
        "authors": authors,
        "publisher": str(attributes.get("publisher") or "").strip() or None,
        "published_date": issued,
        "version": str(attributes.get("version") or "").strip() or None,
        "license_raw": str(rights).strip() if rights else None,
        "resource_kind": kinds.get(general, "other" if general else None),
        "container": container_title,
        "keywords": [
            str(subject.get("subject")).strip()
            for subject in attributes.get("subjects") or []
            if isinstance(subject, dict) and subject.get("subject")
        ],
        "related_identifiers": related,
        "url": str(attributes.get("url") or "").strip() or None,
    }


def map_crossref(payload: dict[str, Any]) -> dict[str, Any]:
    """The bits of a Crossref ``/works/<doi>`` response the catalogue keeps."""
    message = (payload or {}).get("message") or {}

    authors: list[Author] = []
    for person in message.get("author") or []:
        family = str(person.get("family") or "").strip()
        given = str(person.get("given") or "").strip()
        name = str(person.get("name") or "").strip()
        display = name or (f"{family}, {given}".strip(", ") if family else given)
        if not display:
            continue
        orcid = str(person.get("ORCID") or "").strip() or None
        if orcid:
            orcid = orcid.rsplit("/", 1)[-1]
        affiliation = _first(person.get("affiliation"), "name")
        authors.append(
            Author(
                name=display,
                given=given or None,
                family=family or None,
                orcid=orcid,
                affiliation=str(affiliation) if affiliation else None,
            )
        )

    # cr-02: never fabricate a month. A year-only Crossref date stays year-only.
    parts = ((message.get("issued") or {}).get("date-parts") or [[]])[0] or []
    published_date = "-".join(f"{int(p):02d}" if index else str(int(p))
                              for index, p in enumerate(parts) if p is not None) or None

    kinds = {
        "journal-article": "publication",
        "proceedings-article": "publication",
        "posted-content": "publication",
        "book-chapter": "publication",
        "report": "report",
        "dataset": "dataset",
        "component": "other",
        "monograph": "report",
    }
    license_raw = None
    for entry in message.get("license") or []:
        if isinstance(entry, dict) and entry.get("URL"):
            license_raw = str(entry["URL"])
            if str(entry.get("content-version")) == "vor":
                break

    return {
        "title": str(_first(message.get("title")) or "").strip() or None,
        "notes": sanitize_html(message.get("abstract")),
        "authors": authors,
        "publisher": str(message.get("publisher") or "").strip() or None,
        "published_date": published_date,
        "version": None,
        "license_raw": license_raw,
        "resource_kind": kinds.get(str(message.get("type") or ""), "publication"),
        "container": str(_first(message.get("container-title")) or "").strip() or None,
        "keywords": [str(s).strip() for s in message.get("subject") or [] if str(s).strip()],
        "related_identifiers": [],
        "url": str(message.get("URL") or "").strip() or None,
    }


_MAPPERS = {"datacite": map_datacite, "crossref": map_crossref}


def _resolved_title(resolution: Any) -> str:
    """The title a DataCite or Crossref resolution gives, read straight from it."""
    resolution = resolution if isinstance(resolution, dict) else {}
    attributes = (resolution.get("data") or {}).get("attributes") or {}
    for title in attributes.get("titles") or []:
        if isinstance(title, dict) and title.get("title"):
            return str(title["title"])
    for title in (resolution.get("message") or {}).get("title") or []:
        if title:
            return str(title)
    return ""


#: Bumped when ``map()`` or ``harvest()`` starts recording something they did
#: not record before, and folded into the change token so the improvement
#: reaches records already harvested (ADR-0041). Without it a change here only
#: ever applies to records harvested after it ships.
#:
#: 2 — record the discovery route as ``discovered_via`` (ADR-0043).
#: 3 — key a cited Zenodo version DOI on its concept, one observation per
#:     record, the cited version DOIs as ``alias_dois`` (#52, ``iea-19``).
#: 4 — record IEA Wind's own listing type for a DOI, from a Task table's
#:     "Publication Type" cell or the iea-wind.org/publications section that
#:     lists it, as ``extra.iea_listing`` (#56, ``iea-20``).
MAPPING_VERSION = 4

@register
class IeaWindAdapter(Adapter):
    """The Tier-3 task-site adapter. Read the module docstring before editing."""

    source_name = "ieawind"
    tier = 3
    source_key_semantics = "normalised main-content hash (= the LLM cache key input)"

    def __init__(self, *args: Any, resolver: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        #: Every dropped DOI, for ``data/state/last-run.json -> dropped_dois`` (``iea-05``).
        self.drop_log = DoiDropLog()
        #: Coverage gaps and page failures, for the run report (``iea-11``, ``iea-12``).
        self.notices: list[dict] = []
        #: Each Task publication table read, ``{url, iea_task, rows}``, for the run
        #: report to reconcile against the catalogue (#41, ``iea-18``).
        self.tables: list[dict] = []
        self._resolver = resolver
        self._owned: list[Any] = []

    # -- plumbing ----------------------------------------------------------
    def _http(self) -> Any:
        if self.client is None:
            self.client = HarvestClient()
            self._owned.append(self.client)
        return self.client

    def _resolver_client(self) -> Any:
        """A plain client for the DOI registries — API calls, not crawling."""
        if self._resolver is None:
            self._resolver = build_client()
            self._owned.append(self._resolver)
        return self._resolver

    def close(self) -> None:
        for client in self._owned:
            try:
                client.close()
            except Exception:  # pragma: no cover - defensive
                log.debug("closing %r failed", client, exc_info=True)
        self._owned.clear()

    def _note(self, kind: str, url: str, detail: str, **rest: Any) -> None:
        notice = {"type": kind, "source": self.source_name, "url": url, "detail": detail}
        notice.update(rest)
        self.notices.append(notice)
        log.warning("%s: %s (%s)", kind, url, detail)

    # -- harvest -----------------------------------------------------------
    def harvest(self) -> Iterable[RawObservation]:
        """Crawl every configured task page and yield one record per DOI found.

        Nothing is yielded until every page has been read, because a DOI cited
        on two task pages must arrive as **one** observation carrying both
        (``iea-06``). The crawl never stops early, however many DOIs the first
        pages carry (``iea-16``): what a run may write is capped by
        ``run_adapter``, not what it may read.
        """
        pages = list(self.config.get("task_pages") or [])
        if not pages:
            raise SourceUnreachable("sources.yaml declares no ieawind task_pages")

        max_followed = int(self.config.get("max_followed_links_per_page", 2))
        follow = bool(self.config.get("follow_publication_links", True))

        # doi -> {agency, resolution, tasks: set, pages: [page ref]}
        found: dict[str, dict[str, Any]] = {}
        seen_urls: set[str] = set()
        reachable_pages = 0
        #: Every record-bearing page read, for the PDFs they link (#38).
        read_pages: list[dict[str, Any]] = []

        for entry in pages:
            url = str(entry.get("url") or "").strip()
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            read = self._read(url, entry.get("iea_task"), trusted=True)
            if read is None:
                continue
            reachable_pages += 1
            batch = [read] if read.get("record_bearing") else []
            if follow:
                for link in self._publication_links(read["html"], url)[:max_followed]:
                    if link in seen_urls:
                        continue
                    seen_urls.add(link)
                    # A discovered page is NOT trusted: it earns "publication
                    # list" from its own citation-table markers, or it goes to
                    # the model. This is the only path a model call is on.
                    sub = self._read(link, entry.get("iea_task"), trusted=False)
                    if sub is None:
                        continue
                    reachable_pages += 1
                    if sub.get("record_bearing"):
                        batch.append(sub)
            self._collect(batch, found)
            read_pages.extend(batch)

        published = self._wordpress(found, read_pages)

        if reachable_pages == 0 and not published:
            # iea-12: every configured page failed. The source is unreachable;
            # run_adapter records it and existing records are untouched.
            raise SourceUnreachable(
                f"none of the {len(pages)} configured iea-wind.org task pages could be read"
            )

        for record, gathered in self._one_per_record(found).items():
            hashes = sorted({page["content_hash"] for page in gathered["pages"]} - {""})
            # A Task table's type is in its page's hash already; the section of
            # the publications library a work is listed under is not (#56).
            library = [entry for entry in gathered.get("listings") or [] if "section" in entry]
            yield RawObservation(
                source_system=self.source_name,
                source_id=record,
                source_key=stamp(
                    payload_hash([hashes, library]) if library
                    else hashes[0] if len(hashes) == 1 else payload_hash(hashes),
                    MAPPING_VERSION,
                ),
                url=gathered["pages"][0]["url"],
                payload={
                    "doi": gathered["doi"],
                    "cited_dois": gathered["cited_dois"],
                    "agency": gathered["agency"],
                    "resolution": gathered["resolution"],
                    "iea_task": sorted(gathered["tasks"]),
                    "pages": gathered["pages"],
                    "identifier_source": gathered.get("identifier_source", "page-doi-sweep"),
                    **({"listings": gathered["listings"]} if gathered.get("listings") else {}),
                },
                # Every iea-wind.org page IS an IEA Wind attribution: the DOI was
                # found because IEA Wind published it on a Task page, or listed
                # it on iea-wind.org/publications (ADR-0043).
                discovered_via=sorted(
                    {f"task-page:{task}" for task in gathered["tasks"] if task}
                    | set(gathered.get("routes") or ())
                ) or ["task-page:iea-wind.org"],
            )

        for source_id, payload in sorted(published.items()):
            yield RawObservation(
                source_system=self.source_name,
                source_id=source_id,
                source_key=stamp(payload_hash(payload), MAPPING_VERSION),
                url=payload.get("landing") or payload.get("file"),
                payload=payload,
                discovered_via=list(payload["routes"]),
            )

    # -- one page ----------------------------------------------------------
    def _read(self, url: str, task: Any, trusted: bool) -> dict[str, Any] | None:
        """Fetch, reduce and classify one page.

        ``None`` means the page could not be read at all. A page that read fine
        but is not record-bearing comes back with ``record_bearing: False`` —
        it still counts as reachable, which is what keeps a task site made
        entirely of news posts from being reported as a dead source.
        """
        result = self._http().get(url)
        if not result.ok:
            # iea-12: a dead or redirected page is recorded, not fatal.
            self._note(
                "page_unreachable",
                url,
                result.error or f"HTTP {result.status_code}",
                iea_task=task,
            )
            if trusted:
                # A configured Task page is one of this source's routes, so the
                # source was read in part (#40). A link followed from one is
                # content the page points at, and stays a notice.
                self.unread.append(f"{url}: {result.error or f'HTTP {result.status_code}'}")
            return None

        document = document_type(result.text, result.headers)
        if document is not None:
            # F7 (iea-15): the Task 49 page links its report PDF, whose bytes
            # html.parser choked on, ending the whole source at that link on
            # every run from 26 October 2026. Document links are no longer
            # followed (_DOCUMENT_SUFFIXES); this catches a document served
            # without the suffix. It is a recorded gap (iea-11), never parsed,
            # never sent to the model and never queued.
            self._note(
                "coverage_gap_pdf_only" if document == "pdf" else "no_main_content",
                url,
                f"the link serves a {document}, not a page; documents are out of scope "
                "for v1 (fixture iea-11)",
                iea_task=task,
                **({"pdfs": [url]} if document == "pdf" else {}),
            )
            return None

        content = main_text(result.text)
        if not content:
            self._note("no_main_content", url, "trafilatura returned nothing", iea_task=task)
            return None

        page: dict[str, Any] = {
            "url": url,
            "iea_task": page_tasks(task if isinstance(task, str) else None, content),
            "content_hash": content_hash(content),
            "content": content,
            "html": result.text,
            "dois": [],
            "titles_without_doi": [],
            "record_bearing": False,
        }

        classification = classify_page(url, content, trusted=trusted)
        cached, _key = lookup_cache(content, PROMPT_VERSION, resolve_model(None), url=url)
        if pin_held(cached, content):
            # ADR-0038: the page moved beneath a human judgement. The pin
            # holds; the notice is what puts the decision back in front of a
            # human rather than reverting them silently.
            self._note(
                "pin_notice",
                url,
                "a pinned Tier-3 extraction is being served for a page whose content "
                "hash has changed; the pin holds until a human revisits it",
                iea_task=task,
                pin_source_key=cached.pin_source_key,
                content_hash=content_hash(content),
            )
        if classification is None:
            classification = self._classify_with_model(url, content)
        page["classification"] = classification

        if not classification.record_bearing:
            # iea-09: a news post or an event announcement never becomes a
            # record, however many DOIs it quotes. The sweep does not even run.
            self._note(
                "page_not_record_bearing",
                url,
                f"classified {classification.kind} via {classification.method}"
                f" ({classification.reason})",
                iea_task=task,
                confidence=classification.confidence,
            )
            return page

        page["record_bearing"] = True
        page["dois"] = extract_dois(content)
        rows = read_tables(content)
        page["rows"] = rows
        if rows:
            self.tables.append({"url": url, "iea_task": page["iea_task"], "rows": rows})
        if cached is not None:
            # iea-07: citations the extraction found with no DOI attached. Read
            # from the committed cache only — an unambiguous publication list
            # never spends a model call.
            try:
                undoid = [record for record in cached.page().records if not record.doi]
                page["titles_without_doi"] = [record.title for record in undoid]
                # #38: the kind Tier 3 read for a citation with no DOI, by its
                # title, for a PDF the page links that nothing else can type.
                page["llm_records"] = {
                    normalise_title(record.title): {
                        "resource_kind": record.resource_kind,
                        "model": cached.model,
                        "prompt_version": cached.prompt_version,
                        "confidence": record.confidence,
                    }
                    for record in undoid
                    if normalise_title(record.title)
                }
            except Exception as exc:  # a malformed cache entry costs nothing
                log.warning("cache entry for %s is not a valid extraction: %s", url, exc)
        if not page["dois"]:
            self._record_pdf_gap(url, result.text, task)
        return page

    def _classify_with_model(self, url: str, content: str) -> PageClassification:
        """Ambiguous page: ask the model, or queue it and treat it as not a list.

        ADR-0031: no model and no cache entry means ``None``, the page is
        queued, and the run carries on. Unclassified therefore means **no
        records**, which is the safe direction to fail in — a missing record is
        a gap, a wrong one is a defect.

        Always through ``llm_extract``, which consults the committed cache
        first and costs no call on a hit: it is the one place hits and misses
        are counted for the run report (iea-17). Serving the adapter's own
        cache lookup here instead left ``cache.hits`` at 0 on a run that
        answered every page from the cache.
        """
        result = llm_extract(content, context={"url": url, "dois": extract_dois(content)})
        if result is not None:
            try:
                result.page()
            except Exception as exc:
                # A committed cache entry whose fields do not validate is a
                # MISS, never a hard failure (scrape-06). The runbook tells a
                # curator to edit data/cache/<key>.json by hand; one typo there must
                # cost this page, not the whole source.
                log.warning("cache entry for %s is not a valid extraction: %s", url, exc)
                self._note(
                    "cache_entry_invalid",
                    url,
                    f"committed extraction cache entry could not be read ({exc}); "
                    "treated as a cache miss",
                )
                result = None
        if result is None:
            queue_pending(
                url,
                cache_key(content, PROMPT_VERSION, resolve_model(None)),
                "tier-3 page classification unavailable",
            )
            self._note("extraction_queued", url, "no cache entry and no model available")
            return PageClassification("other", "pattern", 0.0, "unclassified: queued")
        page = result.page()
        return PageClassification(
            page.page_kind,
            "llm",
            page.confidence,
            f"model {result.model} prompt {result.prompt_version}",
        )

    def _publication_links(self, html: str, base: str) -> list[str]:
        """Same-site links one level down that look like publication lists."""
        host = urlsplit(base).netloc
        links: list[str] = []
        for href in _HREF_RE.findall(html or ""):
            absolute = urljoin(base, href.strip())
            parts = urlsplit(absolute)
            if parts.scheme not in ("http", "https") or parts.netloc != host:
                continue
            if absolute.rstrip("/") == base.rstrip("/"):
                continue
            if not _PUBLICATION_LINK_RE.search(parts.path):
                continue
            if _NEWS_URL_RE.search(parts.path):
                continue
            if parts.path.lower().endswith(_DOCUMENT_SUFFIXES):
                continue  # F7: a document is a recorded gap, never read as a page
            if absolute not in links:
                links.append(absolute)
        return links

    def _record_pdf_gap(self, url: str, html: str, task: Any) -> None:
        """iea-11: a publication list that lives in a linked PDF is a recorded gap."""
        pdfs = [
            urljoin(url, href)
            for href in _PDF_LINK_RE.findall(html or "")
            if _PUBLICATION_LINK_RE.search(href) or "publi" in href.lower()
        ]
        if not pdfs:
            return
        self._note(
            "coverage_gap_pdf_only",
            url,
            "publication list appears to live in linked PDFs; PDF parsing is out of "
            "scope for v1 (fixture iea-11)",
            iea_task=task,
            pdfs=sorted(set(pdfs))[:10],
        )

    # -- DOIs -> records ---------------------------------------------------
    def _collect(
        self,
        pages: list[dict[str, Any]],
        found: dict[str, dict[str, Any]],
    ) -> None:
        """Resolve each page's DOIs and fold them into ``found``."""
        client = self._resolver_client()
        for page in pages:
            # A DOI may sit on two rows, one of them another work's (iea-18).
            typed: dict[str, list[dict[str, str]]] = {}
            for row in page.get("rows") or []:
                if row.get("doi") and row.get("type"):
                    typed.setdefault(normalise_doi(row["doi"]), []).append(row)
            for doi in page["dois"]:
                normalised = normalise_doi(doi)
                if not normalised:
                    continue
                if normalised in found:
                    # iea-06: the same DOI on a second task page adds its task,
                    # it does not replace the first.
                    found[normalised]["tasks"].update(page["iea_task"])
                    known = {ref["url"] for ref in found[normalised]["pages"]}
                    if page["url"] not in known:
                        found[normalised]["pages"].append(self._page_ref(page))
                    self._listed(found[normalised], typed.get(normalised), page["url"])
                    continue
                # iea-05: resolve or drop. Never a record from an unresolved DOI.
                resolution = resolve_or_drop(
                    normalised, client, self.drop_log, context=page["url"]
                )
                if resolution is None:
                    continue
                found[normalised] = {
                    "agency": resolution.agency,
                    "resolution": resolution.payload,
                    "tasks": set(page["iea_task"]),
                    "pages": [self._page_ref(page)],
                }
                self._listed(found[normalised], typed.get(normalised), page["url"])
            self._title_search(page, found)

    @staticmethod
    def _listed(gathered: dict[str, Any], rows: list[dict[str, str]] | None, url: str) -> None:
        """A Task table's "Publication Type" for the DOI, when the row is that work (#56).

        A table row's DOI is not trusted against its title (``iea-18``): six of
        Task 43's 32 DOIs belonged to other works. A row's type goes to the
        DOI's record only when the row's title names the work the DOI resolved
        to, so another work's type never reaches it.
        """
        title = _resolved_title(gathered.get("resolution"))
        for row in rows or []:
            if not title or not same_work(row.get("title") or "", title):
                continue
            listing = {"type": row["type"], "listing": url}
            listings = gathered.setdefault("listings", [])
            if listing not in listings:
                listings.append(listing)
            return

    # -- iea-wind.org/publications (#38) ------------------------------------
    def _wordpress(
        self, found: dict[str, dict[str, Any]], pages: list[dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        """IEA Wind's own publications, through the WordPress JSON API.

        Returns the records with no DOI, ``{source_id: payload}``, and folds
        what the library says about a DOI into ``found``: its section as IEA
        Wind's listing type (#56), its Task tags and its route. See
        :mod:`harvest.wordpress`.
        """
        options = self.config.get("wordpress") or {}
        api = str(options.get("api") or "").strip()
        if not api:
            return {}
        library, why = _wordpress.read_library(
            lambda url: self._http().get(url, conditional=False), api
        )
        if library is None:
            self._note("source_read_in_part", api, f"the publications library: {why}")
            self.unread.append(f"{api}: {why}")
            return {}

        records, cited = _wordpress.publications(
            library,
            pages,
            str(options.get("listing_url") or "https://iea-wind.org/publications/"),
            known=_wordpress.known_in(self.events_dir, self.source_name),
            note=self._note,
        )

        client = self._resolver_client()
        for doi, listed in cited.items():
            normalised = normalise_doi(doi)
            if not normalised:
                continue
            if normalised not in found:
                resolution = resolve_or_drop(
                    normalised, client, self.drop_log,
                    context=(listed["pages"] or [api])[0],
                )
                if resolution is None:
                    for record in records.values():
                        if record.get("doi") == doi:
                            record["doi"] = None  # never an identifier that does not resolve
                    continue
                found[normalised] = {
                    "agency": resolution.agency,
                    "resolution": resolution.payload,
                    "tasks": set(),
                    "pages": [],
                    "identifier_source": "publications-library",
                }
            gathered = found[normalised]
            gathered["tasks"].update(listed["tasks"])
            gathered.setdefault("routes", set()).update(listed["routes"])
            # The library's section first: IEA Wind's own word for the work.
            earlier = gathered.get("listings") or []
            gathered["listings"] = [
                *[entry for entry in listed["listings"] if entry not in earlier], *earlier
            ]
            known = {ref["url"] for ref in gathered["pages"]}
            gathered["pages"].extend(
                {
                    "url": url,
                    "iea_task": sorted(listed["tasks"]),
                    "content_hash": "",
                    "classified_as": "publication-list",
                    "classification_method": "api",
                    "classification_evidence": "the iea-wind.org/publications library",
                }
                for url in listed["pages"]
                if url not in known
            )

        # #37: a page this route now reads is no longer waiting for the model.
        dropped = drop_pending(library.urls)
        if dropped:
            self._note(
                "extraction_dequeued", api,
                f"{len(dropped)} queued page(s) the publications library now reads",
                urls=dropped,
            )
        return records

    @staticmethod
    def _one_per_record(found: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Fold the DOIs cited for one record into one entry (#52, ``iea-19``).

        A page may cite a Zenodo concept DOI, another one of its versions, and
        another page a third: each resolves to the same record, and two
        observations from one source in one run would take turns as its block.
        The entry is described by the record's own DOI when it was cited, and
        otherwise by the newest version cited.
        """
        groups: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for cited, gathered in found.items():
            record = canonical_doi(cited, gathered["resolution"]).doi or cited
            groups.setdefault(record, []).append((cited, gathered))

        records: dict[str, dict[str, Any]] = {}
        for record, group in groups.items():
            described, first = max(group, key=lambda pair: (pair[0] == record,
                                                           alias_order(pair[0])))
            pages: list[dict[str, Any]] = []
            for _cited, gathered in group:
                known = {ref["url"] for ref in pages}
                pages.extend(ref for ref in gathered["pages"] if ref["url"] not in known)
            how = {gathered.get("identifier_source", "page-doi-sweep") for _, gathered in group}
            records[record] = {
                "doi": described,
                "cited_dois": sorted((cited for cited, _ in group), key=alias_order),
                "agency": first["agency"],
                "resolution": first["resolution"],
                "tasks": set().union(*(gathered["tasks"] for _, gathered in group)),
                "pages": pages,
                "identifier_source": "page-doi-sweep" if "page-doi-sweep" in how else min(how),
                "listings": [],
                "routes": set().union(*(gathered.get("routes") or set() for _, gathered in group)),
            }
            # Each listing once, in the order read: the library before a table.
            for _, gathered in group:
                for listing in gathered.get("listings") or []:
                    if listing not in records[record]["listings"]:
                        records[record]["listings"].append(listing)
        return records

    @staticmethod
    def _page_ref(page: dict[str, Any]) -> dict[str, Any]:
        """What the record remembers about the page it was found on.

        ``classification_evidence`` is here because of scrape-09: on an
        ambiguous page the *model* decides whether the DOI sweep runs at all,
        so a record can exist solely because an LLM said "publication list" —
        and nothing on the record said so. Every field on an ``ieawind`` record
        comes from a DOI registry and is honestly ``api``/``pattern``, so there
        is no field to hang an ``llm`` provenance on; what is machine-inferred
        is the record's *existence*. That is recorded here, and surfaced as
        ``source.extra.page_classification`` on the record, so an
        LLM-influenced record is auditable (ADR-0028).
        """
        classification = page["classification"]
        return {
            "url": page["url"],
            "iea_task": page["iea_task"],
            "content_hash": page["content_hash"],
            "classified_as": classification.kind,
            "classification_method": classification.method,
            "classification_evidence": classification.reason,
        }

    def _title_search(
        self,
        page: dict[str, Any],
        found: dict[str, dict[str, Any]],
    ) -> None:
        """iea-07: a citation with a title but no DOI, looked up in Crossref.

        Accepted **only** on a normalised-title identity match. Anything else
        is flagged in the run report for a human, never guessed into a record.
        The DOI Crossref returns is then put through ``resolve_or_drop`` like
        any other, because a search result is not a resolution.
        """
        candidates = page.get("titles_without_doi") or []
        client = self._resolver_client()
        for title in candidates:
            try:
                response = client.get(
                    TITLE_SEARCH_ENDPOINT,
                    params={"query.bibliographic": title, "rows": 3, "mailto": "tom@octue.com"},
                    timeout=20.0,
                )
                status = getattr(response, "status_code", None)
                if status != 200:
                    # x-27: a refusal has no JSON body. Reading one anyway hid
                    # 72 refusals on 2026-12-14 behind "JSONDecodeError".
                    self._note(
                        "title_search_failed",
                        page["url"],
                        f"Crossref answered HTTP {status}"
                        + (" (rate limited, after retries)" if status == 429 else ""),
                        title=title,
                    )
                    continue
                items = (response.json().get("message") or {}).get("items") or []
            except Exception as exc:
                self._note("title_search_failed", page["url"], f"{type(exc).__name__}: {exc}")
                continue
            wanted = normalise_title(title)
            match = next(
                (
                    item
                    for item in items
                    if normalise_title(str((item.get("title") or [""])[0])) == wanted
                ),
                None,
            )
            if match is None:
                self._note(
                    "unresolved_citation",
                    page["url"],
                    "no high-confidence Crossref match for a citation with no DOI "
                    "(fixture iea-07); flagged rather than guessed",
                    title=title,
                )
                continue
            normalised = normalise_doi(match.get("DOI"))
            if not normalised or normalised in found:
                continue
            resolution = resolve_or_drop(normalised, client, self.drop_log, context=page["url"])
            if resolution is None:
                continue
            found[normalised] = {
                "agency": resolution.agency,
                "resolution": resolution.payload,
                "tasks": set(page["iea_task"]),
                "pages": [self._page_ref(page)],
                "identifier_source": "crossref-title-search",
            }

    # -- map ---------------------------------------------------------------
    def map(self, raw: RawObservation) -> MappedObservation:
        """Build the record from the **resolver payload**, never from the page.

        Pure: no network, no clock, no filesystem. Everything it needs was put
        on ``raw.payload`` by :meth:`harvest`.
        """
        payload = raw.payload
        if payload.get("wordpress"):
            return _wordpress.map_publication(raw, self.source_name)
        described = normalise_doi(payload.get("doi")) or str(payload.get("doi") or "")
        agency = str(payload.get("agency") or "")
        mapper = _MAPPERS.get(agency)
        if mapper is None:
            raise ValueError(f"ieawind: unknown resolver agency {agency!r} for {described}")
        fields = mapper(payload.get("resolution") or {})
        # #52: the record is the concept the resolved record names, and every
        # other DOI cited for it, or declared by it, is one of its aliases.
        canonical = canonical_doi(described, payload.get("resolution"))
        doi = canonical.doi or described
        aliases = sorted(
            {*canonical.aliases, *normalise_dois(payload.get("cited_dois") or [])} - {doi},
            key=alias_order,
        )

        pages = list(payload.get("pages") or [])
        page_urls = [str(page.get("url")) for page in pages if page.get("url")]
        landing = fields.get("url") or f"https://doi.org/{doi}"
        source_urls = [landing, *[u for u in page_urls if u != landing]]

        license_id, _mapped = map_license(fields.get("license_raw"))
        tasks = sorted({_config.canonical_group(t) for t in payload.get("iea_task") or [] if t})

        provenance = {
            "doi": FieldProvenance(extraction_method="pattern", source_system=self.source_name),
            "title": FieldProvenance(extraction_method="api"),
            "authors": FieldProvenance(extraction_method="api"),
            "notes": FieldProvenance(extraction_method="api"),
            "published_date": FieldProvenance(extraction_method="api"),
            "publisher": FieldProvenance(extraction_method="api"),
            "resource_kind": FieldProvenance(extraction_method="api"),
            "license_id": FieldProvenance(extraction_method="pattern"),
            "iea_task": FieldProvenance(
                extraction_method="pattern", source_system=self.source_name
            ),
        }

        return MappedObservation(
            identity_key=identity_key(doi=doi),
            source_system=self.source_name,
            source_id=doi,
            source_key=raw.source_key,
            fetched_at=raw.fetched_at,
            source=SourceNamespace(
                title=fields.get("title"),
                notes=fields.get("notes") or None,
                doi=doi,
                url=landing,
                source_urls=source_urls,
                authors=fields.get("authors") or [],
                publisher=fields.get("publisher"),
                published_date=fields.get("published_date"),
                version=fields.get("version"),
                license_raw=fields.get("license_raw"),
                license_id=license_id,
                resource_kind=fields.get("resource_kind"),
                container=fields.get("container"),
                keywords=fields.get("keywords") or [],
                related_identifiers=fields.get("related_identifiers") or [],
                alias_dois=aliases or None,
                iea_task=tasks,
                resources=[{"name": "DOI", "url": landing, "description": "Resolved landing page"}]
                if landing
                else [],
                extra={
                    "resolved_by": agency,
                    "cited_on": page_urls,
                    "identifier_source": payload.get("identifier_source", "page-doi-sweep"),
                    # scrape-09: how each contributing page was classified, and
                    # whether a model was in that loop. Every *field* below is
                    # api or pattern from a DOI registry; what an LLM may have
                    # decided is that this record should exist at all, and a
                    # catalogue that badges machine inference has to say so.
                    "page_classification": [
                        {
                            "url": page.get("url"),
                            "classified_as": page.get("classified_as"),
                            "method": page.get("classification_method"),
                            "evidence": page.get("classification_evidence"),
                        }
                        for page in pages
                    ],
                    "llm_influenced": any(
                        page.get("classification_method") == "llm" for page in pages
                    ),
                    # #56: what IEA Wind calls the work where it lists it — a
                    # Task table's "Publication Type", or the section of
                    # iea-wind.org/publications. The type is derived from it at
                    # materialise time (ADR-0040 as amended).
                    **({"iea_listing": [
                        {"type": entry.get("type"), "listing": entry.get("listing")}
                        for entry in payload.get("listings") or []
                    ]} if payload.get("listings") else {}),
                },
            ),
            provenance=provenance,
        )
