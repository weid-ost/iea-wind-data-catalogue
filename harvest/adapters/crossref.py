"""Crossref adapter — **owner: Track C (crossref)**. Tier 1, deterministic.

Source
    ``https://api.crossref.org/works``, the REST listing route, with ``mailto``
    in the query so we land in Crossref's `polite pool
    <https://api.crossref.org/swagger-ui/index.html>`_. The project User-Agent
    already carries the same address.

    The queries themselves live in ``sources.yaml`` under ``crossref.queries``
    (see :meth:`CrossrefAdapter._query_urls`). Today there is one:
    ``query.title=IEA Wind Task``, the works whose title names IEA Wind.

    Crossref has no phrase search: ``query.title`` **ranks** every work it
    holds by relevance (477,625 for "IEA Wind Task" on 2026-12-15) rather than
    filtering them, so a query has no last page to read to. It is read down
    the ranking until a page holds no title naming the query's phrase
    (``title_names``, :data:`DEFAULT_TITLE_NAMES`), and only works whose title
    names it are kept, so the route is an attribution because of what the
    title says (#28; fixture ``x-32``). The *Wind Energy Science* query
    (``filter=issn:2366-7451`` + ``query.bibliographic=IEA Wind``) was retired
    on the same day: the filter returned the whole journal, ranked.

    ``sort=deposited`` is deliberately **not** used: it ranks the whole corpus
    by deposit time and returns unrelated chemistry. Relevance ranking,
    verified live, puts the IEA Wind Task literature at the top.

    Every request carries ``select=...`` (see :data:`SELECT_FIELDS`), an
    ordinary API parameter that keeps every field this adapter maps and drops
    the rest. What comes back is still verbatim what the API said for that
    request. ``reference`` is now among the requested fields: it is bulky, but
    it is the only place a "this work cites that work" edge is stated, and the
    catalogue's scope rule needs those edges (ADR-0043). ``map()`` keeps the
    reference DOIs and discards everything else in each entry.

Source key (ADR-0026)
    ``deposited.date-time`` — **not** ``indexed``. ``indexed`` is Crossref's
    own re-indexing timestamp; it moves without any change to the metadata and
    would make every weekly run an append-always run. ``deposited`` moves when
    the publisher deposits metadata, which is exactly the event worth an event.
    See :func:`source_key_for`, and ``test_crossref.py::TestSourceKey``.

Identity
    The work's own DOI, normalised by :func:`harvest.identity.identity_key`,
    whatever route reached it. ``map()`` keys a preprint on its own DOI too:
    which record a preprint a query listed stands for is decided once, in
    :meth:`CrossrefAdapter.harvest` — see cr-04 below.

Fixtures owned
    ``cr-01`` .. ``cr-07`` in ``data/fixtures/crossref/``, plus the ``b`` variants
    that pin down a second real shape of the same behaviour.

The seven behaviours, and how they are implemented
    * **cr-01** — a journal article is ``resource_kind: publication``.
      :data:`RESOURCE_KINDS_BY_TYPE` maps Crossref's ``type`` vocabulary;
      anything unknown falls back to ``publication``, because Crossref is a
      publication registry.
    * **cr-02** — ``date-parts`` may be ``[[2023]]`` or ``[[2016, 9]]``.
      :func:`_date_from_parts` emits ``2023`` and ``2016-09``; it **never**
      fabricates a month or a day.
    * **cr-03** — the container is ``container-title`` (the series, for a
      conference series such as *Journal of Physics: Conference Series*),
      falling back to ``event.name`` for a true ``proceedings-article``.
      ``volume``/``issue``/``page``/``article-number`` are retained in
      ``source.extra`` — the record format has no first-class field for them.
    * **cr-04** — a ``posted-content`` preprint carrying
      ``relation.is-preprint-of`` that a query lists is evidence for its
      **published** version, and is not listed separately. :meth:`harvest`
      gives its routes to the published version and files the published
      version's **own** Crossref record: the one a query listed too, or else
      the one Crossref serves for that DOI, fetched once (the request the
      describe step would make, which then has nothing left to ask). The
      preprint's own payload is never filed under the published DOI: filed
      there, it took turns with the article's own payload, and every run wrote
      events with nothing changed upstream. The published DOI is a third-party
      assertion, and it becomes an identity only through Crossref's own record
      of it; when Crossref has none, the preprint is filed under its own DOI,
      its published version an ``IsPreprintOf`` relation (``related_identifiers``)
      that dedupe's preprint pair reads, as for a preprint the describe step
      asks about. The published record links its preprints by its own
      ``has-preprint`` relation.
    * **cr-05** — titles carry JATS markup (``<i>``, ``<b>``), entities
      (``&amp;``) and deposit whitespace. ``source.title`` is plain text with
      entities decoded once and whitespace collapsed, so it is correct in
      JSON-LD, in ``<title>`` and in a search index; the sanitised marked-up
      form is kept in ``source.extra.crossref_title_html`` for a renderer that
      wants the italics, and the byte-verbatim deposit in
      ``source.extra.crossref_title_raw``. Nothing is stripped blindly and
      nothing is lost.
    * **cr-06** — an author may be an organisation (``{"name": ...}``, no
      ``given``/``family``) or have no ``given``.
      :class:`harvest.models.Author` needs only ``name``; :func:`_authors`
      builds one from whatever is present and tolerates ``author`` being
      absent entirely (fixture ``cr-02`` has no authors at all).
    * **cr-07** — ``update-to``/``updated-by`` of type ``retraction`` set
      ``source.withdrawn = True`` (ADR-0027 keeps the record and the URL; the
      site renders the banner from ``extras.lifecycle_state``), record the
      relation in ``related_identifiers``, and keep the notice verbatim in
      ``source.extra.crossref_update_to``. A retraction notice *about another
      DOI* is a different work: it keeps its own identity and only gains an
      ``IsRetractionOf`` relation, because the flag belongs on the retracted
      article, which is the reconciler's business.

What this adapter deliberately does not do
    * **No ``resources``.** Crossref's ``link`` entries are text-mining and
      similarity-checking endpoints, most of them behind publisher
      authentication. Publishing them as CKAN resources would imply a download
      that often is not there. They are kept verbatim in
      ``source.extra.crossref_links``; the landing page is in ``source_urls``.
    * **No ``access_status``.** Crossref does not state one. Its ``license``
      array is kept verbatim in ``source.extra.crossref_license``, with each
      entry's content version and ``delay-in-days``, and :mod:`harvest.access`
      reads it when the record is materialised: an open licence for the
      version of record from publication is evidence of open access, and a
      delayed or text-mining licence is not (#55).
    * **No ``iea_task``.** Crossref never states Task membership. A title
      saying "IEA Wind Task 43" is the *work* saying it, not the registry: it
      is read at materialise time by :func:`harvest.claims.named_tasks`, the one
      Task-name matcher every source shares, and becomes a claim with
      ``pattern`` provenance (#59).
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterable, Iterator
from urllib.parse import urlencode

from harvest.adapters.base import Adapter, SourceUnreachable, payload_hash, register, stamp
from harvest.describe import ZENODO_DOI
from harvest.doi import DoiDropLog, normalise_doi
from harvest.http import HarvestClient
from harvest.identity import identity_key
from harvest.licenses import map_license
from harvest.models import (
    Author,
    FieldProvenance,
    MappedObservation,
    RawObservation,
    SourceNamespace,
)
from harvest.sanitize import html_to_text, sanitize_html

__all__ = [
    "API",
    "SELECT_FIELDS",
    "RESOURCE_KINDS_BY_TYPE",
    "RETRACTION_TYPES",
    "CrossrefAdapter",
    "source_key_for",
    "published_version_doi",
]

log = logging.getLogger(__name__)

API = "https://api.crossref.org/works"

#: Fields requested with ``select``. Everything this adapter maps, and nothing
#: else. Verified against the route's own list of valid selects on 2026-08-31.
#:
#: ``reference`` was deliberately excluded — it is the bulk of a Crossref item
#: and "of no use to a catalogue of metadata and links". That was true until the
#: catalogue acquired a scope rule (ADR-0043): a work is in scope if it cites,
#: or is cited by, something already in the catalogue, and a reference list is
#: the only place that edge is stated. Only the DOIs are kept — the rest of each
#: reference entry is discarded in ``map()``.
#: The phrase a work's title must name for a query to count as having found it,
#: unless the query sets its own ``title_names``. Crossref has no phrase search:
#: ``query.title`` ranks every work Crossref holds by relevance (477,625 matched
#: "IEA Wind Task" in December 2026), so a query has no end to read to. It is
#: read down the ranking until a page holds no title naming the phrase, and
#: only titles naming it are kept (#28).
DEFAULT_TITLE_NAMES = "IEA Wind"

#: A guard on one query: titles still named IEA Wind 300 rows down the ranking
#: in December 2026, and none did between rows 301 and 400.
DEFAULT_MAX_ROWS = 1000


def title_pattern(phrase: str) -> re.Pattern[str]:
    """``"IEA Wind"`` as a case-blind pattern that also matches ``IEA-Wind``, ``IEAWind`` and line breaks."""
    words = [re.escape(word) for word in str(phrase).split()]
    return re.compile(r"\b" + r"[\s\-\u2010\u2011]*".join(words) + r"\b", re.IGNORECASE)


def names_in_title(item: dict[str, Any], pattern: re.Pattern[str]) -> bool:
    titles = item.get("title") or []
    text = " ".join(str(t) for t in titles) if isinstance(titles, list) else str(titles)
    return bool(pattern.search(text))


SELECT_FIELDS: tuple[str, ...] = (
    "DOI", "type", "title", "subtitle", "short-title", "original-title",
    "container-title", "short-container-title", "group-title", "event",
    "volume", "issue", "page", "article-number", "publisher",
    "publisher-location", "author", "editor", "contributor", "issued",
    "published", "published-print", "published-online", "posted", "created",
    "deposited", "indexed", "license", "link", "URL", "resource", "abstract",
    "subject", "ISSN", "issn-type", "ISBN", "relation", "update-to",
    "updated-by", "update-policy", "funder", "alternative-id", "prefix",
    "member", "references-count", "is-referenced-by-count", "archive",
    "content-domain", "assertion", "standards-body", "reference",
)

#: Bumped when ``map()`` starts preserving something it did not preserve before,
#: and folded into the change token so the improvement reaches records already
#: harvested (ADR-0041). Without it a mapping fix only ever applies to records
#: harvested after it ships.
#:
#: 2 — preserve the DOIs of the work's reference list as
#:     ``extra.crossref_references`` (ADR-0043).
#: 3 — preserve the ``license`` array verbatim as ``extra.crossref_license``:
#:     an open licence for the version of record from publication
#:     (``delay-in-days`` 0) is evidence of open access (#55).
MAPPING_VERSION = 3

#: Crossref's ``type`` vocabulary mapped to the catalogue's ``resource_kind``.
#: Unlisted types fall back to ``publication``: Crossref registers published
#: literature, so that is the honest default rather than ``other``.
RESOURCE_KINDS_BY_TYPE: dict[str, str] = {
    "journal-article": "publication",
    "journal-issue": "publication",
    "journal-volume": "publication",
    "journal": "publication",
    "proceedings-article": "publication",
    "proceedings": "publication",
    "proceedings-series": "publication",
    "posted-content": "publication",
    "book": "publication",
    "book-chapter": "publication",
    "book-part": "publication",
    "book-section": "publication",
    "book-series": "publication",
    "book-set": "publication",
    "book-track": "publication",
    "edited-book": "publication",
    "monograph": "publication",
    "reference-book": "publication",
    "reference-entry": "publication",
    "dissertation": "publication",
    "report": "report",
    "report-component": "report",
    "report-series": "report",
    "standard": "report",
    "standard-series": "report",
    "dataset": "dataset",
    "database": "dataset",
    "component": "other",
    "peer-review": "other",
    "grant": "other",
    "other": "other",
}

#: ``update-to``/``updated-by`` types that mean "this work is retracted".
RETRACTION_TYPES: frozenset[str] = frozenset({"retraction", "withdrawal", "removal"})

#: Crossref relation names → DataCite-style relation names, for
#: ``source.related_identifiers``. Unlisted names are camel-cased generically.
_RELATION_NAMES = {
    "is-preprint-of": "IsPreprintOf",
    "has-preprint": "HasPreprint",
    "is-supplement-to": "IsSupplementTo",
    "has-review": "HasReview",
    "has-comment": "HasComment",
    "is-part-of": "IsPartOf",
}

#: Payload keys excluded from the fallback source key: Crossref's own churn.
#: ``indexed`` above all (ADR-0026), plus the citation counters, which move
#: whenever somebody else publishes.
_VOLATILE_KEYS = frozenset(
    {"indexed", "deposited", "score", "is-referenced-by-count", "references-count",
     "reference-count"}
)

# ``<jats:p>`` → ``<p>``. Crossref abstracts and titles are deposited as JATS;
# unwrapping the namespace lets the ordinary allow-list sanitiser see tags it
# knows, instead of dropping every paragraph boundary in the abstract.
_JATS_RE = re.compile(r"(</?)jats:([a-zA-Z][-a-zA-Z0-9]*)")
_WHITESPACE_RE = re.compile(r"\s+")


# ---------------------------------------------------------------------------
# Pure helpers. Everything below is offline, deterministic and total.
# ---------------------------------------------------------------------------


def _unwrap_jats(text: str) -> str:
    return _JATS_RE.sub(r"\1\2", str(text))


def _collapse(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", str(text)).strip()


def _plain(text: Any) -> str:
    """Crossref markup → plain text: entities decoded once, whitespace collapsed.

    This is the form that is correct everywhere — HTML (the renderer escapes
    it), JSON-LD (the encoder escapes it), ``<title>``, and the search index.
    """
    if not text:
        return ""
    return _collapse(html_to_text(_unwrap_jats(text)))


def _rich(text: Any) -> str:
    """Crossref markup → the sanitised safe HTML subset, whitespace collapsed."""
    if not text:
        return ""
    return _collapse(sanitize_html(_unwrap_jats(text)))


def _first(value: Any) -> str:
    """Crossref's one-element string arrays (``title``, ``container-title``)."""
    if isinstance(value, list):
        for item in value:
            if item:
                return str(item)
        return ""
    return str(value or "")


