"""The staged harvest: fetch, describe, infer, record (ADR-0044).

A harvest is four stages, each its own command and its own workflow step:

``fetch``
    Each source reads its own routes, and nothing else, and writes what it
    read, verbatim, one file per observation. It stops at its turn's deadline,
    or once it has ``max_records`` changed observations pending.
``describe``
    The DOI registries and repositories describe every DOI the fetched
    observations cite and every DOI the catalogue holds that needs it, and the
    citations with no DOI are searched for. One file per answer.
``infer``
    Each source turns what it fetched into observations, using only the files
    the first two stages wrote (and Claude, for a page only a model can
    classify). An observation that needs something the run did not reach is
    deferred, never written half-built.
``record``
    The observations are appended to ``data/events/``, and the records
    materialised, validated and reported. Nothing else writes there.

The stages talk only through the **work directory** (``.harvest/`` by default),
whose every file is written whole or not at all (:func:`write_atomic`) and named
for what it holds, so nothing overwrites anything else. A step that is killed
leaves only complete files behind, and the next stage reads whatever complete
files there are: what the stage before did not reach is simply not there yet.

The work directory outlives the run (the workflow keeps it in the Actions
cache), so what one run fetched and could not finish is **pending** in the
next. A pending observation counts against its source's ``max_records``, so
the backlog cannot grow past it; :func:`reconcile` drops what has since been
recorded, superseded, gone stale or been corrupted. With no work directory at
all a run does the same work, from scratch.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from harvest import config as _config
from harvest.models import RawObservation

__all__ = [
    "STAGES",
    "DEFAULT_MAX_RECORDS",
    "DEFAULT_CARRY_OVER_DAYS",
    "Settings",
    "Deadline",
    "WorkDir",
    "write_atomic",
    "write_json",
    "read_json",
    "item_name",
    "load_settings",
    "reconcile",
]

log = logging.getLogger(__name__)

STAGES = ("fetch", "describe", "infer", "record")

from harvest import DEFAULT_MAX_RECORDS  # noqa: E402  (re-exported: the record cap)

#: How long a fetched observation, a registry's answer or a title search stays
#: usable in the work directory. Past it, the thing is asked again.
DEFAULT_CARRY_OVER_DAYS = 14


@dataclass
class StageTiming:
    """One stage's time: the deadline the code keeps, and the step's hard limit."""

    deadline_minutes: float | None
    step_timeout_minutes: float


@dataclass
class Settings:
    """``sources.yaml -> pipeline``: the limits every stage runs within."""

    max_records: int = DEFAULT_MAX_RECORDS
    carry_over_days: float = DEFAULT_CARRY_OVER_DAYS
    stages: dict[str, StageTiming] = field(default_factory=dict)
    setup_minutes: float = 5
    commit_minutes: float = 3
    margin_minutes: float = 6
    #: Each source's share of the fetch stage, relative to the others'.
    fetch_weights: dict[str, float] = field(default_factory=dict)
    #: Each authority's share of the describe stage (``title-search`` too).
    describe_weights: dict[str, float] = field(default_factory=dict)

    def deadline_seconds(self, stage: str) -> float | None:
        timing = self.stages.get(stage)
        if timing is None or timing.deadline_minutes is None:
            return None
        return float(timing.deadline_minutes) * 60.0


def load_settings(root: Path | None = None) -> Settings:
    """Read ``sources.yaml -> pipeline``; every value has a default."""
    doc = _config.load_yaml(_config.sources_path(root)) or {}
    block = doc.get("pipeline") or {}
    stages = {
        name: StageTiming(
            deadline_minutes=(None if (options or {}).get("deadline_minutes") is None
                              else float(options["deadline_minutes"])),
            step_timeout_minutes=float((options or {}).get("step_timeout_minutes") or 0),
        )
        for name, options in (block.get("stages") or {}).items()
    }
    return Settings(
        max_records=int(block.get("max_records") or DEFAULT_MAX_RECORDS),
        carry_over_days=float(block.get("carry_over_days") or DEFAULT_CARRY_OVER_DAYS),
        stages=stages,
        setup_minutes=float(block.get("setup_minutes") or 5),
        commit_minutes=float(block.get("commit_minutes") or 3),
        margin_minutes=float(block.get("margin_minutes") or 6),
        fetch_weights={str(k): float(v) for k, v in (block.get("fetch_weights") or {}).items()},
        describe_weights={str(k): float(v) for k, v in (block.get("describe_weights") or {}).items()},
    )


# ---------------------------------------------------------------------------
# Deadlines
# ---------------------------------------------------------------------------


class Deadline:
    """A stage's deadline, and each turn's share of what is left of it.

    ``seconds=None`` is no deadline. A turn's share is the time left weighted
    by its weight against the weights of every turn still to come, so a turn
    that finishes early leaves its time to the ones after it, and a slow one
    can take no more than its share from them.
    """

    def __init__(self, seconds: float | None, clock: Callable[[], float] = time.monotonic,
                 ends: float | None = None) -> None:
        self.clock = clock
        self.ends = ends if ends is not None else (None if seconds is None else clock() + seconds)

    def remaining(self) -> float:
        return float("inf") if self.ends is None else max(0.0, self.ends - self.clock())

    def expired(self) -> bool:
        return self.ends is not None and self.clock() >= self.ends

    def share(self, weight: float, weights_left: float) -> "Deadline":
        """This turn's deadline: ``weight / weights_left`` of the time left."""
        if self.ends is None:
            return Deadline(None, self.clock)
        portion = self.remaining() * (weight / weights_left if weights_left > 0 else 1.0)
        return Deadline(None, self.clock, ends=min(self.ends, self.clock() + portion))


