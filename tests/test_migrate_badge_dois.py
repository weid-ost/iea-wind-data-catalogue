"""The one-off migration for #53: a repository is its own record, and cites its badge's DOI."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from harvest import config
from harvest.events import annotate, read_all_events, record_scrape

SCRIPT = config.repo_root() / "scripts" / "migrate_badge_dois.py"
SHARED = "10.5072/zenodo.3414196"
ALONE = "10.5072/zenodo.23569977"


def load_script() -> ModuleType:
    if "migrate_badge_dois" in sys.modules:
        return sys.modules["migrate_badge_dois"]
    spec = importlib.util.spec_from_file_location("migrate_badge_dois", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["migrate_badge_dois"] = module
    spec.loader.exec_module(module)
    return module


def scrape(events: Path, identity: str, system: str, source_id: str, minute: int,
           **source: object) -> None:
    record_scrape(
        identity_key=identity, source_system=system, source_id=source_id,
        source_key=f"k{minute}", source={"title": source_id, **source},
        provenance={"doi": {"extraction_method": "pattern"}} if "doi" in source else {},
        discovered_via=[f"org:{source_id.split('/')[0]}"] if system == "github" else [],
        events_dir=events, observed_at=f"2026-12-01T00:{minute:02d}:00Z",
    )


def corpus(tmp_path: Path) -> tuple[Path, Path]:
    """The two splits #44 found, in miniature."""
    events, records = tmp_path / "events", tmp_path / "records"
    records.mkdir()
    scrape(events, SHARED, "zenodo", "3414196", 0, doi=SHARED)
    for minute, repo in enumerate(["T32/white-paper-openLidar", "T32/wind-lidar-ontology"] * 2, 1):
        scrape(events, SHARED, "github", repo, minute, doi=SHARED, iea_task=["task-32"],
               alias_dois=["10.5072/zenodo.3414197"],
               related_identifiers=[{"relation": "HasVersion", "identifier": "10.5072/zenodo.3414197",
                                     "identifier_type": "DOI"}])
    annotate(SHARED, {"alias_dois": ["10.5072/zenodo.3414197"]}, actor="migration",
             events_dir=events, observed_at="2026-12-01T00:10:00Z")
    scrape(events, "github|Sys/ROWP", "github", "Sys/ROWP", 11)
    scrape(events, ALONE, "github", "Sys/ROWP", 12, doi=ALONE, notes="now with a badge")
    annotate(ALONE, {"alias_dois": ["10.5072/zenodo.23569978"]}, actor="migration",
             events_dir=events, observed_at="2026-12-01T00:13:00Z")
    for name in ("doi-10-5072-zenodo-23569977", "doi-10-5072-zenodo-3414196"):
        (records / f"{name}.json").write_text("{}", encoding="utf-8")
    return events, records


class TestTheMigration:
    def test_each_repository_gets_its_own_log_and_cites_the_deposit(self, tmp_path: Path) -> None:
        events, records = corpus(tmp_path)
        load_script().migrate(events, records, apply=True)
        logs = read_all_events(events)

        for repo in ("T32/white-paper-openLidar", "T32/wind-lidar-ontology"):
            moved = logs[f"github|{repo}"]
            assert [e.source_id for e in moved] == [repo, repo]
            for event in moved:
                assert "doi" not in event.source and "alias_dois" not in event.source
                assert event.source["related_identifiers"] == [
                    {"relation": "Cites", "identifier": SHARED, "identifier_type": "DOI"}
                ], "and no HasVersion, which dedupe would read as one artifact"
                assert event.source["iea_task"] == ["task-32"], "its evidence moves with it"
                assert event.discovered_via == ["org:T32"]
                assert "doi" not in event.provenance

    def test_the_deposit_keeps_its_own_description_and_annotations(self, tmp_path: Path) -> None:
        events, records = corpus(tmp_path)
        load_script().migrate(events, records, apply=True)
        deposit = read_all_events(events)[SHARED]
        assert [(e.event_type, e.source_system) for e in deposit] == [
            ("scraped", "zenodo"), ("annotated", None),
        ]
        assert (records / "doi-10-5072-zenodo-3414196.json").exists()

    def test_a_repository_that_gained_a_badge_is_one_log_again(self, tmp_path: Path) -> None:
        events, records = corpus(tmp_path)
        report = load_script().migrate(events, records, apply=True)
        logs = read_all_events(events)
        assert [e.source.get("notes") for e in logs["github|Sys/ROWP"]] == [
            None, "now with a badge",
        ]
        assert ALONE not in logs, "a DOI log left with no scrape goes"
        assert not (records / "doi-10-5072-zenodo-23569977.json").exists()
        assert report.deleted == ["doi-10-5072-zenodo-23569977"]

    def test_a_dry_run_writes_nothing(self, tmp_path: Path) -> None:
        events, records = corpus(tmp_path)
        before = {p.name: p.read_text("utf-8") for p in events.glob("*.jsonl")}
        report = load_script().migrate(events, records, apply=False)
        assert report.scrapes_moved == 5
        assert {p.name: p.read_text("utf-8") for p in events.glob("*.jsonl")} == before

    def test_a_second_run_changes_nothing(self, tmp_path: Path) -> None:
        events, records = corpus(tmp_path)
        load_script().migrate(events, records, apply=True)
        after = {p.name: p.read_text("utf-8") for p in events.glob("*.jsonl")}
        report = load_script().migrate(events, records, apply=True)
        assert report.scrapes_moved == 0
        assert {p.name: p.read_text("utf-8") for p in events.glob("*.jsonl")} == after


class TestTheShippedCatalogue:
    def test_no_repository_declares_itself_the_deposit_it_cites(self) -> None:
        """The badge's version DOIs, written as HasVersion before #53, are gone:
        dedupe would read them as one artifact and merge the two records.
        (A deposit may still declare its repository the same work, in its own
        registry record; that is the deposit's statement, not the badge's.)"""
        from harvest.dedupe import find_candidates, load_resolved

        candidates = find_candidates(load_resolved(config.events_dir()), root=config.repo_root())
        assert not [c for c in candidates if c.evidence.startswith("github|")]

    def test_no_github_scrape_is_keyed_on_a_doi(self) -> None:
        """#53's Done-when for the data: the migration ran, and the adapter keeps it so."""
        from harvest.doi import normalise_doi

        for identity, events in read_all_events(config.events_dir()).items():
            if normalise_doi(identity):
                assert not [e for e in events if e.source_system == "github"], identity

    def test_the_two_lidar_repositories_are_two_records(self) -> None:
        logs = read_all_events(config.events_dir())
        for repo in ("white-paper-openLidar", "wind-lidar-ontology"):
            events = logs[f"github|IEA-Wind-Task-32/{repo}"]
            assert {e.source_id for e in events} == {f"IEA-Wind-Task-32/{repo}"}