def _date_from_parts(node: Any) -> str | None:
    """``{"date-parts": [[2016, 9]]}`` -> ``"2016-09"``. Precision is preserved.

    A year-only deposit stays year-only (fixture ``cr-02``). Fabricating
    ``-01-01`` would invent a fact the source never stated, and the site would
    then show a day that is not true.
    """
    if not isinstance(node, dict):
        return None
    parts = node.get("date-parts") or []
    if not parts or not isinstance(parts[0], list):
        return None
    numbers = [p for p in parts[0] if isinstance(p, int)]
    if not numbers:
        return None
    year = f"{numbers[0]:04d}"
    if len(numbers) == 1:
        return year
    if len(numbers) == 2:
        return f"{year}-{numbers[1]:02d}"
    return f"{year}-{numbers[1]:02d}-{numbers[2]:02d}"


def _published_date(item: dict[str, Any]) -> str | None:
    """The publication date, at whatever precision Crossref stated it."""
    for key in ("issued", "published", "published-print", "published-online",
                "posted", "created"):
        value = _date_from_parts(item.get(key))
        if value:
            return value
    return None


def _orcid(raw: Any) -> str | None:
    """``https://orcid.org/0000-...`` -> ``0000-...``."""
    if not raw:
        return None
    text = str(raw).strip()
    for prefix in ("https://orcid.org/", "http://orcid.org/", "https://www.orcid.org/",
                   "http://www.orcid.org/", "orcid.org/"):
        if text.lower().startswith(prefix):
            text = text[len(prefix):]
            break
    return text or None


