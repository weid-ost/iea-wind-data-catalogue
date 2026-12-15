"""Identity keys and slugs.

An **identity key** is the catalogue's notion of "the same artifact". It is
derived by a strict three-step preference order:

1. ``10.5281/zenodo.123``      — the lowercase-normalised DOI, when one exists,
                                 after :func:`canonical_doi` has put a version
                                 DOI on its concept DOI.
2. ``zenodo|1234567``          — ``source_system|source_id``, when the source
                                 has a stable identifier of its own.
3. ``hash|<16 hex>``           — a deterministic hash of normalised
                                 title + first author + year. **Fragile.** It
                                 changes if the upstream title is corrected, so
                                 a corrected title creates a second record.
                                 Fixture ``x-06`` exists to keep this honest.

**One artifact, one key, whichever DOI it was found by** (ADR-0042 as amended
by #52 and #63). A repository mints a DOI per deposited version and a *concept*
DOI that resolves to the latest: Zenodo's are two record numbers, figshare's
(DTU Data's) and 4TU.ResearchData's are ``<concept>.v1``, Mendeley Data's
``<concept>.1``. Every adapter that holds a DOI passes it through
:func:`canonical_doi` with the payload it came with, before it calls
:func:`identity_key`: a version DOI is keyed on the concept its registry names,
and becomes one of the record's ``alias_dois``. Nothing is fetched to decide
this; a DOI whose payload says nothing about versions is its own identity
(fixtures ``x-35``, ``dc-11``).

A **slug** is the filesystem- and CKAN-safe rendering of an identity key. It is
the CKAN ``package.name``, the record filename stem (``data/records/<slug>.json``),
the event-log filename stem (``data/events/<slug>.jsonl``) and the site URL segment
(``/record/<slug>/``). It is derived from the identity key **and nothing else**,
so it is stable across metadata edits: a retitled dataset keeps its URL.

Diacritics are transliterated, never dropped: ``Søren`` -> ``soren``,
``Müller`` -> ``muller`` (fixture ``zen-10``). Display text keeps them.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Mapping

__all__ = [
    "IdentityError",
    "MAX_SLUG_LENGTH",
    "ZENODO_DOI",
    "CanonicalDoi",
    "canonical_doi",
    "concepts_stated",
    "is_suffixed_version",
    "alias_order",
    "identity_key",
    "identity_kind",
    "slugify",
    "slug_for_identity",
    "disambiguated_slug",
    "normalise_title",
    "normalise_author",
    "fragile_identity_key",
]


class IdentityError(ValueError):
    """Raised when no identity key can be derived from the inputs given."""


#: CKAN caps ``package.name`` at 100 characters.
MAX_SLUG_LENGTH = 100

#: Characters NFKD will not decompose; map them explicitly.
_TRANSLITERATIONS = {
    "ø": "o", "Ø": "o",
    "æ": "ae", "Æ": "ae",
    "œ": "oe", "Œ": "oe",
    "å": "a", "Å": "a",
    "ß": "ss",
    "đ": "d", "Đ": "d",
    "ð": "d", "Ð": "d",
    "þ": "th", "Þ": "th",
    "ł": "l", "Ł": "l",
    "ı": "i", "İ": "i",
    "ħ": "h", "Ħ": "h",
    "ŋ": "n", "Ŋ": "n",
    "ĸ": "k",
    "µ": "u",
    "№": "no",
    "&": " and ",
    "'": "", "’": "",
}

_SLUG_STRIP_RE = re.compile(r"[^a-z0-9_-]+")
_SLUG_COLLAPSE_RE = re.compile(r"-{2,}")
_WHITESPACE_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)


def _transliterate(text: str) -> str:
    """Fold a Unicode string to ASCII, expanding what NFKD cannot decompose."""
    for source, target in _TRANSLITERATIONS.items():
        text = text.replace(source, target)
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return stripped.encode("ascii", "ignore").decode("ascii")


def slugify(text: str, max_length: int = MAX_SLUG_LENGTH) -> str:
    """Transliterate ``text`` to a CKAN-legal slug: ``[a-z0-9_-]``, 2-100 chars.

    ``Søren Ø. Müller`` -> ``soren-o-muller`` (fixture ``zen-10``).

    An empty or wholly non-Latin input yields ``""``; callers must supply a
    fallback (``slug_for_identity`` always does).
    """
    folded = _transliterate(str(text)).lower()
    folded = folded.replace("/", "-").replace(".", "-").replace("|", "-")
    folded = folded.replace(" ", "-").replace("\t", "-")
    folded = _SLUG_STRIP_RE.sub("-", folded)
    folded = _SLUG_COLLAPSE_RE.sub("-", folded).strip("-_")
    if len(folded) > max_length:
        folded = folded[:max_length].rstrip("-_")
    return folded


def normalise_title(title: str) -> str:
    """Lowercase, strip punctuation and collapse whitespace, for hashing only."""
    folded = _transliterate(str(title)).lower()
    folded = _PUNCT_RE.sub(" ", folded)
    return _WHITESPACE_RE.sub(" ", folded).strip()


def normalise_author(author: str) -> str:
    """Normalise an author string to ``surname`` for hashing only.

    Accepts ``Müller, Søren`` and ``Søren Müller`` and yields ``muller`` for
    both. Deliberately crude: this feeds the fragile identity path only.
    """
    text = str(author).strip()
    if not text:
        return ""
    if "," in text:
        surname = text.split(",", 1)[0]
    else:
        surname = text.split()[-1]
    return normalise_title(surname).replace(" ", "")


def fragile_identity_key(title: str, first_author: str = "", year: str | int = "") -> str:
    """The last-resort identity key: ``hash|<16 hex>`` (fixture ``x-06``).

    Fragile by construction — see the module docstring. Always logged as such
    by the caller so the population using it stays visible in the run report.
    """
    payload = "\x1f".join(
        (
            normalise_title(title),
            normalise_author(first_author),
            str(year or "").strip(),
        )
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return f"hash|{digest}"


#: A Zenodo DOI, ``10.5281/zenodo.<record id>``, or the same on ``10.5072``, the
#: DataCite test prefix Zenodo's sandbox mints and the invented fixtures wear.
ZENODO_DOI = re.compile(r"^10\.(?:5281|5072)/zenodo\.(\d+)$")

#: What a repository appends to a concept DOI to name one of its versions:
#: ``.v1`` (figshare and DTU Data, 4TU.ResearchData) or ``.1`` (Mendeley Data).
_VERSION_SUFFIX = re.compile(r"v?(\d+)")

#: DataCite's relations between a concept and its versions: a version
#: ``IsVersionOf`` its concept, a concept ``HasVersion`` each version.
IS_VERSION_OF, HAS_VERSION = "isversionof", "hasversion"

#: figshare's name for the concept, which DTU Data's records use: a version DOI
#: ``IsIdenticalTo`` the DOI that resolves to the latest version.
IS_IDENTICAL_TO = "isidenticalto"

#: The relations that make a DOI and the same DOI with a version suffix one work
#: in two versions, whichever of the two states it and whichever way round, for
#: the suffix says which is the version: 4TU.ResearchData's concept states
#: ``IsVersionOf`` its own ``.v1``. ``IsNewVersionOf`` and ``IsPreviousVersionOf``
#: relate one version to another, never a version to its concept.
_SUFFIX_RELATIONS = frozenset({IS_VERSION_OF, HAS_VERSION, IS_IDENTICAL_TO})


def is_suffixed_version(version: str, concept: str) -> bool:
    """Is ``version`` the DOI ``concept`` with a version suffix, ``.v1`` or ``.1``?

    Both are normalised DOIs. The shape alone proves nothing, for
    ``10.1016/j.renene.2025.123424`` has it too: it says which of two DOIs is
    the version once a registry has related the two.
    """
    head, dot, tail = version.rpartition(".")
    return bool(dot) and head == concept and _VERSION_SUFFIX.fullmatch(tail) is not None


@dataclass(frozen=True)
class CanonicalDoi:
    """The DOI a record is keyed on, and the version DOIs one observation names for it."""

    #: The DOI to key the record on: the concept DOI, when the DOI given was a version.
    doi: str | None
    #: Version DOIs of that record the observation names: the DOI given, when it
    #: was a version, or the versions a concept's registry record declares.
    aliases: tuple[str, ...] = ()


def _relations(payload: Any) -> list[tuple[str, str]]:
    """``(relation, DOI)`` for each DOI a record relates itself to, the relation lowercased.

    Read from DataCite's ``relatedIdentifiers``, in a listing item
    (``attributes``) or a ``/dois/<doi>`` response (``data.attributes``), and
    from the catalogue's own ``related_identifiers``, in a scraped ``source``
    block or a resolved record, so that one rule reads what an adapter has just
    fetched and what the event log already holds.
    """
    from harvest.doi import normalise_doi  # local import: avoids a cycle

    if not isinstance(payload, Mapping):
        return []
    attributes = payload.get("attributes")
    if not isinstance(attributes, Mapping):
        data = payload.get("data")
        attributes = data.get("attributes") if isinstance(data, Mapping) else None
    stated = [
        (item.get("relationType"), item.get("relatedIdentifier"), item.get("relatedIdentifierType"))
        for item in _listed(attributes.get("relatedIdentifiers") if attributes else None)
    ] + [
        (item.get("relation"), item.get("identifier"), item.get("identifier_type"))
        for item in _listed(payload.get("related_identifiers"))
    ]
    found: list[tuple[str, str]] = []
    for relation, target, kind in stated:
        if str(kind or "").strip().upper() != "DOI":
            continue
        name = re.sub(r"[\s_-]", "", str(relation or "")).lower()
        doi = normalise_doi(target)
        if name and doi and (name, doi) not in found:
            found.append((name, doi))
    return found


def _listed(value: Any) -> list[Mapping[str, Any]]:
    return [item for item in value if isinstance(item, Mapping)] if isinstance(value, list) else []


def _held(others: Mapping[str, Any] | None, own: str) -> dict[str, Any]:
    """The other records the caller holds, by normalised DOI, without ``own``."""
    from harvest.doi import normalise_doi  # local import: avoids a cycle

    held: dict[str, Any] = {}
    for doi, payload in (others or {}).items():
        key = normalise_doi(doi)
        if key and key != own and isinstance(payload, Mapping):
            held.setdefault(key, payload)
    return held


def _names_its_concept(
    own: str, relation: str, target: str, held: Mapping[str, Any], is_a_concept: bool = False
) -> bool:
    """Does ``own``'s record, stating ``relation`` of ``target``, name ``target`` as its concept?

    ``is_a_concept``: ``own``'s record declares ``HasVersion``, so it is a
    Zenodo concept, and an ``IsVersionOf`` beside it is its depositor's,
    pointing at a separate deposit (HM-2).
    """
    if relation == IS_VERSION_OF:
        return bool(
            # Zenodo's own convention: a version's IsVersionOf names its concept.
            (ZENODO_DOI.match(own) and ZENODO_DOI.match(target) and not is_a_concept)
            # The version DOI is the concept's with a version suffix (Mendeley Data).
            or is_suffixed_version(own, target)
            # The concept declares it back.
            or (HAS_VERSION, own) in _relations(held.get(target))
        )
    # figshare's: the version is identical to the DOI that resolves to the latest.
    return relation == IS_IDENTICAL_TO and is_suffixed_version(own, target)


def _names_its_version(own: str, relation: str, target: str, held: Mapping[str, Any]) -> bool:
    """Does ``own``'s record, stating ``relation`` of ``target``, name ``target`` as its version?"""
    if relation in _SUFFIX_RELATIONS and is_suffixed_version(target, own):
        return True
    return relation == HAS_VERSION and bool(
        # A Zenodo concept's record declares every version.
        (ZENODO_DOI.match(own) and ZENODO_DOI.match(target))
        # The version names it back.
        or (IS_VERSION_OF, own) in _relations(held.get(target))
    )


