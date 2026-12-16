"""The describe stage: every DOI cited or held, described by its authority (#53, ADR-0044).

Fixtures: x-37 (an iea-wind.org DOI described by Crossref reads Journal article;
a Zenodo deposit on a Task page shows Zenodo's title and the page's Task),
zen-13 (Zenodo describes a DOI another source found), gh-02 (a README badge
DOI is held through the repository's citation), x-62 (a describe stage cut
short leaves what it did not reach not reached, never "not found").
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from harvest import config
from harvest.adapters.base import SourceConfig
from harvest.adapters.crossref import CrossrefAdapter
from harvest.adapters.datacite import DataCiteAdapter
from harvest.adapters.zenodo import ZenodoAdapter
from harvest.describe import DESCRIBE_ROUTE, TURNS, describe_stage, due, held_dois
from harvest.events import record_scrape
from harvest.http import FetchResult
from harvest.models import RawObservation
from harvest.pipeline import Settings, WorkDir
from harvest.registry import DESCRIBED, FAILED, NOT_FOUND, FileRegistry

FIXTURES = config.fixtures_dir()
WEEKS = [date(2026, 12, 14) + timedelta(weeks=n) for n in range(4)]
ARTICLE = "10.5194/wes-9-883-2024"
DEPOSIT = "10.5281/zenodo.4549875"


def crossref_message() -> dict:
    path = FIXTURES / "ieawind" / "raw" / "iea-01-canonical-crossref.json"
    return json.loads(path.read_text(encoding="utf-8"))["message"]


def hold(events_dir: Path, identity: str, *systems: str, source: dict | None = None) -> None:
    for minute, system in enumerate(systems):
        record_scrape(
            identity_key=identity, source_system=system, source_id=identity,
            source_key=f"k{minute}", source=source or {"doi": identity, "title": "x"},
            events_dir=events_dir, observed_at=f"2026-12-01T00:0{minute}:00Z",
        )


class Answers:
    """A client that answers by URL substring, and records every URL asked."""

    def __init__(self, table: dict[str, tuple[int, Any]]) -> None:
        self.table = table
        self.urls: list[str] = []

    def get(self, url: str, **_: object) -> FetchResult:
        self.urls.append(url)
        for token, (status, body) in self.table.items():
            if token in url:
                return FetchResult(url=url, status_code=status, changed=True,
                                   text=json.dumps(body) if body is not None else "")
        return FetchResult(url=url, status_code=404, changed=False)

    def close(self) -> None:
        pass


def crossref(events_dir: Path, client: Answers) -> CrossrefAdapter:
    adapter = CrossrefAdapter(
        config=SourceConfig.from_mapping("crossref", {"queries": ["IEA Wind Task"]}),
        client=client,
    )
    adapter.events_dir, adapter.today = events_dir, WEEKS[0]
    return adapter


EMPTY_LISTING = (200, {"message": {"items": [], "total-results": 0}})


# ---------------------------------------------------------------------------
# x-37 — the two Done-when records, built by the adapters' own map()
# ---------------------------------------------------------------------------


class TestX37DescribedByAuthority:
    def fixture(self) -> tuple[dict, dict]:
        fixture = json.loads((FIXTURES / "cross-cutting" / "x-37-described-by-authority.json")
                             .read_text("utf-8"))
        raw = json.loads((FIXTURES / "cross-cutting" / fixture["raw"]).read_text("utf-8"))
        return fixture, raw

    def test_the_events_are_what_the_adapters_write(self, tmp_path: Path) -> None:
        from harvest.adapters import get_adapter
        from harvest.models import RawObservation

        fixture, raw = self.fixture()
        events = tmp_path / "events"
        sources = config.load_sources()
        for observation in raw["observations"]:
            system = observation["source_system"]
            payload = observation.get("payload")
            if payload is None:
                payload = json.loads((FIXTURES / observation["payload_file"]).read_text("utf-8"))
                if observation.get("payload_member"):
                    payload = payload[observation["payload_member"]]
            adapter = get_adapter(system)(config=SourceConfig.from_mapping(system, sources[system]))
            mapped = adapter.map(RawObservation(
                source_system=system, source_id=observation["source_id"],
                source_key=observation["source_key"], fetched_at=observation["observed_at"],
                payload=payload, discovered_via=observation["discovered_via"],
            ))
            record_scrape(
                identity_key=mapped.identity_key, source_system=mapped.source_system,
                source_id=mapped.source_id, source_key=mapped.source_key,
                source=mapped.source.model_dump(mode="json", exclude_none=True),
                provenance=mapped.provenance, discovered_via=observation["discovered_via"],
                events_dir=events, observed_at=observation["observed_at"],
            )
        written = sorted(
            (json.loads(line) for path in sorted(events.glob("*.jsonl"))
             for line in path.read_text("utf-8").splitlines()),
            key=lambda event: event["observed_at"],
        )
        assert written == raw["events"]

    @staticmethod
    def extras(record: dict) -> dict[str, str]:
        return {extra["key"]: extra["value"] for extra in record["extras"]}

    def test_the_article_reads_journal_article_with_its_type_from_crossref(self) -> None:
        """#8: before #53 this record read "Publication (unspecified)"."""
        fixture, _ = self.fixture()
        extras = self.extras(fixture["expected_records"]["doi-10-5194-wes-9-883-2024"])
        provenance = json.loads(extras["provenance"])
        assert extras["resource_type"] == "journal-article"
        assert provenance["resource_kind"]["source_system"] == "crossref"
        assert json.loads(extras["iea_task"]) == ["task-43"]
        assert json.loads(extras["source_systems"]) == ["crossref", "ieawind"]

    def test_the_deposit_shows_zenodos_title_and_the_pages_task(self) -> None:
        fixture, _ = self.fixture()
        record = fixture["expected_records"]["doi-10-5281-zenodo-4549875"]
        extras = self.extras(record)
        assert record["title"] == (
            "OpenOA: An Open-Source Codebase For Operational Analysis of Wind Farms"
        )
        assert json.loads(extras["provenance"])["title"]["source_system"] == "zenodo"
        assert json.loads(extras["iea_task"]) == ["task-43", "task-49"]
        assert extras["source_url"].startswith("https://zenodo.org/"), (
            "the work's own landing page leads, not the Task page citing it"
        )