def _affiliation(entry: dict[str, Any]) -> str | None:
    names = [
        _collapse(aff.get("name", ""))
        for aff in entry.get("affiliation") or []
        if isinstance(aff, dict) and aff.get("name")
    ]
    return "; ".join(name for name in names if name) or None


def _authors(item: dict[str, Any]) -> list[Author]:
    """Crossref contributors → :class:`~harvest.models.Author` (fixture ``cr-06``).

    Three shapes, all real and all tolerated:

    * ``{"given": "Erik", "family": "Fritz"}``      -> ``Fritz, Erik``
    * ``{"family": "Boorsma"}`` (no given name)     -> ``Boorsma``
    * ``{"name": "National Renewable Energy ..."}`` -> the organisation verbatim

    ``author`` may also be absent altogether (fixture ``cr-02``), which is a
    missing list, not an error.
    """
    authors: list[Author] = []
    for entry in item.get("author") or []:
        if not isinstance(entry, dict):
            continue
        given = _collapse(entry.get("given", "")) or None
        family = _collapse(entry.get("family", "")) or None
        organisation = _collapse(entry.get("name", "")) or None
        if family and given:
            name = f"{family}, {given}"
        elif family:
            name = family
        elif organisation:
            name = organisation
        elif given:
            name = given
        else:
            continue  # nothing nameable; skip rather than emit an empty author
        authors.append(
            Author(
                name=name,
                given=given,
                family=family,
                orcid=_orcid(entry.get("ORCID")),
                affiliation=_affiliation(entry),
            )
        )
    return authors


