"""The shape of one line of ``data/events/<slug>.jsonl``, as a schema.

:class:`harvest.models.Event` is what the code reads and writes, and it is
deliberately permissive: a reader must survive any line an older version wrote.
The models here are the stricter statement of what a line *is* — one per
``event_type`` — and ``tests/test_event_log_shape.py`` holds every committed line,
and every line the convenience writers in :mod:`harvest.events` produce, to them.

What each kind of line carries:

``scraped``
    One source system's account of the work: ``source_system``, its
    ``source_id`` and ``source_key`` (the change token, ADR-0026), the
    ``source`` namespace verbatim (a valid :class:`~harvest.models.SourceNamespace`),
    its ``provenance``, and ``discovered_via``, the routes it came through
    (ADR-0043). ``local`` is empty: a scrape never annotates. The actor is
    ``harvest/<source_system>``. The identity is the DOI the scrape states, or,
    where it states none, ``<source_system>|<source_id>`` (identity rules 1 and
    2, :mod:`harvest.identity`); a GitHub repository is always
    ``github|<owner>/<repo>``, whatever DOI its README's badge names (#53).
``annotated``
    An additive ``local`` change and nothing else (ADR-0038): no ``source``, no
    source system, no route. Written by a curator (``curator`` or
    ``curator:<name>``), who sets only :data:`~harvest.models.LOCAL_CURATOR_FIELDS`
    and gives a reason with every suppression; by the reconciler
    (``reconcile``); or by a one-off migration (``migration``).
``withdrawn``
    A positive assertion that the work vanished upstream (ADR-0027), by a source
    system (``harvest/<system>``) or by hand (``harvest``, no system).
``displacement_notice`` / ``pin_notice`` / ``merge_proposal``
    A ``notice`` payload and nothing else, raised by the reconciler.

Every line: ``observed_at`` is *our* observation time, ISO 8601 UTC to the
second with a ``Z``; ``identity_key`` is in its canonical form; routes are
``"<kind>:<value>"``.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    field_validator,
    model_validator,
)

from harvest.models import (
    ACCESS_STATUSES,
    LOCAL_CURATOR_FIELDS,
    LOCAL_RECONCILER_FIELDS,
    RESOURCE_KINDS,
    FieldProvenance,
    LocalNamespace,
    SourceNamespace,
)

__all__ = [
    "OBSERVED_AT_PATTERN",
    "ROUTE_PATTERN",
    "ScrapedLine",
    "AnnotatedLine",
    "WithdrawnLine",
    "NoticeLine",
    "EventLine",
    "EVENT_LINE",
    "check_identity_key",
]

#: ``2026-08-24T03:11:07Z``: UTC, second precision, ``Z`` (:func:`harvest.models.utcnow`).
OBSERVED_AT_PATTERN = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"
#: ``community:iea_wind_task_43``, ``query:"IEA Wind Task"``, ``describe:doi``.
ROUTE_PATTERN = r"^[a-z][a-z-]*:\S.*$"
#: An ISO 8601 date, year-only and year-month allowed; never a fabricated month (cr-02).
_PUBLISHED_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2}(T[\d:.]+Z?)?)?)?$")
_FRAGILE = re.compile(r"^hash\|[0-9a-f]{16}$")
_SYSTEM = re.compile(r"^[a-z]+$")

ObservedAt = Annotated[str, StringConstraints(pattern=OBSERVED_AT_PATTERN)]
Route = Annotated[str, StringConstraints(pattern=ROUTE_PATTERN)]
NonEmpty = Annotated[str, StringConstraints(min_length=1)]
Empty = Annotated[dict[str, Any], Field(max_length=0)]
NoRoutes = Annotated[list[str], Field(max_length=0)]


def check_identity_key(key: str) -> str:
    """``key`` in its canonical form, or ``ValueError``.

    A DOI is stored as :func:`harvest.doi.normalise_doi` renders it; a source
    key is ``<system>|<id>`` with a lower-case system; a fragile key is
    ``hash|<16 hex>``.
    """
    from harvest.doi import normalise_doi
    from harvest.identity import identity_kind

    kind = identity_kind(key)
    if kind == "doi":
        if normalise_doi(key) != key:
            raise ValueError(f"DOI identity {key!r} is not in its normalised form")
    elif kind == "fragile":
        if not _FRAGILE.match(key):
            raise ValueError(f"fragile identity {key!r} is not hash|<16 hex>")
    else:
        system, _, identifier = key.partition("|")
        if not _SYSTEM.match(system) or not identifier.strip() or identifier != identifier.strip():
            raise ValueError(f"source identity {key!r} is not <system>|<id>")
    return key


IdentityKey = Annotated[str, Field(min_length=1)]


class _Line(BaseModel):
    """What every line has."""

    model_config = ConfigDict(extra="forbid")

    observed_at: ObservedAt
    identity_key: IdentityKey
    provenance: dict[str, FieldProvenance] = Field(default_factory=dict)
    actor: NonEmpty
    note: str | None = None

    @field_validator("identity_key")
    @classmethod
    def _canonical_identity(cls, value: str) -> str:
        return check_identity_key(value)


def _registered(system: str) -> str:
    """``system`` is an adapter's ``source_name``: ``harvest/adapters/<system>.py`` registers it."""
    import importlib

    from harvest.adapters import ADAPTERS

    if system not in ADAPTERS and _SYSTEM.match(system):
        try:
            importlib.import_module(f"harvest.adapters.{system}")
        except ImportError:
            pass
    if system not in ADAPTERS:
        raise ValueError(f"{system!r} is not a registered adapter's source_name")
    return system


