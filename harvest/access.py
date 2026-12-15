"""A record's access conditions, from the strongest evidence it carries (#55, #3).

Derived when a record is materialised (ADR-0040), never in an adapter. Each
adapter keeps what its source stated, verbatim: Zenodo's ``access_right`` and
files, OSTI's full-text link, arXiv's PDF link, DataCite's rights list,
Crossref's licence entries, GitHub's licence. This module weighs them, so a better rule reaches every
record on the next rebuild and nothing has to be harvested again.

Strongest evidence first (ADR-0041 §3, as amended):

1. **Stated by the repository that holds the work**, in ``sources.yaml``
   precedence order: Zenodo, OSTI, arXiv, the Wind Data Hub. Provenance
   ``api``. **A repository that serves the work's files states it open** (#65):
   Zenodo's files, OSTI's full text, arXiv's PDF, each listed with its link in
   the repository's own record, and the basis names them. A repository that
   serves no file of the work states nothing by it: arXiv states nothing of a
   withdrawn paper, and OSTI's "metadata-only", which says only that OSTI
   links no full text, is not read. Zenodo's ``access_right`` and the Wind Data
   Hub's access level are statements of their own, and stand
   (:func:`repository_statement`).
2. **Stated by the DOI registry**: DataCite's rights list, as an
   ``info:eu-repo/semantics`` or COAR access-rights URI, or in words ("Open
   Access"). Provenance ``api``.
3. **Set by a curator** (``local.access_status``). A statement from the
   repository or the registry displaces it (ADR-0038); an inference does not.
   Provenance ``curator``.
4. **An open licence stated for the work**, as :mod:`harvest.licenses` marks
   it: in DataCite's rights list, in a Crossref licence for the version of
   record from publication (``delay-in-days`` 0), or as a GitHub repository's
   licence. ``open``, provenance ``pattern``. A GitHub repository takes its
   access from its licence, never from being public.
5. **Otherwise ``unknown``**, which a reader sees as "Not stated".

Restricted access is never inferred: only a repository, a registry or a curator
saying so makes a record anything but open or not stated.

A licence that only iea-wind.org's adapter read is not evidence. It is the
registry's statement, re-read by a private mapper and attributed to the page
(finding F1); #53 describes each DOI by its registry instead, and the registry's
block then carries it here.

Every answer carries one sentence for a reader, ``extras.access_basis``, which
the record page shows with the value. The terms the sentences use
("repository", "DOI registry", "curator", "open licence") are defined in
``vocabulary.yaml``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from harvest.licenses import LICENSE_REGISTER, License, map_license
from harvest.models import ACCESS_STATUSES, FieldProvenance, ResolvedRecord

__all__ = [
    "Access",
    "NOT_STATED",
    "REPOSITORIES",
    "HOLDS_NO_COPY",
    "SERVES_FILES",
    "SOURCE_LABELS",
    "derive_access",
    "registry_statement",
    "repository_statement",
]

#: The status a record has when nothing states its access. Its label in
#: ``vocabulary.yaml`` is "Not stated" (#3).
NOT_STATED = "unknown"

#: How a basis names each source: ``site/src/lib/record.ts`` ``SOURCE_LABELS``,
#: which ``tests/test_site_registers_match.py`` keeps equal to this.
SOURCE_LABELS: dict[str, str] = {
    "zenodo": "Zenodo",
    "datacite": "DataCite",
    "crossref": "Crossref",
    "github": "GitHub",
    "osti": "OSTI",
    "arxiv": "arXiv",
    "wdh": "Wind Data Hub",
    "ieawind": "iea-wind.org",
}

#: The sources that hold a work and state its access conditions, in
#: ``sources.yaml`` precedence order: the first that states one is the one
#: shown. GitHub holds code too, but being public is not a statement of
#: access, so it is not here: its licence is (rung 4).
REPOSITORIES: tuple[str, ...] = ("zenodo", "osti", "arxiv", "wdh")

#: The repositories whose own record of a work lists the files it serves, each
#: with a link, and what those files are (#65). Serving the files is a
#: statement: the work reads open, and the basis names them. A restriction, an
#: embargo or a closed deposit the repository states still stands. The Wind
#: Data Hub is not here: its one resource is the dataset's page, never a file
#: (``wdh-03``), and its access level is its statement.
SERVES_FILES: dict[str, str] = {"zenodo": "files", "osti": "full text", "arxiv": "full text"}

#: A status an adapter writes only because its repository lists no file, which
#: says the repository holds no copy, not that the work is served nowhere: it
#: states nothing. OSTI's adapter writes ``metadata-only`` whenever OSTI links
#: no full text, and OSTI indexes journal articles it does not hold, which
#: their publishers may serve openly. arXiv's adapter writes no status, so a
#: paper it serves no file of, such as a withdrawn one, states nothing either.
#: Zenodo's ``metadata-only`` is not here: it is Zenodo's own ``closed``.
HOLDS_NO_COPY: dict[str, str] = {"osti": "metadata-only"}

#: The access terms a registry's rights list uses, with the status each states.
#: ``info:eu-repo/semantics`` is OpenAIRE's vocabulary; COAR's access-rights
#: vocabulary replaced it. Keys are normalised by :func:`_term_key`.
_ACCESS_TERMS: dict[str, str] = {
    "info:eu-repo/semantics/openaccess": "open",
    "info:eu-repo/semantics/embargoedaccess": "embargoed",
    "info:eu-repo/semantics/restrictedaccess": "restricted",
    # Zenodo, where most of DataCite's IEA Wind records come from, writes
    # closedAccess for a restricted deposit: zenodo.3403361 is one, and Zenodo
    # itself states it "restricted".
    "info:eu-repo/semantics/closedaccess": "restricted",
    "http://purl.org/coar/access_right/c_abf2": "open",
    "http://purl.org/coar/access_right/c_f1cf": "embargoed",
    "http://purl.org/coar/access_right/c_16ec": "restricted",
    "http://purl.org/coar/access_right/c_14cb": "metadata-only",
    # The same terms in words, as TIB writes "Open Access" (fixture dc-09).
    "open access": "open",
    "embargoed access": "embargoed",
    "restricted access": "restricted",
    "closed access": "restricted",
    "metadata only access": "metadata-only",
}

#: Crossref deposits a licence per content version. Only the version of record,
#: or one that names no version, is what a reader reaches at the DOI. An
#: accepted manuscript's licence covers a copy elsewhere, and a ``tdm`` licence
#: is for text mining, not reading.
_CROSSREF_READ_VERSIONS = frozenset({"vor", "unspecified"})

_FROM_ITS_LICENCE = (
    "the catalogue takes a repository's access from its licence, not from its being public"
)
_NOTHING_STATES = "No repository or DOI registry states the access conditions"


@dataclass(frozen=True)
class Access:
    """What a record's access is, why, and who said so."""

    status: str
    #: One sentence for a reader: what stated the status, or why nothing does.
    basis: str
    #: ``None`` when nothing states the access: there is no value to source.
    provenance: FieldProvenance | None = None


