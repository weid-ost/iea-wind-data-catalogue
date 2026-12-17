"""IEA Wind's own publications, read from iea-wind.org's WordPress JSON API (#38).

Most of what IEA Wind publishes itself has no DOI: Annual Reports, Recommended
Practices, Technical Reports and Topical Expert Meeting proceedings are PDFs on
iea-wind.org (F13). The site lists them on iea-wind.org/publications, in a
document library its WordPress install serves as JSON, so they are read as
data, never scraped and never sent to a model:

* ``/wp-json/wp/v2/dlp_document`` — the library: one entry per publication,
  with the section it is listed under (``doc_categories``), its tags (which
  name the Task, ``doc_tags``) and the file it links (``download_url``);
* ``/wp-json/wp/v2/doc_categories`` and ``/doc_tags`` — those sections' and
  tags' names;
* ``/wp-json/wp/v2/media?mime_type=application/pdf`` — every PDF the site
  holds, for the ones a Task page links without listing them in the library,
  as the Task 49 page links its reference floating array reports.

About twenty requests a run, paged a hundred at a time, inside the 300 s
iea-wind.org shares with the Task pages.

**One record per publication**, keyed ``ieawind|wp-<id>``: the library entry's
WordPress id when the library lists it, else the PDF's (its media id). Both are
WordPress post ids, so they never collide. The record links to the file and
never mirrors it. A library entry whose file is a DOI is not a record of its
own: its section is IEA Wind's listing type for the DOI's record (#56). If a
publication this route already holds later gets a DOI, it is observed once more
carrying the DOI, and the dedupe's shared-DOI join folds it into the DOI's
record (ADR-0042).

**Its type**, in order (ADR-0028 provenance on each): the library section it is
listed under (``api``); else its title or file name (``pattern``,
:func:`harvest.resource_types.document_name_type`); else the kind Tier 3 read
for it from the Task page that links it (``llm``), from the committed cache
only. A PDF a Task page links that none of these can type — an agenda, a
newsletter, a webinar's slides — is not a record, and the run report says so.

**Inclusion.** These are IEA Wind's own publications, so each is directly
attributed (ADR-0043): its route is ``publications:<section>`` for a library
entry and ``task-page:<task>`` for a PDF a Task page links, neither of which
``sources.yaml`` lists as generic.
"""

from __future__ import annotations

import html as _html
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import urlencode, urljoin, urlsplit

from harvest import config as _config
from harvest.doi import extract_dois
from harvest.identity import normalise_title
from harvest.resource_types import KIND_OF_TYPE, document_name_type, listing_type

__all__ = [
    "Library",
    "library_from_dict",
    "library_to_dict",
    "read_library",
    "linked_pdfs",
    "publications",
    "wordpress_key",
    "kind_of",
    "known_in",
    "map_publication",
]

log = logging.getLogger(__name__)

#: A markdown link, the form ``main_text`` keeps a link in.
_MARKDOWN_LINK = re.compile(r"\[([^\]]*)\]\(([^)\s]+)\)")

#: What a Task's tag in the library is called: "Task 49", "Task 25/63".
_TASK_TAG = re.compile(r"^task\s*(\d{1,3})\b", re.IGNORECASE)

_PER_PAGE = 100


def wordpress_key(post_id: Any) -> str:
    """The ``source_id`` of a WordPress-route record: ``wp-<id>``."""
    return f"wp-{int(post_id)}"


def _text(value: Any) -> str:
    """A WordPress ``rendered`` string as plain text."""
    if isinstance(value, Mapping):
        value = value.get("rendered")
    return " ".join(_html.unescape(re.sub(r"<[^>]+>", " ", str(value or ""))).split())


def _path(url: Any) -> str:
    return urlsplit(str(url or "")).path


