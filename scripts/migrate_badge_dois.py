"""One-off migration for #53: a repository is its own record, and cites its badge's DOI.

Until #53 the GitHub adapter keyed a repository whose README shows a Zenodo
badge on the badge's DOI, so the repository and the deposit it names were one
record. Two repositories with one badge then shared an identity and took turns
as its GitHub block (IEA-Wind-Task-32's white-paper-openLidar and
wind-lidar-ontology, two events every run), and a repository that gained a
badge left its old log behind (IEAWindSystems/IEA-Wind-2200-22-ROWP). Since
#53 the GitHub adapter keys every repository on ``github|<owner>/<repo>`` and
its record ``Cites`` the badge's concept DOI (CONTRACT §4). This script moves
the logs written before then to match, once:

* Every GitHub scrape in a log keyed on a DOI moves to ``github|<source_id>``,
  merged by observation time into any log that repository already has. On the
  way it stops showing the DOI as its own (``doi``, ``alias_dois``, the
  badge's ``HasVersion`` relations and their provenance go) and cites it
  instead, as the adapter now writes it: a
  ``Cites`` relation to the DOI the log was keyed on, which since #52 is the
  badge's concept. Its routes and Tasks move with it, so the repository keeps
  every piece of evidence that placed it.
* What the DOI's registry and Zenodo said stays on the DOI's log, with the
  reconciler's and the migrations' annotations: that is the deposit's record.
* A DOI log left with no scrape is deleted, with its record file. Its
  annotations only named the deposit's version DOIs, which its registry states
  again: the describe step describes every DOI a repository cites, so the
  deposit's record comes back, described by its authority, on the next run.

Idempotent: a second run finds no GitHub scrape keyed on a DOI and changes
nothing. Deterministic: an event that stays in its log keeps its line as
written, a moved one is serialised as :meth:`harvest.models.Event.to_jsonl`
does, and nothing reads the clock.

Usage (from the repository root)::

    uv run python scripts/migrate_badge_dois.py           # say what it would do
    uv run python scripts/migrate_badge_dois.py --apply   # do it
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harvest.describe import BADGE_RELATION  # noqa: E402
from harvest.doi import normalise_doi  # noqa: E402
from harvest.identity import slug_for_identity  # noqa: E402
from harvest.models import Event, FieldProvenance  # noqa: E402


@dataclass
class Report:
    moved: dict[str, list[str]] = field(default_factory=dict)  # repo identity -> DOIs it left
    scrapes_moved: int = 0
    deleted: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"{self.scrapes_moved} GitHub scrape(s) move to {len(self.moved)} repository record(s)"]
        out += [f"  {repo} <- {', '.join(dois)}" for repo, dois in sorted(self.moved.items())]
        out.append(f"{len(self.deleted)} DOI log(s) left with no scrape are deleted")
        out += [f"  {doi}" for doi in self.deleted]
        return out


def read_log(path: Path) -> list[tuple[Event, str]]:
    """Each event with its line as written, which a log it stays in keeps verbatim."""
    return [(Event.model_validate_json(line), line)
            for line in path.read_text("utf-8").splitlines() if line.strip()]


def as_citation(event: Event, doi: str) -> Event:
    """The scrape as the GitHub adapter now writes it: citing ``doi``, not keyed on it."""
    source = {key: value for key, value in event.source.items()
              if key not in ("doi", "alias_dois")}
    # Every DOI relation a GitHub scrape held came from its badge: the badge DOI,
    # or before #53 its version DOIs as HasVersion, which dedupe reads as one
    # artifact and would merge the repository into the deposit.
    relations = [item for item in source.get("related_identifiers") or []
                 if not (isinstance(item, dict)
                         and (normalise_doi(item.get("identifier"))
                              or str(item.get("identifier_type") or "").upper() == "DOI"))]
    source["related_identifiers"] = [
        {"relation": BADGE_RELATION, "identifier": doi, "identifier_type": "DOI"}, *relations,
    ]
    provenance = {key: value for key, value in event.provenance.items()
                  if key not in ("doi", "alias_dois")}
    provenance.setdefault("related_identifiers", FieldProvenance(extraction_method="pattern"))
    return event.model_copy(update={
        "identity_key": f"github|{event.source_id}", "source": source, "provenance": provenance,
    })


def write_log(path: Path, lines: list[str]) -> None:
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


def migrate(events_dir: Path, records_dir: Path, apply: bool) -> Report:
    report = Report()
    moving: dict[str, list[Event]] = {}
    kept: dict[Path, list[tuple[Event, str]]] = {}
    for path in sorted(events_dir.glob("*.jsonl")):
        log = read_log(path)
        if not log:
            continue
        doi = normalise_doi(log[0][0].identity_key)
        if not doi:
            continue
        github = [e for e, _ in log if e.event_type == "scraped" and e.source_system == "github"]
        if not github:
            continue
        for event in github:
            moved = as_citation(event, doi)
            moving.setdefault(moved.identity_key, []).append(moved)
            dois = report.moved.setdefault(moved.identity_key, [])
            if doi not in dois:
                dois.append(doi)
        report.scrapes_moved += len(github)
        kept[path] = [(e, line) for e, line in log
                      if not (e.event_type == "scraped" and e.source_system == "github")]

    emptied = {path for path, log in kept.items()
               if not any(e.event_type == "scraped" for e, _ in log)}
    report.deleted = sorted(path.stem for path in emptied)
    if not apply:
        return report

    for identity, events in moving.items():
        path = events_dir / f"{slug_for_identity(identity)}.jsonl"
        existing = read_log(path) if path.exists() else []
        merged = sorted(existing + [(e, e.to_jsonl()) for e in events],
                        key=lambda pair: pair[0].observed_at)  # stable
        write_log(path, [line for _, line in merged])
    for path, log in kept.items():
        if path in emptied:
            path.unlink()
            (records_dir / f"{path.stem}.json").unlink(missing_ok=True)
        else:
            write_log(path, [line for _, line in log])
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--apply", action="store_true", help="write the change (default: dry run)")
    parser.add_argument("--events", type=Path, default=ROOT / "data" / "events")
    parser.add_argument("--records", type=Path, default=ROOT / "data" / "records")
    args = parser.parse_args()
    report = migrate(args.events, args.records, args.apply)
    for line in report.lines():
        print(line)
    print("applied" if args.apply else "dry run: nothing written (--apply to write)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