# ---------------------------------------------------------------------------
# Files: whole or not at all
# ---------------------------------------------------------------------------


def write_atomic(path: Path, text: str) -> Path:
    """Write ``text`` to ``path`` so that a reader sees all of it or none of it.

    The bytes go to a temporary file in the same directory, are flushed to
    disk, and the file is renamed over ``path``: a process killed at any point
    leaves either the old file, the new one, or a stray temporary file that no
    reader looks at (:meth:`WorkDir.files` skips them).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise
    return path


def write_json(path: Path, data: Any) -> Path:
    return write_atomic(path, json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n")


def read_json(path: Path) -> Any | None:
    """The file's JSON, or ``None`` if it is missing or not JSON."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def _digest(value: str, length: int = 12) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


def slug(value: str) -> str:
    """A filename for ``value``: readable, and unique by its hash."""
    readable = _UNSAFE.sub("-", value).strip("-.")[:60] or "x"
    return f"{readable}~{_digest(value, 10)}"


def item_name(source_id: str, source_key: str) -> str:
    """The file one observation is fetched into: its id, and its change token's hash.

    A newer reading of the same thing has a different token and so a different
    file: nothing is overwritten, and :func:`reconcile` drops the older one.
    """
    return f"{slug(source_id)}~{_digest(source_key)}.json"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# The work directory
# ---------------------------------------------------------------------------


