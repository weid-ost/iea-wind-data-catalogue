"""The arXiv adapter: the repository that holds arXiv works, asked whether it serves their files (#65).

Fixtures ``arx-01-canonical`` (a listed IEA Wind paper whose PDF arXiv serves)
and ``arx-02-withdrawn-no-files`` (a withdrawn paper, whose PDF arXiv's API
still links but no longer serves). Both raw payloads are arXiv's Atom answers,
captured verbatim on 2026-12-15.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harvest import config
from harvest.adapters import get_adapter
from harvest.adapters.arxiv import ArxivAdapter, entries, full_text, withdrawn
from harvest.adapters.base import SourceConfig
from harvest.describe import DESCRIBE_ROUTE, describe_stage
from harvest.pipeline import Settings, WorkDir
from harvest.events import record_scrape, resolve
from harvest.http import FetchResult
from harvest.access import derive_access
from harvest.models import RawObservation

FIXTURES = config.fixtures_dir() / "arxiv"
IDS = ("arx-01-canonical", "arx-02-withdrawn-no-files")

#: How DataCite registers an arXiv DOI: arXiv's own licence, which is not open,
#: and no file (the 2006.07598 record, as the catalogue holds it).
NON_EXCLUSIVE = {
    "license_id": "notspecified",
    "publisher": "arXiv",
    "resources": [],
    "extra": {"rights_list": [{
        "rights": "arXiv.org perpetual, non-exclusive license",
        "rightsUri": "http://arxiv.org/licenses/nonexclusive-distrib/1.0/",
    }]},
}


def fixture(fixture_id: str) -> dict:
    return json.loads((FIXTURES / f"{fixture_id}.json").read_text("utf-8"))


def atom(fixture_id: str) -> str:
    return json.loads((FIXTURES / "raw" / f"{fixture_id}.json").read_text("utf-8"))["atom"]


def observed(fixture_id: str) -> RawObservation:
    expected = fixture(fixture_id)
    return RawObservation(
        source_system="arxiv", source_id=expected["source_id"],
        source_key=ArxivAdapter.source_key_for(entries(atom(fixture_id))[0]),
        payload=entries(atom(fixture_id))[0],
    )


class Answers:
    """A client that answers by URL substring with an Atom body, recording every URL."""

    def __init__(self, table: dict[str, tuple[int, str]]) -> None:
        self.table = table
        self.urls: list[str] = []

    def get(self, url: str, **_: object) -> FetchResult:
        self.urls.append(url)
        for token, (status, body) in self.table.items():
            if token in url:
                return FetchResult(url=url, status_code=status, changed=True, text=body)
        return FetchResult(url=url, status_code=None, changed=False, error="connection reset")

    def close(self) -> None:
        pass


def feed(*fixture_ids: str) -> str:
    """One Atom answer holding the entries of several captured answers."""
    bodies = [atom(fixture_id) for fixture_id in fixture_ids]
    head, _, _ = bodies[0].partition("<entry>")
    entries_xml = ["<entry>" + body.partition("<entry>")[2].rpartition("</feed>")[0] for body in bodies]
    return head + "".join(entries_xml) + "</feed>\n"


def hold(events_dir: Path, *dois: str) -> None:
    """Records DataCite found, keyed on their DOIs, as the catalogue holds arXiv papers."""
    for doi in dois:
        record_scrape(
            identity_key=doi, source_system="datacite", source_id=doi, source_key="k",
            source={"doi": doi, "title": "x", **NON_EXCLUSIVE},
            events_dir=events_dir, observed_at="2026-12-01T00:00:00Z",
        )


def adapter_with(client: Answers, events_dir: Path, **options: object) -> ArxivAdapter:
    sources = config.load_sources()
    adapter = ArxivAdapter(
        config=SourceConfig.from_mapping("arxiv", {**sources["arxiv"], **options}), client=client
    )
    adapter.events_dir = events_dir
    return adapter


CANONICAL = "10.48550/arxiv.2006.07598"
WITHDRAWN = "10.48550/arxiv.0910.4008"


# ---------------------------------------------------------------------------
# map(): each fixture, from the captured answer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fixture_id", IDS)
class TestMap:
    def test_the_namespace_matches_the_fixture(self, fixture_id: str) -> None:
        expected = fixture(fixture_id)
        mapped = ArxivAdapter().map(observed(fixture_id))
        assert mapped.identity_key == expected["identity_key"]
        assert mapped.source_key == expected["source_key"]
        assert mapped.source.model_dump(mode="json", exclude_none=True) == expected["source"]
        assert {k: v.model_dump(exclude_none=True) for k, v in mapped.provenance.items()} == (
            expected["provenance"]
        )

    def test_it_states_no_access_status_of_its_own(self, fixture_id: str) -> None:
        """The rule lives in harvest/access.py, where a rebuild reaches every record."""
        assert ArxivAdapter().map(observed(fixture_id)).source.access_status is None


class TestWhatArxivServes:
    def test_the_canonical_paper_serves_its_pdf(self) -> None:
        mapped = ArxivAdapter().map(observed("arx-01-canonical"))
        assert mapped.source.resources == [
            {"url": "https://arxiv.org/pdf/2006.07598v2", "name": "Full text at arXiv", "format": "PDF"}
        ]

    def test_a_withdrawn_paper_serves_none_although_the_api_links_one(self) -> None:
        """arXiv answers 404 for the withdrawn version's PDF; its API still links it."""
        payload = entries(atom("arx-02-withdrawn-no-files"))[0]
        assert any(link.get("title") == "pdf" for link in payload["links"])
        assert withdrawn(payload)
        assert full_text(payload) == []
        assert ArxivAdapter().map(observed("arx-02-withdrawn-no-files")).source.extra[
            "arxiv_withdrawn"
        ] is True

    def test_a_paper_whose_entry_links_no_pdf_serves_none(self) -> None:
        payload = entries(atom("arx-01-canonical"))[0]
        payload["links"] = [link for link in payload["links"] if link.get("title") != "pdf"]
        assert full_text(payload) == []

    def test_the_journal_doi_is_kept_and_is_not_a_relation(self) -> None:
        """A relation would change what the inclusion rule counts; the brief is access."""
        mapped = ArxivAdapter().map(observed("arx-01-canonical"))
        assert mapped.source.extra["arxiv_journal_doi"] == "10.1088/1742-6596/1618/2/022025"
        assert mapped.source.related_identifiers == []


