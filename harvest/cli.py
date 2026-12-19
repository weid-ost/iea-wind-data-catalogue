"""``python -m harvest`` — the stages, and materialize, validate, extract, report.

    uv run python -m harvest fetch    [--source X] [--max-records N] [--deadline-minutes M]
    uv run python -m harvest describe [--deadline-minutes M]
    uv run python -m harvest infer    [--source X] [--deadline-minutes M]
    uv run python -m harvest record   [--dry-run] [--no-materialize] [--linkcheck]
    uv run python -m harvest run      [--source X] [--max-records N]   (all four, in turn)
    uv run python -m harvest materialize
    uv run python -m harvest validate
    uv run python -m harvest annotations [--dry-run]
    uv run python -m harvest dedupe [--apply] [--threshold R]
    uv run python -m harvest linkcheck [--limit N]
    uv run python -m harvest extract [--limit N]
    uv run python -m harvest report

A harvest is four stages (ADR-0044, :mod:`harvest.pipeline`), each its own
verb and its own workflow step, handing each other files in the work
directory (``.harvest/``, ``--work-dir``):

``fetch``
    reads each source's own routes, until they end, the source has
    ``max_records`` changed observations pending, or its turn of the stage's
    deadline passes;
``describe``
    asks the DOI registries about every DOI the fetched observations cite and
    the catalogue holds, until its deadline;
``infer``
    builds the observations to record from those files alone, and defers any
    that needs a DOI the describe stage did not reach;
``record``
    appends them to ``data/events/``, replays ``data/annotations/``,
    materialises ``data/records/``, validates, reconciles the iea-wind.org
    Task tables, keeps the conditional-GET state, and writes
    ``data/state/last-run.json`` — **always**, including when a stage failed,
    because that file is the cron keepalive (ADR-0029).

``record`` (and ``run``, which ends with it) exits 0 when the run was written
and passed the CKAN gate; 1 when the gate failed or recording crashed; and 3
(:data:`ALARM_EXIT`) when it was written and passed, but a source answered
something the fetch stage refused to believe and a human has to look:
``data/state/last-run.json -> alarms`` says what, and why (#89). The other
stages always exit 0.

Nothing reaches ``data/events/`` but through ``record``. A stage stopped by
its deadline, or by its step's timeout, leaves only whole files, and the
stages after it work on those.

``materialize`` replays ``data/annotations/`` first, idempotently, so a curator
writes one YAML file and runs one command ([[correct-a-record]] §2).
``dedupe`` and ``linkcheck`` are separate verbs because one writes merge
decisions and the other talks to seven upstreams; neither belongs in an
unattended weekly run without being asked for.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from harvest import __version__, config
from harvest.adapters.base import ADAPTERS, SourceConfig, load_adapters
from harvest.ckan_compat import format_violations, validate_records
from harvest.materialize import materialize_all
from harvest.runreport import read_run_report

if TYPE_CHECKING:
    from harvest.pipeline import WorkDir

__all__ = ["main", "build_parser"]

log = logging.getLogger("harvest")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m harvest",
        description="IEA Wind Data Catalogue harvester.",
    )
    parser.add_argument("--version", action="version", version=f"harvest {__version__}")
    parser.add_argument("--root", type=Path, default=None,
                        help="repository root (default: the package's parent)")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    def work_dir(command: argparse.ArgumentParser) -> None:
        command.add_argument("--work-dir", type=Path, default=None,
                             help="the stages' work directory (default: <root>/.harvest)")

    def deadline(command: argparse.ArgumentParser) -> None:
        command.add_argument("--deadline-minutes", type=float, default=None,
                             help="stop the stage cleanly after this long "
                                  "(default: sources.yaml -> pipeline)")

    def fetching(command: argparse.ArgumentParser) -> None:
        command.add_argument("--source", action="append", default=None,
                             help="limit to one source (repeatable); default: all enabled")
        command.add_argument(
            "--max-records", type=int, default=None, dest="max_records",
            help=("most changed observations one source may have pending, fetched this "
                  "run or carried from earlier ones (default: sources.yaml -> pipeline)"),
        )

    def recording(command: argparse.ArgumentParser) -> None:
        command.add_argument("--dry-run", action="store_true",
                             help="record nothing: append no events and keep no state")
        command.add_argument("--no-materialize", action="store_true",
                             help="skip the replay into data/records/")
        command.add_argument("--no-annotations", action="store_true",
                             help="skip replaying data/annotations/ into annotated events")
        command.add_argument("--linkcheck", action="store_true",
                             help="check every record's outbound links and report the dead ones")

    fetch = sub.add_parser("fetch", help="stage 1: read each source's own routes")
    work_dir(fetch), deadline(fetch), fetching(fetch)
    describe = sub.add_parser("describe", help="stage 2: describe the DOIs, by their authority")
    work_dir(describe), deadline(describe)
    infer = sub.add_parser("infer", help="stage 3: build the observations to record")
    work_dir(infer), deadline(infer)
    infer.add_argument("--max-records", type=int, default=None, dest="max_records",
                       help="most changed records one crawled source may record this run")
    infer.add_argument("--source", action="append", default=None,
                       help="limit to one source (repeatable); default: all enabled")
    record = sub.add_parser("record", help="stage 4: append, materialise, validate, report")
    work_dir(record), recording(record)

    run = sub.add_parser("run", help="fetch, describe, infer and record, in turn")
    work_dir(run), fetching(run), recording(run)

    materialize = sub.add_parser("materialize", help="replay data/events/ into data/records/")
    materialize.add_argument("--no-prune", action="store_true",
                             help="keep record files that have no backing events")
    materialize.add_argument("--no-annotations", action="store_true",
                             help="skip replaying data/annotations/ into annotated events")

    sub.add_parser("validate", help="run the CKAN-compat gate over data/records/")

    annotations = sub.add_parser(
        "annotations", help="replay data/annotations/*.yaml into annotated events (idempotent)"
    )
    annotations.add_argument("--dry-run", action="store_true",
                             help="say what would be appended, append nothing")

    dedupe = sub.add_parser(
        "dedupe", help="find cross-source duplicates; propose or apply merges"
    )
    dedupe.add_argument("--apply", action="store_true",
                        help="append the merge events for automatic candidates "
                             "(fuzzy matches are never applied)")
    dedupe.add_argument("--threshold", type=float, default=None,
                        help="fuzzy title-similarity threshold (default: 0.90)")

    linkcheck = sub.add_parser("linkcheck", help="check every record's outbound links")
    linkcheck.add_argument("--limit", type=int, default=None,
                           help="max records to check this pass")

    extract = sub.add_parser("extract", help="drain data/state/pending-extraction.json (Tier 3)")
    extract.add_argument("--limit", type=int, default=None, help="max extractions this pass")

    sub.add_parser("report", help="print the last run report")
    sub.add_parser("sources", help="list configured sources and their adapters")
    return parser


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)-8s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    # httpx logs every request URL at INFO: hundreds of lines a run, and each
    # Crossref URL carries the contact address in its query string. A failed
    # request is reported by the harvest's own logging. --verbose keeps them,
    # for debugging a source.
    if not verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _work(args: argparse.Namespace) -> WorkDir:
    from harvest.pipeline import WorkDir

    return WorkDir(args.work_dir) if getattr(args, "work_dir", None) else WorkDir.default(args.root)


def _seconds(args: argparse.Namespace) -> float | None:
    minutes = getattr(args, "deadline_minutes", None)
    return None if minutes is None else float(minutes) * 60.0


def cmd_fetch(args: argparse.Namespace) -> int:
    """Stage 1. Exits 0 whatever a source did: a source's failure is reported, not raised."""
    from harvest.stages import fetch_stage

    report = fetch_stage(_work(args), root=args.root, asked=args.source,
                         max_records=args.max_records, deadline_seconds=_seconds(args))
    for name, entry in report["sources"].items():
        log.info("fetch: %s fetched %s, unchanged %s%s", name, entry.get("fetched", 0),
                 entry.get("unchanged", 0),
                 f", stopped at {entry['stopped']}" if entry.get("stopped") else "")
    return 0


