"""``data/state/last-run.json`` — the heartbeat, and the only run-level output.

It does two jobs at once, and the second is the reason it is non-negotiable:

1. It is the **freshness banner** the site renders. "Last updated: *date*",
   styled as a warning past 45 days (fixture ``r-08``), plus the pending
   extraction backlog and each source the run did not read in full, with the
   date it was last read (#40). Nobody checks a CI dashboard for a dormant
   project; a stale banner on the front page is seen by whoever next visits.
   iea-wind.org went unread for seven weeks in 2026 while the only place that
   said so was this file.

2. It is written **on every run, even a complete no-op**, so every run
   produces a commit. GitHub disables scheduled workflows after 60 days with
   no repository activity and only commits count. This file is the keepalive
   (ADR-0029) — implemented inline rather than by adding a Marketplace action
   with write permissions to the supply chain.

So: write it last, write it always, write it even when the harvest failed.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from harvest import __version__, config
from harvest.models import utcnow

__all__ = [
    "NOT_READ",
    "READ_IN_FULL",
    "READ_IN_PART",
    "READ_STATES",
    "RunReport",
    "actions_run_url",
    "carried_last_read",
    "compose",
    "read_run_report",
    "read_state",
    "write_run_report",
]

#: How completely a run read one source, in ``sources.<name>.read``. Each is a
#: term in ``vocabulary.yaml``, because the site names them (ADR-0040, #40).
READ_IN_FULL = "read-in-full"
READ_IN_PART = "read-in-part"
NOT_READ = "not-read"
READ_STATES = (READ_IN_FULL, READ_IN_PART, NOT_READ)


def read_state(source: Mapping[str, Any]) -> str | None:
    """How completely the run read one source, from its entry in the report.

    A source was read when its adapter ran without finding it unreachable, and
    read in part when it was read but lists what it could not read: a failed
    page, or requests a stage's deadline stopped. ``None`` for a source
    ``sources.yaml`` disables, which the run did not ask. A source the fetch
    stage reported nothing for (its step was stopped first, ADR-0044) is not
    read: nothing says what this run read of it, so its last-read date stays.
    """
    if not source.get("enabled", True):
        return None
    if source.get("fetch_unreported"):
        return NOT_READ
    if not source.get("implemented", True) or not source.get("reachable", True):
        return NOT_READ
    return READ_IN_PART if source.get("unread") else READ_IN_FULL


@dataclass
class RunReport:
    """The run report. Every field ends up in ``data/state/last-run.json``."""

    started_at: str = field(default_factory=utcnow)
    finished_at: str | None = None
    harvest_version: str = __version__
    #: The most changed observations one source may have pending (ADR-0044).
    max_records: int | None = None
    sources: dict[str, dict[str, Any]] = field(default_factory=dict)
    unreachable_sources: list[str] = field(default_factory=list)
    records_total: int = 0
    records_written: int = 0
    records_unchanged: int = 0
    records_pruned: int = 0
    events_appended: int = 0
    notices: list[dict] = field(default_factory=list)
    #: What a human has to look at (#89): each source's ``Adapter.alarms``.
    #: Non-empty makes ``harvest record`` (and ``run``) exit 3, and the workflow fail its
    #: ``alarm`` job after the run is committed and deployed.
    alarms: list[dict] = field(default_factory=list)
    dropped_dois: list[dict] = field(default_factory=list)
    unmapped_licenses: list[dict] = field(default_factory=list)
    #: ``{inclusion_basis: count}``; ``unassessed`` should always be zero.
    inclusion: dict[str, int] = field(default_factory=dict)
    #: Pages that needed the model: a hit is one the committed cache answered,
    #: a miss one it could not, which then cost a model call or a queue entry.
    cache_hits: int = 0
    cache_misses: int = 0
    #: ``{host: pacing, time and counts}`` for every host the run asked, and
    #: each host ``sources.yaml -> hosts`` paces (x-27, x-28):
    #: ``harvest.http.Pacer.report``.
    hosts: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending_extraction: int = 0
    validation_violations: list[str] = field(default_factory=list)
    #: Each Task publication table the run read, reconciled against the
    #: catalogue (#41): :func:`harvest.tasktables.reconcile`.
    task_tables: list[dict[str, Any]] = field(default_factory=list)
    ok: bool = True
    #: The GitHub Actions run that wrote this report (:func:`actions_run_url`),
    #: so the site can link a source it names to the log that says why.
    run_url: str | None = None
    #: ``{source: when a run last read it}``, carried from the previous report
    #: (:func:`carried_last_read`) because this file is rewritten every run. A
    #: source no run has read is absent from it: never read.
    last_read: dict[str, str] = field(default_factory=dict)
    #: ``harvest run --dry-run``: it reads, and appends no events.
    dry_run: bool = False

    # -- assembly ----------------------------------------------------------
    def add_source(self, name: str, result: Any) -> None:
        """Record one source's outcome. Accepts a ``SourceResult`` or a dict."""
        payload = result.as_dict() if hasattr(result, "as_dict") else dict(result)
        payload["read"] = read_state(payload)
        self.sources[name] = payload
        self.events_appended += int(payload.get("changed", 0) or 0)
        deferred = int(payload.get("deferred", 0) or 0)
        pending = int(payload.get("pending", 0) or 0)
        if deferred or payload.get("stopped") == "max_records":
            # A backlog waits for the next run (ADR-0044). Said where the
            # curator reads, so one draining over weeks is not a mystery.
            reasons = payload.get("deferred_reasons") or {}
            self.notices.append({
                "type": "records_deferred",
                "source": name,
                "detail": (
                    f"{pending} observation(s) are pending, against this source's "
                    f"max_records of {self.max_records}"
                    + (f"; {deferred} could not be finished this run ("
                       + ", ".join(f"{count} {why}" for why, count in sorted(reasons.items()))
                       + ")" if deferred else "")
                    + "; the next run carries on with them"
                ),
                "deferred": deferred,
                "pending": pending,
            })
        if payload.get("enabled", True) and not payload.get("reachable", True):
            if name not in self.unreachable_sources:
                self.unreachable_sources.append(name)

    def add_alarms(self, alarms: Iterable[Mapping[str, Any]]) -> None:
        for alarm in alarms:
            self.alarms.append(dict(alarm))

    def add_notices(self, notices: Iterable[Mapping[str, Any]]) -> None:
        for notice in notices:
            self.notices.append(dict(notice))

    def add_hosts(self, hosts: Mapping[str, Mapping[str, Any]]) -> None:
        """Record every host the run asked, and say so when one refused or a deadline stopped it.

        The pace in ``sources.yaml -> hosts`` is tuned by reading this: a
        refusal means the interval is too short for the limit the host
        enforced, whatever it advertised (x-27). Requests a stage's deadline
        stopped wait for the next run (ADR-0044).
        """
        self.hosts = {host: dict(hosts[host]) for host in sorted(hosts)}
        for host, counts in self.hosts.items():
            skipped = int(counts.get("skipped", 0) or 0)
            if skipped:
                self.notices.append({
                    "type": "deadline_passed",
                    "host": host,
                    "detail": (
                        f"{skipped} request(s) to {host} were not sent because their stage's "
                        f"deadline had passed ({counts.get('requests', 0)} were, taking "
                        f"{float(counts.get('request_seconds', 0) or 0):.0f} s); what they "
                        "would have read waits for the next run"
                    ),
                    "skipped": skipped,
                    "failed": int(counts.get("failed", 0) or 0),
                })
            refused = int(counts.get("refused", 0) or 0)
            if not refused:
                continue
            gave_up = int(counts.get("gave_up", 0) or 0)
            self.notices.append({
                "type": "rate_limited",
                "host": host,
                "detail": (
                    f"{host} refused {refused} of {counts.get('requests', 0)} requests "
                    f"with HTTP 429, paced at one every "
                    f"{counts.get('min_request_interval_seconds')} s; "
                    f"{counts.get('retried', 0)} retried, {gave_up} given up"
                    + ("" if not gave_up else ", so their answers are missing from this run")
                ),
                "refused": refused,
                "gave_up": gave_up,
            })

    def add_task_tables(self, tables: Iterable[Mapping[str, Any]]) -> None:
        """Record each Task table's coverage, and say so when a DOI row is not held.

        A row without a DOI is often a video or a talk the catalogue has no
        record of, so only the rows with a DOI raise the notice.
        """
        self.task_tables = [dict(table) for table in tables]
        for table in self.task_tables:
            held, with_doi = table["rows_with_doi_held"], table["rows_with_doi"]
            if held == with_doi:
                continue
            not_held = [
                row["doi"] for row in (*table["missing"], *table["unmatched"]) if row.get("doi")
            ]
            self.notices.append({
                "type": "task_table_rows_not_held",
                "url": table["url"],
                "detail": (
                    f"the catalogue holds {held} of the {with_doi} rows with a DOI in this "
                    "table; task_tables names each of the others, and why"
                ),
                "dois": not_held,
            })

    @property
    def cache_hit_rate(self) -> float:
        total = self.cache_hits + self.cache_misses
        return round(self.cache_hits / total, 4) if total else 0.0

    def last_reads(self, finished_at: str) -> dict[str, str]:
        """``last_read``, with this run's reads in it.

        A source this run read, in full or in part, was last read when the run
        finished. One it could not read keeps the date it had, which is how the
        site says how long it has gone unread. A run that did not end ``ok``
        moves no date: the workflow keeps none of its events (#48), so nothing
        it read reached the catalogue. Nor does a dry run, which appends none.
        """
        dates = dict(self.last_read)
        if self.ok and not self.dry_run:
            for name, source in self.sources.items():
                if source.get("read") in (READ_IN_FULL, READ_IN_PART):
                    dates[name] = finished_at
        return dict(sorted(dates.items()))

    def as_dict(self) -> dict[str, Any]:
        finished_at = self.finished_at or utcnow()
        return {
            "started_at": self.started_at,
            "finished_at": finished_at,
            "harvest_version": self.harvest_version,
            "max_records": self.max_records,
            "dry_run": self.dry_run,
            "ok": self.ok,
            "run_url": self.run_url,
            "sources": {name: self.sources[name] for name in sorted(self.sources)},
            "last_read": self.last_reads(finished_at),
            "unreachable_sources": sorted(self.unreachable_sources),
            "records": {
                "total": self.records_total,
                "written": self.records_written,
                "unchanged": self.records_unchanged,
                "pruned": self.records_pruned,
            },
            "events_appended": self.events_appended,
            "notices": self.notices,
            "alarms": self.alarms,
            "dropped_dois": self.dropped_dois,
            "unmapped_licenses": self.unmapped_licenses,
            "inclusion": {name: self.inclusion[name] for name in sorted(self.inclusion)},
            "cache": {
                "hits": self.cache_hits,
                "misses": self.cache_misses,
                "hit_rate": self.cache_hit_rate,
            },
            "hosts": self.hosts,
            "pending_extraction": self.pending_extraction,
            "task_tables": self.task_tables,
            "validation_violations": self.validation_violations,
        }

    def to_json(self) -> str:
        return (
            json.dumps(
                self.as_dict(),
                indent=2,
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ": "),
            )
            + "\n"
        )

    def write(self, path: Path | None = None, root: Path | None = None) -> Path:
        """Write ``data/state/last-run.json``, whole or not at all. Call this even when the run failed."""
        from harvest.pipeline import write_atomic

        return write_atomic(path or config.last_run_path(root), self.to_json())


