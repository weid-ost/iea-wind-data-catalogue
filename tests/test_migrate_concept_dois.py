"""The one-off #52 migration, on a log small enough to read, and as it shipped.

``scripts/migrate_concept_dois.py`` ran once on the trunk's logs, and what it
wrote is in ``data/events/``. Every note it wrote is shown on a record page, in
its history, beside the version DOIs the annotation added (EventHistory names
them from the data). So each note says only where those DOIs came from, in the
page's words: they had pages of their own, or the record's own sources had
already named them. A carried observation says which version DOI it saw.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

from harvest import config
from harvest.identity import slug_for_identity
from harvest.models import Event

SCRIPT = config.repo_root() / "scripts" / "migrate_concept_dois.py"

CONCEPT = "10.5072/zenodo.700"
#: A version that was a record of its own until the migration.
VERSION = "10.5072/zenodo.701"
#: A version the concept's own observation named, which never was a record.
NAMED = "10.5072/zenodo.702"

#: The pipeline's words, which the record page does not use.
PIPELINE_WORDS = ("#52", "alias_dois", "keyed", "scrape")


def load_script() -> ModuleType:
    """The script is not a package; its dataclasses need it in ``sys.modules``."""
    if "migrate_concept_dois" in sys.modules:
        return sys.modules["migrate_concept_dois"]
    spec = importlib.util.spec_from_file_location("migrate_concept_dois", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write_log(events_dir: Path, event: Event) -> None:
    path = events_dir / f"{slug_for_identity(event.identity_key)}.jsonl"
    path.write_text(f"{event.to_jsonl()}\n", encoding="utf-8")


def read_log(events_dir: Path, identity: str) -> list[Event]:
    path = events_dir / f"{slug_for_identity(identity)}.jsonl"
    return [Event.from_jsonl(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def migrated(tmp_path: Path) -> Path:
    """A concept Zenodo described, and one of its versions a Task page cited."""
    events_dir, annotations_dir = tmp_path / "events", tmp_path / "annotations"
    events_dir.mkdir()
    annotations_dir.mkdir()
    write_log(events_dir, Event(
        observed_at="2026-09-01T00:00:00Z",
        event_type="scraped",
        identity_key=CONCEPT,
        source_system="zenodo",
        source_id="702",
        source_key="1",
        actor="harvest/zenodo",
        discovered_via=["community:iea_wind_task_43"],
        source={"doi": CONCEPT, "title": "A deposit", "iea_task": ["task-43"],
                "extra": {"zenodo_version_doi": NAMED}},
    ))
    write_log(events_dir, Event(
        observed_at="2026-09-02T00:00:00Z",
        event_type="scraped",
        identity_key=VERSION,
        source_system="ieawind",
        source_id=VERSION,
        source_key="a",
        actor="harvest/ieawind",
        discovered_via=["task-page:task-49"],
        source={"doi": VERSION, "title": "A deposit, version 1", "iea_task": ["task-49"],
                "related_identifiers": [{"relation": "IsVersionOf", "identifier": CONCEPT,
                                         "identifier_type": "DOI"}],
                "extra": {"cited_on": ["https://iea-wind.org/task49/"]}},
    ))
    load_script().migrate(events_dir, annotations_dir, apply=True)
    return events_dir


class TestOnALogSmallEnoughToRead:
    def test_the_version_is_folded_into_its_concept(self, migrated: Path) -> None:
        assert not (migrated / f"{slug_for_identity(VERSION)}.jsonl").exists()
        assert {event.identity_key for event in read_log(migrated, CONCEPT)} == {CONCEPT}

    def test_each_annotation_says_where_its_version_dois_came_from(self, migrated: Path) -> None:
        """Two annotations, because the history names the DOIs each one added."""
        given = [
            (event.local, event.note)
            for event in read_log(migrated, CONCEPT)
            if event.actor == "migration"
        ]
        assert given == [
            ({"alias_dois": [VERSION]}, "It had a page of its own until then."),
            ({"alias_dois": [NAMED]}, "This record's sources had already named it."),
        ]

    def test_a_carried_observation_says_which_version_it_saw(self, migrated: Path) -> None:
        carried = [event for event in read_log(migrated, CONCEPT) if event.source_system == "ieawind"]
        assert [event.note for event in carried] == [
            f"Seen under version DOI {VERSION}: only where it was found and its Tasks are kept."
        ]
        assert carried[0].source["iea_task"] == ["task-49"]
        assert "title" not in carried[0].source, "the concept keeps its own description"

    def test_no_note_uses_the_pipelines_words(self, migrated: Path) -> None:
        for event in read_log(migrated, CONCEPT):
            assert not [word for word in PIPELINE_WORDS if word in (event.note or "")], event.note


class TestAsItShipped:
    """What ``data/events/`` holds, which every record page's history shows."""

    def test_every_note_the_migration_wrote_is_one_the_page_can_show(self) -> None:
        script = load_script()
        written = 0
        for path in sorted(config.events_dir().glob("*.jsonl")):
            for line in path.read_text(encoding="utf-8").splitlines():
                event = json.loads(line)
                if event.get("actor") != "migration":
                    continue
                written += 1
                several = len(event["local"]["alias_dois"]) > 1
                assert set(event["local"]) == {"alias_dois"}, path.name
                assert event["note"] in (script.FOLDED[several], script.NAMED[several]), path.name
        if not written:
            pytest.skip("data/events/ holds no migration annotation in this checkout")

    def test_no_note_names_the_issue_or_the_field(self) -> None:
        for path in sorted(config.events_dir().glob("*.jsonl")):
            for line in path.read_text(encoding="utf-8").splitlines():
                note = json.loads(line).get("note") or ""
                assert "#52" not in note and "alias_dois" not in note, f"{path.name}: {note}"
