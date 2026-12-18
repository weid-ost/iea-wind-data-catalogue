"""What the describe stage learned about DOIs, as the infer stage reads it (ADR-0044).

The describe stage is the only part of a harvest that asks a DOI registry
anything. It writes one file per DOI and authority into the work directory
(:mod:`harvest.pipeline`), and one per Crossref title search. The infer stage
reads them through a :class:`Registry`, which answers three questions about a
DOI, each with one of three states:

* **described** — the registry answered with its record of the DOI;
* **not found** — the registry answered that it has no such DOI (404 or 410
  from every registry that could have minted it). Only this drops a DOI;
* **not reached** — nobody asked this run, or the request failed. ``None``.
  A record that needs a DOI in this state waits for the next run: it is
  neither written nor dropped.

That third state is the point (#78). A DOI the run did not get to is never
reported as one that "did not resolve", and never lets a record be written
without the description it depends on.

:class:`FileRegistry` reads the describe stage's files. :class:`LiveRegistry`
asks the registries directly, through one injected client: it serves the
one-source driver :func:`harvest.adapters.base.run_adapter`, which the tests and
a curator's one-off checks use, and never the scheduled harvest, whose infer
stage asks no registry.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol

from harvest import CONTACT_EMAIL
from harvest.doi import DoiResolution, normalise_doi, resolve_doi
from harvest.identity import normalise_title

__all__ = [
    "AUTHORITIES",
    "NOT_FOUND",
    "DESCRIBED",
    "FAILED",
    "TITLE_SEARCH_ENDPOINT",
    "TitleSearch",
    "Registry",
    "FileRegistry",
    "LiveRegistry",
    "search_title",
    "resolution_from",
]

log = logging.getLogger(__name__)

#: The sources that describe a DOI as its authority: the registries that mint
#: them, and the repositories that hold the works (#53, #65). A record keyed
#: on a DOI is written only once one of them has described it (ADR-0044).
AUTHORITIES = ("datacite", "crossref", "zenodo", "arxiv")

#: The outcomes a describe-stage file records. A request that failed is
#: written as ``failed`` so the run report can say why; it reads as not reached.
DESCRIBED = "described"
NOT_FOUND = "not-found"
FAILED = "failed"

#: Crossref's search, for a citation that names a work and no DOI (``iea-07``).
TITLE_SEARCH_ENDPOINT = "https://api.crossref.org/works"


@dataclass(frozen=True)
class TitleSearch:
    """One Crossref title search: a normalised-title identity match, or why not."""

    title: str
    #: ``match`` (``doi`` is set), ``no-match``, or ``failed`` (asked, no answer).
    outcome: str
    doi: str | None = None
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"title": self.title, "outcome": self.outcome, "doi": self.doi, "detail": self.detail}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TitleSearch":
        return cls(title=str(data.get("title") or ""), outcome=str(data.get("outcome") or "failed"),
                   doi=data.get("doi") or None, detail=str(data.get("detail") or ""))


class Registry(Protocol):
    """What the infer stage may know about DOIs. Nothing here asks the network."""

    def resolve(self, doi: str) -> DoiResolution | None:
        """The DOI's registry record (``resolved``), its absence (not ``resolved``,
        reason ``did-not-resolve``), or ``None`` when it was not reached."""

    def search_title(self, title: str) -> TitleSearch | None:
        """The title search for ``title`` (``failed`` if it was asked and not
        answered), or ``None`` when nobody asked."""

    def described(self, doi: str) -> bool:
        """Did an authority describe ``doi`` this run?"""


def resolution_from(agency: str, payload: dict[str, Any], doi: str) -> DoiResolution:
    """A :class:`DoiResolution` from a describing adapter's verbatim payload.

    The resolution payload is the registry's whole answer, as
    :func:`harvest.doi.resolve_doi` returns it: DataCite's ``{"data": ...}`` and
    Crossref's ``{"message": ...}``. A describing adapter keeps only the inner
    record, so it is wrapped back here.
    """
    wrapped = {"data": payload} if agency == "datacite" else {"message": payload}
    return DoiResolution(doi=doi, resolved=True, agency=agency, payload=wrapped)


class FileRegistry:
    """The describe stage's files, read back (:class:`harvest.pipeline.WorkDir`)."""

    def __init__(self, work: Any) -> None:
        self.work = work

    def _entry(self, authority: str, doi: str) -> dict[str, Any] | None:
        entry = self.work.described_entry(authority, doi)
        if entry is None or entry.get("outcome") not in (DESCRIBED, NOT_FOUND):
            return None  # never asked, or asked and failed: not reached
        return entry

    def resolve(self, doi: str) -> DoiResolution | None:
        normalised = normalise_doi(doi)
        if not normalised:
            return DoiResolution(doi=str(doi), resolved=False, reason="malformed")
        datacite, crossref = self._entry("datacite", normalised), self._entry("crossref", normalised)
        for agency, entry in (("datacite", datacite), ("crossref", crossref)):
            if entry is not None and entry["outcome"] == DESCRIBED:
                return resolution_from(agency, entry["raw"]["payload"], normalised)
        if (datacite is not None and datacite["outcome"] == NOT_FOUND
                and crossref is not None and crossref["outcome"] == NOT_FOUND):
            return DoiResolution(doi=normalised, resolved=False, reason="did-not-resolve")
        return None

    def search_title(self, title: str) -> TitleSearch | None:
        return self.work.title_entry(title)

    def described(self, doi: str) -> bool:
        normalised = normalise_doi(doi) or doi
        return any(
            (entry := self.work.described_entry(authority, normalised)) is not None
            and entry.get("outcome") == DESCRIBED
            for authority in AUTHORITIES
        )