class ScrapedLine(_Line):
    event_type: Literal["scraped"]
    source_system: NonEmpty
    source_id: NonEmpty
    source_key: NonEmpty
    source: dict[str, Any]
    local: Empty = Field(default_factory=dict)
    discovered_via: list[Route] = Field(default_factory=list)

    @field_validator("source_system")
    @classmethod
    def _known_system(cls, value: str) -> str:
        return _registered(value)

    @field_validator("source")
    @classmethod
    def _source_namespace(cls, value: dict[str, Any]) -> dict[str, Any]:
        """A valid ``SourceNamespace``, its vocabularies and formats held."""
        from harvest.doi import normalise_doi
        from harvest.licenses import LICENSE_IDS

        SourceNamespace.model_validate(value)
        kind = value.get("resource_kind")
        if kind is not None and kind not in RESOURCE_KINDS:
            raise ValueError(f"source.resource_kind {kind!r} is not one of {RESOURCE_KINDS}")
        access = value.get("access_status")
        if access is not None and access not in ACCESS_STATUSES:
            raise ValueError(f"source.access_status {access!r} is not one of {ACCESS_STATUSES}")
        licence = value.get("license_id")
        if licence is not None and licence not in LICENSE_IDS:
            raise ValueError(f"source.license_id {licence!r} is not in the licence register")
        date = value.get("published_date")
        if date is not None and not _PUBLISHED_DATE.match(str(date)):
            raise ValueError(f"source.published_date {date!r} is not ISO 8601")
        doi = value.get("doi")
        if doi is not None and normalise_doi(doi) != doi:
            raise ValueError(f"source.doi {doi!r} is not normalised")
        for alias in value.get("alias_dois") or []:
            if normalise_doi(alias) != alias:
                raise ValueError(f"source.alias_dois member {alias!r} is not normalised")
        return value

    @model_validator(mode="after")
    def _keyed_and_signed(self) -> "ScrapedLine":
        if self.actor != f"harvest/{self.source_system}":
            raise ValueError(f"a {self.source_system} scrape is signed {self.actor!r}")
        doi = self.source.get("doi")
        if self.source_system == "github":
            # Keyed on the repository whatever its README's badge names: the
            # badge's deposit is another artifact, joined by a relation (#53).
            if self.identity_key != f"github|{self.source_id}":
                raise ValueError(f"a repository is keyed github|{self.source_id}, not {self.identity_key!r}")
        elif doi:
            if self.identity_key != doi:
                raise ValueError(
                    f"a scrape stating DOI {doi!r} is keyed {self.identity_key!r}, not on it"
                )
        elif not _FRAGILE.match(self.identity_key) and (
            self.identity_key != f"{self.source_system}|{self.source_id}"
        ):
            raise ValueError(
                f"a scrape stating no DOI is keyed {self.identity_key!r}, "
                f"not {self.source_system}|{self.source_id}"
            )
        return self


