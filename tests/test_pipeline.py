"""The staged pipeline (ADR-0044): stages, deadlines, whole files, carry-over.

Fixtures (cross-cutting, ``data/fixtures/fixtures-catalogue.md``):

* ``x-62-describe-cut-short`` — the 16 December 2026 run (97f62e7, #78): the
  describe step ran out of time, and iea-wind.org's page-only reading was
  recorded anyway, stripping 21 records to their DOI and Task. A record keyed
  on a DOI is now recorded from a source that is not its authority only once
  an authority has described it, and a DOI the describe stage did not reach
  holds its record back: it is never written half-built and never dropped.
* ``x-63-killed-stage`` — a stage killed mid-write leaves only whole files,
  and the stages after it work on those.
* ``x-64-max-records-counts-changes`` — the fetch stage stops a source at
  ``max_records`` changed observations; unchanged ones never count, and
  observations carried from an earlier run count first.
* ``x-65-carry-over`` — what a run leaves in the work directory is pending
  next run unless recorded, superseded, stale or unreadable, and a run with
  no carried work directory records the same.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

import pytest
import yaml

from harvest import config
from harvest.adapters.base import Adapter, Deferral, SourceConfig
from harvest.doi import DoiResolution
from harvest.events import read_all_events, record_scrape
from harvest.models import FieldProvenance, MappedObservation, RawObservation, SourceNamespace
from harvest.pipeline import (
    STAGES,
    Deadline,
    WorkDir,
    load_settings,
    reconcile,
    write_atomic,
)
from harvest.stages import (
    MAX_RECORDS,
    fetch_source,
    infer_source,
    record_source,
    tidy_fetched,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "data" / "fixtures" / "cross-cutting"


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


X62, X63, X64, X65 = (fixture(name) for name in (
    "x-62-describe-cut-short", "x-63-killed-stage", "x-64-max-records-counts-changes",
    "x-65-carry-over"))
DOI = X62["scenario"]["cited_doi"]


# ---------------------------------------------------------------------------
# A small source: each observation cites the DOI it is keyed on
# ---------------------------------------------------------------------------


class Citing(Adapter):
    """A source that is not a DOI authority, keyed on the DOIs it cites (as iea-wind.org is)."""

    source_name = "citing"
    tier = 1
    source_key_semantics = "test"
    describes_work = False

    def __init__(self, items: Iterable[tuple[str, str]] = (), **kwargs: Any) -> None:
        super().__init__(config=SourceConfig.from_mapping("citing", {}), **kwargs)
        self.items = list(items)
        self.asked = 0

    def harvest(self) -> Iterable[RawObservation]:
        for doi, key in self.items:
            self.asked += 1
            yield RawObservation(source_system="citing", source_id=doi, source_key=key,
                                 payload={"doi": doi, "task": "task-43"},
                                 discovered_via=["task-page:task-43"])

    def cites(self, raw: RawObservation) -> list[str]:
        return [raw.payload["doi"]]

    def map(self, raw: RawObservation) -> MappedObservation:
        doi = raw.payload["doi"]
        return MappedObservation(
            identity_key=doi, source_system="citing", source_id=doi,
            source_key=raw.source_key, fetched_at=raw.fetched_at,
            source=SourceNamespace(doi=doi, iea_task=[raw.payload["task"]]),
            provenance={"iea_task": FieldProvenance(extraction_method="pattern",
                                                   source_system="citing")},
        )


class Registry:
    """A registry that knows ``described``, says ``missing`` do not exist, and has
    not been asked about anything else."""

    def __init__(self, described: Iterable[str] = (), missing: Iterable[str] = ()) -> None:
        self._described, self._missing = set(described), set(missing)

    def resolve(self, doi: str) -> DoiResolution | None:
        if doi in self._described:
            return DoiResolution(doi=doi, resolved=True, agency="crossref",
                                 payload={"message": {"DOI": doi}})
        if doi in self._missing:
            return DoiResolution(doi=doi, resolved=False, reason="did-not-resolve")
        return None

    def search_title(self, title: str) -> None:
        return None

    def described(self, doi: str) -> bool:
        return doi in self._described


def describe(events: Path, doi: str, title: str = X62["scenario"]["described_title"]) -> None:
    record_scrape(identity_key=doi, source_system="crossref", source_id=doi, source_key="cr-1",
                  source={"doi": doi, "title": title, "license_id": "cc-by"},
                  discovered_via=["describe:doi"], events_dir=events,
                  observed_at="2026-12-01T00:00:00Z")


def run(adapter: Citing, work: WorkDir, events: Path, registry: Registry,
        max_records: int = 50, described: set[str] | None = None) -> tuple[Any, Any, Any]:
    fetched = fetch_source(adapter, work, Deadline(None), max_records, events)
    work.clear("observations")  # as the infer stage does
    inferred = infer_source(adapter, work, registry, events, described or set())
    recorded = record_source(adapter.source_name, work, events)
    tidy_fetched(work, {adapter.source_name: {}}, events,
                 {"sources": {adapter.source_name: inferred.as_dict()}},
                 {adapter.source_name: recorded}, {adapter.source_name: adapter})
    return fetched, inferred, recorded


# ---------------------------------------------------------------------------
# x-62 — a describe stage cut short defers; it never damages
# ---------------------------------------------------------------------------


class TestX62DescribeCutShort:
    def test_a_doi_no_authority_described_is_held_back_not_written(self, tmp_path: Path) -> None:
        """97f62e7: nothing had described the DOI and the describe step never ran."""
        events, work = tmp_path / "events", WorkDir(tmp_path / "work")
        k1, expected = X62["scenario"]["first_key"], X62["expected"]["undescribed"]
        _fetched, inferred, recorded = run(Citing([(DOI, k1)]), work, events, Registry())
        assert recorded.changed == expected["changed"]
        assert read_all_events(events) == {}
        [deferral] = inferred.deferred
        assert (deferral.reason, deferral.dois) == (expected["deferral_reason"], [DOI])
        assert len(work.fetched("citing")) == expected["pending"], "it stays pending"

    def test_once_described_it_is_recorded_beside_the_description(self, tmp_path: Path) -> None:
        events, work = tmp_path / "events", WorkDir(tmp_path / "work")
        k1, expected = X62["scenario"]["first_key"], X62["expected"]["described"]
        run(Citing([(DOI, k1)]), work, events, Registry())
        describe(events, DOI)
        _fetched, inferred, recorded = run(Citing([(DOI, k1)]), work, events,
                                           Registry(described=[DOI]), described={DOI})
        assert (recorded.changed, inferred.deferred) == (expected["changed"], [])
        systems = [e.source_system for e in read_all_events(events)[DOI]]
        assert systems == expected["systems"]

    def test_a_held_record_keeps_its_description_when_the_page_moves(self, tmp_path: Path) -> None:
        """#78: the page's new reading waits for nothing, and takes nothing away."""
        events, work = tmp_path / "events", WorkDir(tmp_path / "work")
        scenario, expected = X62["scenario"], X62["expected"]["page_moves"]
        describe(events, DOI)
        run(Citing([(DOI, scenario["first_key"])]), work, events, Registry(described=[DOI]),
            described={DOI})
        _f, _i, recorded = run(Citing([(DOI, scenario["moved_key"])]), work, events, Registry(),
                               described={DOI})
        assert recorded.changed == expected["changed"]
        crossref = [e for e in read_all_events(events)[DOI] if e.source_system == "crossref"]
        assert crossref[-1].source["title"] == expected["title_kept"]

    def test_only_not_found_drops_a_doi(self, tmp_path: Path) -> None:
        events, work = tmp_path / "events", WorkDir(tmp_path / "work")
        adapter = Citing([(DOI, "k1")])

        class Strict(Citing):
            def assemble(self, raws, registry):  # the default: resolve or drop
                for raw in raws:
                    yield from self.complete(raw, registry)

        gone = X62["scenario"]["registered_nowhere"]
        strict = Strict([(DOI, "k1"), (gone, "k2")])
        fetch_source(strict, work, Deadline(None), 50, events)
        inferred = infer_source(strict, work, Registry(missing=[gone]), events, set())
        assert [d["doi"] for d in strict.drop_log.as_notices()] == X62["expected"]["dropped"]
        assert [d.dois for d in inferred.deferred] == [[DOI]], "not reached: waits"
        assert adapter.drop_log.as_notices() == []