def _license(item: dict[str, Any]) -> tuple[str | None, str, bool]:
    """``(license_raw, license_id, mapped)`` from Crossref's ``license`` array.

    Crossref deposits one entry per content version. The version of record
    (``vor``) is the one a reader gets, so it wins; ``am`` (accepted
    manuscript) is next; a ``tdm`` text-mining licence is the weakest signal
    and is used only when it is all there is.

    An absent licence is ``notspecified`` with ``mapped=True`` — nothing went
    wrong, Crossref simply carries no licence for this work. **Never infer an
    open licence** from an open-access-looking publisher.
    """
    entries = [e for e in item.get("license") or [] if isinstance(e, dict) and e.get("URL")]
    if not entries:
        return None, map_license(None)[0], True
    ranking = {"vor": 0, "am": 1, "unspecified": 2, "tdm": 3}
    best = min(
        enumerate(entries),
        key=lambda pair: (ranking.get(str(pair[1].get("content-version", "")).lower(), 2), pair[0]),
    )[1]
    raw = str(best["URL"]).strip()
    license_id, mapped = map_license(raw)
    return raw, license_id, mapped


def _relation_name(raw: str) -> str:
    key = str(raw).strip().lower()
    if key in _RELATION_NAMES:
        return _RELATION_NAMES[key]
    return "".join(part.capitalize() for part in re.split(r"[-_]", key) if part)


def _related_identifiers(item: dict[str, Any], own_doi: str | None) -> list[dict[str, str]]:
    """``relation`` + ``update-to``/``updated-by`` → catalogue relation dicts.

    Crossref asserts the same relation twice — once by the subject and once by
    the object — so the list is deduplicated, order preserved.
    """
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(relation: str, identifier: str | None, identifier_type: str = "DOI") -> None:
        if not identifier:
            return
        key = (relation, identifier)
        if key in seen or identifier == own_doi:
            return
        seen.add(key)
        out.append(
            {"relation": relation, "identifier": identifier, "identifier_type": identifier_type}
        )

    relation = item.get("relation")
    if isinstance(relation, dict):
        for name, entries in sorted(relation.items()):
            for entry in entries or []:
                if not isinstance(entry, dict):
                    continue
                id_type = str(entry.get("id-type", "")).strip()
                identifier = str(entry.get("id", "")).strip()
                if id_type.lower() == "doi":
                    add(_relation_name(name), normalise_doi(identifier))
                elif identifier:
                    add(_relation_name(name), identifier, id_type.upper() or "OTHER")

    for entry in item.get("update-to") or []:
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("type", "")).strip().lower()
        relation_name = "IsRetractionOf" if kind in RETRACTION_TYPES else f"Is{_relation_name(kind)}Of"
        add(relation_name, normalise_doi(entry.get("DOI")))

    for entry in item.get("updated-by") or []:
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("type", "")).strip().lower()
        relation_name = "IsRetractedBy" if kind in RETRACTION_TYPES else f"Is{_relation_name(kind)}By"
        add(relation_name, normalise_doi(entry.get("DOI")))

    return out


