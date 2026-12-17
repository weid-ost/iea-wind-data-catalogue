"""arXiv adapter: the repository that holds arXiv works, asked whether it serves their files (#65).

Source
    arXiv's API, ``https://export.arxiv.org/api/query?id_list=<id>,<id>,...``,
    which answers in Atom. arXiv has no route of its own here: it only
    **describes** (``harvest/describe.py``, #53). DataCite registers the
    ``10.48550/arXiv.<id>`` DOIs and finds them; its record of one names the
    licence and the landing page, and never a file. arXiv's own record of the
    work lists its files, so arXiv is asked about each arXiv DOI the catalogue
    holds, the way Zenodo is asked about each Zenodo DOI.

    Many ids go in one request (:data:`BATCH`), and ``sources.yaml -> hosts``
    paces the host at one request every 3 seconds, as arXiv's API terms ask.
    The Atom is read with the standard library's XML parser: no dependency.

    ``export.arxiv.org/robots.txt`` disallows every path. That file is for
    crawlers of the site; the host exists to serve the API, which arXiv
    documents for exactly this use, and ``arxiv.org/api`` redirects to it. So
    ``sources.yaml`` opts this source out of robots, as it does Zenodo's API,
    and the run identifies itself and keeps to arXiv's pace.

What it states
    Whether arXiv serves the work's full text: the entry's PDF link
    (``title="pdf"`` or ``type="application/pdf"``) becomes the record's one
    resource, ``Full text at arXiv``. A paper whose current version is
    withdrawn serves no full text of it: arXiv's convention puts "This paper
    has been withdrawn" in the version's comment, and its PDF link is not
    kept. A paper with no files states nothing about access (fixture
    ``arx-02``). The adapter states no ``access_status``: the rule that a
    repository serving the work's files states it open is applied when the
    record is materialised (``harvest/access.py``, ADR-0041 §3 as amended by
    #65), from the resource kept here.

    Beside it: title, abstract, authors, first-version date, the current
    version, and in ``source.extra`` the arXiv id with its version, the
    categories, the comment, the journal reference and the journal DOI the
    authors gave. DataCite outranks arXiv in ``sources.yaml``, so where both
    state a field DataCite's value is shown.

Identity
    The arXiv DOI, ``10.48550/arxiv.<id>``, normalised, so the description lands
    on the record DataCite's DOI keys. The id comes from the entry's own
    ``<id>`` (``http://arxiv.org/abs/<id>v<n>``), without its version.

Source key (ADR-0026)
    ``<id>v<n>|<updated>``: a new version, or arXiv revising the current one,
    writes an event, and nothing else does. Folded with :data:`MAPPING_VERSION`.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ElementTree
from typing import Any, Iterable
from urllib.parse import urlencode

from harvest.adapters.base import Adapter, register, stamp
from harvest.doi import normalise_doi
from harvest.http import HarvestClient
from harvest.identity import identity_key
from harvest.models import Author, FieldProvenance, MappedObservation, RawObservation, SourceNamespace
from harvest.sanitize import sanitize_html

__all__ = ["ArxivAdapter", "ARXIV_DOI", "API", "BATCH", "entries", "full_text"]

log = logging.getLogger(__name__)

#: Bump when ``map()`` starts recording something new (ADR-0041 §1).
#: 1 — first version (#65).
MAPPING_VERSION = 1

API = "https://export.arxiv.org/api/query"

#: How many ids one request asks about. arXiv answers up to 2,000 results a
#: request; a short list keeps each answer small and each URL readable.
BATCH = 50

#: An arXiv DOI. The suffix is the arXiv id: ``2006.07598``, or an old-style
#: ``hep-th/9901001``.
ARXIV_DOI = re.compile(r"^10\.48550/arxiv\.(.+)$", re.IGNORECASE)

_ATOM = "{http://www.w3.org/2005/Atom}"
_ARXIV = "{http://arxiv.org/schemas/atom}"

#: ``http://arxiv.org/abs/<id>v<n>``: the id and its version.
_ENTRY_ID = re.compile(r"^https?://arxiv\.org/abs/(?P<id>.+?)(?:v(?P<version>\d+))?$")

#: arXiv's withdrawal convention: the withdrawn version's comment says so.
_WITHDRAWN = re.compile(r"\bwithdrawn\b", re.IGNORECASE)

#: The full-text formats arXiv links, by the link's ``title`` or ``type``.
_FULL_TEXT = {"pdf": "PDF", "application/pdf": "PDF"}


def _text(element: ElementTree.Element | None) -> str | None:
    return element.text if element is not None and element.text else None


def _collapse(text: Any) -> str | None:
    collapsed = " ".join(str(text or "").split())
    return collapsed or None


def entry_payload(entry: ElementTree.Element) -> dict[str, Any]:
    """One Atom ``<entry>`` as a dict, every value as arXiv wrote it."""
    payload: dict[str, Any] = {
        "id": _text(entry.find(f"{_ATOM}id")),
        "updated": _text(entry.find(f"{_ATOM}updated")),
        "published": _text(entry.find(f"{_ATOM}published")),
        "title": _text(entry.find(f"{_ATOM}title")),
        "summary": _text(entry.find(f"{_ATOM}summary")),
        "authors": [
            {
                "name": _text(author.find(f"{_ATOM}name")),
                "affiliations": [
                    text for text in (_text(a) for a in author.findall(f"{_ARXIV}affiliation"))
                    if text
                ],
            }
            for author in entry.findall(f"{_ATOM}author")
        ],
        "links": [dict(sorted(link.attrib.items())) for link in entry.findall(f"{_ATOM}link")],
        "comment": _text(entry.find(f"{_ARXIV}comment")),
        "journal_ref": _text(entry.find(f"{_ARXIV}journal_ref")),
        "doi": _text(entry.find(f"{_ARXIV}doi")),
        "primary_category": next(
            (c.get("term") for c in entry.findall(f"{_ARXIV}primary_category")), None
        ),
        "categories": [c.get("term") for c in entry.findall(f"{_ATOM}category") if c.get("term")],
    }
    return {key: value for key, value in payload.items() if value not in (None, [])}


def entries(atom: str) -> list[dict[str, Any]]:
    """Every ``<entry>`` of an arXiv API answer. Raises ``ValueError`` on a body that is not Atom."""
    try:
        root = ElementTree.fromstring(atom)
    except ElementTree.ParseError as exc:
        raise ValueError(f"not Atom: {exc}") from exc
    if root.tag != f"{_ATOM}feed":
        raise ValueError(f"not an Atom feed: <{root.tag}>")
    return [entry_payload(entry) for entry in root.findall(f"{_ATOM}entry")]


def _entry_id(payload: dict[str, Any]) -> tuple[str, str | None] | None:
    """``(id, version)`` from the entry's ``<id>``, or ``None`` for an error entry."""
    match = _ENTRY_ID.match(str(payload.get("id") or "").strip())
    return (match["id"], match["version"]) if match else None