def concepts_stated(
    doi: str, payload: Any = None, others: Mapping[str, Any] | None = None
) -> list[str]:
    """Every concept a record's own statements name for it, in the order stated.

    A statement counts only where the registry makes it a concept relation
    (:func:`canonical_doi`). :func:`canonical_doi` keys the record on the one
    concept when there is exactly one; two are no statement to act on.
    """
    from harvest.doi import normalise_doi  # local import: avoids a cycle

    own = normalise_doi(doi)
    if not own:
        return []
    held = _held(others, own)
    relations = _relations(payload)
    is_a_concept = any(relation == HAS_VERSION for relation, _ in relations)
    found: list[str] = []
    for relation, target in relations:
        if target != own and target not in found and _names_its_concept(
            own, relation, target, held, is_a_concept
        ):
            found.append(target)
    return found


def _versions_stated(own: str, payload: Any, held: Mapping[str, Any]) -> list[str]:
    found: list[str] = []
    for relation, target in _relations(payload):
        if target != own and target not in found and _names_its_version(own, relation, target, held):
            found.append(target)
    return found


def alias_order(doi: str) -> tuple[int, str | int, int, str]:
    """Sort key for a record's other DOIs, oldest first.

    Zenodo's by record number; another repository's by the concept they are a
    version of and their version number, so ``.v2`` comes before ``.v10``; the
    rest as written.
    """
    match = ZENODO_DOI.match(doi)
    if match:
        return (0, int(match.group(1)), 0, doi)
    head, dot, tail = doi.rpartition(".")
    number = _VERSION_SUFFIX.fullmatch(tail) if dot else None
    return (1, head, int(number.group(1)), doi) if number else (1, doi, -1, doi)