def _label(system: str) -> str:
    return SOURCE_LABELS.get(system, system)


def _term_key(value: Any) -> str:
    """A rights value, normalised for :data:`_ACCESS_TERMS`."""
    text = re.sub(r"\s+", " ", str(value or "")).strip().lower().rstrip(".")
    return text.replace("https://", "http://").rstrip("/")


def registry_statement(rights_list: Iterable[Any] | None) -> tuple[str, str] | None:
    """``(status, the words that state it)`` from a DataCite rights list, or ``None``.

    The first entry that names an access term wins, and its words are quoted
    in preference to its URI. A licence in the same list is not an access
    statement; that is rung 4's business.
    """
    for entry in rights_list or []:
        if not isinstance(entry, Mapping):
            continue
        for key in ("rights", "rightsUri"):
            status = _ACCESS_TERMS.get(_term_key(entry.get(key)))
            if status:
                return status, str(entry[key]).strip()
    return None


def _licence(license_id: Any) -> License | None:
    return LICENSE_REGISTER.get(str(license_id or ""))


def _open(license_id: Any) -> License | None:
    licence = _licence(license_id)
    return licence if licence is not None and licence.is_open else None


def _crossref_open_licence(block: Mapping[str, Any]) -> License | None:
    """An open licence Crossref states for the version of record from publication."""
    for entry in (block.get("extra") or {}).get("crossref_license") or []:
        if not isinstance(entry, Mapping):
            continue
        version = str(entry.get("content-version") or "unspecified").strip().lower()
        if version not in _CROSSREF_READ_VERSIONS:
            continue
        if str(entry.get("delay-in-days")).strip() != "0":
            continue
        licence = _open(map_license(entry.get("URL"))[0])
        if licence is not None:
            return licence
    return None


def _licence_evidence(by_system: Mapping[str, Mapping[str, Any]]) -> tuple[str, str] | None:
    """``(system, who gives which licence for what)``, or ``None``."""
    datacite = by_system.get("datacite")
    if datacite is not None and (licence := _open(datacite.get("license_id"))):
        return "datacite", f"DataCite, the DOI registry, gives the work's licence as {licence.title}"
    crossref = by_system.get("crossref")
    if crossref is not None and (licence := _crossref_open_licence(crossref)):
        return "crossref", (
            "Crossref, the DOI registry, gives the licence of the published version, from "
            f"the day of publication, as {licence.title}"
        )
    github = by_system.get("github")
    if github is not None and (licence := _open(github.get("license_id"))):
        return "github", f"GitHub gives the repository's licence as {licence.title}"
    return None