def _retraction(item: dict[str, Any], own_doi: str | None) -> dict[str, Any] | None:
    """The retraction that applies to **this** work, or ``None`` (fixture ``cr-07``).

    Two shapes, and only one of them retracts the record in hand:

    * ``update-to`` / ``updated-by`` naming **this** DOI — Crossref (via
      Retraction Watch or the publisher) says this work is retracted.
    * ``update-to`` naming **another** DOI — this work *is* the retraction
      notice. The notice is not itself retracted; the flag belongs on the
      article it names, which is the reconciler's job. Only the
      ``IsRetractionOf`` relation is recorded here.
    """
    for key in ("update-to", "updated-by"):
        for entry in item.get(key) or []:
            if not isinstance(entry, dict):
                continue
            if str(entry.get("type", "")).strip().lower() not in RETRACTION_TYPES:
                continue
            target = normalise_doi(entry.get("DOI"))
            if own_doi and target and target != own_doi:
                continue
            return {
                "type": str(entry.get("type", "")).strip().lower(),
                "label": str(entry.get("label", "")).strip() or "Retraction",
                "source": str(entry.get("source", "")).strip() or None,
                "retracted_date": _date_from_parts(entry.get("updated")),
                "doi": target,
            }
    return None


def published_version_doi(item: dict[str, Any]) -> str | None:
    """The published article a ``posted-content`` preprint says it became.

    ``relation.is-preprint-of`` only — the reverse relation (``has-preprint``)
    is on the published article and means the opposite. Returns ``None`` for
    anything that is not a preprint with a syntactically valid target DOI
    (fixture ``cr-04``).
    """
    if str(item.get("type", "")) != "posted-content":
        return None
    relation = item.get("relation")
    if not isinstance(relation, dict):
        return None
    for entry in relation.get("is-preprint-of") or []:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("id-type", "")).lower() != "doi":
            continue
        target = normalise_doi(entry.get("id"))
        if target:
            return target
    return None


def source_key_for(item: dict[str, Any]) -> str:
    """The change token: ``deposited.date-time`` (ADR-0026).

    **Never ``indexed``.** ``indexed`` is Crossref's re-indexing timestamp; it
    moves on its own schedule, with no change to a single metadata field, and
    keying on it would turn append-on-change into append-always.

    Falls back to the ``deposited`` timestamp, then to the date parts, and
    finally — for a payload with no ``deposited`` at all — to
    :func:`~harvest.adapters.base.payload_hash` over the content fields, with
    ``indexed`` and the citation counters excluded for exactly the same reason.
    """
    if _deposited_key(item):
        return stamp(_deposited_key(item), MAPPING_VERSION)
    return stamp(
        payload_hash({k: v for k, v in item.items() if k not in _VOLATILE_KEYS}),
        MAPPING_VERSION,
    )


def _deposited_key(item: dict[str, Any]) -> str:
    deposited = item.get("deposited")
    if isinstance(deposited, dict):
        for key in ("date-time", "timestamp"):
            value = deposited.get(key)
            if value not in (None, ""):
                return str(value)
        stamped = _date_from_parts(deposited)
        if stamped:
            return stamped
    return ""


def _reference_dois(item: dict[str, Any]) -> list[str]:
    """The DOIs a work cites, deduplicated, order preserved.

    Only the DOIs. A Crossref reference entry also carries the cited work's
    title, authors, journal, volume and page — none of which the catalogue
    uses, all of which would bloat every event and every fixture. A citation
    edge needs an identifier and nothing else.
    """
    out: list[str] = []
    for entry in item.get("reference") or []:
        if not isinstance(entry, dict):
            continue
        doi = normalise_doi(entry.get("DOI"))
        if doi and doi not in out:
            out.append(doi)
    return out


def _extra(item: dict[str, Any]) -> dict[str, Any]:
    """Everything Crossref said that the record format has no field for.

    Kept verbatim so the event log stays a complete account of the deposit.
    ``source.extra`` is never rendered unless a curator opts in.
    """
    extra: dict[str, Any] = {"crossref_type": str(item.get("type", ""))}

    # The citation edges the scope rule runs on (ADR-0043). DOIs only.
    references = _reference_dois(item)
    if references:
        extra["crossref_references"] = references

    title_raw = _first(item.get("title"))
    plain, rich = _plain(title_raw), _rich(title_raw)
    if title_raw and title_raw != plain:
        # ADR-0038: whenever the plain title differs from the deposit by so
        # much as a doubled space, the deposit is kept byte-for-byte.
        extra["crossref_title_raw"] = title_raw
    if rich and rich != plain and rich != extra.get("crossref_title_raw"):
        # Only when the marked-up form says something the deposit does not
        # already say verbatim — an entity-only title needs no third copy.
        extra["crossref_title_html"] = rich

    for key, source_key in (
        ("crossref_subtitle", "subtitle"),
        ("crossref_short_container_title", "short-container-title"),
        ("crossref_group_title", "group-title"),
    ):
        value = _plain(_first(item.get(source_key)))
        if value:
            extra[key] = value

    for key, source_key in (
        ("crossref_volume", "volume"),
        ("crossref_issue", "issue"),
        ("crossref_page", "page"),
        ("crossref_article_number", "article-number"),
        ("crossref_update_policy", "update-policy"),
    ):
        value = item.get(source_key)
        if value not in (None, "", [], {}):
            extra[key] = str(value)

    for key, source_key in (
        ("crossref_issn", "ISSN"),
        ("crossref_isbn", "ISBN"),
        ("crossref_event", "event"),
        # Every entry, with its content version, start and delay: the record's
        # licence is one of them, and access is weighed from all (#55).
        ("crossref_license", "license"),
        ("crossref_links", "link"),
        ("crossref_update_to", "update-to"),
        ("crossref_updated_by", "updated-by"),
    ):
        value = item.get(source_key)
        if value not in (None, "", [], {}):
            extra[key] = value

    return extra