# ---------------------------------------------------------------------------
# Which DOIs, which authority, when
# ---------------------------------------------------------------------------


class TestWhichDois:
    def test_every_record_keyed_on_a_doi_and_every_badge_doi(self, tmp_path: Path) -> None:
        hold(tmp_path, ARTICLE, "ieawind")
        hold(tmp_path, "github|IEA-Wind-Task-32/wind-lidar-ontology", "github", source={
            "title": "x",
            "related_identifiers": [{"relation": "Cites", "identifier": "10.5281/zenodo.3414196",
                                     "identifier_type": "DOI"}],
        })
        hold(tmp_path, "osti|1", "osti")
        assert held_dois(tmp_path) == {
            ARTICLE: frozenset({"ieawind"}), "10.5281/zenodo.3414196": frozenset(),
        }

    def test_only_the_latest_github_scrape_names_the_badge(self, tmp_path: Path) -> None:
        cites = {"title": "x", "related_identifiers": [
            {"relation": "Cites", "identifier": "10.5281/zenodo.1", "identifier_type": "DOI"}]}
        record_scrape(identity_key="github|a/b", source_system="github", source_id="a/b",
                      source_key="k1", source=cites, events_dir=tmp_path,
                      observed_at="2026-12-01T00:00:00Z")
        record_scrape(identity_key="github|a/b", source_system="github", source_id="a/b",
                      source_key="k2", source={"title": "x"}, events_dir=tmp_path,
                      observed_at="2026-12-02T00:00:00Z")
        assert held_dois(tmp_path) == {}


class TestWhichAuthority:
    def test_zenodo_describes_zenodo_dois_only(self) -> None:
        assert ZenodoAdapter.describes(DEPOSIT, frozenset({"datacite"}))
        assert not ZenodoAdapter.describes(ARTICLE, frozenset())

    def test_datacite_and_crossref_each_describe_what_the_other_has_not(self) -> None:
        nobody = frozenset({"ieawind"})
        assert DataCiteAdapter.describes(ARTICLE, nobody)
        assert CrossrefAdapter.describes(ARTICLE, nobody)
        assert not DataCiteAdapter.describes(ARTICLE, frozenset({"crossref"}))
        assert not CrossrefAdapter.describes(DEPOSIT, nobody), "Crossref never mints Zenodo's"
        assert not CrossrefAdapter.describes("10.1234/x", frozenset({"datacite"}))


class TestWhen:
    def test_every_doi_is_due_in_exactly_one_week_of_the_period(self) -> None:
        for doi in (ARTICLE, DEPOSIT, "10.1234/a", "10.1234/b"):
            assert sum(due(doi, 4, day) for day in WEEKS) == 1


# ---------------------------------------------------------------------------
# The describe stage
# ---------------------------------------------------------------------------


def datacite(client: Answers) -> DataCiteAdapter:
    return DataCiteAdapter(
        config=SourceConfig.from_mapping("datacite", {
            "api": "https://api.datacite.org/dois", "queries": ['"IEA Wind Task"'],
        }),
        client=client,
    )


def stage(tmp_path: Path, adapters: dict, seconds: float | None = None,
          work: WorkDir | None = None) -> tuple[WorkDir, dict]:
    work = work or WorkDir(tmp_path / "work")
    report = describe_stage(work, deadline_seconds=seconds, settings=Settings(),
                            today=WEEKS[0], events_dir=tmp_path / "events", adapters=adapters)
    return work, report


def cite(work: WorkDir, *dois: str) -> None:
    """A fetched OSTI observation citing each of ``dois``: what the stage must describe."""
    for n, doi in enumerate(dois):
        work.put_fetched(RawObservation(source_system="osti", source_id=str(n), source_key=f"k{n}",
                                        payload={"osti_id": str(n), "doi": doi}))