def write_run_report(report: RunReport, path: Path | None = None,
                     root: Path | None = None) -> Path:
    return report.write(path, root)


def read_run_report(path: Path | None = None, root: Path | None = None) -> dict[str, Any]:
    """Read the last run report, or ``{}`` if there has never been a run."""
    target = path or config.last_run_path(root)
    if not target.exists():
        return {}
    return json.loads(target.read_text(encoding="utf-8"))


def carried_last_read(previous: Mapping[str, Any]) -> dict[str, str]:
    """``{source: when it was last read}`` from the previous run report.

    Its ``last_read`` when it has one. A report written before that existed
    (#40) still says which sources its run read and when the run finished, so
    the dates start there rather than at "never". Anything else is no dates:
    the run that reads it must still write its own report.
    """
    if not isinstance(previous, Mapping):
        return {}
    if isinstance(previous.get("last_read"), Mapping):
        return {str(name): str(when) for name, when in previous["last_read"].items() if when}
    finished, sources = previous.get("finished_at"), previous.get("sources")
    if not finished or previous.get("ok") is False or not isinstance(sources, Mapping):
        return {}
    return {
        str(name): str(finished)
        for name, source in sources.items()
        if isinstance(source, Mapping) and read_state(source) in (READ_IN_FULL, READ_IN_PART)
    }