class WorkDir:
    """``.harvest/``: everything the stages hand each other, one file per thing.

    ``fetched/<source>/``      one file per fetched observation (pending until recorded)
    ``described/<authority>/`` one file per DOI an authority was asked about
    ``titles/``                one file per Crossref title search
    ``observations/<source>/`` the infer stage's output, rebuilt every run
    ``fetch-state/``           each source's conditional-GET state, if it read in full
    ``reports/``               each stage's part of the run report
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    @classmethod
    def default(cls, root: Path | None = None) -> "WorkDir":
        return cls(_config.repo_root() / ".harvest" if root is None else Path(root) / ".harvest")

    # -- layout ------------------------------------------------------------
    def dir(self, *parts: str) -> Path:
        return self.root.joinpath(*parts)

    @staticmethod
    def files(directory: Path) -> list[Path]:
        """The complete files in ``directory``, in name order; temporary ones are skipped."""
        if not directory.is_dir():
            return []
        return sorted(p for p in directory.iterdir()
                      if p.is_file() and p.suffix == ".json" and not p.name.startswith("."))

    def sources(self, area: str) -> list[str]:
        directory = self.dir(area)
        return sorted(p.name for p in directory.iterdir() if p.is_dir()) if directory.is_dir() else []

    # -- fetched -----------------------------------------------------------
    def put_fetched(self, raw: RawObservation) -> Path:
        path = self.dir("fetched", raw.source_system, item_name(raw.source_id, raw.source_key))
        return write_json(path, raw.model_dump(mode="json"))

    def fetched(self, source: str) -> list[tuple[Path, RawObservation]]:
        """The newest readable observation fetched for each of ``source``'s ids.

        A carried observation and this run's newer reading of the same thing can
        both be on disk until the record stage tidies up; only the newer counts.
        In fetch order, oldest first.
        """
        newest: dict[str, tuple[Path, RawObservation]] = {}
        for path in self.files(self.dir("fetched", source)):
            data = read_json(path)
            try:
                raw = RawObservation.model_validate(data)
            except Exception:
                continue  # reconcile() removes it
            kept = newest.get(raw.source_id)
            if kept is None or (raw.fetched_at, path.name) > (kept[1].fetched_at, kept[0].name):
                newest[raw.source_id] = (path, raw)
        return sorted(newest.values(), key=lambda pair: (pair[1].fetched_at, pair[0].name))

    def superseded(self, source: str) -> list[Path]:
        """Fetched files a newer reading of the same thing has replaced."""
        keep = {path for path, _ in self.fetched(source)}
        return [path for path in self.files(self.dir("fetched", source)) if path not in keep]

    # -- described ---------------------------------------------------------
    def put_described(self, authority: str, doi: str, outcome: str,
                      raw: RawObservation | None = None, detail: str = "") -> Path:
        entry = {"authority": authority, "doi": doi, "outcome": outcome, "detail": detail,
                 "asked_at": utcnow().isoformat(),
                 "raw": raw.model_dump(mode="json") if raw is not None else None}
        return write_json(self.dir("described", authority, f"{slug(doi)}.json"), entry)

    def described_entry(self, authority: str, doi: str) -> dict[str, Any] | None:
        data = read_json(self.dir("described", authority, f"{slug(doi)}.json"))
        return data if isinstance(data, dict) and data.get("doi") == doi else None

    def described_entries(self, authority: str) -> list[dict[str, Any]]:
        out = []
        for path in self.files(self.dir("described", authority)):
            data = read_json(path)
            if isinstance(data, dict) and data.get("doi"):
                out.append(data)
        return out

    # -- title searches ----------------------------------------------------
    def put_title(self, search: Any) -> Path:
        entry = {**search.as_dict(), "asked_at": utcnow().isoformat()}
        return write_json(self.dir("titles", f"{slug(search.title)}.json"), entry)

    def title_entry(self, title: str) -> Any | None:
        from harvest.registry import TitleSearch

        data = read_json(self.dir("titles", f"{slug(title)}.json"))
        if not isinstance(data, dict) or data.get("title") != title:
            return None
        return TitleSearch.from_dict(data)

    # -- observations (infer's output) -------------------------------------
    def put_observation(self, source: str, entry: Mapping[str, Any]) -> Path:
        mapped = entry["mapped"]
        name = item_name(f"{mapped['identity_key']}|{mapped['source_id']}", mapped["source_key"])
        return write_json(self.dir("observations", source, name), dict(entry))

    def observations(self, source: str) -> list[dict[str, Any]]:
        out = []
        for path in self.files(self.dir("observations", source)):
            data = read_json(path)
            if isinstance(data, dict) and isinstance(data.get("mapped"), dict):
                out.append(data)
        return out

    # -- fetch state and reports -------------------------------------------
    def put_fetch_state(self, source: str, state: Mapping[str, Any]) -> Path:
        return write_json(self.dir("fetch-state", f"{source}.json"), dict(state))

    def fetch_state(self, source: str) -> dict[str, Any] | None:
        data = read_json(self.dir("fetch-state", f"{source}.json"))
        return data if isinstance(data, dict) else None

    def write_report(self, stage: str, data: Mapping[str, Any]) -> Path:
        return write_json(self.dir("reports", f"{stage}.json"), {"stage": stage, **dict(data)})

    def report(self, stage: str) -> dict[str, Any] | None:
        data = read_json(self.dir("reports", f"{stage}.json"))
        return data if isinstance(data, dict) else None

    def clear(self, *parts: str) -> None:
        """Remove one area of the work directory, files and all."""
        directory = self.dir(*parts)
        if not directory.exists():
            return
        for path in sorted(directory.rglob("*"), reverse=True):
            if path.is_file() or path.is_symlink():
                path.unlink()
            else:
                path.rmdir()
        directory.rmdir()


# ---------------------------------------------------------------------------
# Carry-over
# ---------------------------------------------------------------------------


@dataclass
class Carried:
    """What one source carried into this run, and what of it was dropped."""

    pending: int = 0
    recorded: int = 0
    superseded: int = 0
    stale: int = 0
    corrupt: int = 0

    def as_dict(self) -> dict[str, int]:
        return {"pending": self.pending, "dropped_recorded": self.recorded,
                "dropped_superseded": self.superseded, "dropped_stale": self.stale,
                "dropped_corrupt": self.corrupt}


def _stale(stamp: Any, now: datetime, days: float) -> bool:
    when = parse_time(stamp)
    return when is None or now - when > timedelta(days=days)


def reconcile(
    work: WorkDir,
    recorded: Callable[[str, RawObservation], bool],
    carry_over_days: float = DEFAULT_CARRY_OVER_DAYS,
    now: datetime | None = None,
) -> dict[str, Carried]:
    """Tidy what an earlier run left, before this run fetches anything.

    In ``fetched/``, an observation is dropped when it is unreadable, older
    than ``carry_over_days``, superseded by a newer reading of the same thing,
    or already recorded (``recorded(source, raw)``: the event log holds its
    change token). What is left is **pending**, counted per source. Registry
    answers and title searches past ``carry_over_days`` are dropped, so they
    are asked again. The infer stage's output, the fetch states and the stage
    reports belong to one run and are always dropped.
    """
    now = now or utcnow()
    carried: dict[str, Carried] = {}
    for source in work.sources("fetched"):
        counts = carried.setdefault(source, Carried())
        newest: dict[str, tuple[Path, RawObservation]] = {}
        for path in work.files(work.dir("fetched", source)):
            data = read_json(path)
            try:
                raw = RawObservation.model_validate(data)
            except Exception:
                path.unlink()
                counts.corrupt += 1
                continue
            if _stale(raw.fetched_at, now, carry_over_days):
                path.unlink()
                counts.stale += 1
                continue
            kept = newest.get(raw.source_id)
            if kept is not None:
                older, newer = sorted((kept, (path, raw)), key=lambda pair: pair[1].fetched_at)
                older[0].unlink()
                counts.superseded += 1
                newest[raw.source_id] = newer
            else:
                newest[raw.source_id] = (path, raw)
        for path, raw in newest.values():
            try:
                done = recorded(source, raw)
            except Exception:  # a carried observation the adapter cannot read is not pending
                log.warning("could not check carried %s observation %s; dropping it",
                            source, path.name, exc_info=True)
                done = True
            if done:
                path.unlink()
                counts.recorded += 1
            else:
                counts.pending += 1
    for area in ("described", "titles"):
        directory = work.dir(area)
        if not directory.exists():
            continue
        for path in directory.rglob("*.json"):
            data = read_json(path)
            if not isinstance(data, dict) or _stale(data.get("asked_at"), now, carry_over_days):
                path.unlink()
    for area in ("observations", "fetch-state", "reports"):
        work.clear(area)
    return carried


def iter_pending(work: WorkDir, source: str) -> Iterator[RawObservation]:
    for _path, raw in work.fetched(source):
        yield raw