_ANNOTATION_ACTOR = re.compile(r"^(curator(:\S+)?|reconcile|migration)$")


class AnnotatedLine(_Line):
    event_type: Literal["annotated"]
    local: dict[str, Any] = Field(min_length=1)
    source: Empty = Field(default_factory=dict)
    discovered_via: NoRoutes = Field(default_factory=list)

    @field_validator("actor")
    @classmethod
    def _who(cls, value: str) -> str:
        if not _ANNOTATION_ACTOR.match(value):
            raise ValueError(f"an annotation's actor is curator[:name], reconcile or migration, not {value!r}")
        return value

    @field_validator("local")
    @classmethod
    def _local_namespace(cls, value: dict[str, Any]) -> dict[str, Any]:
        LocalNamespace.model_validate(value)
        unknown = set(value) - LOCAL_CURATOR_FIELDS - LOCAL_RECONCILER_FIELDS
        if unknown:
            raise ValueError(f"local fields no annotation may set: {sorted(unknown)}")
        kind = value.get("resource_kind")
        if kind is not None and kind not in RESOURCE_KINDS:
            raise ValueError(f"local.resource_kind {kind!r} is not one of {RESOURCE_KINDS}")
        access = value.get("access_status")
        if access is not None and access not in ACCESS_STATUSES:
            raise ValueError(f"local.access_status {access!r} is not one of {ACCESS_STATUSES}")
        for link in value.get("links") or []:
            if not (isinstance(link, dict) and link.get("url")):
                raise ValueError(f"a local link is {{url, label}}, not {link!r}")
        for entry in value.get("curator_notes") or []:
            if not (isinstance(entry, dict) and entry.get("note")):
                raise ValueError(f"a curator note is {{field?, note, added_at?}}, not {entry!r}")
        return value

    @model_validator(mode="after")
    def _curators_annotate(self) -> "AnnotatedLine":
        if self.actor.startswith("curator"):
            beyond = set(self.local) - LOCAL_CURATOR_FIELDS
            if beyond:
                raise ValueError(f"a curator may not set {sorted(beyond)}")
            if self.local.get("suppressed") is True and not str(
                self.local.get("suppressed_reason") or ""
            ).strip():
                raise ValueError("a curator's suppression must say why (suppressed_reason)")
        return self


class WithdrawnLine(_Line):
    event_type: Literal["withdrawn"]
    source_system: str | None = None
    source: Empty = Field(default_factory=dict)
    local: Empty = Field(default_factory=dict)
    discovered_via: NoRoutes = Field(default_factory=list)

    @model_validator(mode="after")
    def _signed(self) -> "WithdrawnLine":
        expected = f"harvest/{self.source_system}" if self.source_system else "harvest"
        if self.actor != expected:
            raise ValueError(f"a withdrawal by {self.source_system!r} is signed {self.actor!r}")
        return self


class NoticeLine(_Line):
    event_type: Literal["displacement_notice", "pin_notice", "merge_proposal"]
    notice: dict[str, Any] = Field(min_length=1)
    source: Empty = Field(default_factory=dict)
    local: Empty = Field(default_factory=dict)
    discovered_via: NoRoutes = Field(default_factory=list)
    actor: Literal["reconcile"]


EventLine = Annotated[
    Union[ScrapedLine, AnnotatedLine, WithdrawnLine, NoticeLine],
    Field(discriminator="event_type"),
]

#: ``EVENT_LINE.validate_python(json.loads(line))`` — the check, for one line.
EVENT_LINE: TypeAdapter[Any] = TypeAdapter(EventLine)