def _not_stated(by_system: Mapping[str, Mapping[str, Any]]) -> str:
    """Why nothing states the access: what was looked at, in one sentence."""
    github = by_system.get("github")
    if github is not None and not set(by_system) & {*REPOSITORIES, "datacite", "crossref"}:
        licence = _licence(github.get("license_id"))
        if licence is None or licence.id == "notspecified":
            return f"GitHub states no licence for this repository, and {_FROM_ITS_LICENCE}."
        return (
            f"GitHub gives this repository's licence as {licence.title}, which is not an "
            f"open licence, and {_FROM_ITS_LICENCE}."
        )
    crossref = by_system.get("crossref")
    if crossref is not None and (licence := _open(crossref.get("license_id"))):
        return (
            f"{_NOTHING_STATES}, and Crossref does not say that its licence, {licence.title}, "
            "covers the published version from the day of publication."
        )
    ieawind = by_system.get("ieawind")
    if ieawind is not None and (licence := _open(ieawind.get("license_id"))):
        return (
            f"{_NOTHING_STATES}, and the licence shown, {licence.title}, was read by way of "
            "iea-wind.org, not from the DOI registry."
        )
    return f"{_NOTHING_STATES}, and none states an open licence for the work."


def _stated(value: Any) -> str | None:
    """A status a source or curator actually stated: known, and not "unknown"."""
    text = str(value or "").strip()
    return text if text in ACCESS_STATUSES and text != NOT_STATED else None


def _served(kind: str, files: list[Mapping[str, Any]]) -> str:
    """What a repository serves, for the basis: "its full text as a PDF", "its 3 files, …"."""
    formats = {str(f.get("format") or "").upper() for f in files} - {""}
    if kind == "full text":
        return "its full text" + (f" as a {formats.pop()}" if len(formats) == 1 else "")
    first = f"“{files[0].get('name') or files[0]['url']}”"
    if len(files) == 1:
        return f"its file {first}"
    return f"its {len(files)} files, {first} among them"


def repository_statement(system: str, block: Mapping[str, Any]) -> tuple[str, str] | None:
    """``(status, basis)`` that a repository states, or ``None`` (rung 1).

    A repository in :data:`SERVES_FILES` that serves the work's files states it
    open, and the basis names them (#65). Otherwise it states what its
    ``access_status`` says, unless that only says it holds no copy
    (:data:`HOLDS_NO_COPY`), which states nothing.
    """
    label = _label(system)
    status = _stated(block.get("access_status"))
    files = [f for f in block.get("resources") or [] if isinstance(f, Mapping) and f.get("url")]
    if system in SERVES_FILES and files and status in (None, "open"):
        return "open", (
            f"Stated by {label}, the repository that holds the work, which serves "
            f"{_served(SERVES_FILES[system], files)}."
        )
    if status is not None and HOLDS_NO_COPY.get(system) == status and not files:
        return None
    if status:
        return status, f"Stated by {label}, the repository that holds the work."
    return None


def derive_access(resolved: ResolvedRecord) -> Access:
    """The record's access status, its basis and its provenance (module docstring)."""
    by_system = resolved.by_system

    for system in REPOSITORIES:
        stated = repository_statement(system, by_system.get(system) or {})
        if stated:
            return Access(*stated, FieldProvenance(extraction_method="api", source_system=system))

    datacite = by_system.get("datacite") or {}
    stated = registry_statement((datacite.get("extra") or {}).get("rights_list"))
    if stated:
        status, words = stated
        return Access(
            status,
            f"Stated by DataCite, the DOI registry: its record for this DOI gives the "
            f"access as “{words}”.",
            FieldProvenance(extraction_method="api", source_system="datacite"),
        )

    status = _stated(resolved.local.get("access_status"))
    if status:
        return Access(
            status,
            "Set by a curator of this catalogue, as neither the repository nor the DOI "
            "registry states it.",
            FieldProvenance(extraction_method="curator"),
        )

    evidence = _licence_evidence(by_system)
    if evidence:
        system, licence = evidence
        return Access(
            "open",
            f"Derived by the catalogue from the licence: {licence}, which is an open "
            "licence, so anyone may read the work.",
            FieldProvenance(extraction_method="pattern", source_system=system),
        )

    return Access(NOT_STATED, _not_stated(by_system))
