"""The shapes of the state files the harvest writes and the site reads.

``data/state/last-run.json`` (:class:`LastRun`, written by
:class:`harvest.runreport.RunReport`) and ``data/state/link-check.json``
(:class:`LinkCheck`, written by :class:`harvest.linkcheck.LinkCheckReport`)
are an interface between two programs that cannot import each other: the
harvest is Python, the site is TypeScript (``site/src/lib/state.ts``). These
models are that interface, asserted. ``tests/test_run_report_shape.py`` holds
the committed files, a freshly composed report and the gallery's fixtures to
them, holds :meth:`RunReport.as_dict` to exactly these fields, and holds every
field ``state.ts`` declares to a field here.

Every model forbids fields it does not name, so a field the harvest starts
writing has to be added here, where the test then asks whether the site's
interface knows it.

What the site reads, and for what:

* ``finished_at``: the home page's status card ("last updated"), a warning
  past ``STALE_AFTER_DAYS`` (45) UTC calendar days, counted by the reader's
  browser because the page is rebuilt only after a harvest (fixture ``r-08``).
* ``pending_extraction``: the backlog, on the same card.
* ``sources.<name>.read``, ``last_read`` and ``run_url``: each source a run
  had read and the latest could not, with the date it was last read, and each
  read in part (fixtures ``r-10`` to ``r-13``, #40). A source no run has read
  is absent from ``last_read``.
* ``notices``: the curator's short monthly read; each names its ``type``.
* ``link-check.json -> dead_by_record``: the record page's "source link
  unreachable" note. Never in the record itself: an HTTP status in a
  byte-stable record would churn ``data/records/`` every run.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from harvest.inclusion import INCLUSION_BASES
from harvest.runreport import READ_STATES

__all__ = [
    "Cache",
    "DeadLink",
    "DroppedDoi",
    "LEGACY_FIELDS",
    "LastRun",
    "LinkCheck",
    "Notice",
    "RecordCounts",
    "SourceReport",
    "TaskTable",
    "UnmappedLicense",
]

#: ``2026-12-16T14:20:15Z``: every time the harvest writes is UTC, to the second.
_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def _utc(value: str | None) -> str | None:
    if value is not None and not _UTC.match(value):
        raise ValueError(f"{value!r} is not a UTC timestamp (YYYY-MM-DDTHH:MM:SSZ)")
    return value


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceReport(_Strict):
    """One source's entry in ``sources``: :meth:`SourceResult.as_dict`, as
    :func:`harvest.runreport.compose` extends it, with ``read`` added by
    :meth:`RunReport.add_source`. Every field is optional because a report
    written before a field existed still has to be read (``state.ts``
    ``readState`` falls back from ``read`` to ``reachable``)."""

    enabled: bool | None = None
    reachable: bool | None = None
    implemented: bool | None = None
    #: How completely the run read the source; ``None`` for a disabled one.
    read: Literal[READ_STATES] | None = None  # type: ignore[valid-type]
    seen: int | None = Field(default=None, ge=0)
    fetched: int | None = Field(default=None, ge=0)
    changed: int | None = Field(default=None, ge=0)
    skipped_unchanged: int | None = Field(default=None, ge=0)
    not_modified: int | None = Field(default=None, ge=0)
    #: Observations the run could not finish, and why (ADR-0044).
    deferred: int | None = Field(default=None, ge=0)
    deferred_reasons: dict[str, int] | None = None
    #: Observations pending in the work directory, against ``max_records``.
    pending: int | None = Field(default=None, ge=0)
    #: Why the fetch stopped early (``max_records``, a deadline), or ``""``.
    stopped: str | None = None
    #: What the fetch stage carried over from the last run (``Carried.as_dict``).
    carried: dict[str, int] | None = None
    #: The fetch stage wrote no report on this source: it was stopped first.
    fetch_unreported: bool | None = None
    errors: list[str] | None = None
    #: What the run could not read from a source it reached: non-empty means
    #: the source was read in part (#40).
    unread: list[str] | None = None
    #: This source's turn as a DOI authority in the describe stage
    #: (``harvest.describe.TurnReport.as_dict``).
    describe: dict[str, Any] | None = None


class RecordCounts(_Strict):
    total: int = Field(ge=0)
    written: int = Field(ge=0)
    unchanged: int = Field(ge=0)
    pruned: int = Field(ge=0)


class Cache(_Strict):
    """The Tier-3 extraction cache: a hit is a page the committed cache answered."""

    hits: int = Field(ge=0)
    misses: int = Field(ge=0)
    hit_rate: float = Field(ge=0.0, le=1.0)


class Notice(BaseModel):
    """Something the curator should read. Each kind carries its own fields."""

    model_config = ConfigDict(extra="allow")

    type: str = Field(min_length=1)


class Alarm(BaseModel):
    """An answer a source gave that the harvest refused to believe (#89).

    Each names what was seen and why it was refused (``detail``) and what a
    human should do (``action``); a kind may carry more fields. Non-empty
    ``alarms`` makes ``harvest record`` exit 3 and the workflow's ``alarm``
    job fail, after the run is committed and deployed (ADR-0031 as amended).
    """

    model_config = ConfigDict(extra="allow")

    type: str = Field(min_length=1)
    source: str = Field(min_length=1)
    detail: str = Field(min_length=1)
    action: str = Field(min_length=1)


class DroppedDoi(_Strict):
    """A DOI found in a page that no registry holds: dropped, never recorded."""

    doi: str
    reason: str
    context: str | None = None


class UnmappedLicense(_Strict):
    """A licence the source stated and ``harvest.licenses`` did not recognise:
    the record carries ``notspecified`` and ``license_mapped: "false"``."""

    identity_key: str | None = None
    name: str
    license_raw: str


class _TableRow(_Strict):
    title: str
    doi: str | None = None


class _HeldElsewhere(_TableRow):
    held_as: str
    matched_by: Literal["merge", "version", "title"]


class _Missing(_TableRow):
    doi: str
    #: Dropped this run, deferred by the cap, suppressed by a curator, merged
    #: into an unlisted record, out of scope, or not in the catalogue.
    cause: str


class _Unmatched(_TableRow):
    reason: str


class TaskTable(_Strict):
    """One Task publication table, reconciled against the records the site
    lists (:func:`harvest.tasktables.reconcile`, #41)."""

    url: str
    iea_task: list[str]
    rows: int = Field(ge=0)
    rows_with_doi: int = Field(ge=0)
    #: The table's figure: rows with a DOI that a listed record holds.
    rows_with_doi_held: int = Field(ge=0)
    #: Rows held under their own DOI, counted and not named.
    held: int = Field(ge=0)
    held_under_another_doi: list[_HeldElsewhere]
    missing: list[_Missing]
    unmatched: list[_Unmatched]


#: Fields a report written before the staged pipeline (ADR-0044) carries and
#: :class:`RunReport` no longer writes: ``max_changes`` is ``max_records``'s
#: former name. The next run's report replaces them.
LEGACY_FIELDS = frozenset({"max_changes"})


class LastRun(_Strict):
    """``data/state/last-run.json``: :meth:`harvest.runreport.RunReport.as_dict`."""

    started_at: str
    finished_at: str
    harvest_version: str
    #: The most changed observations one source may have pending (ADR-0044).
    #: Optional only because a report written before ADR-0044 lacks it.
    max_records: int | None = None
    max_changes: int | None = None
    dry_run: bool
    ok: bool
    run_url: str | None
    sources: dict[str, SourceReport]
    #: ``{source: when a run last read it}``; a source no run read is absent.
    last_read: dict[str, str]
    unreachable_sources: list[str]
    records: RecordCounts
    events_appended: int = Field(ge=0)
    notices: list[Notice]
    #: What a human has to look at (#89). Optional only because a report
    #: written before #89 lacks it.
    alarms: list[Alarm] = []
    dropped_dois: list[DroppedDoi]
    unmapped_licenses: list[UnmappedLicense]
    #: ``{inclusion_basis: count}`` (ADR-0043); ``unassessed`` should be zero.
    inclusion: dict[Literal[INCLUSION_BASES], int]  # type: ignore[valid-type]
    cache: Cache
    #: ``{host: pacing, time and counts}``: ``harvest.http.Pacer.report``.
    hosts: dict[str, dict[str, Any]]
    pending_extraction: int = Field(ge=0)
    task_tables: list[TaskTable]
    validation_violations: list[str]

    @field_validator("started_at", "finished_at")
    @classmethod
    def _times(cls, value: str) -> str:
        return _utc(value)

    @field_validator("last_read")
    @classmethod
    def _dates(cls, value: dict[str, str]) -> dict[str, str]:
        for when in value.values():
            _utc(when)
        return value


class DeadLink(_Strict):
    """One URL that failed: :meth:`harvest.linkcheck.LinkStatus.as_dict`."""

    url: str
    ok: bool
    method: str
    status_code: int | None = None
    #: What went wrong when no status came back (a transport error).
    error: str | None = None
    checked_at: str | None = None


class LinkCheck(_Strict):
    """``data/state/link-check.json``: :meth:`harvest.linkcheck.LinkCheckReport.as_dict`.

    The link checker never edits, withdraws or deletes a record: a 404 means
    the page moved, and the record keeps its link."""

    started_at: str
    finished_at: str
    checked: int = Field(ge=0)
    dead: list[DeadLink]
    #: ``{record slug: [dead URL]}``, which the record page reads.
    dead_by_record: dict[str, list[str]]
    unreachable_hosts: list[str]
    #: ``{record slug: [every URL checked]}``.
    records: dict[str, list[str]]