class TestTheStage:
    def test_it_describes_a_doi_only_a_task_page_holds(self, tmp_path: Path) -> None:
        """#8, #78: the page found it; Crossref's own mapping says what it is."""
        hold(tmp_path / "events", ARTICLE, "ieawind")
        client = Answers({f"/works/{ARTICLE}": (200, {"message": crossref_message()})})
        work, report = stage(tmp_path, {"datacite": datacite(Answers({})),
                                        "crossref": crossref(tmp_path / "events", client)})
        assert work.described_entry("datacite", ARTICLE)["outcome"] == NOT_FOUND, (
            "asked of DataCite first, which answers 404 for a Crossref DOI")
        entry = work.described_entry("crossref", ARTICLE)
        assert entry["outcome"] == DESCRIBED
        raw = RawObservation.model_validate(entry["raw"])
        assert (raw.source_id, raw.discovered_via) == (ARTICLE, [DESCRIBE_ROUTE])
        mapped = CrossrefAdapter(config=SourceConfig.from_mapping("crossref", {})).map(raw)
        assert mapped.source.extra["crossref_type"] == "journal-article"
        assert report["authorities"]["crossref"]["described"] == 1

    def test_a_doi_a_fetched_observation_cites_is_asked_first(self, tmp_path: Path) -> None:
        for n in range(3):
            hold(tmp_path / "events", f"10.1234/held-{n}", "ieawind")
        client = Answers({})
        work = WorkDir(tmp_path / "work")
        cite(work, "10.1234/cited")
        stage(tmp_path, {"datacite": datacite(client)}, work=work)
        assert client.urls[0] == "https://api.datacite.org/dois/10.1234/cited"
        assert client.urls[1:] == [f"https://api.datacite.org/dois/10.1234/held-{n}"
                                   for n in range(3)]

    def test_a_404_from_both_registries_is_not_found(self, tmp_path: Path) -> None:
        work = WorkDir(tmp_path / "work")
        cite(work, "10.1234/x")
        stage(tmp_path, {"datacite": datacite(Answers({})),
                         "crossref": crossref(tmp_path / "events", Answers({}))}, work=work)
        assert work.described_entry("datacite", "10.1234/x")["outcome"] == NOT_FOUND
        assert work.described_entry("crossref", "10.1234/x")["outcome"] == NOT_FOUND
        resolution = FileRegistry(work).resolve("10.1234/x")
        assert resolution is not None and not resolution.resolved

    def test_a_404_from_datacite_alone_is_not_reached(self, tmp_path: Path) -> None:
        """x-62: Crossref's turn did not come, so the DOI says nothing yet."""
        work = WorkDir(tmp_path / "work")
        cite(work, "10.1234/x")
        stage(tmp_path, {"datacite": datacite(Answers({}))}, work=work)
        assert FileRegistry(work).resolve("10.1234/x") is None

    def test_a_failure_is_not_reached_and_says_why(self, tmp_path: Path) -> None:
        hold(tmp_path / "events", ARTICLE, "crossref")
        work = WorkDir(tmp_path / "work")
        cite(work, ARTICLE)
        work, report = stage(tmp_path, {"crossref": crossref(
            tmp_path / "events", Answers({f"/works/{ARTICLE}": (500, None)}))}, work=work)
        assert work.described_entry("crossref", ARTICLE)["outcome"] == FAILED
        assert FileRegistry(work).resolve(ARTICLE) is None
        assert report["authorities"]["crossref"]["unread"] == [
            f"describe: the Crossref record of {ARTICLE}: HTTP 500"
        ]

    def test_a_passed_deadline_leaves_the_rest_not_reached(self, tmp_path: Path) -> None:
        """x-62, the 16 December case (#78): the stage stops; nothing is called missing."""
        hold(tmp_path / "events", ARTICLE, "crossref")
        work = WorkDir(tmp_path / "work")
        cite(work, ARTICLE)
        work, report = stage(tmp_path, {"crossref": crossref(tmp_path / "events", Answers({}))},
                             seconds=0, work=work)
        assert work.described_entry("crossref", ARTICLE) is None
        assert FileRegistry(work).resolve(ARTICLE) is None
        assert report["authorities"]["crossref"]["not_reached"] == 1
        assert [n["type"] for n in report["notices"]] == ["describe_not_reached"]

    def test_an_answer_carried_from_an_earlier_run_is_not_asked_again(self, tmp_path: Path) -> None:
        hold(tmp_path / "events", ARTICLE, "crossref")
        work = WorkDir(tmp_path / "work")
        cite(work, ARTICLE)
        table = {f"/works/{ARTICLE}": (200, {"message": crossref_message()})}
        stage(tmp_path, {"crossref": crossref(tmp_path / "events", Answers(table))}, work=work)
        again = Answers(table)
        _, report = stage(tmp_path, {"crossref": crossref(tmp_path / "events", again)}, work=work)
        assert again.urls == []
        assert report["authorities"]["crossref"]["reused"] == 1

    def test_the_authorities_take_their_turns_datacite_before_crossref(self) -> None:
        assert TURNS.index("datacite") < TURNS.index("crossref")
        assert TURNS[0] == "title-search", "a title search's DOI is described in the same stage"
