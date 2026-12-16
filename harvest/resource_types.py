"""Deriving the specific ``resource_type`` from what the source already said.

**The problem.** ``resource_kind`` has six values and every adapter flattens a
much richer upstream vocabulary into them at map time. DataCite's
"Project deliverable", "Conference Paper" and "Technical Report" all arrive as
``publication`` or ``report``; Zenodo's ``presentation``, ``poster`` and
``event`` all arrive as ``other``. An IEA Wind board member reading the
catalogue asked, reasonably, what "publication", "report" and "other" mean, and
whether IEA Wind's own publication types could be used instead (issues #1, #2,
#3 on the repository). They can: the specific value was never lost, only
unused — each adapter preserves the upstream type verbatim in
``source.extra``.

**So this is a derivation, not a re-harvest** (ADR-0040). It runs at
materialise time over the stored event log, exactly like
:func:`harvest.licenses.map_license` and
:func:`harvest.institutions.infer_owner_org`. Deleting ``data/records/`` and
running ``make materialize`` reclassifies the whole catalogue offline. Note
that re-running the *harvest* would not: change detection is by source key
(ADR-0026), so an unchanged upstream record emits no new event and no adapter
mapping change would ever reach the existing corpus.

**Two levels, and which one wins.** ``resource_kind`` stays the coarse facet —
six values, fixed by the CKAN promotion contract (ADR-0021) and by every
``/catalogue?kind=`` URL already published. ``resource_type`` is the specific
value. When the specific value implies a different parent than the adapter
guessed — a "Project deliverable" the adapter called ``publication`` is grey
literature, not a journal output — **the derived parent wins**, because the
specific signal is better evidence than the flattening that discarded it.

**Order of evidence**, IEA Wind's own words first (#56, amending ADR-0040 §3):

1. **IEA Wind's own listing type.** Where iea-wind.org lists the work, the
   section it lists it under (Annual Reports, Recommended Practices, Technical
   Reports, Topical Expert Meeting proceedings) or the "Publication Type" cell
   of a Task's publication table. The iea-wind.org adapter records each listing
   as ``source.extra.iea_listing``; :func:`listing_type` maps it onto the
   vocabulary, and the type's provenance is ``api`` and names the listing.
2. **The source's own vocabulary**: Zenodo's ``resource_type`` (the richest —
   type *and* subtype), then OSTI, Crossref, DataCite.
3. **The title regex**: an IEA Wind publication type in the title, matched
   conservatively (see :func:`iea_publication_type`). It refines a generic
   registry type ("Report", "Text"), never a specific one: a journal article
   that discusses best practice stays a journal article. For an iea-wind.org
   document with no DOI, the title and file name are read for a type as well
   (:func:`document_name_type`).
4. **Tier 3**, for publications without a DOI only: a kind the model read from
   the page that links the document, which the generic type then inherits with
   its ``llm`` provenance.
5. **The generic child of whatever kind the adapter recorded**, which is always
   defined, so every record gets a type and "unspecified" is a stated fact
   rather than a gap.

Anything already known to be software is then split by research provenance
(FAIR4RS, :func:`research_software_type`).

Every value this module can produce must exist in ``vocabulary.yaml`` with a
definition; :func:`check_vocabulary` is the gate that proves it, and it runs in
the test suite. A term that cannot be defined has no business on a chip.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping

from harvest import config

__all__ = [
    "KIND_OF_TYPE",
    "GENERIC_TYPE_FOR_KIND",
    "iea_publication_type",
    "document_name_type",
    "listing_type",
    "research_software_type",
    "derive",
    "derive_with_method",
    "derive_with_evidence",
    "check_vocabulary",
    "known_types",
    "known_kinds",
]


# ---------------------------------------------------------------------------
# The vocabulary, read from the register
# ---------------------------------------------------------------------------


def _vocabulary(root: Path | None = None) -> dict[str, Any]:
    return config.load_vocabulary(root)


def known_kinds(root: Path | None = None) -> list[str]:
    return [str(entry["name"]) for entry in _vocabulary(root).get("resource_kinds", [])]


def known_types(root: Path | None = None) -> list[str]:
    return [str(entry["name"]) for entry in _vocabulary(root).get("resource_types", [])]


def _kind_of_type(root: Path | None = None) -> dict[str, str]:
    return {
        str(entry["name"]): str(entry["kind"])
        for entry in _vocabulary(root).get("resource_types", [])
    }


#: ``{resource_type: parent resource_kind}``, from ``vocabulary.yaml``. Built
#: eagerly so a typo in this module fails at import rather than at materialise.
KIND_OF_TYPE: dict[str, str] = _kind_of_type()

#: The value used when a kind is known but nothing narrower is. Every kind has
#: one, so ``resource_type`` is never absent.
GENERIC_TYPE_FOR_KIND: dict[str, str] = {
    "dataset": "dataset",
    "publication": "publication",
    "report": "report",
    "software": "other-software",
    "model": "model",
    "other": "other",
}


# ---------------------------------------------------------------------------
# 1. IEA Wind's own listing type
# ---------------------------------------------------------------------------

#: What IEA Wind calls a work where it lists it, normalised, and the
#: ``resource_type`` that says the same. Two listings use these words: the
#: sections of iea-wind.org/publications (its document library's categories,
#: read 2026-12-15) and the "Publication Type" column of a Task's publication
#: table (Task 43's is the only one, read 2026-12-15). Every value either
#: listing used that day is here; a value not here falls through to the next
#: kind of evidence, and the run report names it (``iea_listing_type_unmapped``).
_IEA_LISTING: dict[str, str] = {
    # iea-wind.org/publications, its document library's categories
    "annual reports": "annual-report",
    "new! ar25": "annual-report",
    "recommended practices": "recommended-practice",
    "technical reports": "technical-report",
    "topical expert meeting (tem)": "tem-proceedings",
    "tems": "tem-proceedings",
    "datasheets": "dataset",
    # A Task table's "Publication Type" cell
    "journal paper": "journal-article",
    "conference paper": "conference-paper",
    "conference proceedings": "conference-paper",
    "presentation": "presentation",
    "presentation on zenodo": "presentation",
    "poster": "poster",
    "conference poster": "poster",
    "software": "research-software",
    "youtube": "video",
    "video": "video",
    "technical note": "technical-report",
    "report": "report",
    "dataset": "dataset",
}


def listing_type(listings: Any) -> tuple[str, Mapping[str, Any]] | None:
    """``(resource_type, the listing that said so)`` from IEA Wind's own listings.

    ``listings`` is ``source.extra.iea_listing``: ``[{"type", "listing"}]``, in
    the order the adapter read them, the publications library before a Task
    table. The first whose words the vocabulary knows decides.
    """
    for entry in listings if isinstance(listings, list) else ():
        if not isinstance(entry, Mapping):
            continue
        name = _IEA_LISTING.get(_norm(entry.get("type")))
        if name:
            return name, entry
    return None


#: A document's own name, for an iea-wind.org document with no DOI: its title
#: and its file name, words split on ``_``, ``-`` and ``.``. Most specific
#: first. "Report" alone is the weakest claim and comes last.
_DOCUMENT_NAMES: tuple[tuple[str, str], ...] = (
    (r"\brecommended practices?\b|\brp \d", "recommended-practice"),
    (r"\bbest practices?\b", "best-practice"),
    (r"\bannual report\b", "annual-report"),
    (r"\btechnical report\b", "technical-report"),
    (r"\btopical expert meeting\b|\btem \d", "tem-proceedings"),
    (r"\bdeliverable\b|\bd\d+\b", "project-deliverable"),
    (r"\breport\b|\bwhite ?paper\b", "report"),
)


def document_name_type(*names: Any) -> str | None:
    """The publication type a document's title or file name states, or ``None``.

    For iea-wind.org documents with no DOI only, which have no registry entry
    to state a type: ``IEAWind_Task49_RFA1_Shallow_Reference_Floating_Array_Report.pdf``
    says ``report``, ``IEA_Wind_Task49_WP4_Deliverable_4.pdf`` says
    ``project-deliverable``, and an agenda, a newsletter or a webinar's slides
    say nothing, so the adapter does not make them records.
    """
    text = " ".join(
        re.sub(r"([a-z])([A-Z])", r"\1 \2", str(name or "")) for name in names
    )
    text = " ".join(re.sub(r"[_\-.]+", " ", text).lower().split())
    for pattern, name in _DOCUMENT_NAMES:
        if re.search(pattern, text):
            return name
    return None


# ---------------------------------------------------------------------------
# 3. IEA Wind's own publication types, in the title
# ---------------------------------------------------------------------------

#: The phrase, and the ``resource_type`` it names. Order matters: "technical
#: report" must be tried before the bare "report" that is not in this table at
#: all, and "expert group report" before "report" for the same reason.
_IEA_PHRASES: tuple[tuple[str, str], ...] = (
    (r"recommended\s+practices?", "recommended-practice"),
    (r"best\s+practices?", "best-practice"),
    (r"experts?\s+group\s+(?:report|study)", "expert-group-report"),
    (r"topical\s+expert\s+meeting", "tem-proceedings"),
    (r"technical\s+report", "technical-report"),
    (r"annual\s+report", "annual-report"),
)

#: "IEA Wind", "IEA-Wind", "IEA Wind TCP" — the adjacency that makes a phrase in
#: a title a claim about the document's *type* rather than its subject.
_IEA_WIND = re.compile(r"iea[\s‐-―-]*wind", re.IGNORECASE)

#: What may follow the phrase for it to read as a type label: a number ("RP 13"),
#: a separator, "on"/"for the" style continuations that IEA Wind titles use, or
#: the end of the title.
_TYPE_FOLLOWER = r"(?:\s*[:‐-―\-–—,]|\s+\d|\s+on\b|\s*$)"

#: …and what may precede it at the head of a title: nothing, or a separator.
_TYPE_LEADER = r"(?:^|[:‐-―\-–—]\s*)"

#: Upstream types specific enough that a phrase in the title must not override
#: them. A journal article that discusses best practice is still a journal
#: article — "Definition of Best Practice for Testing Icephobic Surfaces" is the
#: real example this guard exists for.
_UNOVERRIDABLE = frozenset({"journal-article", "conference-paper", "thesis", "preprint"})


def iea_publication_type(title: str | None) -> str | None:
    """The IEA Wind publication type a title claims, or ``None``.

    Deliberately conservative — a false positive relabels somebody else's
    journal paper as an IEA Wind Recommended Practice, which is worse than
    leaving it generic. A phrase counts only when it sits in *type position*:

    * the title mentions IEA Wind **and** the phrase is followed by a number, a
      separator, "on", or the end of the title
      ("IEA Wind TCP Recommended practice 13: …", "IEA Wind Task 43 Joint Best
      Practice on Classifying …"); or
    * the phrase opens the title and is followed by a separator or a number
      ("Recommended Practice: Ontology creation …"); or
    * the phrase closes the title after a separator
      ("Ontologies for wind energy domain experts – Recommended Practice").

    It therefore does **not** match "IEA Wind Task 32: best practices **for** the
    certification of …", where the phrase names the subject and not the
    document. Those stay generic, and a curator can annotate one if it matters.
    """
    if not title:
        return None
    text = " ".join(str(title).split())
    has_iea = bool(_IEA_WIND.search(text))
    for phrase, name in _IEA_PHRASES:
        if has_iea and re.search(phrase + _TYPE_FOLLOWER, text, re.IGNORECASE):
            return name
        if re.search(r"^" + phrase + r"(?:\s*[:‐-―\-–—]|\s+\d)", text, re.IGNORECASE):
            return name
        if re.search(r"[:‐-―\-–—]\s*" + phrase + r"\s*$", text, re.IGNORECASE):
            return name
    return None


# ---------------------------------------------------------------------------
# 2. Each source's own vocabulary
# ---------------------------------------------------------------------------

#: Zenodo ``metadata.resource_type.subtype``, which is the most specific thing
#: any source in this catalogue publishes.
_ZENODO_SUBTYPE: dict[str, str] = {
    "article": "journal-article",
    "conferencepaper": "conference-paper",
    "section": "book-chapter",
    "book": "book-chapter",
    "preprint": "preprint",
    "thesis": "thesis",
    "workingpaper": "working-paper",
    "deliverable": "project-deliverable",
    "milestone": "project-deliverable",
    "report": "report",
    "technicalnote": "technical-report",
    "datamanagementplan": "report",
    "proposal": "report",
    "softwaredocumentation": "report",
    "other": "",  # fall through to the type
}

#: Zenodo ``metadata.resource_type.type``.
_ZENODO_TYPE: dict[str, str] = {
    "publication": "publication",
    "dataset": "dataset",
    "software": "research-software",
    "presentation": "presentation",
    "poster": "poster",
    "image": "image",
    "video": "video",
    "lesson": "presentation",
    "event": "meeting-record",
    "model": "model",
    "other": "other",
    "physicalobject": "other",
}

#: OSTI ``product_type``.
_OSTI_PRODUCT: dict[str, str] = {
    "journal article": "journal-article",
    "technical report": "technical-report",
    "conference": "conference-paper",
    "dataset": "dataset",
    "book": "book-chapter",
    "thesis/dissertation": "thesis",
    "software": "research-software",
    "program document": "report",
    "patent": "other",
    "miscellaneous": "other",
}

#: Crossref ``type``.
_CROSSREF_TYPE: dict[str, str] = {
    "journal-article": "journal-article",
    "proceedings-article": "conference-paper",
    "posted-content": "preprint",
    "report": "report",
    "report-component": "report",
    "book-chapter": "book-chapter",
    "monograph": "book-chapter",
    "book": "book-chapter",
    "dissertation": "thesis",
    "dataset": "dataset",
}

#: DataCite ``types.resourceType`` — free text a client chose, so matched on a
#: normalised form. Richer than ``resourceTypeGeneral`` and tried first.
_DATACITE_RESOURCE_TYPE: dict[str, str] = {
    "journal article": "journal-article",
    "article": "journal-article",
    "conference paper": "conference-paper",
    "conferenceobject": "conference-paper",
    "conference proceeding": "conference-paper",
    "conference poster": "poster",
    "poster": "poster",
    "presentation": "presentation",
    "lecture": "presentation",
    "project deliverable": "project-deliverable",
    "deliverable": "project-deliverable",
    "working paper": "working-paper",
    "preprint": "preprint",
    "thesis": "thesis",
    "dissertation": "thesis",
    "technical report": "technical-report",
    "report": "report",
    "book/report": "report",
    "book chapter": "book-chapter",
    "dataset": "dataset",
    "software": "research-software",
    "model": "model",
    "video": "video",
    "image": "image",
    "figure": "image",
}

#: DataCite ``types.resourceTypeGeneral`` — the controlled fallback.
_DATACITE_GENERAL: dict[str, str] = {
    "journalarticle": "journal-article",
    "conferencepaper": "conference-paper",
    "conferenceproceeding": "conference-paper",
    "preprint": "preprint",
    "dissertation": "thesis",
    "book": "book-chapter",
    "bookchapter": "book-chapter",
    "report": "report",
    "dataset": "dataset",
    "software": "research-software",
    "computationalnotebook": "research-software",
    "workflow": "research-software",
    "model": "model",
    "poster": "poster",
    "presentation": "presentation",
    "image": "image",
    "audiovisual": "video",
    "event": "meeting-record",
    "text": "",       # says nothing; fall through
    "other": "",      # ditto
    "collection": "",
}


def _norm(value: Any) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _from_zenodo(extra: Mapping[str, Any]) -> str | None:
    entry = extra.get("zenodo_resource_type")
    if not isinstance(entry, Mapping):
        return None
    subtype = _ZENODO_SUBTYPE.get(_norm(entry.get("subtype")).replace(" ", ""))
    if subtype:
        return subtype
    return _ZENODO_TYPE.get(_norm(entry.get("type")).replace(" ", "")) or None


def _from_osti(extra: Mapping[str, Any]) -> str | None:
    return _OSTI_PRODUCT.get(_norm(extra.get("osti_product_type"))) or None


def _from_crossref(extra: Mapping[str, Any]) -> str | None:
    return _CROSSREF_TYPE.get(_norm(extra.get("crossref_type"))) or None


def _from_datacite(extra: Mapping[str, Any]) -> str | None:
    types = extra.get("datacite_types")
    if not isinstance(types, Mapping):
        return None
    specific = _DATACITE_RESOURCE_TYPE.get(_norm(types.get("resourceType")))
    if specific:
        return specific
    return _DATACITE_GENERAL.get(_norm(types.get("resourceTypeGeneral")).replace(" ", "")) or None


#: Most specific vocabulary first, not highest precedence first. Precedence
#: (ADR-0026) settles which source's *value* for a field wins; this settles
#: which source's *vocabulary* is most informative, and Zenodo's is, because it
#: is the only one with a subtype.
_VOCABULARIES = (_from_zenodo, _from_osti, _from_crossref, _from_datacite)


# ---------------------------------------------------------------------------
# Research software, per FAIR4RS
# ---------------------------------------------------------------------------


def research_software_type(effective: Mapping[str, Any]) -> str:
    """``research-software`` or ``other-software``, from research provenance.

    FAIR4RS draws the line at intent — software "created during the research
    process or for a research purpose", as against software merely *used* in
    research. Intent is not in any payload, so the catalogue uses the three
    signals that do travel with a record and that a reader can check:

    * **it has a DOI** — somebody deposited it as a citable research output;
    * **it is attributed to an IEA Wind Task** — it came out of the programme;
    * **it came from a research repository** rather than from a code host —
      Zenodo, OSTI and DataCite hold research deposits by construction;
    * **it reached the catalogue through an IEA Wind route** — an IEA Wind
      GitHub organisation, community or Task page (ADR-0043). Code an IEA Wind
      Task publishes is research software whether or not anyone minted a DOI
      for it, and that is precisely what separates it from a repository that
      merely carries the ``wind-energy`` topic.

    Everything else is ``other-software``. That is what separates ``windIO``,
    ``OpenOA`` and the FAD-Toolset from the wind-adjacent company repositories
    a GitHub topic sweep also finds. It is a rule about evidence, not a
    judgement about quality, and the About page says so.
    """
    if effective.get("doi"):
        return "research-software"
    if effective.get("iea_task"):
        return "research-software"
    if effective.get("_inclusion_basis") == "direct":
        return "research-software"
    systems = set(effective.get("_source_systems") or ())
    if systems - {"github", "ieawind", "wdh"}:
        return "research-software"
    return "other-software"


# ---------------------------------------------------------------------------
# The derivation
# ---------------------------------------------------------------------------


def derive(
    effective: Mapping[str, Any],
    source_systems: list[str] | None = None,
    inclusion_basis: str | None = None,
) -> tuple[str | None, str | None]:
    """``(resource_kind, resource_type)`` for one resolved record.

    Pure and offline: everything it reads is already in the event log. Returns
    the adapter's kind unchanged and a ``None`` type only when the record has no
    kind at all, which is the one case where inventing a type would be a guess.
    """
    kind, resource_type, _ = derive_with_method(effective, source_systems, inclusion_basis)
    return kind, resource_type


def derive_with_method(
    effective: Mapping[str, Any],
    source_systems: list[str] | None = None,
    inclusion_basis: str | None = None,
) -> tuple[str | None, str | None, str | None]:
    """``(kind, type, extraction method)`` — the method being how the TYPE was known.

    ``"api"`` when IEA Wind's listing or a source's own vocabulary named it,
    ``"pattern"`` when a deterministic rule over stored data did (the IEA Wind
    title match, a document's name, the research-software signals), and
    ``None`` when nothing narrower than the record's existing kind was
    available — in which case the type is only as good as the kind, and
    inherits the kind's provenance.

    That distinction is the whole of ADR-0028 applied to a derived field. A
    record whose kind a model guessed, and whose type is merely the generic
    child of that guess, must carry the machine-inferred badge; one whose type
    DataCite stated must not, even if a model guessed the kind.
    """
    kind, resource_type, method, _ = derive_with_evidence(
        effective, source_systems, inclusion_basis
    )
    return kind, resource_type, method


def derive_with_evidence(
    effective: Mapping[str, Any],
    source_systems: list[str] | None = None,
    inclusion_basis: str | None = None,
) -> tuple[str | None, str | None, str | None, dict[str, str] | None]:
    """:func:`derive_with_method`, and the listing that stated the type, if one did.

    The fourth value names the iea-wind.org listing whose type won (step 1),
    for the type's provenance: ``{"listing": <its URL>, "listed_as": <IEA
    Wind's words>}``; ``None`` otherwise.
    """
    extra = effective.get("extra")
    extra = extra if isinstance(extra, Mapping) else {}
    stored_kind = effective.get("resource_kind")

    derived: str | None = None
    method: str | None = None
    listing: dict[str, str] | None = None

    # 1. IEA Wind's own listing.
    listed = listing_type(extra.get("iea_listing"))
    if listed:
        derived, method = listed[0], "api"
        listing = {
            "listing": str(listed[1].get("listing") or ""),
            "listed_as": str(listed[1].get("type") or ""),
        }
    else:
        # 2. The source vocabularies: their answer is what an IEA phrase has to
        # beat, and what tells us whether beating it would be wrong.
        for reader in _VOCABULARIES:
            derived = reader(extra)
            if derived:
                method = "api"
                break

        # 3. The title regex refines a generic registry type, never a specific one.
        iea = iea_publication_type(effective.get("title"))
        if iea and derived not in _UNOVERRIDABLE:
            derived, method = iea, "pattern"

        # …and an iea-wind.org document with no DOI is read by its name too.
        if derived is None and extra.get("wordpress_id") and not effective.get("doi"):
            named = document_name_type(effective.get("title"), extra.get("filename"))
            if named:
                derived, method = named, "pattern"

    if derived is None and stored_kind:
        # 4 and 5. Nothing narrower than the kind was available, so the type is
        # exactly as well-known as the kind is — and inherits its provenance,
        # which is `llm` when Tier 3 read the kind of a document with no DOI.
        derived, method = GENERIC_TYPE_FOR_KIND.get(str(stored_kind)), None

    if derived is None:
        return (stored_kind, None, None, None)

    kind = KIND_OF_TYPE.get(derived, stored_kind)

    if kind == "software":
        view = dict(effective)
        view["_source_systems"] = source_systems or []
        view["_inclusion_basis"] = inclusion_basis
        derived = research_software_type(view)
        kind = "software"
        if listing is None:
            method = "pattern"

    return (kind, derived, method, listing)


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


def check_vocabulary(root: Path | None = None) -> list[str]:
    """Every problem with the vocabulary register, as readable lines.

    Empty means the register and this module agree. The test suite asserts
    that, so a value can never reach a chip without a definition behind it.
    """
    problems: list[str] = []
    vocab = _vocabulary(root)
    kinds = {str(entry["name"]) for entry in vocab.get("resource_kinds", [])}
    types = {str(entry["name"]): entry for entry in vocab.get("resource_types", [])}
    authorities = set(vocab.get("authorities", {}))

    from harvest.models import ACCESS_STATUSES, RESOURCE_KINDS

    for name in RESOURCE_KINDS:
        if name not in kinds:
            problems.append(f"resource_kind {name!r} is in harvest.models but not vocabulary.yaml")
    for name in kinds - set(RESOURCE_KINDS):
        problems.append(f"resource_kind {name!r} is in vocabulary.yaml but not harvest.models")

    statuses = {str(entry["name"]) for entry in vocab.get("access_statuses", [])}
    for name in ACCESS_STATUSES:
        if name not in statuses:
            problems.append(f"access_status {name!r} is in harvest.models but not vocabulary.yaml")

    for name, entry in types.items():
        parent = str(entry.get("kind", ""))
        if parent not in kinds:
            problems.append(f"resource_type {name!r} names unknown kind {parent!r}")
        if not str(entry.get("definition", "")).strip():
            problems.append(f"resource_type {name!r} has no definition")
        authority = entry.get("authority")
        if authority and authority not in authorities:
            problems.append(f"resource_type {name!r} names unknown authority {authority!r}")

    for entry in vocab.get("resource_kinds", []) + vocab.get("access_statuses", []) + vocab.get("terms", []):
        if not str(entry.get("definition", "")).strip():
            problems.append(f"{entry.get('name')!r} has no definition")

    # Every value the mapping tables can produce must be a defined type.
    produced = set(GENERIC_TYPE_FOR_KIND.values())
    for table in (
        _ZENODO_SUBTYPE, _ZENODO_TYPE, _OSTI_PRODUCT, _CROSSREF_TYPE,
        _DATACITE_RESOURCE_TYPE, _DATACITE_GENERAL,
    ):
        produced |= {value for value in table.values() if value}
    produced |= {name for _, name in _IEA_PHRASES}
    produced |= set(_IEA_LISTING.values())
    produced |= {name for _, name in _DOCUMENT_NAMES}
    produced |= {"research-software", "other-software"}
    for name in sorted(produced - set(types)):
        problems.append(f"the derivation can produce {name!r}, which vocabulary.yaml does not define")

    for kind in kinds:
        if kind not in GENERIC_TYPE_FOR_KIND:
            problems.append(f"kind {kind!r} has no generic resource_type to fall back to")

    terms = {str(entry.get("name")) for entry in vocab.get("terms", [])}
    for term, produced_by in sorted(harvest_terms().items()):
        if term not in terms:
            problems.append(f"the harvest produces {produced_by}, whose term {term!r} vocabulary.yaml does not define")

    return problems


def harvest_terms() -> dict[str, str]:
    """``{term: what the harvest produces that a reader is shown by it}``.

    The values outside the type and access registers that reach a reader: each
    is shown under, or labelled by, a term of ``vocabulary.yaml`` (HM-6).
    """
    from harvest.events import METHOD_STRENGTH
    from harvest.inclusion import INCLUSION_BASES
    from harvest.runreport import READ_STATES

    origin = {"api": "origin", "pattern": "derived", "curator": "curator", "llm": "ai-inferred"}
    produced: dict[str, str] = {
        "origin": "a provenance entry on every value",
        "not-recorded": "a value with no provenance entry",
        "iea-task": "iea_task",
        "access-basis": "access_basis",
        "published-at": "published_at",
        "described-by": "source_system",
        "institution": "institution",
    }
    for method in METHOD_STRENGTH:
        produced.setdefault(origin.get(method, method), f"extraction_method {method!r}")
    for basis in INCLUSION_BASES:
        produced.setdefault("not-included" if basis == "none" else "inclusion-basis",
                            f"inclusion_basis {basis!r}")
    for state in READ_STATES:
        produced.setdefault(state, f"the read state {state!r}")
    return produced