def cmd_describe(args: argparse.Namespace) -> int:
    """Stage 2."""
    from harvest.describe import describe_stage

    describe_stage(_work(args), root=args.root, deadline_seconds=_seconds(args))
    return 0


def cmd_infer(args: argparse.Namespace) -> int:
    """Stage 3."""
    from harvest.stages import infer_stage

    infer_stage(_work(args), root=args.root, deadline_seconds=_seconds(args),
                max_records=args.max_records, asked=getattr(args, "source", None))
    return 0


def cmd_record(args: argparse.Namespace) -> int:
    """Stage 4. Returns 1 on a validation violation or if recording failed, 3 on an alarm.

    **``data/state/last-run.json`` is written whatever happens** (ADR-0029 §1,
    ADR-0031). It is the cron keepalive and the site's freshness
    banner, so a crash anywhere must still leave a report behind saying the
    run happened and what broke. The report it replaces is read first, for
    the date each source was last read: a source this run could not read
    keeps that date (#40).
    """
    from harvest import events as event_log
    from harvest.runreport import compose
    from harvest.stages import record_stage

    root: Path | None = args.root
    try:
        previous = read_run_report(root=root)
    except (OSError, ValueError):
        log.warning("the previous run report is unreadable; no source carries a last-read date")
        previous = {}
    event_log.reset_log_problems()
    work = _work(args)
    try:
        report = record_stage(work, root=root, dry_run=args.dry_run,
                              annotations=not args.no_annotations,
                              materialize=not args.no_materialize,
                              linkcheck=args.linkcheck, previous=previous)
    except Exception as exc:  # the record stage never takes the heartbeat with it
        log.exception("harvest record failed")
        try:
            report = compose(work, {}, previous=previous, dry_run=args.dry_run, root=root)
        except Exception:  # a work directory too broken to read still gets a heartbeat
            from harvest.runreport import RunReport

            report = RunReport(dry_run=args.dry_run)
        report.ok = False
        report.add_notices([{
            "type": "run_failed",
            "message": f"{type(exc).__name__}: {exc}",
            "action": "the run report is written anyway; the cron stays alive",
        }])
        report.add_notices(event_log.log_problems())
        report.finished_at = None
        log.info("wrote %s", report.write(root=root))
        print(f"harvest record: FAILED — {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if report.alarms:
        print_alarms(report.alarms)
    if report.validation_violations:
        print("validate-ckan-compat: FAIL", file=sys.stderr)
        for violation in report.validation_violations:
            print(f"  - {violation}", file=sys.stderr)
        return 1
    return ALARM_EXIT if report.alarms else 0


#: ``harvest record``'s (and ``run``'s) exit status when the run completed, passed the CKAN gate
#: and was written, but a source answered something it refused to believe
#: (#89). The workflow commits and deploys such a run like any other, then
#: fails its ``alarm`` job so that a human looks (ADR-0031 as amended).
ALARM_EXIT = 3


def print_alarms(alarms: list[dict]) -> None:
    """Each alarm, as a GitHub Actions error annotation and in plain words.

    The annotation puts it on the workflow run's summary page; the plain lines
    are for a local run. Both say what was seen, why it was refused, and what
    to do.
    """
    for alarm in alarms:
        title = f"{alarm.get('source', 'harvest')}: {alarm.get('type', 'alarm')} ({alarm.get('route', '')})"
        message = f"{alarm.get('detail', '')} What to do: {alarm.get('action', '')}"
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(f"::error title={_escape_property(title)}::{_escape_data(message)}")
        print(f"harvest: ALARM — {title}\n  {alarm.get('detail', '')}\n"
              f"  What to do: {alarm.get('action', '')}", file=sys.stderr)


def _escape_data(text: str) -> str:
    """A workflow command's message, escaped as the Actions runner reads it."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_property(text: str) -> str:
    return _escape_data(text).replace(":", "%3A").replace(",", "%2C")


def cmd_run(args: argparse.Namespace) -> int:
    """The four stages in turn, each within its own deadline (for local use).

    In CI each stage is its own workflow step, with its own timeout
    (``.github/workflows/catalogue.yml``). Here a stage that fails outright
    still leaves the next its whole files, as a step timeout would.
    """
    args.deadline_minutes = None
    for name, command in (("fetch", cmd_fetch), ("describe", cmd_describe),
                          ("infer", cmd_infer)):
        try:
            command(args)
        except Exception:
            log.exception("the %s stage failed; the stages after it carry on with what it wrote",
                          name)
    return cmd_record(args)


def cmd_materialize(args: argparse.Namespace) -> int:
    if not args.no_annotations:
        from harvest.annotations import apply_annotations, check_pins

        annotation_outcome = apply_annotations(
            root=args.root, events_dir=config.events_dir(args.root)
        )
        print(annotation_outcome.summary())
        for notice in check_pins(root=args.root, events_dir=config.events_dir(args.root)):
            print(f"  pin_notice: {notice['identity_key']}: {notice['reason']}")
        for message in annotation_outcome.errors:
            print(f"  - {message}", file=sys.stderr)

    outcome = materialize_all(root=args.root, prune=not args.no_prune)
    print(
        f"materialize: {outcome.total} record(s) "
        f"({len(outcome.written)} written, {len(outcome.unchanged)} unchanged, "
        f"{len(outcome.pruned)} pruned)"
    )
    if outcome.violations:
        print("validate-ckan-compat: FAIL", file=sys.stderr)
        print(format_violations(outcome.violations), file=sys.stderr)
        return 1
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    records_directory = config.records_dir(args.root)
    violations = validate_records(records_directory, root=args.root)
    count = len(list(records_directory.glob("*.json"))) if records_directory.exists() else 0
    if violations:
        print(
            f"validate-ckan-compat: FAIL — {len(violations)} violation(s) "
            f"across {count} record(s)",
            file=sys.stderr,
        )
        print(format_violations(violations), file=sys.stderr)
        return 1
    print(f"validate-ckan-compat: OK — {count} record(s)")
    return 0


def cmd_annotations(args: argparse.Namespace) -> int:
    from harvest.annotations import apply_annotations, check_pins

    outcome = apply_annotations(
        root=args.root, events_dir=config.events_dir(args.root), dry_run=args.dry_run
    )
    prefix = "would apply" if args.dry_run else "applied"
    print(f"annotations: {prefix} {len(outcome.applied)}, "
          f"{len(outcome.skipped)} already present, "
          f"{len(outcome.pending)} waiting for their record")
    for annotation in outcome.applied:
        print(f"  + {annotation.identity_key}: {sorted(annotation.local)}")
    for annotation in outcome.pending:
        print(f"  … {annotation.identity_key}: waits for the record to be harvested")
    for notice in check_pins(
        root=args.root, events_dir=config.events_dir(args.root), dry_run=args.dry_run
    ):
        print(f"  pin_notice: {notice['identity_key']}: {notice['reason']}")
    for message in outcome.errors:
        print(f"  - {message}", file=sys.stderr)
    return 1 if outcome.errors else 0


def cmd_dedupe(args: argparse.Namespace) -> int:
    from harvest.dedupe import DEFAULT_FUZZY_THRESHOLD, dedupe, write_proposals

    threshold = args.threshold if args.threshold is not None else DEFAULT_FUZZY_THRESHOLD
    result = dedupe(root=args.root, apply=args.apply, threshold=threshold)
    path = write_proposals(result, root=args.root)
    print(result.summary())
    for candidate in result.applied:
        print(f"  merged  {candidate.secondary} -> {candidate.primary}  ({candidate.kind})")
    for candidate in result.merges:
        if candidate not in result.applied and not args.apply:
            print(f"  would merge {candidate.secondary} -> {candidate.primary} "
                  f"({candidate.kind}); re-run with --apply")
    for candidate in result.proposals:
        print(f"  PROPOSAL {candidate.secondary} ~ {candidate.primary} "
              f"({candidate.confidence:.2f}) — review by hand, never auto-merged")
    print(f"wrote {path}")
    for message in result.errors:
        print(f"  - {message}", file=sys.stderr)
    return 1 if result.errors else 0


def cmd_linkcheck(args: argparse.Namespace) -> int:
    from harvest.linkcheck import check_records, write_link_report

    report = check_records(root=args.root, limit=args.limit)
    path = write_link_report(report, root=args.root)
    print(report.summary())
    for name, urls in report.dead_by_record().items():
        for url in urls:
            status = report.checked[url]
            print(f"  DEAD {name}: {url} "
                  f"({status.status_code or status.error}) — record retained")
    print(f"wrote {path}")
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    from harvest import extract as extraction

    limit = args.limit if args.limit is not None else extraction.MAX_EXTRACTIONS
    state_directory = config.state_dir(args.root) if args.root else None
    cache_directory = config.cache_dir(args.root) if args.root else None
    resolved = extraction.drain_pending(
        limit=limit, state_directory=state_directory, cache_directory=cache_directory
    )
    print(f"extract: resolved {resolved} pending extraction(s)")
    remaining = len(extraction.read_pending(state_directory))
    if remaining:
        print(f"extract: {remaining} still queued (see data/state/pending-extraction.json)")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    report = read_run_report(root=args.root)
    if not report:
        print("no run report yet — run `python -m harvest run`", file=sys.stderr)
        return 1
    import json

    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


def cmd_sources(args: argparse.Namespace) -> int:
    sources = config.load_sources(args.root)
    load_adapters(list(sources), args.root)
    for name in sorted(sources):
        source_config = SourceConfig.from_mapping(name, sources[name])
        adapter = ADAPTERS.get(name)
        state = "enabled" if source_config.enabled else "disabled"
        adapter_name = f"{adapter.__module__}.{adapter.__name__}" if adapter else "(no adapter)"
        print(f"{name:<10} tier {source_config.tier}  {state:<8} {adapter_name}")
    return 0


_COMMANDS = {
    "fetch": cmd_fetch,
    "describe": cmd_describe,
    "infer": cmd_infer,
    "record": cmd_record,
    "run": cmd_run,
    "materialize": cmd_materialize,
    "validate": cmd_validate,
    "annotations": cmd_annotations,
    "dedupe": cmd_dedupe,
    "linkcheck": cmd_linkcheck,
    "extract": cmd_extract,
    "report": cmd_report,
    "sources": cmd_sources,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _configure_logging(args.verbose)
    return _COMMANDS[args.command](args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