@dataclass
class Library:
    """What the WordPress API says about IEA Wind's publications, as read this run."""

    #: ``{category id: (name, slug)}`` — the sections of iea-wind.org/publications.
    sections: dict[int, tuple[str, str]] = field(default_factory=dict)
    #: ``{tag id: name}``.
    tags: dict[int, str] = field(default_factory=dict)
    documents: list[dict[str, Any]] = field(default_factory=list)
    #: ``{URL path: media item}`` for every PDF the site holds.
    media: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Every URL this route read about, for the extraction queue to forget (#37).
    urls: set[str] = field(default_factory=set)


def library_to_dict(library: Library) -> dict[str, Any]:
    """The library as JSON, for the fetch stage to store whole (ADR-0044)."""
    return {
        "sections": {str(k): [name, slug] for k, (name, slug) in library.sections.items()},
        "tags": {str(k): name for k, name in library.tags.items()},
        "documents": library.documents,
        "media": library.media,
    }


def library_from_dict(data: Mapping[str, Any]) -> Library:
    """:func:`library_to_dict` read back."""
    return Library(
        sections={int(k): (str(v[0]), str(v[1])) for k, v in (data.get("sections") or {}).items()},
        tags={int(k): str(v) for k, v in (data.get("tags") or {}).items()},
        documents=list(data.get("documents") or []),
        media=dict(data.get("media") or {}),
    )


def _read_all(
    get: Callable[[str], Any], endpoint: str, query: Mapping[str, Any]
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Every page of one listing, or ``(None, why)`` when any page cannot be read."""
    items: list[dict[str, Any]] = []
    page = 1
    while True:
        url = f"{endpoint}?{urlencode({**query, 'per_page': _PER_PAGE, 'page': page})}"
        result = get(url)
        if not getattr(result, "ok", False):
            return None, f"{url}: {getattr(result, 'error', None) or f'HTTP {result.status_code}'}"
        try:
            batch = result.json()
        except ValueError as exc:
            return None, f"{url}: not JSON ({exc})"
        if not isinstance(batch, list):
            return None, f"{url}: not a list"
        items.extend(item for item in batch if isinstance(item, dict))
        headers = {str(k).lower(): v for k, v in (getattr(result, "headers", None) or {}).items()}
        try:
            pages = int(headers.get("x-wp-totalpages") or 0)
        except ValueError:
            pages = 0
        # WordPress paginates first and then drops what it won't show, so a
        # middle page can come back short (iea-wind.org's media page 3 held 98
        # of 100, and the reader stopped at 298 of 1,345 PDFs). The page count
        # it states is the end; a short page ends the listing only when the
        # site states no count.
        if not batch or (page >= pages if pages else len(batch) < _PER_PAGE):
            return items, None
        page += 1


def read_library(get: Callable[[str], Any], api: str) -> tuple[Library | None, str | None]:
    """Read the library, its sections and tags, and the site's PDFs: all or nothing.

    ``None`` and the reason when any listing cannot be read in full. A route
    read in part would key some publications differently from the last run, so
    it is not used at all: the records it already holds are untouched, and the
    adapter reports the source read in part (#40).
    """
    api = api.rstrip("/")
    library = Library()
    listings = (
        ("sections", f"{api}/doc_categories", {"_fields": "id,name,slug"}),
        ("tags", f"{api}/doc_tags", {"_fields": "id,name"}),
        ("documents", f"{api}/dlp_document", {
            "_fields": "id,date,modified,link,title,doc_categories,doc_tags,download_url",
        }),
        ("media", f"{api}/media", {
            "mime_type": "application/pdf",
            "_fields": "id,date,modified,link,title,source_url,post",
        }),
    )
    for name, endpoint, query in listings:
        items, why = _read_all(get, endpoint, query)
        if items is None:
            return None, why
        if name == "sections":
            library.sections = {
                int(item["id"]): (_text(item.get("name")), str(item.get("slug") or ""))
                for item in items if item.get("id") is not None
            }
        elif name == "tags":
            library.tags = {
                int(item["id"]): _text(item.get("name")) for item in items if item.get("id") is not None
            }
        elif name == "documents":
            library.documents = sorted(
                (item for item in items if item.get("id") is not None), key=lambda d: int(d["id"])
            )
        else:
            for item in sorted(items, key=lambda m: int(m.get("id") or 0)):
                if item.get("source_url"):
                    library.media.setdefault(_path(item["source_url"]), item)
    return library, None


def linked_pdfs(page: Mapping[str, Any]) -> list[tuple[str, str]]:
    """``(absolute URL, link text)`` for each PDF on the site a page's main text links."""
    base = str(page.get("url") or "")
    host = urlsplit(base).netloc
    links: list[tuple[str, str]] = []
    for text, href in _MARKDOWN_LINK.findall(str(page.get("content") or "")):
        url = urljoin(base, href.strip())
        parts = urlsplit(url)
        if parts.netloc != host or not parts.path.lower().endswith(".pdf"):
            continue
        if url not in [seen for seen, _ in links]:
            links.append((url, " ".join(text.split())))
    return links


def _tasks(tag_names: Iterable[str]) -> set[str]:
    groups = set(_config.group_names())
    tasks: set[str] = set()
    for name in tag_names:
        match = _TASK_TAG.match(str(name).strip())
        if match:
            task = _config.canonical_group(f"task-{int(match.group(1))}")
            if task in groups:
                tasks.add(task)
    return tasks


def _clean_link_text(text: str) -> str:
    text = re.sub(r"\((?:pdf|download)[^)]*\)", " ", text, flags=re.IGNORECASE)
    return " ".join(text.split()).strip(" -–—:")


def _title_from_name(name: str) -> str:
    return " ".join(re.sub(r"[_]+", " ", name).split())


def publications(
    library: Library,
    pages: Iterable[Mapping[str, Any]],
    listing_url: str,
    known: Callable[[str], bool] = lambda _key: False,
    note: Callable[..., None] = lambda *a, **k: None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """``(records, cited)`` from the library and the Task pages read this run.

    ``records`` is ``{source_id: payload}``, one per publication with no DOI.
    ``cited`` is ``{doi: {"listings", "tasks", "routes", "pages"}}``: what the
    library says about a publication it lists by DOI, for that DOI's record.
    ``known(source_id)`` says whether the catalogue already holds a record under
    that key, which is the one case a DOI'd publication is observed here too.
    """
    records: dict[str, dict[str, Any]] = {}
    cited: dict[str, dict[str, Any]] = {}
    by_file: dict[str, str] = {}  # URL path of a library file -> its record's source_id

    for doc in library.documents:
        doc_id = int(doc["id"])
        sections = [library.sections[c] for c in doc.get("doc_categories") or [] if c in library.sections]
        listings = [
            {"type": name, "listing": listing_url, "section": slug} for name, slug in sections
        ]
        for name, _slug in sections:
            if listing_type([{"type": name}]) is None:
                note("iea_listing_type_unmapped", listing_url,
                     f"the vocabulary has no type for IEA Wind's section {name!r}", section=name)
        routes = {f"publications:{slug}" for _name, slug in sections if slug} or {"publications:iea-wind.org"}
        tasks = _tasks(library.tags[t] for t in doc.get("doc_tags") or [] if t in library.tags)
        download = str(doc.get("download_url") or "").strip()
        link = str(doc.get("link") or "").strip()
        library.urls.update(u for u in (download, link) if u)
        dois = extract_dois(download) if "doi.org/" in download.lower() else []
        if dois:
            entry = cited.setdefault(dois[0], {"listings": [], "tasks": set(), "routes": set(), "pages": []})
            entry["listings"].extend(l for l in listings if l not in entry["listings"])
            entry["tasks"] |= tasks
            entry["routes"] |= routes
            if link and link not in entry["pages"]:
                entry["pages"].append(link)
            if not known(wordpress_key(doc_id)):
                continue  # the DOI's record is the record (#56)
        key = by_file.get(_path(download)) if download and not dois else None
        if key is not None:
            # IEA Wind lists one file twice (RP 19 is under two titles): one
            # record, both entries' sections.
            record = records[key]
            record["listings"].extend(l for l in listings if l not in record["listings"])
            record["tasks"] = sorted(set(record["tasks"]) | tasks)
            record["routes"] = sorted(set(record["routes"]) | routes)
            record["listed_on"] = sorted({*record["listed_on"], link} - {""})
            continue
        key = wordpress_key(doc_id)
        if download and not dois:
            by_file[_path(download)] = key
        name = download.rsplit("/", 1)[-1] if download else ""
        records[key] = {
            "wordpress": "dlp_document",
            "wordpress_id": doc_id,
            "title": _text(doc.get("title")),
            "published": str(doc.get("date") or "")[:10] or None,
            "modified": str(doc.get("modified") or "") or None,
            "file": download or None,
            "filename": name or None,
            "landing": link or download or None,
            "listed_on": [link] if link else [],
            "listings": listings,
            "tasks": sorted(tasks),
            "routes": sorted(routes),
            "doi": dois[0] if dois else None,
            "kind_from": "listing" if listings else None,
        }

    # A PDF a Task page links, and the library does not list.
    for page in pages:
        page_url = str(page.get("url") or "")
        llm_kinds = page.get("llm_records") or {}
        for url, text in linked_pdfs(page):
            path = _path(url)
            if path in by_file:
                record = records[by_file[path]]
                record["tasks"] = sorted(set(record["tasks"]) | set(page.get("iea_task") or []))
                record["listed_on"] = sorted({*record["listed_on"], page_url})
                # The page is a route to it, as it is to a PDF the library does
                # not list: routes accumulate across a source's events, so a run
                # in which the page fails does not take its Task off (H5).
                record["routes"] = sorted(
                    {*record["routes"], *(f"task-page:{t}" for t in page.get("iea_task") or [])}
                )
                continue
            media = library.media.get(path)
            if media is None:
                note("pdf_not_in_media_library", page_url,
                     "a linked PDF the WordPress media library does not hold", pdfs=[url])
                continue
            key = wordpress_key(media["id"])
            library.urls.update(u for u in (url, media.get("link")) if u)
            if key in records:
                record = records[key]
                record["tasks"] = sorted(set(record["tasks"]) | set(page.get("iea_task") or []))
                record["listed_on"] = sorted({*record["listed_on"], page_url})
                record["routes"] = sorted(
                    {*record["routes"], *(f"task-page:{t}" for t in page.get("iea_task") or [])}
                )
                continue
            name = str(media.get("source_url") or url).rsplit("/", 1)[-1]
            text = _clean_link_text(text)
            media_title = _title_from_name(_text(media.get("title")))
            title = text if len(text.split()) >= 3 else media_title
            kind_from, llm = None, None
            if document_name_type(title, media_title, name):
                kind_from = "name"
            else:
                llm = llm_kinds.get(normalise_title(text)) or llm_kinds.get(normalise_title(media_title))
                if llm:
                    kind_from = "llm"
            if kind_from is None:
                note("pdf_not_a_publication", page_url,
                     "a linked PDF whose title, file name and Tier-3 reading state no "
                     "publication type; not made a record", pdfs=[url])
                continue
            records[key] = {
                "wordpress": "attachment",
                "wordpress_id": int(media["id"]),
                "title": title,
                "published": str(media.get("date") or "")[:10] or None,
                "modified": str(media.get("modified") or "") or None,
                "file": str(media.get("source_url") or url),
                "filename": name,
                "landing": str(media.get("source_url") or url),
                "listed_on": [page_url],
                "listings": [],
                "tasks": sorted(page.get("iea_task") or []),
                "routes": sorted(f"task-page:{t}" for t in page.get("iea_task") or []) or ["task-page:iea-wind.org"],
                "doi": None,
                "kind_from": kind_from,
                **({"llm": llm} if llm else {}),
            }
    return records, cited


def kind_of(payload: Mapping[str, Any]) -> str:
    """The coarse kind a WordPress-route record is stored with.

    Its type is derived at materialise time (ADR-0040) from the same evidence;
    this is only the parent that derivation starts from and falls back to.
    """
    listed = listing_type(payload.get("listings"))
    if listed:
        return KIND_OF_TYPE.get(listed[0], "other")
    named = document_name_type(payload.get("title"), payload.get("filename"))
    if named:
        return KIND_OF_TYPE.get(named, "other")
    llm = payload.get("llm") or {}
    return str(llm.get("resource_kind") or "other")


def known_in(events_dir: Path | None, source_name: str) -> Callable[[str], bool]:
    """``known(source_id)``: whether the event log holds that record already."""
    from harvest.events import event_path
    from harvest.identity import identity_key

    def known(source_id: str) -> bool:
        if events_dir is None:
            return False
        key = identity_key(source_system=source_name, source_id=source_id)
        return event_path(key, events_dir).exists()

    return known


_FORMATS = {"pdf": "PDF", "zip": "ZIP", "xlsx": "XLSX", "xls": "XLS", "docx": "DOCX", "doc": "DOC"}


def map_publication(raw: Any, source_name: str) -> Any:
    """A WordPress-route observation as the record's ``source`` block. Pure."""
    from harvest.identity import identity_key
    from harvest.models import FieldProvenance, MappedObservation, SourceNamespace

    payload = raw.payload
    kind = kind_of(payload)
    llm = payload.get("llm") or {}
    if payload.get("kind_from") == "llm" and llm:
        kind_provenance = FieldProvenance(
            extraction_method="llm",
            model=llm.get("model"),
            prompt_version=llm.get("prompt_version"),
            confidence=llm.get("confidence"),
            source_system=source_name,
        )
    else:
        kind_provenance = FieldProvenance(
            extraction_method="api" if payload.get("kind_from") == "listing" else "pattern",
            source_system=source_name,
        )

    file_url = payload.get("file")
    extension = str(payload.get("filename") or "").rsplit(".", 1)[-1].lower() if file_url else ""
    resources = []
    if file_url:
        resources.append({
            "name": _FORMATS.get(extension, "Web page"),
            "url": file_url,
            **({"format": _FORMATS[extension]} if extension in _FORMATS else {}),
            "description": "Published by IEA Wind on iea-wind.org",
        })
    landing = payload.get("landing") or file_url
    source_urls = [u for u in dict.fromkeys([landing, file_url, *(payload.get("listed_on") or [])]) if u]
    extra = {
        "wordpress_id": str(payload.get("wordpress_id")),
        "wordpress_type": payload.get("wordpress"),
        "filename": payload.get("filename"),
        "listed_on": list(payload.get("listed_on") or []),
        "iea_listing": [
            {"type": entry.get("type"), "listing": entry.get("listing")}
            for entry in payload.get("listings") or []
        ],
    }

    return MappedObservation(
        identity_key=identity_key(source_system=source_name, source_id=raw.source_id),
        source_system=source_name,
        source_id=raw.source_id,
        source_key=raw.source_key,
        fetched_at=raw.fetched_at,
        source=SourceNamespace(
            title=payload.get("title") or None,
            doi=payload.get("doi") or None,
            url=landing,
            source_urls=source_urls,
            publisher="IEA Wind TCP",
            published_date=payload.get("published"),
            resource_kind=kind,
            iea_task=list(payload.get("tasks") or []),
            resources=resources,
            extra={k: v for k, v in extra.items() if v not in (None, [], "")},
        ),
        provenance={
            "title": FieldProvenance(extraction_method="api"),
            "published_date": FieldProvenance(extraction_method="api"),
            "url": FieldProvenance(extraction_method="api"),
            "publisher": FieldProvenance(extraction_method="pattern", source_system=source_name),
            "resource_kind": kind_provenance,
            "iea_task": FieldProvenance(
                extraction_method="api" if payload.get("listings") else "pattern",
                source_system=source_name,
            ),
            **({"doi": FieldProvenance(extraction_method="pattern", source_system=source_name)}
               if payload.get("doi") else {}),
        },
    )
