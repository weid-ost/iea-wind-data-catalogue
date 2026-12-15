"""The describe step: every DOI the catalogue holds, described by its authority (#53).

Fixtures: x-37 (an iea-wind.org DOI described by Crossref reads Journal article;
a Zenodo deposit on a Task page shows Zenodo's title and the page's Task),
zen-13 (Zenodo describes a DOI another source found), gh-02 (a README badge
DOI is held through the repository's citation).
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from harvest import config
from harvest import http as harvest_http
from harvest.adapters.base import SourceConfig, run_adapter
from harvest.adapters.crossref import CrossrefAdapter
from harvest.adapters.datacite import DataCiteAdapter
from harvest.adapters.zenodo import ZenodoAdapter
from harvest.describe import DESCRIBE_ROUTE, due, held_dois, targets
from harvest.events import record_scrape
from harvest.http import FetchResult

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

    def test_the_missing_come_first_then_the_due_and_never_what_was_read(
        self, tmp_path: Path
    ) -> None:
        dois = [f"10.1234/{n}" for n in range(12)]
        for doi in dois[:6]:
            hold(tmp_path, doi, "ieawind")
        for doi in dois[6:]:
            hold(tmp_path, doi, "ieawind", "datacite")
        today = WEEKS[0]
        queue = targets("datacite", DataCiteAdapter.describes, tmp_path,
                        read=[dois[0]], today=today)
        assert queue == dois[1:6] + [d for d in dois[6:] if due(d, 4, today)]


# ---------------------------------------------------------------------------
# Each authority, in its own harvest
# ---------------------------------------------------------------------------


class TestCrossrefDescribes:
    def test_it_describes_a_doi_only_a_task_page_holds(self, tmp_path: Path) -> None:
        """#8: the page found it; Crossref's own mapping says what it is."""
        hold(tmp_path, ARTICLE, "ieawind")
        client = Answers({f"/works/{ARTICLE}": (200, {"message": crossref_message()}),
                          "/works?": EMPTY_LISTING})
        adapter = crossref(tmp_path, client)
        (raw,) = list(adapter.harvest())
        assert (raw.source_id, raw.discovered_via) == (ARTICLE, [DESCRIBE_ROUTE])
        mapped = adapter.map(raw)
        assert (mapped.identity_key, mapped.source_system) == (ARTICLE, "crossref")
        assert mapped.source.extra["crossref_type"] == "journal-article"

    def test_a_doi_crossref_did_not_mint_is_not_reported(self, tmp_path: Path) -> None:
        hold(tmp_path, "10.1234/x", "ieawind")
        adapter = crossref(tmp_path, Answers({"/works?": EMPTY_LISTING}))
        assert list(adapter.harvest()) == []
        assert adapter.unread == []

    def test_a_failure_waits_for_the_next_run_and_says_so(self, tmp_path: Path) -> None:
        hold(tmp_path, ARTICLE, "ieawind")
        adapter = crossref(tmp_path, Answers({f"/works/{ARTICLE}": (500, None),
                                              "/works?": EMPTY_LISTING}))
        assert list(adapter.harvest()) == []
        assert adapter.unread == [f"describe: the Crossref record of {ARTICLE}: HTTP 500"]

    def test_its_description_is_one_event_and_then_none(self, tmp_path: Path) -> None:
        """Through the same change detection as everything else."""
        hold(tmp_path, ARTICLE, "ieawind")
        table = {f"/works/{ARTICLE}": (200, {"message": crossref_message()}),
                 "/works?": EMPTY_LISTING}
        days = [day for day in WEEKS if due(ARTICLE, 4, day)]
        first = crossref(tmp_path, Answers(table))
        assert run_adapter(first, max_changes=5, events_dir=tmp_path).changed == 1
        again = crossref(tmp_path, Answers(table))
        again.today = days[0]
        assert run_adapter(again, max_changes=5, events_dir=tmp_path).changed == 0


class TestDataCiteDescribes:
    def test_a_crossref_doi_answers_404_and_is_left_to_crossref(self, tmp_path: Path) -> None:
        hold(tmp_path, ARTICLE, "ieawind")
        client = Answers({"/dois?": (200, {"data": [], "meta": {"total": 0}})})
        adapter = DataCiteAdapter(
            config=SourceConfig.from_mapping("datacite", {
                "api": "https://api.datacite.org/dois", "page_size": 25,
                "queries": ['"IEA Wind Task"'],
            }),
            client=client,
        )
        adapter.events_dir, adapter.today = tmp_path, WEEKS[0]
        assert list(adapter.harvest()) == []
        assert client.urls[-1] == f"https://api.datacite.org/dois/{ARTICLE}"
        assert adapter.unread == []

    def test_it_stops_when_its_hosts_time_is_spent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for n in range(3):
            hold(tmp_path, f"10.1234/{n}", "ieawind")
        monkeypatch.setattr(harvest_http.PACER, "spent", lambda url: "/dois/" in url)
        adapter = DataCiteAdapter(
            config=SourceConfig.from_mapping("datacite", {
                "api": "https://api.datacite.org/dois", "queries": ['"IEA Wind Task"'],
            }),
            client=Answers({"/dois?": (200, {"data": [], "meta": {"total": 0}})}),
        )
        adapter.events_dir, adapter.today = tmp_path, WEEKS[0]
        assert list(adapter.harvest()) == []
        assert adapter.unread == [
            "describe: 3 DOI(s) wait for the next run, because api.datacite.org has had "
            "its time for this run"
        ]


class TestTheRunOrder:
    def test_the_describing_sources_read_last_datacite_before_crossref(self) -> None:
        from harvest.adapters import load_adapters
        from harvest.cli import run_order

        sources = config.load_sources()
        load_adapters(list(sources))
        order = run_order(sources)
        describing = ["datacite", "crossref", "zenodo", "arxiv"]
        assert order[-4:] == describing
        assert order.index("ieawind") < order.index("datacite")
        assert order.index("github") < order.index("datacite")

    def test_asking_for_sources_narrows_the_run_and_never_reorders_it(self) -> None:
        from harvest.adapters import load_adapters
        from harvest.cli import run_order

        sources = config.load_sources()
        load_adapters(list(sources))
        assert run_order(sources, ["crossref", "ieawind", "datacite"]) == [
            "ieawind", "datacite", "crossref",
        ]