def canonical_doi(
    doi: str | None,
    payload: Mapping[str, Any] | None = None,
    others: Mapping[str, Any] | None = None,
) -> CanonicalDoi:
    """The DOI to key a record on, read from what its registry states.

    A **version DOI is keyed on its concept DOI** wherever the registry says so,
    whichever repository minted it (#52 for Zenodo, #63 for the rest):

    * a Zenodo record's ``conceptdoi``;
    * a DataCite ``IsVersionOf`` naming the concept, in a listing item
      (``attributes``), a ``/dois/<doi>`` response (``data.attributes``) or a
      scraped ``source`` block, where the registry makes it a concept: both are
      Zenodo DOIs (Zenodo's convention), or the version is the concept's DOI
      with a version suffix (``.v1``, ``.1``), or the concept's own record
      declares ``HasVersion`` back;
    * a DataCite ``IsIdenticalTo`` naming the version's own DOI less its
      suffix (figshare's way, which DTU Data's records use);
    * nothing in the version's own record, when the concept's record, among
      ``others``, relates the two and the version is the concept's DOI with a
      version suffix: 4TU.ResearchData's concept states ``IsVersionOf`` its own
      ``.v1``, whose record names no concept.

    ``IsNewVersionOf`` and ``IsPreviousVersionOf`` relate one version to
    another, and are never read as a concept. The version DOI comes back as
    the concept's alias. A concept's record names its versions the same ways
    (a Zenodo concept's ``HasVersion``; any relation to its DOI with a version
    suffix; a ``HasVersion`` the version's record answers), and so do the
    versions among ``others`` that name it: those come back as its aliases. A
    DOI whose registry says nothing about versions, or names two concepts, is
    its own identity, unless exactly one of the two is the concept whose
    record, among ``others``, declares ``HasVersion`` back. A Zenodo record
    that declares ``HasVersion`` is a concept, and its ``IsVersionOf`` (its
    depositor's, of another deposit) names no concept (HM-2).

    ``others`` are other registry records the caller already holds, by DOI:
    the other items of a listing, or the versions an adapter folded into one
    observation. Pure: nothing is fetched (fixtures ``x-35``, ``dc-11``).
    """
    from harvest.doi import normalise_doi  # local import: avoids a cycle

    own = normalise_doi(doi)
    if not own:
        return CanonicalDoi(None)
    payload = payload if isinstance(payload, Mapping) else {}
    held = _held(others, own)

    if "conceptdoi" in payload:  # a Zenodo record: every one of them is a version
        concept = normalise_doi(payload.get("conceptdoi"))
        if concept and concept != own:
            return CanonicalDoi(concept, (own,))
        return CanonicalDoi(own)

    concepts = concepts_stated(own, payload, held)
    if len(concepts) > 1:
        # A depositor's IsVersionOf an earlier deposit beside Zenodo's own:
        # the concept is the one whose record answers HasVersion (HM-2).
        concepts = [c for c in concepts if (HAS_VERSION, own) in _relations(held.get(c))] or concepts
    if len(concepts) == 1:
        return CanonicalDoi(concepts[0], (own,))
    if concepts:
        return CanonicalDoi(own)  # two concepts stated: no statement to act on

    # A version whose own record is silent: its concept's record names it.
    head = own.rpartition(".")[0]
    if is_suffixed_version(own, head) and own in _versions_stated(head, held.get(head), {own: payload}):
        return CanonicalDoi(head, (own,))

    versions = _versions_stated(own, payload, held)
    # A version the caller holds, the record's DOI with a version suffix, that
    # names the record as its concept: Mendeley Data's and DTU Data's concepts
    # name no version, their versions name them. (A Zenodo concept's own record
    # declares every version, so no other is read for one.)
    for other, statement in held.items():
        if other not in versions and is_suffixed_version(other, own) and concepts_stated(
            other, statement, {own: payload}
        ) == [own]:
            versions.append(other)
    return CanonicalDoi(own, tuple(sorted(versions, key=alias_order)))


