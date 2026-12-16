"""Where a work is published: ``extras.published_at`` (#61, fixture ``x-61``).

"Source" named the adapter that read a record, so a Zenodo deposit found on a
Task page said "Source: iea-wind.org" (#2). Published at names the places that
hold the work, from what each source already stated, and nothing else.
"""

from __future__ import annotations

import json

import pytest

from harvest import config
from harvest.materialize import EXTRA_KEYS
from harvest.models import ResolvedRecord
from harvest.published import host_of, published_at


def record(by_system: dict, publisher: str | None = None) -> ResolvedRecord:
    return ResolvedRecord(
        identity_key="10.5072/x.1",
        slug="doi-10-5072-x-1",
        systems={system: {"source": block, "source_id": "1"} for system, block in by_system.items()},
        effective={"publisher": publisher} if publisher else {},
    )


class TestTheRegister:
    def test_every_host_has_a_name_a_label_and_hostnames(self) -> None:
        hosts = config.load_vocabulary()["hosts"]
        assert hosts
        for entry in hosts:
            assert entry["name"] and entry["label"] and entry["hostnames"], entry

    def test_names_and_hostnames_are_unique(self) -> None:
        hosts = config.load_vocabulary()["hosts"]
        names = [entry["name"] for entry in hosts]
        hostnames = [name for entry in hosts for name in entry["hostnames"]]
        assert len(names) == len(set(names))
        assert len(hostnames) == len(set(hostnames))

    def test_a_subdomain_falls_under_its_domain(self) -> None:
        assert host_of("https://www.osti.gov/biblio/1") == {"host": "osti", "label": "OSTI"}
        assert host_of("https://wes.copernicus.org/articles/1/1/2026/")["host"] == "copernicus"
        assert host_of("https://sandbox.zenodo.org/records/1")["host"] == "zenodo"

    def test_a_lookalike_domain_does_not(self) -> None:
        assert host_of("https://notzenodo.org/records/1") is None

    def test_two_repositories_at_one_university_stay_two(self) -> None:
        assert host_of("https://data.dtu.dk/articles/1")["label"] == "DTU Data"
        assert host_of("https://orbit.dtu.dk/en/publications/1")["label"] == "DTU Orbit"


class TestPublishedAt:
    def test_the_doi_resolver_is_not_a_host(self) -> None:
        hosts = published_at(record({"crossref": {"url": "https://doi.org/10.5072/x.1"}}))
        assert hosts == []

    def test_a_page_that_cites_the_work_lists_it_and_does_not_publish_it(self) -> None:
        page = "https://iea-wind.org/task43/t43-publications/"
        hosts = published_at(record({
            "ieawind": {"doi": "10.5072/x.1", "url": "https://doi.org/10.5072/x.1",
                        "source_urls": [page], "extra": {"cited_on": [page]}},
            "zenodo": {"url": "https://zenodo.org/records/1"},
        }))
        assert [host["host"] for host in hosts] == ["zenodo"]

    def test_an_iea_wind_block_written_before_cited_on_lists_its_pages(self) -> None:
        page = "https://iea-wind.org/task43/outputs/"
        hosts = published_at(record({
            "ieawind": {"doi": "10.5072/x.1", "url": page, "source_urls": [page]},
        }))
        assert hosts == []

    def test_iea_winds_own_document_is_published_at_iea_wind(self) -> None:
        landing = "https://iea-wind.org/publications/annual-report-2025/"
        hosts = published_at(record({
            "ieawind": {"url": landing, "source_urls": [landing, "https://iea-wind.org/publications/"],
                        "extra": {"wordpress_id": "1", "listed_on": ["https://iea-wind.org/publications/"]}},
        }))
        assert hosts == [{"host": "iea-wind", "label": "IEA Wind", "url": landing}]

    def test_a_journal_the_register_does_not_name_is_named_by_its_publisher(self) -> None:
        url = "https://journal.example.org/article/1"
        hosts = published_at(record({"crossref": {"url": "https://doi.org/10.5072/x.1",
                                                  "source_urls": [url]}}, publisher="Example Press"))
        assert hosts == [{"host": "journal.example.org", "label": "Example Press", "url": url}]

    def test_a_host_no_registry_states_is_named_by_its_hostname(self) -> None:
        url = "https://www.lab.example.org/data/1"
        hosts = published_at(record({"github": {"url": url}}, publisher="Example Press"))
        assert hosts == [{"host": "lab.example.org", "label": "lab.example.org", "url": url}]

    def test_one_entry_per_host_the_landing_page_first(self) -> None:
        hosts = published_at(
            record({
                "datacite": {"url": "https://zenodo.org/records/1"},
                "osti": {"url": "https://www.osti.gov/biblio/1"},
                "zenodo": {"url": "https://zenodo.org/records/1", "source_urls": ["https://zenodo.org/records/1/files"]},
            }),
            source_url="https://www.osti.gov/biblio/1",
        )
        assert [(host["host"], host["url"]) for host in hosts] == [
            ("osti", "https://www.osti.gov/biblio/1"),
            ("zenodo", "https://zenodo.org/records/1"),
        ]

    def test_only_web_links_are_hosts(self) -> None:
        assert published_at(record({"github": {"url": "javascript:alert(1)"}})) == []


class TestTheExtra:
    def test_it_is_a_documented_ckan_extra(self) -> None:
        assert "published_at" in EXTRA_KEYS
        scheming = json.loads(config.scheming_path().read_text(encoding="utf-8"))
        field = {f["field_name"]: f for f in scheming["dataset_fields"]}["published_at"]
        assert field["label"] == "Published at"

    @pytest.mark.parametrize("term", ["published-at", "described-by", "listed-by"])
    def test_the_words_are_defined(self, term: str) -> None:
        terms = {entry["name"]: entry for entry in config.load_vocabulary()["terms"]}
        assert term in terms
        # "Source" once named the adapter that harvested a record, and these
        # words replaced it (#61). It is a term again only in the sense the
        # record page's notes use it: where a value came from.
        source = terms.get("source")
        assert source is None or source["definition"].startswith("Where a value"), (
            "'Source' means where a value came from, not the adapter (#61)"
        )
