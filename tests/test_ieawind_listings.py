"""IEA Wind's own words first: its listing type, and its publications with no DOI.

* ``iea-20`` — a Task table's "Publication Type" cell is IEA Wind's listing type
  for the DOI's record, when the row's title is the work the DOI resolves to
  (#56).
* ``iea-21`` — the iea-wind.org/publications library, read as JSON through the
  WordPress API: one record per publication with no DOI, keyed
  ``ieawind|wp-<id>``; a DOI'd entry's section goes to the DOI's record; the
  Task 49 report a Task page links becomes a record (#38, #34).
* ``iea-22`` — a page the library route reads is dropped from the extraction
  queue (#37).
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from conftest import assembled
from harvest import config
from harvest.adapters.base import SourceConfig, run_adapter
from harvest.adapters.ieawind import IeaWindAdapter
from harvest.events import read_events
from harvest.extract import queue_pending, read_pending
from harvest.http import FetchResult
from harvest.materialize import materialize_all

FIXTURES = config.fixtures_dir() / "ieawind"
IEA15 = json.loads((FIXTURES / "iea-15-linked-pdf.json").read_text(encoding="utf-8"))
IEA18 = json.loads((FIXTURES / "iea-18-task-table-coverage.json").read_text(encoding="utf-8"))
IEA21 = json.loads((FIXTURES / "iea-21-publications-library.json").read_text(encoding="utf-8"))

ONTOLOGY = "10.5281/zenodo.15308604"
TASK49_REPORT = "wp-21272"


class Server:
    """iea-wind.org: its pages by URL, and its WordPress API from the fixture."""

    def __init__(self, pages: dict[str, str], library: dict | None = IEA21, fail: str | None = None):
        self.pages = pages
        self.library = library
        self.fail = fail
        self.requested: list[str] = []

    def get(self, url: str, **kwargs) -> FetchResult:
        self.requested.append(url)
        parts = urlsplit(url)
        if self.library and url.startswith(self.library["api"]):
            endpoint = parts.path.rsplit("/", 1)[-1]
            if endpoint == self.fail:
                return FetchResult(url=url, status_code=503, changed=True, text="")
            query = parse_qs(parts.query)
            page, size = int(query["page"][0]), int(query["per_page"][0])
            items = self.library[endpoint]
            return FetchResult(
                url=url, status_code=200, changed=True,
                text=json.dumps(items[(page - 1) * size: page * size]),
                headers={"X-WP-TotalPages": str(max(1, -(-len(items) // size)))},
            )
        if url in self.pages:
            return FetchResult(url=url, status_code=200, changed=True, text=self.pages[url])
        return FetchResult(url=url, status_code=404, changed=True, text="")

    def close(self) -> None:
        pass


class Response:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict:
        return self._payload


class Resolver:
    """Crossref and DataCite: only the DOIs it is given resolve."""

    def __init__(self, crossref: dict[str, str] | None = None, datacite: dict[str, str] | None = None):
        self.crossref = crossref or {}
        self.datacite = datacite or {}

    def get(self, url: str, params=None, **kwargs):
        if params:
            return Response(200, {"message": {"items": []}})
        if url.startswith("https://api.datacite.org/dois/"):
            doi = url.rsplit("/dois/", 1)[1]
            if doi in self.datacite:
                return Response(200, {"data": {"id": doi, "attributes": {
                    "doi": doi, "titles": [{"title": self.datacite[doi]}],
                    "types": {"resourceTypeGeneral": "Text", "resourceType": "Report"},
                    "creators": [], "publicationYear": 2025,
                }}})
        if url.startswith("https://api.crossref.org/works/"):
            doi = url.rsplit("/works/", 1)[1]
            if doi in self.crossref:
                return Response(200, {"message": {
                    "DOI": doi, "title": [self.crossref[doi]], "type": "journal-article",
                }})
        return Response(404, {})

    def close(self) -> None:
        pass


def raw(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def adapter(server: Server, resolver: Resolver, task_pages: list[dict], wordpress: bool = True) -> IeaWindAdapter:
    options = {"tier": 3, "task_pages": task_pages, "follow_publication_links": False}
    if wordpress:
        options["wordpress"] = {"api": IEA21["api"], "listing_url": IEA21["listing_url"]}
    return IeaWindAdapter(
        config=SourceConfig.from_mapping("ieawind", options), client=server, resolver=resolver
    )


def records(repo: Path) -> dict[str, dict]:
    materialize_all(repo / "data" / "events", repo / "data" / "records", root=repo)
    out = {}
    for path in (repo / "data" / "records").glob("*.json"):
        package = json.loads(path.read_text(encoding="utf-8"))
        extras = {e["key"]: e["value"] for e in package["extras"]}
        out[extras["identity_key"]] = {"package": package, **extras}
    return out


# ---------------------------------------------------------------------------
# iea-20 — a Task table's "Publication Type" is IEA Wind's listing type (#56)
# ---------------------------------------------------------------------------


class TestIea20TheTaskTablesType:
    PAGE = IEA18["page_url"]
    SAME, OTHER = "10.5072/iea-18.101", "10.5072/iea-18.201"

    def harvest(self, repo: Path) -> dict[str, dict]:
        server = Server({self.PAGE: raw(IEA18["raw"])}, library=None)
        resolver = Resolver(crossref={
            self.SAME: "Lidar Data Standard Gap Analysis",  # the row's own title
            self.OTHER: "Icing loads on offshore jackets",  # another work's DOI
        })
        run_adapter(
            adapter(server, resolver, [{"iea_task": "task-43", "url": self.PAGE}], wordpress=False),
            max_records=1000, events_dir=repo / "data" / "events",
        )
        return records(repo)

    def test_the_rows_type_reaches_the_record_its_title_names(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        held = self.harvest(repo)[self.SAME]
        assert (held["resource_kind"], held["resource_type"]) == ("other", "poster")
        assert held["resource_type"] == "poster", "the Task's word, over Crossref's journal-article"
        assert json.loads(held["provenance"])["resource_type"] == {
            "extraction_method": "api", "source_system": "ieawind",
            "listing": self.PAGE, "listed_as": "Poster",
        }

    def test_another_works_doi_never_takes_the_rows_type(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        other = self.harvest(repo)[self.OTHER]
        # The page states no type of its own for it, and its registry's is the
        # describe step's to give (#53), which this harvest does not run.
        assert other.get("resource_type") is None
        assert "listing" not in json.loads(other["provenance"]).get("resource_type", {})


# ---------------------------------------------------------------------------
# iea-21 — the publications library, through the WordPress JSON API (#38)
# ---------------------------------------------------------------------------


class TestIea21ThePublicationsLibrary:
    def run(self, repo: Path, **kwargs) -> tuple[IeaWindAdapter, dict[str, dict]]:
        server = Server({IEA15["page_url"]: raw(IEA15["raw"])}, **kwargs)
        harvester = adapter(
            server,
            Resolver(datacite={ONTOLOGY: "Recommended Practice: Ontology Creation, Publication, "
                                         "and Maintenance for Wind Energy Domain Experts"}),
            [{"iea_task": "task-49", "url": IEA15["page_url"]}],
        )
        run_adapter(harvester, max_records=1000, events_dir=repo / "data" / "events")
        return harvester, records(repo)

    def test_one_record_per_publication_keyed_on_its_wordpress_id(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        _, held = self.run(repo)
        assert sorted(key for key in held if key.startswith("ieawind|")) == [
            "ieawind|wp-18443",  # RP 19, listed twice under two titles: one record
            "ieawind|wp-18451",
            "ieawind|wp-19143",
            "ieawind|wp-19455",
            "ieawind|wp-19460",
            "ieawind|wp-20819",
            "ieawind|wp-21272",  # the Task 49 report: a Task page links it, the library does not
            "ieawind|wp-22305",
            "ieawind|wp-22888",
        ]
        assert ONTOLOGY in held, "a DOI'd entry is the DOI's record, not one of its own"

    def test_each_takes_the_section_it_is_listed_under(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        _, held = self.run(repo)
        types = {key: (r["resource_type"], json.loads(r["provenance"])["resource_type"])
                 for key, r in held.items()}
        listing = IEA21["listing_url"]

        def listed(name: str) -> dict:
            return {"extraction_method": "api", "source_system": "ieawind",
                    "listing": listing, "listed_as": name}

        assert types["ieawind|wp-18443"] == ("recommended-practice", listed("Recommended Practices"))
        assert types["ieawind|wp-22305"] == ("technical-report", listed("Technical Reports"))
        assert types["ieawind|wp-19143"] == ("annual-report", listed("Annual Reports"))
        assert types["ieawind|wp-19455"] == ("tem-proceedings", listed("Topical Expert Meeting (TEM)"))
        assert types["ieawind|wp-19460"] == ("dataset", listed("Datasheets"))
        # IEA Wind lists its ontology Recommended Practice under Technical Reports.
        assert types[ONTOLOGY] == ("technical-report", listed("Technical Reports"))
        # No section, and nothing in the title: other, as the adapter stored it.
        assert held["ieawind|wp-20819"]["resource_type"] == "other"

    def test_the_task_49_report_is_a_record_typed_by_its_name(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        _, held = self.run(repo)
        report = held["ieawind|" + TASK49_REPORT]
        package = report["package"]
        assert report["resource_type"] == "report"
        assert json.loads(report["provenance"])["resource_type"] == {"extraction_method": "pattern"}
        assert json.loads(report["iea_task"]) == ["task-49"]
        assert report["inclusion_basis"] == "direct"
        assert [r["url"] for r in package["resources"]] == [
            IEA15["linked_document"]["url"]
        ], "it links the PDF and never mirrors it"

    def test_a_library_entry_is_attributed_to_its_tasks_tag_and_its_section(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        _, held = self.run(repo)
        report = held["ieawind|wp-18451"]
        assert json.loads(report["iea_task"]) == ["task-49"]
        assert report["inclusion_basis"] == "direct"
        assert "in IEA Wind's publications, under Technical reports" in report["inclusion_evidence"]
        routes = read_events("ieawind|wp-18451", repo / "data" / "events")[-1].discovered_via
        assert routes == ["publications:technical-reports"]

    def test_a_pdf_whose_name_states_no_type_is_not_a_record(self) -> None:
        from harvest import wordpress

        library, _ = wordpress.read_library(Server({}).get, IEA21["api"])
        page = {
            "url": "https://iea-wind.org/task52/", "iea_task": ["task-52"],
            "content": "[Agenda](/wp-content/uploads/2026/09/IEAWind-Task52_GM-2026_AGENDA-sessions.pdf)"
                       " [D4](/wp-content/uploads/2026/01/IEA_Wind_Task49_WP4_Deliverable_4.pdf)",
        }
        notes: list[tuple] = []
        made, _ = wordpress.publications(
            library, [page], IEA21["listing_url"], note=lambda *a, **k: notes.append(a[:2])
        )
        assert [key for key in made if made[key]["wordpress"] == "attachment"] == ["wp-20481"]
        assert notes == [("pdf_not_a_publication", "https://iea-wind.org/task52/")]

    def test_a_task_page_that_links_a_library_entry_is_a_route_to_it(self, tmp_path: Path) -> None:
        """H5: a page read in part this run must not take its Task off the record.

        A library entry the Task 49 page links got Task 49 and the page in its
        block, but no route, so a run in which that page failed wrote an event
        without the Task, and the record lost it for a week. Routes accumulate
        across a source's events, so with the route the Task's claim stands.
        """
        from harvest import wordpress
        from harvest.claims import collect, tasks_of
        from harvest.events import record_scrape, resolve

        library = wordpress.Library(
            sections={7: ("Technical Reports", "technical-reports")},
            documents=[{"id": 101, "title": {"rendered": "A technical report"}, "doc_categories": [7],
                        "download_url": "https://iea-wind.org/wp-content/uploads/2026/01/report.pdf",
                        "link": "https://iea-wind.org/document/report/"}],
        )
        page = {"url": "https://iea-wind.org/task49/", "iea_task": ["task-49"],
                "content": "[The report](/wp-content/uploads/2026/01/report.pdf)"}
        with_page, _ = wordpress.publications(library, [page], IEA21["listing_url"])
        without_page, _ = wordpress.publications(library, [], IEA21["listing_url"])
        assert "task-page:task-49" in with_page["wp-101"]["routes"]

        events = tmp_path / "events"
        for day, payload in (("01", with_page["wp-101"]), ("08", without_page["wp-101"])):
            record_scrape("ieawind|wp-101", "ieawind", "wp-101", f"k{day}",
                          {"title": payload["title"], "iea_task": payload["tasks"]},
                          discovered_via=payload["routes"], events_dir=events,
                          observed_at=f"2026-12-{day}T00:00:00Z")
        claims = collect("ieawind|wp-101", resolve("ieawind|wp-101", events_dir=events))
        assert tasks_of(claims) == ["task-49"]

    def test_a_library_that_cannot_be_read_in_full_is_a_route_read_in_part(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        harvester, held = self.run(repo, fail="media")
        assert not [key for key in held if key.startswith("ieawind|")]
        assert harvester.unread and "media" in harvester.unread[0]

    def test_a_publication_iea_wind_s_library_serves_reads_open(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Measured 2026-12-15: 453 listed library entries read "Not stated",
        though iea-wind.org serves each file to anyone (rung 4, ADR-0041)."""
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        _, held = self.run(repo)
        library = {key: r for key, r in held.items() if key.startswith("ieawind|")}
        assert {r["access_status"] for r in library.values()} == {"open"}
        assert library["ieawind|wp-21272"]["access_basis"] == (
            "Stated by iea-wind.org, where IEA Wind publishes the work: its library serves "
            "the PDF to anyone."
        )
        assert "serves the ZIP" in library["ieawind|wp-19455"]["access_basis"]
        # The DOI'd entry is its DOI's record, whose ieawind block is no library entry.
        assert held[ONTOLOGY]["access_status"] == "unknown"

    @pytest.mark.parametrize("pages", ["3", None], ids=["page-count-stated", "no-page-count"])
    def test_a_short_middle_page_does_not_end_the_listing(self, pages: str | None) -> None:
        """Measured 2026-12-15: WordPress paginates, then drops what it won't
        show, so iea-wind.org's media page 3 of 14 held 98 items. The reader
        stopped there, holding 298 of 1,345 PDFs, and still said read in full.
        """
        from harvest import wordpress

        sizes = {1: 100, 2: 98, 3: 40}
        asked: list[int] = []

        def get(url: str) -> FetchResult:
            page = int(parse_qs(urlsplit(url).query)["page"][0])
            asked.append(page)
            start = sum(sizes[p] for p in range(1, page))
            items = [{"id": start + n} for n in range(sizes.get(page, 0))]
            headers = {"X-WP-TotalPages": pages} if pages else {}
            return FetchResult(url=url, status_code=200, changed=True, text=json.dumps(items), headers=headers)

        items, why = wordpress._read_all(get, IEA21["api"] + "/media", {})
        if pages:
            assert (why, asked, len(items)) == (None, [1, 2, 3], 238)
        else:
            # With no count stated, a short page is all there is to go on.
            assert (why, asked, len(items)) == (None, [1, 2], 198)

    def test_a_publication_that_gains_a_doi_carries_it_into_the_dedupe(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A record the route already holds is observed with the DOI it now has."""
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        library = json.loads(json.dumps(IEA21))
        entry = next(d for d in library["dlp_document"] if d["id"] == 22305)
        self.run(repo, library=library)
        entry["download_url"] = f"https://doi.org/{ONTOLOGY}"
        _, held = self.run(repo, library=library)
        assert held["ieawind|wp-22305"]["doi"] == ONTOLOGY


# ---------------------------------------------------------------------------
# iea-22 — a page the library route reads leaves the extraction queue (#37)
# ---------------------------------------------------------------------------


class TestIea22TheQueueForgetsWhatTheLibraryReads:
    def test_a_queued_library_page_is_dropped(self, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        state = repo / "data" / "state"
        library_page = next(d for d in IEA21["dlp_document"] if d["id"] == 22305)["link"]
        queue_pending(library_page, "k1", "tier-3 page classification unavailable", state)
        queue_pending("https://iea-wind.org/elsewhere/", "k2", "tier-3", state)
        server = Server({IEA15["page_url"]: raw(IEA15["raw"])})
        harvester = adapter(server, Resolver(), [{"iea_task": "task-49", "url": IEA15["page_url"]}])
        assembled(harvester)
        assert [entry["url"] for entry in read_pending(state)] == ["https://iea-wind.org/elsewhere/"]
        assert [n["urls"] for n in harvester.notices if n["type"] == "extraction_dequeued"] == [
            [library_page]
        ]