def identity_key(
    *,
    doi: str | None = None,
    source_system: str | None = None,
    source_id: str | None = None,
    title: str | None = None,
    first_author: str | None = None,
    year: str | int | None = None,
) -> str:
    """Derive the identity key, preferring DOI > source id > fragile hash.

    ``doi`` is normalised here (case, prefixes, trailing punctuation) via
    :func:`harvest.doi.normalise_doi`, so ``10.5281/ZENODO.123``,
    ``https://doi.org/10.5281/zenodo.123`` and ``doi:10.5281/zenodo.123.``
    all produce one identity (fixture ``dc-05``).

    Raises :class:`IdentityError` when nothing usable was supplied.
    """
    from harvest.doi import normalise_doi  # local import: avoids a cycle

    if doi:
        normalised = normalise_doi(doi)
        if normalised:
            return normalised

    if source_system and source_id:
        system = str(source_system).strip().lower()
        identifier = str(source_id).strip()
        if system and identifier:
            return f"{system}|{identifier}"

    if title:
        return fragile_identity_key(title, first_author or "", year or "")

    raise IdentityError(
        "cannot derive an identity key: need a DOI, a source_system+source_id, "
        "or at minimum a title"
    )


def identity_kind(key: str) -> str:
    """``'doi'`` | ``'source'`` | ``'fragile'`` — which rule produced ``key``."""
    if key.startswith("hash|"):
        return "fragile"
    if key.startswith("10.") and "/" in key:
        return "doi"
    if "|" in key:
        return "source"
    return "source"