class TestAccess:
    """The two Done-when cases, end to end: DataCite's record plus arXiv's."""

    def access_for(self, fixture_id: str, tmp_path: Path):
        mapped = ArxivAdapter().map(observed(fixture_id))
        hold(tmp_path, mapped.identity_key)
        record_scrape(
            identity_key=mapped.identity_key, source_system="arxiv", source_id=mapped.source_id,
            source_key=mapped.source_key, source=mapped.source.model_dump(mode="json", exclude_none=True),
            provenance=mapped.provenance, events_dir=tmp_path, observed_at="2026-12-15T00:00:00Z",
        )
        return derive_access(resolve(mapped.identity_key, events_dir=tmp_path))

    def test_a_paper_arxiv_serves_reads_open_with_arxiv_as_its_basis(self, tmp_path: Path) -> None:
        result = self.access_for("arx-01-canonical", tmp_path)
        assert result.status == "open" == fixture("arx-01-canonical")["expected_access_status"]
        assert result.basis == (
            "Stated by arXiv, the repository that holds the work, which serves its full "
            "text as a PDF."
        )
        assert result.provenance.source_system == "arxiv"
        assert result.provenance.extraction_method == "api"

    def test_a_paper_without_files_states_nothing(self, tmp_path: Path) -> None:
        result = self.access_for("arx-02-withdrawn-no-files", tmp_path)
        assert result.status == "unknown" == fixture("arx-02-withdrawn-no-files")["expected_access_status"]
        assert result.provenance is None


# ---------------------------------------------------------------------------
# harvest(): the describe step, in batches
# ---------------------------------------------------------------------------


def described(adapter: ArxivAdapter, events: Path, seconds: float | None = None
              ) -> tuple[list[RawObservation], dict]:
    """What the describe stage stored from arXiv, and its report of arXiv's turn."""
    work = WorkDir(events / "work")
    report = describe_stage(work, deadline_seconds=seconds, settings=Settings(),
                            events_dir=events, adapters={"arxiv": adapter})
    raws = [RawObservation.model_validate(entry["raw"])
            for entry in work.described_entries("arxiv") if entry.get("raw")]
    return raws, report["authorities"].get("arxiv", {})