# ---------------------------------------------------------------------------
# x-63 — a killed stage leaves only whole files
# ---------------------------------------------------------------------------


class TestX63KilledStage:
    def test_a_write_that_dies_leaves_the_old_file_and_no_half(self, tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
        target = tmp_path / "a.json"
        write_atomic(target, X63["scenario"]["whole"])

        def killed(src: str, dst: str) -> None:
            raise KeyboardInterrupt("SIGKILL stands in here")

        monkeypatch.setattr(os, "replace", killed)
        with pytest.raises(KeyboardInterrupt):
            write_atomic(target, X63["scenario"]["truncated"])
        assert json.loads(target.read_text()) == X63["expected"]["file_after_kill"]
        assert [p.name for p in tmp_path.iterdir()] == ["a.json"]

    def test_a_stray_temporary_file_is_never_read(self, tmp_path: Path) -> None:
        work = WorkDir(tmp_path)
        events = tmp_path / "events"
        fetch_source(Citing([(DOI, "k1")]), work, Deadline(None), 50, events)
        directory = work.dir("fetched", "citing")
        (directory / X63["scenario"]["stray_temporary_file"]).write_text('{"source_sys')
        assert len(work.fetched("citing")) == 1
        assert reconcile(work, lambda *_: False)["citing"].pending == 1

    def test_the_stages_after_a_stopped_fetch_work_on_what_it_wrote(self, tmp_path: Path) -> None:
        events, work = tmp_path / "events", WorkDir(tmp_path / "work")
        first, second = X63["scenario"]["cited_dois"]
        describe(events, first)
        describe(events, second)
        fetched = fetch_source(Citing([(first, "k1"), (second, "k2")]), work,
                               Deadline(0), 50, events)
        assert fetched.stopped == X63["expected"]["stopped"]
        inferred = infer_source(Citing(), work, Registry(), events, {first, second})
        recorded = record_source("citing", work, events)
        expected = X63["expected"]["recorded_after_stopped_fetch"]
        assert (inferred.observations, recorded.changed) == (expected, expected)

    def test_a_fetch_that_left_no_report_reads_nothing_and_unreaches_nothing(
        self, tmp_path: Path
    ) -> None:
        """A fetch step killed before its report: the run report cannot say what
        was read, so no source is called read (its last-read date stays), none is
        called unreachable, and a notice names the stage."""
        from harvest.runreport import compose

        work = WorkDir(tmp_path / "work")
        work.write_report("infer", {"sources": {"zenodo": {"assembled": 3, "observations": 3}}})
        before, expected = X63["scenario"]["last_read_before"], X63["expected"]["without_fetch_report"]
        payload = compose(work, {}, previous={"last_read": before}).as_dict()
        zenodo = payload["sources"]["zenodo"]
        assert zenodo["read"] == expected["read"]
        assert "the fetch stage did not report" in zenodo["unread"][0]
        assert payload["unreachable_sources"] == expected["unreachable_sources"]
        assert payload["last_read"] == before
        assert [n["stage"] for n in payload["notices"]
                if n["type"] == "stage_not_completed"] == expected["stage_not_completed"]


# ---------------------------------------------------------------------------
# x-64 — max_records counts changed observations, carried ones first
# ---------------------------------------------------------------------------


def x64_dois(count: int) -> list[str]:
    return [f'{X64["scenario"]["prefix"]}{n}' for n in range(count)]


class TestX64MaxRecords:
    scenario, expected = X64["scenario"], X64["expected"]

    def test_it_stops_reading_at_max_records_changed(self, tmp_path: Path) -> None:
        events, work = tmp_path / "events", WorkDir(tmp_path / "work")
        adapter = Citing([(d, "k") for d in x64_dois(self.scenario["listed"])])
        fetched = fetch_source(adapter, work, Deadline(None), self.scenario["max_records"], events)
        assert (fetched.fetched, fetched.stopped, adapter.asked) == (
            self.expected["fetched_at_cap"], self.expected["stopped"], self.expected["asked_at_cap"])
        assert MAX_RECORDS == self.expected["stopped"]

    def test_unchanged_observations_never_count(self, tmp_path: Path) -> None:
        events, work = tmp_path / "events", WorkDir(tmp_path / "work")
        dois = x64_dois(self.scenario["listed_after"])
        for doi in dois:
            describe(events, doi)
        held = dois[:self.scenario["recorded_unchanged"]]
        run(Citing([(d, "k") for d in held]), work, events, Registry(), described=set(dois))
        fetched = fetch_source(Citing([(d, "k") for d in dois]), WorkDir(tmp_path / "w2"),
                               Deadline(None), self.scenario["cap_after"], events)
        assert (fetched.unchanged, fetched.fetched, fetched.stopped) == (
            self.expected["unchanged_skipped"], self.expected["fetched_past_unchanged"],
            self.expected["stopped"])

    def test_carried_observations_count_first(self, tmp_path: Path) -> None:
        events, work = tmp_path / "events", WorkDir(tmp_path / "work")
        dois = x64_dois(self.scenario["listed"])
        fetch_source(Citing([(d, "k") for d in dois[:self.scenario["carried"]]]), work,
                     Deadline(None), 50, events)
        carried = reconcile(work, lambda *_: False)["citing"]
        assert carried.pending == self.scenario["carried"]
        fetched = fetch_source(Citing([(d, "k") for d in dois]), work, Deadline(None),
                               self.scenario["cap_with_carried"], events, pending=carried.pending)
        assert (fetched.already_pending, fetched.fetched, fetched.stopped) == (
            self.expected["already_pending"], self.expected["fetched_beside_carried"],
            self.expected["stopped"])
        assert len(work.fetched("citing")) == self.expected["pending_after"]

    def test_a_full_backlog_fetches_nothing(self, tmp_path: Path) -> None:
        events, work = tmp_path / "events", WorkDir(tmp_path / "work")
        adapter = Citing([(x64_dois(1)[0], "k")])
        cap = self.scenario["cap_with_carried"]
        fetched = fetch_source(adapter, work, Deadline(None), cap, events, pending=cap)
        assert (fetched.fetched, adapter.asked) == (self.expected["full_backlog_fetches"], 0)
        assert fetched.stopped == self.expected["stopped"]


# ---------------------------------------------------------------------------
# x-65 — carry-over
# ---------------------------------------------------------------------------


class TestX65CarryOver:
    def raw(self, key: str, fetched_at: str) -> RawObservation:
        return RawObservation(source_system="citing", source_id=DOI, source_key=key,
                              fetched_at=fetched_at, payload={"doi": DOI, "task": "task-43"})

    scenario, expected = X65["scenario"], X65["expected"]
    now = datetime.fromisoformat(X65["scenario"]["now"].replace("Z", "+00:00"))

    def test_a_newer_reading_supersedes_an_older_one(self, tmp_path: Path) -> None:
        work = WorkDir(tmp_path)
        for reading in (self.scenario["older"], self.scenario["newer"]):
            work.put_fetched(self.raw(reading["key"], reading["fetched_at"]))
        carried = reconcile(work, lambda *_: False, now=self.now)["citing"]
        expected = self.expected["superseded"]
        assert (carried.pending, carried.superseded) == (expected["pending"], expected["superseded"])
        [(_path, kept)] = work.fetched("citing")
        assert kept.source_key == expected["kept_key"]

    def test_a_stale_reading_is_dropped(self, tmp_path: Path) -> None:
        work = WorkDir(tmp_path)
        age = timedelta(days=self.scenario["stale_age_days"])
        work.put_fetched(self.raw("k1", (self.now - age).isoformat()))
        carried = reconcile(work, lambda *_: False, carry_over_days=self.scenario["carry_over_days"],
                            now=self.now)["citing"]
        assert (carried.pending, carried.stale) == (self.expected["stale"]["pending"],
                                                    self.expected["stale"]["stale"])

    def test_a_recorded_reading_is_dropped(self, tmp_path: Path) -> None:
        work = WorkDir(tmp_path)
        work.put_fetched(self.raw("k1", datetime.now(timezone.utc).isoformat()))
        carried = reconcile(work, lambda *_: True)["citing"]
        assert (carried.pending, carried.recorded) == (self.expected["recorded"]["pending"],
                                                       self.expected["recorded"]["recorded"])

    def test_an_unreadable_file_is_dropped(self, tmp_path: Path) -> None:
        work = WorkDir(tmp_path)
        work.dir("fetched", "citing").mkdir(parents=True)
        (work.dir("fetched", "citing") / "x.json").write_text(self.scenario["unreadable"])
        assert reconcile(work, lambda *_: False)["citing"].corrupt == self.expected["corrupt"]

    def test_without_the_carried_directory_the_same_events_are_written(self, tmp_path: Path) -> None:
        """The cache only saves work: losing it costs a fetch, never a record."""
        described = {DOI}
        results = []
        for carried in (True, False):
            events = tmp_path / f"events-{carried}"
            describe(events, DOI)
            work = WorkDir(tmp_path / f"work-{carried}")
            run(Citing([(DOI, "k1")]), work, events, Registry(), described=described)
            if not carried:
                work = WorkDir(tmp_path / "fresh")
            run(Citing([(DOI, "k1")]), work, events, Registry(), described=described)
            results.append([(e.source_system, e.source_key)
                            for e in read_all_events(events)[DOI]])
        assert results[0] == results[1]


# ---------------------------------------------------------------------------
# Timing: each stage's deadline inside its step, every step inside the job
# ---------------------------------------------------------------------------


class TestTiming:
    def workflow(self) -> dict:
        return yaml.safe_load((ROOT / ".github" / "workflows" / "catalogue.yml").read_text("utf-8"))

    def test_every_stage_has_a_step_timeout_and_a_deadline_three_minutes_inside_it(self) -> None:
        settings = load_settings()
        assert set(settings.stages) == set(STAGES)
        for name, timing in settings.stages.items():
            assert timing.step_timeout_minutes > 0, name
            if timing.deadline_minutes is not None:
                assert timing.deadline_minutes + 3 <= timing.step_timeout_minutes, name
        assert settings.stages["record"].deadline_minutes is None, "record runs to completion"

    def test_the_workflow_steps_have_the_timeouts_sources_yaml_gives(self) -> None:
        settings = load_settings()
        steps = {step.get("id"): step for step in self.workflow()["jobs"]["harvest"]["steps"]}
        for name, timing in settings.stages.items():
            assert steps[name]["timeout-minutes"] == timing.step_timeout_minutes, name

    def test_the_job_spans_every_step_with_a_margin(self) -> None:
        settings = load_settings()
        job = self.workflow()["jobs"]["harvest"]
        steps = sum(t.step_timeout_minutes for t in settings.stages.values())
        assert job["timeout-minutes"] >= (steps + settings.setup_minutes
                                          + settings.commit_minutes + settings.margin_minutes)

    def test_a_later_stage_still_runs_after_an_earlier_one_stops(self) -> None:
        steps = {step.get("id"): step for step in self.workflow()["jobs"]["harvest"]["steps"]}
        for name in ("describe", "infer", "record"):
            assert "!cancelled()" in steps[name]["if"], name

    def test_events_and_records_are_committed_only_when_record_succeeded(self) -> None:
        commit = next(step for step in self.workflow()["jobs"]["harvest"]["steps"]
                      if step.get("name") == "Commit the heartbeat")
        assert commit["env"]["HARVEST_OUTCOME"] == "${{ steps.record.outcome }}"
        assert re.search(r"git checkout HEAD -- data/events data/records", commit["run"])

    def test_the_work_directory_is_carried_and_never_committed(self) -> None:
        steps = self.workflow()["jobs"]["harvest"]["steps"]
        uses = [step.get("uses", "").split("@")[0] for step in steps]
        assert uses.index("actions/cache/restore") < [s.get("id") for s in steps].index("fetch")
        assert "actions/cache/save" in uses
        assert ".harvest/" in (ROOT / ".gitignore").read_text("utf-8")


def test_deferral_names_what_it_waits_for() -> None:
    assert Deferral("x", "awaiting description", ["10.1/a"]).as_dict() == {
        "source_id": "x", "reason": "awaiting description", "dois": ["10.1/a"],
    }


def test_the_stages_are_the_four_verbs() -> None:
    from harvest.cli import build_parser

    parser = build_parser()
    for stage in STAGES:
        assert parser.parse_args([stage]).command == stage
    assert config.load_sources()  # the real register still loads with its pipeline block


# ---------------------------------------------------------------------------
# ADR-0042 — a version's answer resolves its concept; the concept's is filed
# ---------------------------------------------------------------------------


def test_a_version_doi_s_description_is_never_filed_on_its_concept(tmp_path: Path) -> None:
    """The 16 December drill: DataCite's record of Zenodo version …604, asked
    because a Task page cites it, was filed on concept …603's record, and the
    two took turns there, the version's with none of the concept's keywords."""
    from harvest.adapters.base import load_adapters
    from harvest.stages import describe_observations

    concept, version = "10.5281/zenodo.15308603", "10.5281/zenodo.15308604"
    events, work = tmp_path / "events", WorkDir(tmp_path / "work")
    record_scrape(identity_key=concept, source_system="zenodo", source_id="15308603",
                  source_key="z-1", source={"doi": concept, "title": "Ontology"},
                  discovered_via=["community:x"], events_dir=events,
                  observed_at="2026-12-01T00:00:00Z")

    def answer(doi: str, relation: list[dict], keywords: list[str]) -> RawObservation:
        return RawObservation(
            source_system="datacite", source_id=doi, source_key=f"dc-{doi[-3:]}",
            discovered_via=["describe:doi"],
            payload={"id": doi, "attributes": {
                "doi": doi, "titles": [{"title": "Ontology"}], "types": {"resourceTypeGeneral": "Dataset"},
                "subjects": [{"subject": k} for k in keywords], "relatedIdentifiers": relation,
                "state": "findable", "url": f"https://zenodo.org/doi/{doi}"}})

    of_version = answer(version, [{"relatedIdentifier": concept, "relatedIdentifierType": "DOI",
                                   "relationType": "IsVersionOf"}], [])
    of_concept = answer(concept, [{"relatedIdentifier": version, "relatedIdentifierType": "DOI",
                                   "relationType": "HasVersion"}], ["Wind power", "IEA Wind Task 43"])
    sources = config.load_sources()
    load_adapters(list(sources))
    from harvest.adapters.base import get_adapter

    datacite = get_adapter("datacite")(config=SourceConfig.from_mapping("datacite", sources["datacite"]))
    assert datacite.map(of_version).identity_key == concept, "the version folds into its concept"
    held = datacite.map(of_concept)
    record_scrape(identity_key=concept, source_system="datacite", source_id=concept,
                  source_key=held.source_key, source={"doi": concept, "title": "Ontology"},
                  discovered_via=["describe:doi"], events_dir=events,
                  observed_at="2026-12-08T00:00:00Z")
    work.put_described("datacite", version, "described", of_version)
    work.put_described("datacite", concept, "described", of_concept)

    outcome = describe_observations(work, sources, events, set())["datacite"]
    assert (outcome.unchanged, outcome.observations) == (1, 0), (
        "the concept's answer is unchanged, and the version's is never filed in its place"
    )


# ---------------------------------------------------------------------------
# The stages' own rules: whole files, turns of a deadline, what is kept
# ---------------------------------------------------------------------------


def test_every_work_directory_file_is_written_whole_and_named_by_what_it_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing in ``.harvest/`` is written but through ``write_atomic``, and a newer
    reading of the same thing is a file of its own, never an overwrite."""
    from harvest import pipeline
    from harvest.registry import TitleSearch

    written: list[Path] = []

    def spy(path: Path, text: str) -> Path:
        written.append(path)
        return write_atomic(path, text)

    monkeypatch.setattr(pipeline, "write_atomic", spy)
    work = WorkDir(tmp_path)
    first = RawObservation(source_system="citing", source_id=DOI, source_key="k1",
                           fetched_at="2026-12-01T00:00:00Z", payload={"doi": DOI, "task": "task-43"})
    newer = first.model_copy(update={"source_key": "k2", "fetched_at": "2026-12-08T00:00:00Z"})
    work.put_fetched(first)
    work.put_fetched(first)
    work.put_fetched(newer)
    work.put_described("crossref", DOI, "described", first)
    work.put_title(TitleSearch("A title", "no-match"))
    work.put_observation("citing", {"mapped": Citing().map(first).model_dump(mode="json")})
    work.put_fetch_state("citing", {"urls": {}})
    work.write_report("fetch", {"sources": {}})

    on_disk = sorted(p for p in tmp_path.rglob("*") if p.is_file())
    assert on_disk == sorted(set(written)), "every file came through write_atomic"
    assert len(WorkDir.files(work.dir("fetched", "citing"))) == 2, (
        "the same reading twice is one file; a newer one is another"
    )


def test_a_turn_takes_its_weighted_share_and_leaves_what_it_does_not_use() -> None:
    clock = [1000.0]
    stage = Deadline(100.0, clock=lambda: clock[0])
    first = stage.share(1, 4)
    assert first.remaining() == pytest.approx(25.0)
    clock[0] += 5.0  # the first turn finishes early
    second = stage.share(1, 3)
    assert second.remaining() == pytest.approx(95.0 / 3), "its unused 20 s pass on"
    assert stage.share(10, 1).ends == stage.ends, "no turn outlasts its stage"
    assert Deadline(None).share(1, 4).ends is None


def test_a_fetch_stopped_by_its_deadline_keeps_no_fetch_state(tmp_path: Path) -> None:
    """Only a source that read every route may keep its validators (#29)."""
    events = tmp_path / "events"
    complete, stopped = WorkDir(tmp_path / "complete"), WorkDir(tmp_path / "stopped")
    items = [(DOI, "k1"), (X63["scenario"]["cited_dois"][0], "k2")]
    assert fetch_source(Citing(items), complete, Deadline(None), 50, events, fetch_states={}).complete
    outcome = fetch_source(Citing(items), stopped, Deadline(0), 50, events, fetch_states={})
    assert outcome.stopped == "deadline" and not outcome.complete
    assert complete.fetch_state("citing") is not None
    assert stopped.fetch_state("citing") is None


def test_the_infer_stage_closes_the_adapter_when_assembling_fails(tmp_path: Path) -> None:
    class Broken(Citing):
        closed = False

        def assemble(self, raws, registry):  # noqa: ANN001, ANN201
            raise RuntimeError("upstream changed its shape")
            yield  # pragma: no cover

        def close(self) -> None:
            self.closed = True

    events, work = tmp_path / "events", WorkDir(tmp_path / "work")
    fetch_source(Citing([(DOI, "k1")]), work, Deadline(None), 50, events)
    adapter = Broken()
    outcome = infer_source(adapter, work, Registry(), events, set())
    assert adapter.closed is True
    assert outcome.errors == ["RuntimeError: upstream changed its shape"]


def test_the_record_stage_asks_nothing(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from harvest.stages import record_stage

    sent: list[str] = []

    def refuse(self: httpx.Client, request: httpx.Request, **_: Any) -> httpx.Response:
        sent.append(str(request.url))
        raise httpx.ConnectError("the record stage asks nothing", request=request)

    monkeypatch.setattr(httpx.Client, "send", refuse)
    work = WorkDir(repo / ".harvest")
    mapped = MappedObservation(
        identity_key=DOI, source_system="crossref", source_id=DOI, source_key="cr-1",
        source=SourceNamespace(doi=DOI, title="A described work", license_id="cc-by"),
    )
    work.put_observation("crossref", {"mapped": mapped.model_dump(mode="json"),
                                      "discovered_via": ["describe:doi"],
                                      "fetched_at": "2026-12-01T00:00:00Z"})
    report = record_stage(work, root=repo)
    assert report.records_total == 1
    assert sent == []


def test_the_record_stage_keeps_a_source_s_fetch_state_only_if_it_finished(repo: Path) -> None:
    """Deferred or failed in the infer stage: the last committed state stays (#29, ADR-0044 §7)."""
    from harvest.stages import record_stage

    work = WorkDir(repo / ".harvest")
    for source in ("datacite", "zenodo", "github"):
        work.put_fetch_state(source, {"mapping_version": 1, "config": "c",
                                      "urls": {f"https://{source}.example/": {"etag": '"e"'}}})
    work.write_report("infer", {"sources": {
        "datacite": {"deferred": [], "errors": []},
        "zenodo": {"deferred": [{"source_id": "1", "reason": "awaiting description", "dois": []}]},
        "github": {"deferred": [], "errors": ["RuntimeError: boom"]},
    }})
    record_stage(work, root=repo, annotations=False, materialize=False)
    saved = json.loads(config.fetch_state_path(repo).read_text("utf-8"))
    assert set(saved["sources"]) == {"datacite"}
