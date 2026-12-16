"""Where a work is published: the ``published_at`` extra (#61, ADR-0040 §6 as amended).

**Published at** is the set of places that hold the work or a copy of it, each
named for a reader and linked to the work's own page there: the repository
(Zenodo, GitHub, OSTI, DTU Data, iea-wind.org for IEA Wind's own documents) or,
for an article, the journal's site, named by its publisher::

    [{"host": "zenodo", "label": "Zenodo", "url": "https://zenodo.org/records/123"}]

It is derived at materialise time from what each source already stated (ADR-0040
§3), so nothing is re-harvested:

* each system's ``url``, its statement of the work's own page, and its
  ``source_urls``;
* minus the pages a system records as **listing** the work (``extra.cited_on``
  for a Task page that cites a DOI, ``extra.listed_on`` for an iea-wind.org
  listing, and every page of an iea-wind.org DOI block written before
  ``cited_on`` was): a Task page lists a work, it does not publish it, and it
  is a claim (harvest/claims.py), not a host;
* minus the DOI resolver (doi.org), which forwards to a host and is not one.

Hosts are named by the ``hosts`` register in ``vocabulary.yaml``; a hostname
matches an entry when it is one of the entry's ``hostnames`` or a subdomain of
one, and the longest match wins. A host the register does not name is named by
the publisher the DOI registry states when the URL is the registry's landing
page (a journal's site, by definition the publisher's), and by its bare
hostname otherwise. The work's own landing page (``source_url``) comes first,
then each system's in ``sources.yaml`` precedence; one entry per host.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from harvest import config
from harvest.models import ResolvedRecord

__all__ = ["RESOLVERS", "REGISTRIES", "host_of", "published_at"]

#: Hostnames that resolve an identifier to a host rather than hold anything.
RESOLVERS = frozenset({"doi.org", "dx.doi.org"})

#: The DOI registries: their landing URL is the one the publisher registered.
REGISTRIES = frozenset({"crossref", "datacite"})


def _hostname(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _register(root: Path | None) -> list[dict[str, Any]]:
    return list(config.load_vocabulary(root).get("hosts") or [])


def host_of(url: str, root: Path | None = None) -> dict[str, str] | None:
    """The register entry ``url``'s host falls under, as ``{host, label}``, or ``None``."""
    hostname = _hostname(url)
    best: tuple[int, dict[str, Any]] | None = None
    for entry in _register(root):
        for domain in entry.get("hostnames") or []:
            domain = str(domain).lower()
            if hostname == domain or hostname.endswith("." + domain):
                if best is None or len(domain) > best[0]:
                    best = (len(domain), entry)
    if best is None:
        return None
    return {"host": str(best[1]["name"]), "label": str(best[1]["label"])}


def _listing_pages(system: str, block: Mapping[str, Any]) -> set[str]:
    """The pages ``block`` records as listing the work rather than holding it."""
    extra = block.get("extra") or {}
    listing = {str(url) for url in [*(extra.get("cited_on") or []), *(extra.get("listed_on") or [])]}
    # An iea-wind.org block for a DOI it found on Task pages, written before
    # `cited_on` existed, kept those pages as its `url` and `source_urls`.
    if system == "ieawind" and block.get("doi") and not extra.get("wordpress_id") and "cited_on" not in extra:
        listing |= {str(url) for url in [block.get("url"), *(block.get("source_urls") or [])] if url}
    return listing


def _candidates(resolved: ResolvedRecord, ranks: Mapping[str, int]) -> list[tuple[str, str]]:
    """``(url, system)`` for every page a system states for the work, best system first."""
    out: list[tuple[str, str]] = []
    for system in sorted(resolved.by_system, key=lambda name: (ranks.get(name, 500), name)):
        block = resolved.by_system[system]
        listing = _listing_pages(system, block)
        for url in [block.get("url"), *(block.get("source_urls") or [])]:
            if isinstance(url, str) and url.startswith(("https://", "http://")) and url not in listing:
                out.append((url, system))
    return out


def published_at(
    resolved: ResolvedRecord, source_url: str | None = None, root: Path | None = None
) -> list[dict[str, str]]:
    """Every place the work is published, best first, one per host (module docstring)."""
    ranks = {
        name: int(cfg["precedence"])
        for name, cfg in config.load_sources(root).items()
        if isinstance(cfg, dict) and cfg.get("precedence") is not None
    }
    publisher = resolved.effective.get("publisher")
    candidates = _candidates(resolved, ranks)
    # The work's own landing page leads; the sort is stable, so the rest keep
    # their precedence order.
    candidates.sort(key=lambda pair: pair[0] != source_url)

    seen: set[str] = set()
    hosts: list[dict[str, str]] = []
    for url, system in candidates:
        hostname = _hostname(url)
        if not hostname or hostname in RESOLVERS:
            continue
        named = host_of(url, root)
        if named is None:
            bare = hostname.removeprefix("www.")
            label = str(publisher) if system in REGISTRIES and publisher else bare
            named = {"host": bare, "label": label}
        if named["host"] in seen:
            continue
        seen.add(named["host"])
        hosts.append({**named, "url": url})
    return hosts
