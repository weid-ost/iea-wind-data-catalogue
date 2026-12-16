"""The decoded shape of every extra a record carries.

A record is a CKAN ``package`` dict, so every ``extras`` value is a string
(:mod:`harvest.ckan_compat` refuses anything else). What the string holds is
this module's business: :data:`EXTRA_TYPES` names, for every key in
:data:`harvest.materialize.EXTRA_KEYS`, what the string decodes to, and the
models below are the structured values the site reads with ``jsonExtra``
(``site/src/lib/record.ts``, ``provenance.ts``, ``footnotes.ts``).
``tests/test_record_rules.py`` holds every committed record to them.

**The encoding.** Lists and objects are JSON inside the string, compact and
sorted (:func:`harvest.models.json_extra`); booleans are ``"true"`` and
``"false"``; an empty value is omitted, never written as ``""``, because on a
record page "absent" and "empty" say different things.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from harvest.models import ACCESS_STATUSES, LIFECYCLE_STATES, RESOURCE_KINDS, FieldProvenance

__all__ = [
    "Claim",
    "CuratorNote",
    "EXTRA_TYPES",
    "JSON_EXTRAS",
    "LocalLink",
    "OWNER_ORG_BASES",
    "PublishedAt",
    "RecordAuthor",
    "RecordProvenance",
    "RelatedIdentifier",
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _web(url: str) -> str:
    if not url.startswith(("https://", "http://")):
        raise ValueError(f"{url!r} is not a web link")
    return url


class Claim(_Strict):
    """One piece of evidence that places the work (ADR-0043 §3 as amended, #59),
    derived at materialise time by :func:`harvest.claims.collect`."""

    #: In the reader's words; a route is named by its ``sources.yaml``
    #: ``route_labels`` entry, never by its code (#60).
    label: str = Field(min_length=1)
    #: Where to check it: the community, the Task page, the registry record,
    #: the curator's annotation file, the cited record. Absent only when
    #: :func:`harvest.claims.registry_url` knows no page for the system.
    url: str | None = None
    #: The Task it supports, when it supports one.
    task: str | None = None
    #: ``api``: a source stated it; ``pattern``: matched in the work's own
    #: metadata; ``curator``: an annotation.
    provenance: Literal["api", "pattern", "curator"]
    #: The inclusion limb it counts towards; ``none`` for a generic or retired route.
    basis: Literal["direct", "cites", "cited-by", "none"]
    #: On a route's claim: the route as the log records it, and the source that
    #: reported it, since two sources can run one query and only one retire it.
    #: ``system`` alone names the source of a membership it stated (a Zenodo
    #: community, from ``extra.zenodo_communities``).
    route: str | None = None
    system: str | None = None
    #: On a route's claim: when that source first reported the route for this work.
    first_seen: str | None = None
    #: On a route that does not count.
    discounted: Literal["generic", "retired"] | None = None

    @field_validator("url")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        return None if value is None else _web(value)

    @model_validator(mode="after")
    def _consistent(self) -> "Claim":
        if self.discounted and self.basis != "none":
            raise ValueError("a discounted route counts towards no limb")
        if self.route is not None and self.system is None:
            raise ValueError("a route's claim names the source that reported the route")
        if self.first_seen is not None and self.route is None:
            raise ValueError("only a route's claim is dated")
        if self.discounted and self.route is None:
            raise ValueError("only a route is discounted")
        return self


class PublishedAt(_Strict):
    """One place that holds the work or a copy (#61, :mod:`harvest.published`)."""

    #: A ``vocabulary.yaml`` ``hosts`` name, or a bare hostname the register does not name.
    host: str = Field(min_length=1)
    label: str = Field(min_length=1)
    url: str

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        return _web(value)


class RecordAuthor(_Strict):
    name: str = Field(min_length=1)
    given: str | None = None
    family: str | None = None
    orcid: str | None = None
    affiliation: str | None = None


class CuratorNote(_Strict):
    """A note a curator wrote, shown beside the value it is about, which stays
    verbatim (ADR-0038, fixture ``x-10``)."""

    note: str = Field(min_length=1)
    field: str | None = None
    added_at: str | None = None
    url: str | None = None


class LocalLink(_Strict):
    url: str
    label: str | None = None


class RelatedIdentifier(_Strict):
    identifier: str
    identifier_type: str
    relation: str


#: What an inferred ``owner_org`` was matched from (:mod:`harvest.institutions`);
#: ``extra.<key>`` names a research-organisation field a source states.
OWNER_ORG_BASES = frozenset({
    "publisher", "container", "first-author-affiliation", "author-affiliation",
    "github-owner", "fallback",
})


class RecordProvenance(FieldProvenance):
    """One field's entry in ``extras.provenance``: how the value shown came to be known.

    Beyond :class:`~harvest.models.FieldProvenance`, a record's entry may name
    the IEA Wind listing that stated a ``resource_type`` (``listing``, its URL;
    ``listed_as``, IEA Wind's words; #56) and what an inferred ``owner_org``
    was matched from (``basis``, #60). A scalar names the one system whose
    value won (``source_system``); a set-valued field names every system that
    contributed to the union (``source_systems``) and never one alone; a
    derived value may name neither.
    """

    listing: str | None = None
    listed_as: str | None = None
    basis: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "RecordProvenance":
        if self.source_system is not None and self.source_systems is not None:
            raise ValueError("an entry names one winning system or a union's systems, not both")
        if (self.listing is None) != (self.listed_as is None):
            raise ValueError("a listing is named with the words it used")
        if self.listing is not None and (self.source_system, self.extraction_method) != ("ieawind", "api"):
            raise ValueError("only IEA Wind's own listing states a type by listing it")
        if self.basis is not None and not (
            self.basis in OWNER_ORG_BASES or re.fullmatch(r"extra\.[a-z_]+", self.basis)
        ):
            raise ValueError(f"{self.basis!r} is not a basis harvest.institutions matches from")
        return self


_Bool = Literal["true", "false"]

#: ``{extra key: what its string decodes to}``. A ``str`` extra is the string
#: itself; anything else is JSON in the string, or a boolean's word.
EXTRA_TYPES: dict[str, Any] = {
    "access_basis": str,
    "access_status": Literal[ACCESS_STATUSES],  # type: ignore[valid-type]
    "alias_dois": list[str],
    "authors": list[RecordAuthor],
    "claims": list[Claim],
    "container": str,
    "curator_notes": list[CuratorNote],
    "doi": str,
    "embargo_date": str,
    "first_seen": str,
    "iea_task": list[str],
    "identity_key": str,
    "identity_kind": Literal["doi", "source", "fragile"],
    "last_seen": str,
    "license_raw": str,
    "license_mapped": _Bool,
    "lifecycle_state": Literal[LIFECYCLE_STATES],  # type: ignore[valid-type]
    "local_links": list[LocalLink],
    "merged_into": str,
    "pinned": _Bool,
    "provenance": dict[str, RecordProvenance],
    "published_at": list[PublishedAt],
    "published_date": str,
    "publisher": str,
    "related_identifiers": list[RelatedIdentifier],
    "report_number": str,
    "inclusion_basis": Literal["direct", "cites", "cited-by", "unassessed", "none"],
    "inclusion_evidence": str,
    "resource_kind": Literal[RESOURCE_KINDS],  # type: ignore[valid-type]
    "resource_type": str,
    "source_id": str,
    "source_key": str,
    "source_system": str,
    "source_systems": list[str],
    "source_url": str,
    "source_urls": list[str],
    "suppressed": _Bool,
    "suppressed_reason": str,
    "withdrawn": _Bool,
    "withdrawn_at": str,
}

#: The extras whose string is JSON.
JSON_EXTRAS = frozenset(
    key for key, kind in EXTRA_TYPES.items()
    if getattr(kind, "__origin__", None) in (list, dict)
)