class TestHarvest:
    def test_its_own_routes_read_nothing(self, tmp_path: Path) -> None:
        """arXiv only describes: the fetch stage asks it nothing (ADR-0044)."""
        hold(tmp_path, CANONICAL)
        client = Answers({})
        assert list(adapter_with(client, tmp_path).harvest()) == []
        assert client.urls == []

    def test_it_asks_about_every_arxiv_doi_in_one_request(self, tmp_path: Path) -> None:
        hold(tmp_path, CANONICAL, WITHDRAWN, "10.5281/zenodo.1")
        client = Answers({"id_list=": (200, feed("arx-02-withdrawn-no-files", "arx-01-canonical"))})
        observations, _ = described(adapter_with(client, tmp_path), tmp_path)
        assert client.urls == [
            "https://export.arxiv.org/api/query?id_list=0910.4008%2C2006.07598&max_results=2"
        ]
        assert sorted(o.source_id for o in observations) == [WITHDRAWN, CANONICAL]
        assert all(o.discovered_via == [DESCRIBE_ROUTE] for o in observations)
        assert all(o.source_system == "arxiv" for o in observations)

    def test_it_asks_in_batches(self, tmp_path: Path) -> None:
        hold(tmp_path, CANONICAL, WITHDRAWN)
        client = Answers({
            "id_list=0910.4008&": (200, atom("arx-02-withdrawn-no-files")),
            "id_list=2006.07598&": (200, atom("arx-01-canonical")),
        })
        observations, _ = described(adapter_with(client, tmp_path, batch=1), tmp_path)
        assert len(client.urls) == 2
        assert len(observations) == 2

    def test_the_source_key_changes_only_with_the_version_or_its_update(self) -> None:
        payload = entries(atom("arx-01-canonical"))[0]
        assert ArxivAdapter.source_key_for(payload) == "2006.07598v2|2020-06-16T11:55:05Z~m1"

    def test_a_failed_request_is_unread_and_not_reached(self, tmp_path: Path) -> None:
        hold(tmp_path, CANONICAL)
        adapter = adapter_with(Answers({"id_list=": (429, "Rate exceeded.")}), tmp_path)
        observations, turn = described(adapter, tmp_path)
        assert observations == []
        assert (turn["failed"], turn["not_found"]) == (1, 0)
        assert turn["unread"] == [
            f"describe: arXiv's record of 1 DOI(s) from {CANONICAL}: HTTP 429"
        ]

    def test_an_answer_that_is_not_atom_is_unread(self, tmp_path: Path) -> None:
        hold(tmp_path, CANONICAL)
        adapter = adapter_with(Answers({"id_list=": (200, "<html>maintenance</html>")}), tmp_path)
        _, turn = described(adapter, tmp_path)
        assert "unexpected response" in turn["unread"][0]

    def test_nothing_held_asks_nothing_and_is_not_a_failure(self, tmp_path: Path) -> None:
        client = Answers({})
        observations, turn = described(adapter_with(client, tmp_path), tmp_path)
        assert (observations, client.urls, turn["unread"]) == ([], [], [])

    def test_it_stops_at_the_stage_s_deadline_and_says_what_waits(self, tmp_path: Path) -> None:
        hold(tmp_path, CANONICAL, WITHDRAWN)
        client = Answers({})
        _, turn = described(adapter_with(client, tmp_path, batch=1), tmp_path, seconds=0)
        assert client.urls == []
        assert turn["not_reached"] == 2


class TestRegistration:
    def test_it_is_registered_and_describes_only_arxiv_dois(self) -> None:
        assert get_adapter("arxiv") is ArxivAdapter
        assert ArxivAdapter.describes("10.48550/arxiv.2006.07598", frozenset())
        assert not ArxivAdapter.describes("10.5281/zenodo.1", frozenset())

    def test_sources_yaml_paces_the_api_as_arxiv_asks(self) -> None:
        assert config.load_hosts()["export.arxiv.org"]["min_request_interval_seconds"] >= 3
        arxiv = config.load_sources()["arxiv"]
        assert arxiv["respect_robots"] is False
        assert arxiv["precedence"] > config.load_sources()["datacite"]["precedence"]