def slug_for_identity(key: str) -> str:
    """Render an identity key as its slug — the CKAN name and file stem.

    ``10.5281/zenodo.123``  -> ``doi-10-5281-zenodo-123``
    ``zenodo|1234567``      -> ``zenodo-1234567``
    ``hash|ab12cd34...``    -> ``hash-ab12cd34...``

    Over-long keys (long OSTI paths, long DOI suffixes) are truncated and given
    an 8-hex suffix of the full key.

    **This mapping is not injective, and pretending otherwise was the bug**
    (site-07). :func:`slugify` folds ``.``, ``/``, ``:``, ``|`` and every other
    non-``[a-z0-9_-]`` character to ``-``, so ``10.2314/KXP:1790028361``,
    ``10.2314/KXP.1790028361`` and ``10.2314/KXP-1790028361`` — three DOIs a
    registry may legitimately mint, and the first of which is a live record in
    this catalogue — all render to ``doi-10-2314-kxp-1790028361``. Truncation
    was given a hash suffix; collision was not, so the second identity to
    arrive simply got no record file and failed the run.

    Suffixing *every* slug would be injective and would also rewrite every URL
    in the catalogue for a case that occurs roughly never, so the resolution
    lives where the ambiguity is actually observable: the event log knows which
    identity owns which file, and :func:`harvest.events.event_path` hands a
    late arrival its :func:`disambiguated_slug` instead of refusing it. First
    writer keeps the plain slug — so no existing URL moves — and the loser gets
    a stable, distinct one rather than being dropped.
    """
    kind = identity_kind(key)
    prefix = "doi-" if kind == "doi" else ""
    body = slugify(prefix + key, max_length=MAX_SLUG_LENGTH)
    if not body:
        body = "record"
    if len(body) < 2:
        body = f"{body}-record"
    if len(slugify(prefix + key, max_length=10_000)) > MAX_SLUG_LENGTH:
        body = _with_digest(body, key)
    return body


def _with_digest(body: str, key: str) -> str:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
    return f"{body[: MAX_SLUG_LENGTH - 9].rstrip('-_')}-{digest}"


def disambiguated_slug(key: str) -> str:
    """The slug this identity takes when another already owns its plain one.

    Deterministic in the key alone (an 8-hex sha256 suffix), so a record that
    lands here keeps its URL for as long as the collision stands — and, because
    the suffix is derived from the *identity key* rather than from arrival
    order, replaying the whole event log reproduces the same allocation.
    """
    return _with_digest(slug_for_identity(key), key)