# ---------------------------------------------------------------------------
# The adapter
# ---------------------------------------------------------------------------


@register
class CrossrefAdapter(Adapter):
    """Crossref REST, tier 1. See the module docstring for the whole contract."""

    source_name = "crossref"
    tier = 1
    source_key_semantics = "deposited.date-time (never indexed, which churns)"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._client: HarvestClient | None = None
        self._owns_client = False
        #: Every DOI this adapter refused to accept, for the run report.
        self.drop_log = DoiDropLog()
        #: ``{doi: [discovery route]}``, for each DOI a query listed. Crossref
        #: collects across every query and dedupes by DOI before yielding, so
        #: the route that found a work has to be remembered here or it is gone
        #: by the time it is needed (ADR-0043).
        self._routes: dict[str, list[str]] = {}

    # -- configuration -----------------------------------------------------
    def _api(self) -> str:
        return str(self.config.get("api") or API)

    def _queries(self) -> list[tuple[str, dict[str, str], re.Pattern[str]]]:
        """``[(discovery route, {param: value}, title pattern)]`` — the route
        travels with the query, because the catalogue's scope rule turns on why
        a record was fetched (ADR-0043) and the query is otherwise gone by the
        time a payload is in hand. The pattern is what a title must name for the
        query to count as having found the work (``title_names``)."""
        configured = self.config.get("queries") or []
        queries: list[tuple[str, dict[str, str], re.Pattern[str]]] = []
        for entry in configured:
            if isinstance(entry, dict) and isinstance(entry.get("params"), dict):
                name = str(entry.get("name") or entry["params"])
                phrase = str(entry.get("title_names") or DEFAULT_TITLE_NAMES)
                params = {str(k): str(v) for k, v in entry["params"].items()}
                queries.append((f"query:{name}", params, title_pattern(phrase)))
            elif isinstance(entry, str) and entry.strip():
                queries.append((f"query:{entry.strip()}", {"query.bibliographic": entry.strip()},
                                title_pattern(DEFAULT_TITLE_NAMES)))
        return queries or [("query:iea-wind-task-by-title", {"query.title": "IEA Wind Task"},
                            title_pattern(DEFAULT_TITLE_NAMES))]

    def _query_url(self, params: dict[str, str], rows: int, offset: int = 0) -> str:
        query = dict(params)
        query["rows"] = str(max(1, rows))
        if offset:
            query["offset"] = str(offset)
        query["select"] = ",".join(SELECT_FIELDS)
        mailto = str(self.config.get("mailto") or "").strip()
        if mailto:
            query["mailto"] = mailto
        return f"{self._api()}?{urlencode(query)}"

    def _query_urls(self, rows: int) -> list[tuple[str, str]]:
        """``[(discovery route, url)]``: the first page of each configured query,
        with ``select``, ``rows`` and ``mailto``."""
        return [(route, self._query_url(params, rows)) for route, params, _ in self._queries()]

    # -- harvest -----------------------------------------------------------
    def harvest(self) -> Iterable[RawObservation]:
        """Run every configured query and yield its verbatim work items, one per
        record: a preprint's published version in its place (cr-04,
        :meth:`_one_per_work`). What the catalogue holds is described in the
        describe stage (#53, ADR-0044), not here.

        Degradation (fixture ``wdh-07``): a query that fails is logged and
        skipped. Only when **every** query fails does the source declare itself
        unreachable, so a single 500 costs one query, not the run.
        """
        client = self._open_client()
        for item, routes in self._one_per_work(self._collect(client), client):
            raw = self._observation(item)
            yield raw.model_copy(update={"discovered_via": routes})

    # -- the describe stage (#53, ADR-0044) ----------------------------------
    #: DOIs per describe request.
    describe_batch = 1

    def describe_url(self, dois: list[str]) -> str:
        return self._work_url(dois[0])

    def describe_observe(self, dois: list[str], url: str) -> list[RawObservation]:
        """Crossref's record of one DOI; none if Crossref did not mint it (a
        failure is noted in :attr:`unread`)."""
        raw = self._work(self._open_client(), dois[0], url)
        return [] if raw is None else [raw]

    def _observation(self, item: dict[str, Any]) -> RawObservation:
        doi = str(item.get("DOI", "")).strip()
        return RawObservation(
            source_system=self.source_name,
            source_id=doi,
            source_key=source_key_for(item),
            url=str(item.get("URL") or "") or None,
            payload=item,  # VERBATIM
        )

    @staticmethod
    def describes(doi: str, described_by: frozenset[str]) -> bool:
        """Is Crossref the authority for ``doi``? Unless DataCite has described it (#53).

        DataCite is asked first in a run (``sources.yaml`` order), so a DOI it
        minted is already described by the time Crossref is asked.
        """
        return "datacite" not in described_by and not ZENODO_DOI.match(doi)

    def _work_url(self, doi: str) -> str:
        mailto = str(self.config.get("mailto") or "").strip()
        return f"{self._api()}/{doi}" + (f"?{urlencode({'mailto': mailto})}" if mailto else "")

    def _work(self, client: HarvestClient, doi: str, url: str) -> RawObservation | None:
        """The describe step's answer: Crossref's record of one DOI, or ``None``
        if Crossref did not mint it.

        Any other failure is noted in :attr:`unread`, and the DOI is asked again
        next run.
        """
        work, failure = self._fetch_work(client, url)
        if failure is not None:
            self.unread.append(f"describe: the Crossref record of {doi}: {failure}")
        return None if work is None else self._observation(work)

    @staticmethod
    def _fetch_work(
        client: HarvestClient, url: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Crossref's record of one DOI (``/works/<doi>``), verbatim.

        ``(work, None)``; ``(None, None)`` when Crossref did not mint the DOI,
        because a 404 or 410 is an answer, not a failure (H3); ``(None, why)``
        when it could not be read.
        """
        result = client.get(url)
        if result.status_code in (404, 410):
            return None, None
        if not result.ok:
            return None, result.error or f"HTTP {result.status_code}"
        try:
            work = result.json()["message"]
        except Exception as exc:  # upstream changed its shape
            return None, f"unexpected response shape: {exc}"
        if not isinstance(work, dict) or not normalise_doi(work.get("DOI")):
            return None, "unexpected response shape: no work with a DOI"
        return work, None

    def _open_client(self) -> HarvestClient:
        if self.client is not None:
            self._client = self.client
        else:
            self._client = HarvestClient()
            self._owns_client = True
        return self._client

    def _collect(self, client: HarvestClient) -> list[dict[str, Any]]:
        """Run every configured query down its ranking; dedupe by DOI, order preserved.

        A page is ``rows`` works from ``offset``. The query ends at a short page
        (the end of the results), at the first page where no title names the
        query's phrase (where its relevance has run out), or at ``max_rows``.
        Only works whose title names the phrase are kept.
        """
        rows = int(self.config.get("rows") or 20)
        max_rows = int(self.config.get("max_rows") or DEFAULT_MAX_ROWS)
        collected: dict[str, dict[str, Any]] = {}
        queries = self._queries()

        for route, params, pattern in queries:
            read = kept = 0
            for offset in range(0, max(1, max_rows), max(1, rows)):
                url = self._query_url(params, rows, offset)
                found = self._page(client, url, f"{route} offset {offset}")
                if found is None:
                    break
                read += len(found)
                named = [item for item in found if names_in_title(item, pattern)]
                kept += len(named)
                for item in named:
                    doi = normalise_doi(item.get("DOI"))
                    if not doi:
                        self.drop_log.record(str(item.get("DOI")), "malformed", "crossref listing")
                        continue
                    collected.setdefault(doi, item)
                    # A work two queries both return was discovered by both, and
                    # the union is what the scope rule should see.
                    routes = self._routes.setdefault(doi, [])
                    if route not in routes:
                        routes.append(route)
                if len(found) < rows or not named:
                    break
            log.info("crossref %s: read %d works, kept the %d whose title names %r",
                     route, read, kept, pattern.pattern)

        if self.unread and not collected:
            raise SourceUnreachable("; ".join(self.unread))
        return list(collected.values())

    def _page(self, client: HarvestClient, url: str, where: str) -> list[dict[str, Any]] | None:
        """The works on one page, or ``None`` if it could not be read, saying which
        (``where``) and why in :attr:`unread`."""
        result = client.get(url)
        if not result.ok:
            self.unread.append(f"{where}: {result.error or f'HTTP {result.status_code}'}")
            log.warning("crossref query failed (%s): %s", self.unread[-1], url)
            return None
        try:
            found = result.json()["message"]["items"]
        except Exception as exc:  # upstream changed its shape
            self.unread.append(f"{where}: unexpected response shape: {exc}")
            log.warning("crossref returned an unexpected shape for %s: %s", url, exc)
            return None
        return [item for item in found if isinstance(item, dict)]

    def _one_per_work(
        self, items: list[dict[str, Any]], client: HarvestClient
    ) -> Iterator[tuple[dict[str, Any], list[str]]]:
        """cr-04: each work the queries listed, with its routes, one payload per record.

        A preprint a query listed is evidence for its published version, so its
        routes go to the published version, and what is filed is the published
        version's own Crossref record: the one a query listed too, wherever it
        came in the batch, or else the one Crossref serves for that DOI, asked
        once. The preprint's payload is never filed under the published DOI.

        When Crossref has no record of the published DOI, the preprint is filed
        under its own DOI, with its own routes. When the request fails, neither
        is filed this run, and :attr:`unread` says why.
        """
        listed = {normalise_doi(item.get("DOI")): item for item in items}

        def published_version(doi: str) -> str | None:
            target = published_version_doi(listed[doi])
            return target if target != doi else None

        preprints: dict[str, list[str]] = {}
        for doi in listed:
            if (target := published_version(doi)) is not None:
                preprints.setdefault(target, []).append(doi)

        def routes(*dois: str) -> list[str]:
            out: list[str] = []
            for doi in dois:
                out.extend(route for route in self._routes.get(doi, []) if route not in out)
            return out

        for doi, item in listed.items():
            target = published_version(doi)
            if target is None:
                yield item, routes(doi, *preprints.get(doi, []))
            elif target in listed:
                log.info("crossref: %s is a preprint of %s, which a query listed too", doi, target)
            elif doi == preprints[target][0]:  # its published version is asked about once
                work, failure = self._fetch_work(client, self._work_url(target))
                if work is not None:
                    yield work, routes(target, *preprints[target])
                elif failure is not None:
                    self.unread.append(
                        f"the Crossref record of {target}, the published version of "
                        f"{', '.join(preprints[target])}: {failure}"
                    )
                else:
                    log.info("crossref: no record of %s, which %s names as its published "
                             "version; filed under its own DOI", target, doi)
                    for preprint in preprints[target]:
                        yield listed[preprint], routes(preprint)

    def close(self) -> None:
        if self._client is not None and self._owns_client:
            self._client.close()
        self._client = None
        self._owns_client = False

    # -- map ---------------------------------------------------------------
    def map(self, raw: RawObservation) -> MappedObservation:
        """One Crossref work → ``source.*`` plus provenance. Pure and total.

        Every work is keyed on its own DOI, whatever route reached it. A
        preprint's published version is an ``IsPreprintOf`` relation here; which
        record a preprint a query listed stands for is :meth:`harvest`'s to
        decide, once (cr-04).
        """
        item = raw.payload
        doi = normalise_doi(item.get("DOI")) or normalise_doi(raw.source_id)

        license_raw, license_id, license_mapped = _license(item)
        retraction = _retraction(item, doi)
        title = _plain(_first(item.get("title")))

        landing = str(item.get("URL") or "").strip()
        primary = ""
        resource = item.get("resource")
        if isinstance(resource, dict) and isinstance(resource.get("primary"), dict):
            primary = str(resource["primary"].get("URL") or "").strip()
        url = landing or primary or (f"https://doi.org/{doi}" if doi else "")

        source = SourceNamespace(
            title=title or None,
            notes=_rich(item.get("abstract")) or None,
            doi=doi,
            url=url or None,
            source_urls=_unique([url, primary]),
            authors=_authors(item),
            publisher=_collapse(item.get("publisher", "")) or None,
            published_date=_published_date(item),
            license_raw=license_raw,
            license_id=license_id,
            resource_kind=RESOURCE_KINDS_BY_TYPE.get(str(item.get("type", "")), "publication"),
            container=_plain(_first(item.get("container-title")))
            or _plain((item.get("event") or {}).get("name") if isinstance(item.get("event"), dict) else "")
            or None,
            keywords=_unique(_plain(subject) for subject in item.get("subject") or []),
            resources=[],  # links only, and Crossref's links are machine links
            related_identifiers=_related_identifiers(item, doi),
            withdrawn=retraction is not None,
            extra=_extra(item),
        )
        if retraction is not None:
            source.extra["crossref_retraction"] = retraction

        provenance: dict[str, FieldProvenance] = {
            "title": FieldProvenance(extraction_method="api"),
            "doi": FieldProvenance(extraction_method="api"),
            "published_date": FieldProvenance(extraction_method="api"),
            "resource_kind": FieldProvenance(extraction_method="api"),
            "license_id": FieldProvenance(extraction_method="pattern"),
        }
        if source.notes:
            provenance["notes"] = FieldProvenance(extraction_method="api")
        if source.authors:
            provenance["authors"] = FieldProvenance(extraction_method="api")
        if source.publisher:
            provenance["publisher"] = FieldProvenance(extraction_method="api")
        if source.container:
            provenance["container"] = FieldProvenance(extraction_method="api")
        if source.related_identifiers:
            provenance["related_identifiers"] = FieldProvenance(extraction_method="api")
        if source.keywords:
            provenance["keywords"] = FieldProvenance(extraction_method="api")
        if retraction is not None:
            provenance["withdrawn"] = FieldProvenance(extraction_method="pattern")

        return MappedObservation(
            identity_key=identity_key(
                doi=doi,
                source_system=self.source_name,
                source_id=raw.source_id,
                title=title or None,
                first_author=source.authors[0].name if source.authors else "",
                year=(source.published_date or "")[:4],
            ),
            source_system=self.source_name,
            source_id=raw.source_id,
            source_key=raw.source_key,
            source=source,
            provenance=provenance,
            fetched_at=raw.fetched_at,
        )


def _unique(values: Iterable[str]) -> list[str]:
    """Order-preserving dedupe that drops empties."""
    out: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in out:
            out.append(text)
    return out
