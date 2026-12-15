"""``data/state/last-run.json`` — the heartbeat, and the only run-level output.

It does two jobs at once, and the second is the reason it is non-negotiable:

1. It is the **freshness banner** the site renders. "Last updated: *date*",
   styled as a warning past 45 days (fixture ``r-08``), plus the pending
   extraction backlog and any unreachable sources. Nobody checks a CI
   dashboard for a dormant project; a stale banner on the front page is seen
   by whoever next visits.

2. It is written **on every run, even a complete no-op**, so every run
   produces a commit. GitHub disables scheduled workflows after 60 days with
   no repository activity and only commits count. This file is the keepalive
   (ADR-0029) — implemented inline rather than by adding a Marketplace action
   with write permissions to the supply chain.

So: write it last, write it always, write it even when the harvest failed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from harvest import __version__, config
from harvest.models import utcnow

__all__ = ["RunReport", "write_run_report", "read_run_report"]


@dataclass
class RunReport:
    """The run report. Every field ends up in ``data/state/last-run.json``."""

    started_at: str = field(default_factory=utcnow)
    finished_at: str | None = None
    harvest_version: str = __version__
    max_changes: int | None = None
    sources: dict[str, dict[str, Any]] = field(default_factory=dict)
    unreachable_sources: list[str] = field(default_factory=list)
    records_total: int = 0
    records_written: int = 0
    records_unchanged: int = 0
    records_pruned: int = 0
    events_appended: int = 0
    notices: list[dict] = field(default_factory=list)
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

    # -- assembly ----------------------------------------------------------
    def add_source(self, name: str, result: Any) -> None:
        """Record one source's outcome. Accepts a ``SourceResult`` or a dict."""
        payload = result.as_dict() if hasattr(result, "as_dict") else dict(result)
        self.sources[name] = payload
        self.events_appended += int(payload.get("changed", 0) or 0)
        deferred = int(payload.get("deferred", 0) or 0)
        if deferred:
            # x-26: changes over the cap wait for the next run. Said where the
            # curator reads, so a backlog draining over weeks is not a mystery.
            self.notices.append({
                "type": "changes_deferred",
                "source": name,
                "detail": (
                    f"{deferred} changed record(s) over this run's cap of "
                    f"{self.max_changes} were read but not written; the next run "
                    "writes them"
                ),
                "deferred": deferred,
            })
        if payload.get("enabled", True) and not payload.get("reachable", True):
            if name not in self.unreachable_sources:
                self.unreachable_sources.append(name)

    def add_notices(self, notices: Iterable[Mapping[str, Any]]) -> None:
        for notice in notices:
            self.notices.append(dict(notice))

    def add_hosts(self, hosts: Mapping[str, Mapping[str, Any]]) -> None:
        """Record every host the run asked, and say so when one refused or stalled.

        The pace in ``sources.yaml -> hosts`` is tuned by reading this: a
        refusal means the interval is too short for the limit the host
        enforced, whatever it advertised (x-27). A host that used up its time
        budget was slow or silent, and what it was not asked waits for the next
        run (x-28).
        """
        self.hosts = {host: dict(hosts[host]) for host in sorted(hosts)}
        for host, counts in self.hosts.items():
            skipped = int(counts.get("skipped", 0) or 0)
            if skipped:
                failed = int(counts.get("failed", 0) or 0)
                self.notices.append({
                    "type": "host_time_budget_spent",
                    "host": host,
                    "detail": (
                        f"{host} took {float(counts.get('request_seconds', 0) or 0):.0f} s over "
                        f"{counts.get('requests', 0)} requests"
                        + (f", {failed} of which failed in transit" if failed else "")
                        + f", so the run stopped asking it at its "
                        f"{float(counts.get('max_seconds_per_run', 0) or 0):.0f} s budget; "
                        f"{skipped} requests were not sent and wait for the next run"
                    ),
                    "skipped": skipped,
                    "failed": failed,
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

    def as_dict(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at,
            "finished_at": self.finished_at or utcnow(),
            "harvest_version": self.harvest_version,
            "max_changes": self.max_changes,
            "ok": self.ok,
            "sources": {name: self.sources[name] for name in sorted(self.sources)},
            "unreachable_sources": sorted(self.unreachable_sources),
            "records": {
                "total": self.records_total,
                "written": self.records_written,
                "unchanged": self.records_unchanged,
                "pruned": self.records_pruned,
            },
            "events_appended": self.events_appended,
            "notices": self.notices,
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
        """Write ``data/state/last-run.json``. Call this even when the run failed."""
        target = path or config.last_run_path(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self.to_json(), encoding="utf-8")
        return target


def write_run_report(report: RunReport, path: Path | None = None,
                     root: Path | None = None) -> Path:
    return report.write(path, root)


def read_run_report(path: Path | None = None, root: Path | None = None) -> dict[str, Any]:
    """Read the last run report, or ``{}`` if there has never been a run."""
    target = path or config.last_run_path(root)
    if not target.exists():
        return {}
    return json.loads(target.read_text(encoding="utf-8"))