def actions_run_url(environ: Mapping[str, str] | None = None) -> str | None:
    """The GitHub Actions run this process belongs to, or ``None`` outside one.

    GitHub sets ``GITHUB_SERVER_URL``, ``GITHUB_REPOSITORY`` and ``GITHUB_RUN_ID``
    in every step, so the workflow passes nothing for the harvest to name its run.
    """
    env = os.environ if environ is None else environ
    server, repository, run_id = (
        str(env.get(name) or "").strip()
        for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID")
    )
    if not (server and repository and run_id):
        return None
    return f"{server.rstrip('/')}/{repository}/actions/runs/{run_id}"


def _merge_hosts(*reports: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Each host's counts, summed over the stages that asked it."""
    merged: dict[str, dict[str, Any]] = {}
    for report in reports:
        for host, counts in (report.get("hosts") or {}).items():
            into = merged.setdefault(host, {})
            for key, value in counts.items():
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    into[key] = value if key not in into or not into[key] else into[key]
                elif key == "min_request_interval_seconds":
                    into[key] = value
                else:
                    into[key] = round((into.get(key) or 0) + value, 1)
    return merged


def compose(work: Any, recorded: Mapping[str, Any], previous: Mapping[str, Any] | None = None,
            dry_run: bool = False, root: Path | None = None) -> RunReport:
    """The run report, from what each stage wrote to the work directory (ADR-0044).

    A stage whose report is missing was stopped by its step's timeout, or did
    not run: the report says so, and the run carries on with what the stages
    before it completed.
    """
    previous = previous if previous is not None else _previous_or_empty(root)
    fetch, describe, infer = (work.report(stage) or {} for stage in ("fetch", "describe", "infer"))
    report = RunReport(max_records=fetch.get("max_records"), run_url=actions_run_url(),
                       last_read=carried_last_read(previous), dry_run=dry_run)
    for stage, data in (("fetch", fetch), ("describe", describe), ("infer", infer)):
        if not data:
            report.add_notices([{
                "type": "stage_not_completed",
                "stage": stage,
                "detail": (f"the {stage} stage wrote no report: its step was stopped or did not "
                           "run, so this run records only what it completed before that"),
            }])
    names = sorted(set(fetch.get("sources") or {}) | set(infer.get("sources") or {})
                   | set(recorded))
    for name in names:
        f = (fetch.get("sources") or {}).get(name) or {}
        i = (infer.get("sources") or {}).get(name) or {}
        r = recorded.get(name)
        deferred = i.get("deferred") or []
        reasons: dict[str, int] = {}
        for item in deferred:
            reasons[item.get("reason", "?")] = reasons.get(item.get("reason", "?"), 0) + 1
        pending = len(work.fetched(name)) if hasattr(work, "fetched") else 0
        unreported = not f
        report.add_source(name, {
            **({"fetch_unreported": True} if unreported else {}),
            "enabled": f.get("enabled", True),
            "reachable": f.get("reachable", True),
            "implemented": f.get("implemented", True),
            "seen": int(f.get("seen", 0) or 0),
            "fetched": int(f.get("fetched", 0) or 0),
            "changed": int(getattr(r, "changed", 0) or 0),
            "skipped_unchanged": int(f.get("unchanged", 0) or 0) + int(i.get("unchanged", 0) or 0)
                                 + int(getattr(r, "unchanged", 0) or 0),
            "not_modified": int(f.get("not_modified", 0) or 0),
            "deferred": len(deferred),
            "deferred_reasons": reasons,
            "pending": pending,
            "stopped": f.get("stopped", ""),
            "carried": f.get("carried") or {},
            "errors": [*(f.get("errors") or []), *(i.get("errors") or []),
                       *(getattr(r, "errors", None) or [])],
            "unread": [*(["the fetch stage did not report on this source: its step was stopped "
                          "before it finished, so what this run read of it is unknown; what it "
                          "had fetched was carried through the other stages"] if unreported else []),
                       *(f.get("unread") or []), *(i.get("unread") or [])],
            **({"describe": (describe.get("authorities") or {}).get(name)}
               if (describe.get("authorities") or {}).get(name) else {}),
        })
    report.add_notices(fetch.get("notices") or [])
    report.add_alarms(fetch.get("alarms") or [])
    report.add_notices(describe.get("notices") or [])
    report.add_notices(infer.get("notices") or [])
    report.dropped_dois.extend(infer.get("dropped_dois") or [])
    report.cache_hits = int(infer.get("cache_hits", 0) or 0)
    report.cache_misses = int(infer.get("cache_misses", 0) or 0)
    report.add_hosts(_merge_hosts(fetch, describe))
    from harvest import extract as extraction

    report.pending_extraction = len(extraction.read_pending(config.state_dir(root)))
    return report


def _previous_or_empty(root: Path | None = None) -> dict[str, Any]:
    try:
        return read_run_report(root=root)
    except (OSError, ValueError):
        return {}