def withdrawn(payload: dict[str, Any]) -> bool:
    """Is the current version withdrawn? arXiv's comment on it says so."""
    return bool(_WITHDRAWN.search(str(payload.get("comment") or "")))


def full_text(payload: dict[str, Any]) -> list[dict[str, str]]:
    """The full text arXiv serves, as resources: none for a withdrawn version."""
    if withdrawn(payload):
        return []
    resources: list[dict[str, str]] = []
    for link in payload.get("links") or []:
        if not isinstance(link, dict) or not link.get("href"):
            continue
        file_format = _FULL_TEXT.get(str(link.get("title") or "").lower()) or _FULL_TEXT.get(
            str(link.get("type") or "").lower()
        )
        if not file_format:
            continue
        url = re.sub(r"^http://arxiv\.org/", "https://arxiv.org/", str(link["href"]))
        if not any(resource["url"] == url for resource in resources):
            resources.append({"url": url, "name": "Full text at arXiv", "format": file_format})
    return resources


@register
class ArxivAdapter(Adapter):
    """arXiv's API, tier 1. It only describes: see the module docstring."""

    source_name = "arxiv"
    tier = 1
    source_key_semantics = "the entry's <id> (with its version) and <updated>"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._client: HarvestClient | None = None

    @staticmethod
    def describes(doi: str, described_by: frozenset[str]) -> bool:
        """arXiv describes every arXiv DOI the catalogue holds: it holds the work."""
        return bool(ARXIV_DOI.match(doi))

    def _api(self) -> str:
        return str(self.config.get("api") or API)

    def _url(self, dois: list[str]) -> str:
        ids = [ARXIV_DOI.match(doi).group(1) for doi in dois]
        return f"{self._api()}?{urlencode({'id_list': ','.join(ids), 'max_results': len(ids)})}"

    def _ensure_client(self) -> HarvestClient:
        if self.client is not None:
            return self.client
        if self._client is None:
            self._client = HarvestClient(
                respect_robots=self.config.get("respect_robots", True) is not False,
                min_interval=float(self.config.get("min_request_interval_seconds", 3.0)),
            )
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def harvest(self) -> Iterable[RawObservation]:
        """arXiv has no routes of its own: it only describes, in the describe
        stage (#65, ADR-0044). The fetch stage reads nothing from it."""
        return iter(())

    # -- the describe stage (#65, ADR-0044) ----------------------------------
    @property
    def describe_batch(self) -> int:
        """DOIs per request: arXiv's API takes a list of ids (:data:`BATCH`)."""
        return int(self.config.get("batch") or BATCH)

    def describe_url(self, dois: list[str]) -> str:
        return self._url(dois)

    def describe_observe(self, dois: list[str], url: str) -> list[RawObservation]:
        """arXiv's entries for ``dois``. A request that fails is noted in
        :attr:`unread`, and its DOIs are asked again next run."""
        return self._observe(dois, url)

    def _observe(self, dois: list[str], url: str) -> list[RawObservation]:
        where = f"describe: arXiv's record of {len(dois)} DOI(s) from {dois[0]}"
        result = self._ensure_client().get(url)
        if not result.ok:
            self.unread.append(f"{where}: {result.error or f'HTTP {result.status_code}'}")
            return []
        try:
            found = entries(result.text or "")
        except ValueError as exc:
            self.unread.append(f"{where}: unexpected response: {exc}")
            return []
        asked = {ARXIV_DOI.match(doi).group(1).lower(): doi for doi in dois}
        observations: list[RawObservation] = []
        for payload in found:
            parsed = _entry_id(payload)
            if parsed is None:
                # arXiv answers a malformed id with an entry whose <id> names the error.
                self.unread.append(f"{where}: {_collapse(payload.get('summary')) or payload.get('id')}")
                continue
            doi = asked.get(parsed[0].lower())
            if doi is None:
                continue
            observations.append(RawObservation(
                source_system=self.source_name,
                source_id=doi,
                source_key=self.source_key_for(payload),
                url=f"https://arxiv.org/abs/{parsed[0]}",
                payload=payload,  # the entry, every value as arXiv wrote it
            ))
        return observations

    @staticmethod
    def source_key_for(payload: dict[str, Any]) -> str:
        parsed = _entry_id(payload)
        version = f"{parsed[0]}v{parsed[1]}" if parsed and parsed[1] else str(payload.get("id"))
        return stamp(f"{version}|{payload.get('updated') or ''}", MAPPING_VERSION)

    def map(self, raw: RawObservation) -> MappedObservation:
        """Interpret one entry. Pure: no network, no clock, no filesystem."""
        payload = raw.payload
        parsed = _entry_id(payload)
        arxiv_id, version = parsed if parsed else (None, None)
        doi = normalise_doi(f"10.48550/arXiv.{arxiv_id}") if arxiv_id else normalise_doi(raw.source_id)
        landing = f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else raw.url

        authors = []
        for entry in payload.get("authors") or []:
            name = _collapse((entry or {}).get("name"))
            if name:
                affiliations = (entry or {}).get("affiliations") or []
                authors.append(Author(name=name, affiliation=_collapse(affiliations[0]) if affiliations else None))

        extra: dict[str, Any] = {}
        for key, target in (
            ("id", "arxiv_entry_id"),
            ("updated", "arxiv_updated"),
            ("comment", "arxiv_comment"),
            ("journal_ref", "arxiv_journal_ref"),
            ("doi", "arxiv_journal_doi"),
            ("primary_category", "arxiv_primary_category"),
            ("categories", "arxiv_categories"),
        ):
            if payload.get(key):
                extra[target] = payload[key]
        if withdrawn(payload):
            extra["arxiv_withdrawn"] = True

        published = str(payload.get("published") or "")[:10] or None
        source = SourceNamespace(
            title=_collapse(payload.get("title")),
            notes=sanitize_html(_collapse(payload.get("summary"))) or None,
            doi=doi,
            url=landing,
            source_urls=[landing] if landing else [],
            authors=authors,
            publisher="arXiv",
            published_date=published,
            version=version,
            resource_kind="publication",
            resources=full_text(payload),
            extra=extra,
        )
        provenance = {
            field: FieldProvenance(extraction_method="api")
            for field in ("title", "notes", "doi", "authors", "published_date", "version", "resources")
            if getattr(source, field)
        }
        return MappedObservation(
            identity_key=identity_key(doi=doi, source_system=self.source_name, source_id=raw.source_id),
            source_system=self.source_name,
            source_id=raw.source_id,
            source_key=raw.source_key,
            source=source,
            provenance=provenance,
            fetched_at=raw.fetched_at,
        )