class LiveRegistry:
    """The registries asked directly, for the one-source driver and the tests.

    Never used by the scheduled harvest: its infer stage reads
    :class:`FileRegistry`, and asks nothing.
    """

    def __init__(self, client: Any) -> None:
        self.client = client
        self._resolved: dict[str, DoiResolution | None] = {}

    def resolve(self, doi: str) -> DoiResolution | None:
        normalised = normalise_doi(doi) or str(doi)
        if normalised not in self._resolved:
            resolution = resolve_doi(doi, self.client)
            # A registry that did not answer, or refused to, has said nothing.
            unanswered = not resolution.resolved and resolution.reason in (
                "resolver-unreachable", "rate-limited"
            )
            self._resolved[normalised] = None if unanswered else resolution
        return self._resolved[normalised]

    def search_title(self, title: str) -> TitleSearch | None:
        return search_title(self.client, title)

    def described(self, doi: str) -> bool:
        resolution = self.resolve(doi)
        return bool(resolution is not None and resolution.resolved)


def search_title(client: Any, title: str) -> TitleSearch:
    """Ask Crossref for ``title``; accept **only** a normalised-title identity match.

    A near match is never accepted (``iea-07``): it comes back ``no-match`` and
    the run report flags the citation for a human. ``failed`` means Crossref
    gave no usable answer, so the search is asked again next run. Every search
    carries ``mailto=`` :data:`harvest.CONTACT_EMAIL`, Crossref's polite pool.
    """
    params: dict[str, Any] = {"query.bibliographic": title, "rows": 3, "mailto": CONTACT_EMAIL}
    try:
        response = client.get(TITLE_SEARCH_ENDPOINT, params=params, timeout=20.0)
        status = getattr(response, "status_code", None)
        if status != 200:
            # x-27: a refusal has no JSON body. Reading one anyway hid 72
            # refusals on 2026-12-14 behind "JSONDecodeError".
            return TitleSearch(title, "failed", detail=f"Crossref answered HTTP {status}"
                               + (" (rate limited, after retries)" if status == 429 else ""))
        items = (response.json().get("message") or {}).get("items") or []
    except Exception as exc:
        return TitleSearch(title, "failed", detail=f"{type(exc).__name__}: {exc}")
    wanted = normalise_title(title)
    for item in items:
        if normalise_title(str((item.get("title") or [""])[0])) == wanted:
            doi = normalise_doi(item.get("DOI"))
            if doi:
                return TitleSearch(title, "match", doi=doi)
    return TitleSearch(title, "no-match",
                       detail="no high-confidence Crossref match for a citation with no DOI")
