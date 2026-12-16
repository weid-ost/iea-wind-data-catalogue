"""The iea-wind.org Tier-3 adapter — fixtures ``iea-01`` .. ``iea-12``.

The order of operations is the whole safety argument, so it is what is tested:

    classify deterministically  →  regex the DOIs  →  resolve every one
                                →  build the record FROM THE RESOLVER

A news post never reaches step two however many DOIs it quotes (``iea-09``).
An unresolvable DOI never reaches step four, and its drop is logged rather than
swallowed (``iea-05``). Nothing on the page is ever trusted as metadata: the
page's only lasting contribution is the ``iea_task`` attribution (``iea-01``).

Every page here is a real capture or an explicitly-marked invention, and the two
model-classified pages replay from the **committed** cache, so the whole suite
runs with no network and no key.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import assembled
from harvest import config
from harvest.adapters.base import SourceConfig, SourceUnreachable, payload_hash, run_adapter
from harvest.adapters.base import stamp
from harvest.adapters.ieawind import (
    MAPPING_VERSION,
    IeaWindAdapter,
    classify_page,


    page_tasks,
)
from harvest.doi import extract_dois
from harvest.events import read_events
from harvest.extract import (
    PROMPT_VERSION,
    STATS,
    content_hash,
    lookup_cache,
    main_text,
    read_pending,
    reset_stats,
)
from harvest.http import FetchResult
from harvest.identity import slug_for_identity
from harvest.models import RawObservation

FIXTURES = config.fixtures_dir() / "ieawind"


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def html(fixture: dict) -> str:
    return (FIXTURES / fixture["raw"]).read_text(encoding="utf-8")


def page_fixtures() -> list[dict]:
    out = []
    for path in sorted(FIXTURES.glob("*.json")):
        fixture = json.loads(path.read_text(encoding="utf-8"))
        if fixture["fixture_kind"] == "page":
            out.append(fixture)
    return out


def namespace_fixtures() -> list[dict]:
    out = []
    for path in sorted(FIXTURES.glob("*.json")):
        fixture = json.loads(path.read_text(encoding="utf-8"))
        if fixture["fixture_kind"] == "source_namespace":
            out.append(fixture)
    return out


# ---------------------------------------------------------------------------
# Doubles
# ---------------------------------------------------------------------------


class PageServer:
    """Serves captured pages by URL. Anything not configured 404s (``iea-12``)."""

    def __init__(self, pages: dict[str, object]):
        self.pages = pages
        self.requested: list[str] = []
        self.closed = False

    def get(self, url: str, **kwargs) -> FetchResult:
        self.requested.append(url)
        value = self.pages.get(url)
        if value is None:
            return FetchResult(url=url, status_code=404, changed=True, text="")
        if isinstance(value, int):
            return FetchResult(url=url, status_code=value, changed=True, text="")
        return FetchResult(url=url, status_code=200, changed=True, text=str(value))

    def close(self) -> None:
        self.closed = True


class Response:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict:
        return self._payload


class Resolver:
    """DataCite/Crossref stand-in. Only the DOIs it is told about resolve."""

    def __init__(
        self,
        datacite: dict[str, dict] | None = None,
        crossref: dict[str, dict] | None = None,
        search: list[dict] | None = None,
    ):
        self.datacite = datacite or {}
        self.crossref = crossref or {}
        self.search = search or []
        self.searched: list[str] = []
        self.closed = False

    def get(self, url: str, params=None, **kwargs):
        if url.startswith("https://api.crossref.org/works?") or params:
            self.searched.append(str((params or {}).get("query.bibliographic")))
            wanted = str((params or {}).get("query.bibliographic") or "")
            items = [item for item in self.search if item.get("_query") in (None, wanted)]
            return Response(200, {"message": {"items": items}})
        for prefix, table in (
            ("https://api.datacite.org/dois/", self.datacite),
            ("https://api.crossref.org/works/", self.crossref),
        ):
            if url.startswith(prefix):
                doi = url[len(prefix):]
                if doi in table:
                    return Response(200, table[doi])
                return Response(404, {})
        return Response(404, {})

    def close(self) -> None:
        self.closed = True


def read_page(adapter: IeaWindAdapter, url: str, task, trusted: bool) -> dict | None:  # noqa: ANN001
    """One page as the fetch stage reads it and the infer stage classifies it (ADR-0044).

    The fetch stage classifies by pattern only and sweeps a page the patterns
    leave to the model; the infer stage asks the model, and a page it rules
    out contributes no DOI to any record (so ``dois`` is emptied here).
    """
    from harvest.adapters.ieawind import _classification

    page = adapter._read(url, task, trusted=trusted)
    if page is None:
        return None
    classification = _classification(page["classification"])
    if classification is None:
        classification = adapter._classify_with_model(url, page["content"])
        if not classification.record_bearing:  # as assemble() notes it
            adapter._note("page_not_record_bearing", url,
                          f"classified {classification.kind} via {classification.method}"
                          f" ({classification.reason})", iea_task=task,
                          confidence=classification.confidence)
    page["classification"] = classification
    page["record_bearing"] = classification.record_bearing
    if not classification.record_bearing:
        page["dois"] = []
    return page


def adapter_for(pages, resolver=None, **options) -> IeaWindAdapter:
    task_pages = options.pop("task_pages", [])
    source_config = SourceConfig.from_mapping(
        "ieawind",
        {"tier": 3, "task_pages": task_pages,
         "follow_publication_links": False, **options},
    )
    return IeaWindAdapter(config=source_config, client=pages, resolver=resolver or Resolver())


# ---------------------------------------------------------------------------
# The page fixtures: content, sweep, classification (iea-02 .. iea-12)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fixture", page_fixtures(), ids=lambda f: f["fixture_id"])
class TestEveryPageFixture:
    def test_main_content_reduces_to_the_pinned_hash(self, fixture: dict) -> None:
        content = main_text(html(fixture))
        assert len(content) == fixture["expected_content_chars"]
        assert content_hash(content) == fixture["expected_content_hash"], (
            "the content hash IS the source key; a drift here is a spurious re-scrape"
        )

    def test_no_markup_survives_into_the_model_input(self, fixture: dict) -> None:
        content = main_text(html(fixture))
        for forbidden in ("<script", "<nav", "<footer", "</div>", "javascript:"):
            assert forbidden not in content

    def test_the_adapter_agrees_with_the_pinned_expectations(self, fixture: dict) -> None:
        url = fixture["page_url"]
        status = fixture.get("serve_status")
        served = status if status else html(fixture)
        server = PageServer({url: served})
        adapter = adapter_for(server)

        page = adapter._read(url, fixture.get("iea_task"), trusted=fixture["trusted"])

        if status and status >= 400:
            assert page is None, "an unreachable page yields nothing"
            assert [n["type"] for n in adapter.notices] == fixture["expected_notice_types"]
            return

        assert page is not None
        # The fetch stage classifies by pattern; a page only the model can
        # classify is left to the infer stage, which asks it (ADR-0044).
        from harvest.adapters.ieawind import _classification

        classification = (_classification(page["classification"])
                          or adapter._classify_with_model(url, page["content"]))
        assert classification.record_bearing is fixture.get("expected_record_bearing", True)
        if classification.record_bearing:
            assert page["dois"] == fixture["expected_dois"]
        else:
            assert page["candidate"] is (page["classification"] is None), (
                "a page the patterns rule out is never swept; one left to the model is, "
                "and the model's verdict keeps its DOIs out of every record"
            )
        expected_classification = fixture["expected_classification"]
        assert classification.kind == expected_classification["kind"]
        assert classification.method == expected_classification["method"]
        if "expected_iea_task" in fixture:
            assert page["iea_task"] == fixture["expected_iea_task"]
        if fixture.get("expected_notices") == []:
            assert adapter.notices == []
        if "expected_notice_types" in fixture:
            # Reading a page can only raise the notices that reading a page
            # raises; the citation-stage ones (``iea-07``) come later and are
            # pinned exactly by that fixture's own test.
            assert {n["type"] for n in adapter.notices} <= set(fixture["expected_notice_types"])


# ---------------------------------------------------------------------------
# iea-16 — every configured page is read, however many DOIs come first (F6)
# ---------------------------------------------------------------------------


class TestEveryConfiguredPageIsRead:
    fixture = load("iea-16-every-page-is-read")

    def adapter(self) -> tuple[IeaWindAdapter, PageServer, list[str]]:
        last = self.fixture["last_task_page"]
        server = PageServer({
            self.fixture["page_url"]: html(self.fixture),
            last["url"]: (FIXTURES / last["raw"]).read_text(encoding="utf-8"),
        })
        dois = self.fixture["expected_dois"] + last["expected_dois"]
        adapter = adapter_for(
            server,
            Resolver(crossref={doi: {"message": {"DOI": doi, "title": ["ok"]}} for doi in dois}),
            task_pages=[
                {"iea_task": self.fixture["iea_task"], "url": self.fixture["page_url"]},
                {"iea_task": last["iea_task"], "url": last["url"]},
            ],
        )
        return adapter, server, dois

    def test_the_page_after_sixty_dois_is_still_read(self) -> None:
        assert len(self.fixture["expected_dois"]) > 50, "more than the old cap on reads"
        adapter, server, dois = self.adapter()

        observations = assembled(adapter)

        assert self.fixture["last_task_page"]["url"] in server.requested
        assert [o.source_id for o in observations] == dois

    def test_the_cap_defers_writes_and_the_next_run_catches_up(
        self, events_dir: Path
    ) -> None:
        """End to end: the crawl is read whole, its records capped where they
        are assembled (ADR-0044): fifty written, eleven deferred, then the eleven."""
        first = run_adapter(self.adapter()[0], max_records=50, events_dir=events_dir)
        second = run_adapter(self.adapter()[0], max_records=50, events_dir=events_dir)

        assert (first.seen, first.changed, first.deferred) == (1, 50, 11)
        assert (second.seen, second.skipped_unchanged, second.changed, second.deferred) == (
            1, 50, 11, 0
        )
        assert len(list(events_dir.glob("*.jsonl"))) == 61


# ---------------------------------------------------------------------------
# iea-15 — a followed link that serves a document is a gap, not a crash (F7)
# ---------------------------------------------------------------------------


class TestALinkedDocumentIsNeverParsed:
    fixture = load("iea-15-linked-pdf")

    def served(self) -> dict[str, str]:
        document, nxt = self.fixture["linked_document"], self.fixture["next_task_page"]
        return {
            self.fixture["page_url"]: html(self.fixture),
            document["url"]: (FIXTURES / document["raw"]).read_text(encoding="utf-8"),
            nxt["url"]: (FIXTURES / nxt["raw"]).read_text(encoding="utf-8"),
        }

    def test_the_pdf_is_a_recorded_gap_and_the_crawl_goes_on(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        document, nxt = self.fixture["linked_document"], self.fixture["next_task_page"]
        server = PageServer(self.served())
        doi = nxt["expected_dois"][0]
        adapter = adapter_for(
            server,
            Resolver(crossref={doi: {"message": {"DOI": doi, "title": ["ok"]}}}),
            task_pages=[
                {"iea_task": self.fixture["iea_task"], "url": self.fixture["page_url"]},
                {"iea_task": nxt["iea_task"], "url": nxt["url"]},
            ],
            follow_publication_links=True,
        )

        observations = assembled(adapter)

        assert document["url"] not in server.requested, "a document link is never followed"
        assert nxt["url"] in server.requested, "the crawl reached the page after Task 49"
        assert [o.source_id for o in observations] == nxt["expected_dois"]
        gaps = [n for n in adapter.notices if n["type"] == document["expected_notice_type"]]
        assert [(n["url"], n["pdfs"]) for n in gaps] == [
            (self.fixture["page_url"], [document["url"]])
        ], "the page that links the PDF records it as a coverage gap (iea-11)"
        assert read_pending(repo / "data" / "state") == [], "a document is never queued"

    def test_a_document_fetched_anyway_is_a_gap_not_a_crash(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A document served without its suffix is caught by its type in ``_read``."""
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        document = self.fixture["linked_document"]
        adapter = adapter_for(PageServer(self.served()))

        page = adapter._read(document["url"], self.fixture["iea_task"], trusted=False)

        assert page is None
        assert [(n["type"], n["url"]) for n in adapter.notices] == [
            (document["expected_notice_type"], document["url"])
        ]
        assert read_pending(repo / "data" / "state") == [], "a document is never queued"

    def test_main_text_never_parses_the_document(self) -> None:
        document = self.fixture["linked_document"]
        text = (FIXTURES / document["raw"]).read_text(encoding="utf-8")
        assert main_text(text) == ""


# ---------------------------------------------------------------------------
# iea-01 — the record is built from the resolver, never from the page
# ---------------------------------------------------------------------------


class TestIea01Canonical:
    fixture = load("iea-01-canonical")

    def test_map_reproduces_the_expected_source_namespace(self) -> None:
        payload = json.loads((FIXTURES / self.fixture["raw"]).read_text(encoding="utf-8"))
        raw = RawObservation(
            source_system="ieawind",
            source_id=self.fixture["source_id"],
            source_key=self.fixture["source_key"],
            url=self.fixture["page_url"],
            payload=payload,
        )
        mapped = IeaWindAdapter().map(raw)
        assert mapped.identity_key == self.fixture["identity_key"]
        assert mapped.source_key == self.fixture["source_key"]
        assert mapped.source.model_dump(exclude_none=True) == self.fixture["source"]
        assert {
            key: value.model_dump(exclude_none=True) for key, value in mapped.provenance.items()
        } == self.fixture["provenance"]

    def test_the_slug_follows_the_doi(self) -> None:
        assert slug_for_identity(self.fixture["identity_key"]) == self.fixture["expected_slug"]

    def test_the_source_key_is_the_page_content_hash(self) -> None:
        content = main_text((FIXTURES / "raw" / "iea-01-canonical.html").read_text(encoding="utf-8"))
        assert stamp(content_hash(content), MAPPING_VERSION) == self.fixture["source_key"]

    def test_the_page_supplies_only_what_it_states(self) -> None:
        """#53: the Task, the page's link, and its table row's title and year."""
        source = self.fixture["source"]
        assert source["iea_task"] == ["task-43"]
        assert source["source_urls"] == [self.fixture["page_url"]]
        assert (source["title"], source["published_date"]) == (
            "Knowledge Engineering for Wind Energy", "2024"
        ), "as the Task 43 table's row gives them"
        for registry_field in ("authors", "publisher", "resource_kind", "notes",
                               "license_id", "container", "resources", "related_identifiers"):
            assert not source.get(registry_field), f"{registry_field} is the registry's to state"

    def test_its_registry_describes_it_as_a_journal_article(self) -> None:
        """#8: the Crossref adapter maps the registry's payload, and keeps its type."""
        from harvest.adapters.crossref import CrossrefAdapter, source_key_for
        from harvest.resource_types import derive

        message = json.loads((FIXTURES / "raw" / "iea-01-canonical-crossref.json")
                             .read_text(encoding="utf-8"))["message"]
        mapped = CrossrefAdapter().map(RawObservation(
            source_system="crossref", source_id=message["DOI"],
            source_key=source_key_for(message), payload=message,
        ))
        assert mapped.identity_key == self.fixture["identity_key"]
        effective = mapped.source.model_dump(mode="json", exclude_none=True)
        assert derive(effective, ["crossref"])[1] == "journal-article"

    def test_no_field_is_attributed_to_a_model(self) -> None:
        methods = {p["extraction_method"] for p in self.fixture["provenance"].values()}
        assert methods == {"pattern"}, "a deterministic page never spends a model call"

    def test_the_real_page_sweeps_thirty_dois(self) -> None:
        content = main_text((FIXTURES / "raw" / "iea-01-canonical.html").read_text(encoding="utf-8"))
        dois = extract_dois(content)
        assert len(dois) == self.fixture["expected_doi_count"]
        assert dois[: len(self.fixture["expected_dois_head"])] == self.fixture["expected_dois_head"]


# ---------------------------------------------------------------------------
# iea-02 .. iea-05 — the DOI sweep edge cases, and resolve-or-drop
# ---------------------------------------------------------------------------


class TestTheDoiSweep:
    def test_iea02_a_trailing_full_stop_is_not_part_of_the_doi(self) -> None:
        fixture = load("iea-02-doi-punctuation")
        dois = extract_dois(main_text(html(fixture)))
        assert dois == fixture["expected_dois"]
        for absent in fixture["assert_absent_dois"]:
            assert absent not in dois, "the classic regex bug"

    def test_iea03_five_spellings_are_one_identity(self) -> None:
        fixture = load("iea-03-doi-prefixed")
        content = main_text(html(fixture))
        assert extract_dois(content) == fixture["expected_dois"]
        assert len(fixture["expected_dois"]) == 1
        for spelling in ("doi:", "https://doi.org/", "dx.doi.org/", "info:doi/"):
            assert spelling.lower() in content.lower() or spelling in html(fixture).lower()

    def test_iea14_a_doi_linked_by_its_own_url_is_swept_clean(self) -> None:
        """scrape-13: ``[https://doi.org/X](https://doi.org/X)`` is one DOI, ``X``."""
        fixture = load("iea-14-doi-markdown-link")
        content = main_text(html(fixture))
        dois = extract_dois(content)
        assert "](" in content, "main_text keeps links as markdown; the fixture must show it"
        assert dois == fixture["expected_dois"]
        for absent in fixture["assert_absent_dois"]:
            assert absent not in dois, "the whole markdown link swept as one DOI"

    def test_iea04_a_wrapped_doi_is_rejoined_and_a_truncated_one_is_dropped(self) -> None:
        fixture = load("iea-04-doi-linebreak")
        dois = extract_dois(main_text(html(fixture)))
        assert dois == fixture["expected_dois"]
        assert set(fixture["expected_resolved"]) | set(fixture["expected_dropped"]) == set(dois)

    def test_iea05_an_unresolvable_doi_is_dropped_and_logged(self) -> None:
        fixture = load("iea-05-invalid-doi")
        url = fixture["page_url"]
        good, bad = fixture["expected_resolved"][0], fixture["expected_dropped"][0]
        resolver = Resolver(crossref={good: {"message": {"DOI": good, "title": ["ok"]}}})
        adapter = adapter_for(
            PageServer({url: html(fixture)}),
            resolver,
            task_pages=[{"iea_task": fixture["iea_task"], "url": url}],
        )

        observations = assembled(adapter)

        assert [o.source_id for o in observations] == [good]
        assert [drop["doi"] for drop in adapter.drop_log.as_notices()] == [bad]
        assert adapter.drop_log.as_notices()[0]["context"] == url
        assert adapter.drop_log.as_notices()[0]["reason"] == "did-not-resolve"

    def test_a_dropped_doi_is_never_silent(self) -> None:
        fixture = load("iea-05-invalid-doi")
        url = fixture["page_url"]
        adapter = adapter_for(
            PageServer({url: html(fixture)}),
            Resolver(),  # nothing resolves at all
            task_pages=[{"iea_task": fixture["iea_task"], "url": url}],
        )
        assert assembled(adapter) == []
        assert len(adapter.drop_log) == 2, "both DOIs dropped, both logged"


# ---------------------------------------------------------------------------
# iea-06 — one DOI, two task pages, one record
# ---------------------------------------------------------------------------


class TestIea06MultiTask:
    fixture = load("iea-06-multi-task")

    def test_map_unions_the_tasks(self) -> None:
        payload = json.loads((FIXTURES / self.fixture["raw"]).read_text(encoding="utf-8"))
        raw = RawObservation(
            source_system="ieawind",
            source_id=self.fixture["source_id"],
            source_key=self.fixture["source_key"],
            payload=payload,
        )
        mapped = IeaWindAdapter().map(raw)
        assert mapped.identity_key == self.fixture["identity_key"]
        assert mapped.source.iea_task == ["task-43", "task-49"]
        assert mapped.source.model_dump(exclude_none=True) == self.fixture["source"]
        assert len(mapped.source.extra["cited_on"]) == 2

    def test_the_source_key_covers_both_pages(self) -> None:
        payload = json.loads((FIXTURES / self.fixture["raw"]).read_text(encoding="utf-8"))
        hashes = sorted({page["content_hash"] for page in payload["pages"]})
        assert len(hashes) == 2
        assert stamp(payload_hash(hashes), MAPPING_VERSION) == self.fixture["source_key"], (
            "the record must re-emit when EITHER citing page moves"
        )

    def test_harvest_unions_within_one_run(self) -> None:
        payload = json.loads((FIXTURES / self.fixture["raw"]).read_text(encoding="utf-8"))
        doi = payload["doi"]  # the version the pages cite (#52)
        pages = {
            page["url"]: (FIXTURES / "raw" / f"iea-06-multi-task-{task}.html").read_text(
                encoding="utf-8"
            )
            for page, task in zip(payload["pages"], ("task43", "task49"))
        }
        adapter = adapter_for(
            PageServer(pages),
            Resolver(datacite={doi: payload["resolution"]}),
            task_pages=[
                {"iea_task": "task-43", "url": payload["pages"][0]["url"]},
                {"iea_task": "task-49", "url": payload["pages"][1]["url"]},
            ],
        )

        observations = assembled(adapter)

        assert len(observations) == 1, "one DOI on two pages is ONE record"
        assert observations[0].payload["iea_task"] == ["task-43", "task-49"]
        assert len(observations[0].payload["pages"]) == 2
        assert observations[0].source_key == self.fixture["source_key"]
        assert observations[0].source_id == self.fixture["identity_key"]
        assert (observations[0].payload["doi"], observations[0].payload["cited_dois"]) == (
            doi, [doi]
        )


# ---------------------------------------------------------------------------
# iea-19 (#52) — a concept DOI on one page, its version on another: one record
# ---------------------------------------------------------------------------


class TestIea19ConceptAndVersion:
    fixture = load("iea-19-concept-and-version")
    CONCEPT, VERSION = "10.5281/zenodo.4549875", "10.5281/zenodo.11289823"
    T43, T49 = "https://iea-wind.org/task43/t43-publications/", "https://iea-wind.org/task49/publications/"

    def harvest(self, concept_resolves: bool = True) -> list[RawObservation]:
        version = json.loads((FIXTURES / "raw" / "iea-06-multi-task.json").read_text("utf-8"))
        records = {self.VERSION: version["resolution"]}
        if concept_resolves:
            records[self.CONCEPT] = json.loads(
                (FIXTURES / "raw" / "iea-19-concept-and-version-datacite.json").read_text("utf-8")
            )
        pages = {self.T43: (FIXTURES / self.fixture["pages"][0]).read_text("utf-8"),
                 self.T49: (FIXTURES / self.fixture["pages"][1]).read_text("utf-8")}
        adapter = adapter_for(
            PageServer(pages), Resolver(datacite=records),
            task_pages=[{"iea_task": "task-43", "url": self.T43},
                        {"iea_task": "task-49", "url": self.T49}],
        )
        return assembled(adapter)

    def test_two_dois_for_one_work_are_one_observation(self) -> None:
        (raw,) = self.harvest()
        expected = json.loads((FIXTURES / self.fixture["raw"]).read_text("utf-8"))
        expected.pop("_invented")
        assert raw.payload == expected
        assert (raw.source_id, raw.source_key) == (self.CONCEPT, self.fixture["source_key"])
        assert raw.discovered_via == ["task-page:task-43", "task-page:task-49"]

    def test_the_record_is_the_concept_and_every_version_is_an_alias(self) -> None:
        mapped = IeaWindAdapter().map(self.harvest()[0])
        assert mapped.identity_key == self.fixture["identity_key"] == self.CONCEPT
        assert mapped.source.model_dump(exclude_none=True) == self.fixture["source"]
        assert mapped.source.doi == self.CONCEPT
        assert self.VERSION in mapped.source.alias_dois
        assert self.CONCEPT not in mapped.source.alias_dois

    def test_the_version_alone_is_keyed_on_the_same_record(self) -> None:
        """iea-06 cites only the version; it is the same record as this one."""
        assert load("iea-06-multi-task")["identity_key"] == self.fixture["identity_key"]

    def test_a_concept_that_does_not_resolve_is_still_the_record(self) -> None:
        """The version's own record names its concept: no second resolution needed.

        The concept DOI cited on the Task 43 page is dropped (iea-05), but the
        version cited on the Task 49 page is still keyed on it.
        """
        (raw,) = self.harvest(concept_resolves=False)
        mapped = IeaWindAdapter().map(raw)
        assert (raw.source_id, mapped.identity_key) == (self.CONCEPT, self.CONCEPT)
        assert mapped.source.alias_dois == [self.VERSION]
        assert raw.payload["iea_task"] == ["task-49"]


class TestAnotherRepositorysVersionPair:
    """#63, iea-19's pages citing 4TU.ResearchData's dataset and its .v1 (dc-11).

    The dataset's record states ``IsVersionOf`` its own .v1, and the .v1's
    record states nothing: the .v1 is folded into the dataset because the
    dataset's record, cited beside it, names it.
    """

    T43, T49 = TestIea19ConceptAndVersion.T43, TestIea19ConceptAndVersion.T49
    DATASET = "10.4121/eb05e4b2-989c-4508-b912-8145fd40b5b1"
    VERSION = f"{DATASET}.v1"

    def harvest(self) -> list[RawObservation]:
        datacite_raw = config.fixtures_dir() / "datacite" / "raw"
        records = {
            self.DATASET: {"data": json.loads(
                (datacite_raw / "dc-11-version-named-by-its-concept.json").read_text("utf-8"))},
            self.VERSION: {"data": json.loads(
                (datacite_raw / "dc-11-version-named-by-its-concept-v1.json").read_text("utf-8"))},
        }
        fixture = TestIea19ConceptAndVersion.fixture
        pages = {
            self.T43: (FIXTURES / fixture["pages"][0]).read_text("utf-8").replace(
                TestIea19ConceptAndVersion.CONCEPT, self.DATASET),
            self.T49: (FIXTURES / fixture["pages"][1]).read_text("utf-8").replace(
                TestIea19ConceptAndVersion.VERSION, self.VERSION),
        }
        adapter = adapter_for(
            PageServer(pages), Resolver(datacite=records),
            task_pages=[{"iea_task": "task-43", "url": self.T43},
                        {"iea_task": "task-49", "url": self.T49}],
        )
        return assembled(adapter)

    def test_the_dataset_and_its_version_are_one_record_on_the_dataset(self) -> None:
        (raw,) = self.harvest()
        assert (raw.source_id, raw.payload["doi"]) == (self.DATASET, self.DATASET)
        assert raw.payload["cited_dois"] == [self.DATASET, self.VERSION]
        mapped = IeaWindAdapter().map(raw)
        assert (mapped.identity_key, mapped.source.alias_dois) == (self.DATASET, [self.VERSION])
        assert sorted(raw.payload["iea_task"]) == ["task-43", "task-49"]


# ---------------------------------------------------------------------------
# iea-07 — a citation with no DOI
# ---------------------------------------------------------------------------


class TestIea07TitleSearch:
    fixture = load("iea-07-no-doi-citation")

    def test_the_committed_cache_supplies_the_undoi_d_titles(self) -> None:
        content = main_text(html(self.fixture))
        cached, _key = lookup_cache(content, PROMPT_VERSION, "openai/gpt-4o-mini")
        assert cached is not None, "the seeded cache entry must be committed"
        assert cached.model == "claude-fable-5"
        titles = [record.title for record in cached.page().records if not record.doi]
        assert titles == self.fixture["expected_titles_without_doi"]

    def test_an_exact_title_match_is_accepted_and_anything_else_is_flagged(self) -> None:
        url = self.fixture["page_url"]
        accepted_title, accepted_doi = next(iter(self.fixture["expected_title_search_accepts"].items()))
        resolver = Resolver(
            crossref={accepted_doi: {"message": {"DOI": accepted_doi, "title": [accepted_title]}}},
            search=[{"_query": accepted_title, "DOI": accepted_doi, "title": [accepted_title]}],
        )
        adapter = adapter_for(
            PageServer({url: html(self.fixture)}),
            resolver,
            task_pages=[{"iea_task": self.fixture["iea_task"], "url": url}],
        )

        observations = assembled(adapter)

        assert [o.source_id for o in observations] == [accepted_doi]
        assert observations[0].payload["identifier_source"] == "crossref-title-search"
        assert [n["type"] for n in adapter.notices] == self.fixture["expected_notice_types"]
        assert adapter.notices[0]["title"] == self.fixture["expected_titles_without_doi"][1]

    def test_a_near_match_is_never_accepted(self) -> None:
        url = self.fixture["page_url"]
        title = self.fixture["expected_titles_without_doi"][0]
        resolver = Resolver(
            crossref={"10.9999/near": {"message": {"DOI": "10.9999/near"}}},
            # A plausible but different title: Crossref's top hit for a fuzzy query.
            search=[{"DOI": "10.9999/near", "title": [title + " systems: a review"]}],
        )
        adapter = adapter_for(
            PageServer({url: html(self.fixture)}),
            resolver,
            task_pages=[{"iea_task": self.fixture["iea_task"], "url": url}],
        )

        assert assembled(adapter) == []
        assert {n["type"] for n in adapter.notices} == {"unresolved_citation"}

    def test_a_search_result_is_still_put_through_resolve_or_drop(self) -> None:
        url = self.fixture["page_url"]
        title, doi = next(iter(self.fixture["expected_title_search_accepts"].items()))
        resolver = Resolver(search=[{"DOI": doi, "title": [title]}])  # search hit, no resolution
        adapter = adapter_for(
            PageServer({url: html(self.fixture)}),
            resolver,
            task_pages=[{"iea_task": self.fixture["iea_task"], "url": url}],
        )
        assert assembled(adapter) == []
        assert [drop["doi"] for drop in adapter.drop_log.as_notices()] == [doi]

    def test_x27_a_refused_search_is_reported_as_a_refusal_not_a_json_error(self) -> None:
        """On 2026-12-14, 72 refusals reached the report as "JSONDecodeError"."""
        url = self.fixture["page_url"]
        adapter = adapter_for(
            PageServer({url: html(self.fixture)}),
            RefusingSearch(),
            task_pages=[{"iea_task": self.fixture["iea_task"], "url": url}],
        )

        assert assembled(adapter) == []
        failures = [n for n in adapter.notices if n["type"] == "title_search_failed"]
        assert [n["title"] for n in failures] == self.fixture["expected_titles_without_doi"]
        assert {n["detail"] for n in failures} == {
            "Crossref answered HTTP 429 (rate limited, after retries)"
        }


class RefusingSearch(Resolver):
    """Crossref over its limit: every search is a 429 whose body is not JSON."""

    def get(self, url: str, params=None, **kwargs):
        if params:
            return Refusal()
        return super().get(url, params=params, **kwargs)


class Refusal:
    status_code = 429

    def json(self) -> dict:
        raise ValueError("Expecting value: line 1 column 1 (char 0)")


# ---------------------------------------------------------------------------
# iea-08 — task renumbering
# ---------------------------------------------------------------------------


class TestIea08Renumbering:
    def test_the_old_number_resolves_to_the_new_group(self) -> None:
        assert config.canonical_group("task-34") == "task-59"
        assert config.canonical_group("task-19") == "task-54"
        assert config.canonical_group("task-59") == "task-59"

    def test_the_page_carries_one_task_not_two(self) -> None:
        fixture = load("iea-08-renumbered-task")
        content = main_text(html(fixture))
        assert "Task 34" in content, "the page really does mention the old number"
        assert page_tasks("task-59", content) == fixture["expected_iea_task"] == ["task-59"]

    def test_the_alias_spelling_is_accepted_as_the_pages_own_task(self) -> None:
        fixture = load("iea-08-renumbered-task")
        assert page_tasks("task-34", main_text(html(fixture))) == ["task-59"]

    def test_a_number_mentioned_in_prose_never_attributes_a_record_elsewhere(self) -> None:
        content = "Task 43 collaborates closely with Task 52 and Task 25 on lidar."
        assert page_tasks("task-43", content) == ["task-43"], (
            "a false task chip is worse than a missing one"
        )

    def test_no_group_is_invented_for_a_retired_number(self) -> None:
        assert "task-34" not in config.group_names()


# ---------------------------------------------------------------------------
# iea-09 — a news post is not a publication list
# ---------------------------------------------------------------------------


class TestIea09NotARecord:
    def test_the_news_post_is_caught_by_pattern_before_any_model(self) -> None:
        fixture = load("iea-09-news-page")
        content = main_text(html(fixture))
        classification = classify_page(fixture["page_url"], content, trusted=fixture["trusted"])
        assert classification is not None, "no model call is needed or made"
        assert classification.kind == "news"
        assert classification.record_bearing is False

    def test_its_real_dois_are_present_but_never_swept(self) -> None:
        fixture = load("iea-09-news-page")
        content = main_text(html(fixture))
        assert extract_dois(content) == fixture["dois_present_on_page"]

        url = fixture["page_url"]
        adapter = adapter_for(
            PageServer({url: html(fixture)}),
            Resolver(crossref={d: {"message": {"DOI": d}} for d in fixture["dois_present_on_page"]}),
            task_pages=[{"iea_task": fixture["iea_task"], "url": url}],
        )
        assert assembled(adapter) == [], (
            "a news post never becomes a record, however many DOIs it quotes"
        )
        assert [n["type"] for n in adapter.notices] == ["page_not_record_bearing"]

    def test_the_ambiguous_workshop_page_is_classified_from_the_committed_cache(self) -> None:
        """A *discovered* page (``trusted: false``) — the only model path there is."""
        fixture = load("iea-13-workshop-page")
        content = main_text(html(fixture))
        assert classify_page(fixture["page_url"], content, trusted=False) is None, (
            "the deterministic heuristics must decline — this is the ONLY model path"
        )

        url = fixture["page_url"]
        adapter = adapter_for(
            PageServer({url: html(fixture)}),
            Resolver(datacite={d: {"data": {}} for d in fixture["dois_present_on_page"]}),
        )
        page = read_page(adapter, url, fixture["iea_task"], trusted=False)

        assert page["classification"].kind == fixture["expected_classification"]["kind"] == "event"
        assert page["classification"].method == "llm"
        assert fixture["expected_cache_model"] == "claude-fable-5"
        assert page["record_bearing"] is False
        assert page["dois"] == [], "an event page's DOIs are never swept"
        assert extract_dois(content) == fixture["dois_present_on_page"], (
            "…even though the page really does cite one"
        )

    def test_a_configured_task_page_is_trusted_but_a_discovered_one_is_not(self) -> None:
        fixture = load("iea-13-workshop-page")
        content = main_text(html(fixture))
        assert classify_page(fixture["page_url"], content, trusted=True).kind == "task-overview"
        assert classify_page(fixture["page_url"], content, trusted=False) is None, (
            "reachable is not the same as record-bearing"
        )

    def test_x07_no_cache_and_no_model_fails_safe_to_no_records(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Fixture ``x-07`` through the adapter: queued, skipped, run succeeds."""
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        fixture = load("iea-13-workshop-page")
        url = fixture["page_url"]
        adapter = adapter_for(
            PageServer({url: html(fixture)}),
            Resolver(datacite={d: {"data": {}} for d in fixture["dois_present_on_page"]}),
        )

        page = read_page(adapter, url, fixture["iea_task"], trusted=False)

        assert page["record_bearing"] is False, "unclassified means NO records"
        assert page["dois"] == []
        assert page["classification"].method == "pattern"
        assert page["classification"].confidence == 0.0

        queued = read_pending(repo / "data" / "state")
        assert len(queued) == 1
        assert queued[0]["url"] == url
        assert "classification unavailable" in queued[0]["reason"]
        assert {n["type"] for n in adapter.notices} == {
            "extraction_queued", "page_not_record_bearing"
        }


@pytest.fixture
def fresh_stats():
    """The extraction counters are process-wide: zero them either side."""
    reset_stats()
    yield STATS
    reset_stats()


class TestIea17TheCacheIsCounted:
    """``cache.hits`` read 0 on 14 December 2026, on a run the cache answered.

    The adapter served its own cache lookup, and only ``extract()`` counts.
    Every page that needs the model now goes through ``extract()``, which reads
    the cache first and costs no call on a hit.
    """

    fixture = load("iea-13-workshop-page")

    def adapter(self) -> IeaWindAdapter:
        url = self.fixture["page_url"]
        return adapter_for(
            PageServer({url: html(self.fixture)}),
            Resolver(datacite={d: {"data": {}} for d in self.fixture["dois_present_on_page"]}),
        )

    def test_a_page_the_cache_answers_is_a_hit(self, fresh_stats) -> None:  # noqa: ANN001
        page = read_page(self.adapter(), self.fixture["page_url"], self.fixture["iea_task"], trusted=False)

        assert page["classification"].method == "llm", "answered by the committed entry"
        assert (fresh_stats.hits, fresh_stats.misses, fresh_stats.calls) == (1, 0, 0)

    def test_a_page_it_cannot_answer_is_a_miss(
        self, fresh_stats, repo: Path, monkeypatch: pytest.MonkeyPatch  # noqa: ANN001
    ) -> None:
        monkeypatch.setenv("HARVEST_ROOT", str(repo))  # an empty cache, and no model

        read_page(self.adapter(), self.fixture["page_url"], self.fixture["iea_task"], trusted=False)

        assert (fresh_stats.hits, fresh_stats.misses) == (0, 1)

    def test_a_page_the_patterns_classify_is_neither(self, fresh_stats) -> None:  # noqa: ANN001
        """Not every page needs the model, so not every page is a lookup that counts."""
        fixture = load("iea-01-canonical")
        url = fixture["page_url"]
        adapter = adapter_for(PageServer({url: html(fixture)}))

        page = read_page(adapter, url, "task-43", trusted=True)

        assert page["classification"].method != "llm", "classified without the model"
        assert (fresh_stats.hits, fresh_stats.misses) == (0, 0)


class TestAPinnedExtraction:
    """Plan §4.3, through the adapter: the pin holds and the notice fires."""

    def _pin(self, repo: Path, url: str, pinned_against: str) -> None:
        from harvest.extract import ExtractionResult, cache_key, write_cache

        write_cache(
            ExtractionResult(
                key=cache_key(pinned_against),
                model="curator:tom",
                prompt_version=PROMPT_VERSION,
                content_sha256="irrelevant",
                extracted_at="2026-08-31T22:15:04Z",
                fields={
                    "page_kind": "publication-list",
                    "is_record_bearing": True,
                    "confidence": 1.0,
                    "records": [],
                },
                pinned=True,
                pin_source_key=content_hash(pinned_against),
                pin_url=url,
            ),
            repo / "data" / "cache",
        )

    def test_a_redesigned_page_keeps_the_human_judgement_and_raises_a_notice(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        fixture = load("iea-13-workshop-page")
        url = fixture["page_url"]
        served = html(fixture)
        # The pin was made against the page as it was; the served page differs.
        self._pin(repo, url, main_text(served) + "\nA paragraph added later.")

        adapter = adapter_for(PageServer({url: served}), Resolver())
        page = read_page(adapter, url, fixture["iea_task"], trusted=False)

        assert page["classification"].kind == "publication-list", "the pin held"
        assert page["classification"].method == "llm"
        notices = [n for n in adapter.notices if n["type"] == "pin_notice"]
        assert len(notices) == 1
        assert notices[0]["content_hash"] == fixture["expected_content_hash"]
        assert notices[0]["pin_source_key"] != fixture["expected_content_hash"]

    def test_an_unmoved_page_raises_no_pin_notice(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        fixture = load("iea-13-workshop-page")
        url = fixture["page_url"]
        served = html(fixture)
        self._pin(repo, url, main_text(served))

        adapter = adapter_for(PageServer({url: served}), Resolver())
        read_page(adapter, url, fixture["iea_task"], trusted=False)

        assert [n for n in adapter.notices if n["type"] == "pin_notice"] == []


class TestACorruptCacheEntryIsAMiss:
    """scrape-06: one bad committed cache entry must not kill the source.

    ``data/cache/`` is committed, and the pinning runbook tells a curator to write
    an entry by hand. An entry that parses as JSON but whose ``fields`` are not
    a valid ``PageExtraction`` — a typo'd ``page_kind``, a ``confidence`` of
    ``"high"`` — used to raise out of ``_classify_with_model`` and take the
    whole ``ieawind`` source down with it, on this run and on every run after,
    because the file is committed.

    A cache is a convenience. A convenience that cannot be read is a miss.
    """

    def _bad_entry(self, repo: Path, content: str, fields: dict) -> None:
        from harvest.extract import ExtractionResult, cache_key, write_cache

        write_cache(
            ExtractionResult(
                key=cache_key(content),
                model="openai/gpt-4o-mini",
                prompt_version=PROMPT_VERSION,
                content_sha256="irrelevant",
                extracted_at="2026-08-31T22:15:04Z",
                fields=fields,
            ),
            repo / "data" / "cache",
        )

    def test_an_unreadable_entry_does_not_raise(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        fixture = load("iea-13-workshop-page")
        url, served = fixture["page_url"], html(fixture)
        self._bad_entry(repo, main_text(served), {"page_kind": "not-a-kind"})

        adapter = adapter_for(PageServer({url: served}), Resolver())
        page = read_page(adapter, url, fixture["iea_task"], trusted=False)

        assert page["record_bearing"] is False

    def test_it_is_treated_as_a_miss_and_the_page_queues(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """ADR-0031: an unclassifiable page queues, exactly as it would with no cache."""
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        fixture = load("iea-13-workshop-page")
        url, served = fixture["page_url"], html(fixture)
        self._bad_entry(repo, main_text(served), {"page_kind": "not-a-kind"})

        adapter = adapter_for(PageServer({url: served}), Resolver())
        read_page(adapter, url, fixture["iea_task"], trusted=False)

        kinds = {notice["type"] for notice in adapter.notices}
        assert "cache_entry_invalid" in kinds, "the bad entry must be reported, not hidden"
        assert "extraction_queued" in kinds

    def test_the_rest_of_the_source_still_harvests(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The whole point: one bad file costs one page, not thirty records."""
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        broken = load("iea-13-workshop-page")
        healthy = load("iea-02-doi-punctuation")
        self._bad_entry(repo, main_text(html(broken)), {"page_kind": "not-a-kind"})

        adapter = adapter_for(
            PageServer({broken["page_url"]: html(broken),
                        healthy["page_url"]: html(healthy)}),
            Resolver(),
        )
        read_page(adapter, broken["page_url"], broken["iea_task"], trusted=False)
        page = read_page(adapter, healthy["page_url"], healthy["iea_task"], trusted=False)

        assert page["record_bearing"] is True
        assert page["dois"], "the healthy page still yields its DOIs"


# ---------------------------------------------------------------------------
# iea-10 — boilerplate
# ---------------------------------------------------------------------------


class TestIea10Boilerplate:
    fixture = load("iea-10-boilerplate")

    def test_the_page_really_is_mostly_boilerplate(self) -> None:
        raw = html(self.fixture)
        assert len(raw) == self.fixture["raw_bytes"]
        assert raw.count("<script") >= 20 and "<nav" in raw and "<footer" in raw

    def test_reduction_is_at_least_fiftyfold(self) -> None:
        content = main_text(html(self.fixture))
        ratio = len(html(self.fixture)) / max(len(content), 1)
        assert ratio >= self.fixture["expected_min_reduction_ratio"]

    def test_body_prose_survives_and_furniture_does_not(self) -> None:
        content = main_text(html(self.fixture))
        for present in self.fixture["expected_present_in_text"]:
            assert present in content
        for absent in self.fixture["expected_absent_from_text"]:
            assert absent not in content

    def test_a_task_overview_is_not_a_publication_list(self) -> None:
        """The prose "our published journal papers … are listed here" is not a table."""
        content = main_text(html(self.fixture))
        assert "journal papers" in content.lower()
        classification = classify_page(self.fixture["page_url"], content, trusted=True)
        assert classification.kind == self.fixture["expected_classification"]["kind"]
        assert classification.method == self.fixture["expected_classification"]["method"]


# ---------------------------------------------------------------------------
# iea-11 / iea-12 — recorded gaps and link rot
# ---------------------------------------------------------------------------


class TestIea11PdfOnly:
    def test_the_gap_is_recorded_not_silently_skipped(self) -> None:
        fixture = load("iea-11-pdf-only")
        url = fixture["page_url"]
        adapter = adapter_for(
            PageServer({url: html(fixture)}),
            task_pages=[{"iea_task": fixture["iea_task"], "url": url}],
        )
        assert assembled(adapter) == []
        gaps = [n for n in adapter.notices if n["type"] == "coverage_gap_pdf_only"]
        assert len(gaps) == 1
        assert sorted(gaps[0]["pdfs"]) == sorted(fixture["expected_gap_pdfs"])
        assert "out of scope for v1" in gaps[0]["detail"]

    def test_pdf_publication_lists_are_declared_out_of_scope(self) -> None:
        assert config.load_sources()["ieawind"]["pdf_publication_lists"] is False


class TestIea12DeadPage:
    fixture = load("iea-12-dead-page")

    def test_one_dead_page_does_not_stop_the_crawl(self) -> None:
        live = load("iea-05-invalid-doi")
        dead_url, live_url = self.fixture["page_url"], live["page_url"]
        good = live["expected_resolved"][0]
        adapter = adapter_for(
            PageServer({dead_url: 404, live_url: html(live)}),
            Resolver(crossref={good: {"message": {"DOI": good}}}),
            task_pages=[
                {"iea_task": self.fixture["iea_task"], "url": dead_url},
                {"iea_task": live["iea_task"], "url": live_url},
            ],
        )
        observations = assembled(adapter)
        assert [o.source_id for o in observations] == [good]
        assert [n["type"] for n in adapter.notices][0] == "page_unreachable"

    def test_a_dead_task_page_is_named_as_unread(self) -> None:
        """#40: a configured Task page is one of the source's routes, so the
        source was read in part, and the run report says which page."""
        live = load("iea-05-invalid-doi")
        dead_url, live_url = self.fixture["page_url"], live["page_url"]
        good = live["expected_resolved"][0]
        adapter = adapter_for(
            PageServer({dead_url: 404, live_url: html(live)}),
            Resolver(crossref={good: {"message": {"DOI": good}}}),
            task_pages=[
                {"iea_task": self.fixture["iea_task"], "url": dead_url},
                {"iea_task": live["iea_task"], "url": live_url},
            ],
        )
        assembled(adapter)
        assert adapter.unread == [f"{dead_url}: HTTP 404"]

    def test_a_dead_followed_link_is_link_rot_not_a_page_unread(self) -> None:
        """A link a Task page points at is content, not one of the source's
        routes: it stays a ``page_unreachable`` notice."""
        adapter = adapter_for(PageServer({}))
        assert adapter._read("https://iea-wind.org/task43/gone/", "task-43", trusted=False) is None
        assert adapter.unread == []
        assert [n["type"] for n in adapter.notices] == ["page_unreachable"]

    def test_only_a_total_failure_declares_the_source_unreachable(self) -> None:
        adapter = adapter_for(
            PageServer({}),
            task_pages=[
                {"iea_task": "task-65", "url": "https://iea-wind.org/task11-retired/"},
                {"iea_task": "task-43", "url": "https://iea-wind.org/task43/"},
            ],
        )
        with pytest.raises(SourceUnreachable) as caught:
            assembled(adapter)
        assert "none of the 2 configured" in str(caught.value)

    def test_existing_records_are_untouched_by_a_dead_page(
        self, repo: Path, events_dir: Path
    ) -> None:
        records = repo / "data" / "records"
        (records / "doi-10-5194-wes-9-883-2024.json").write_text("{}", encoding="utf-8")
        before = (records / "doi-10-5194-wes-9-883-2024.json").read_bytes()

        adapter = adapter_for(
            PageServer({}),
            task_pages=[{"iea_task": "task-65", "url": self.fixture["page_url"]}],
        )
        result = run_adapter(adapter, max_records=5, events_dir=events_dir)

        assert result.reachable is False and result.changed == 0
        assert list(events_dir.glob("*.jsonl")) == []
        assert (records / "doi-10-5194-wes-9-883-2024.json").read_bytes() == before

    def test_no_task_pages_configured_is_also_unreachable(self) -> None:
        adapter = adapter_for(PageServer({}), task_pages=[])
        with pytest.raises(SourceUnreachable):
            assembled(adapter)


# ---------------------------------------------------------------------------
# iea-18 — a Task's publication table, reconciled in the run report (#41)
# ---------------------------------------------------------------------------


class TestIea18TheTaskTableIsReconciled:
    fixture = load("iea-18-task-table-coverage")
    LIDAR, KNOWLEDGE = "10.5072/iea-18.101", "10.5072/iea-18.1000"

    def adapter(self, **options) -> IeaWindAdapter:
        url = self.fixture["page_url"]
        resolver = Resolver(crossref={
            self.LIDAR: {"message": {"DOI": self.LIDAR, "title": ["Lidar Data Standard Gap Analysis"]}},
            self.KNOWLEDGE: {"message": {"DOI": self.KNOWLEDGE,
                                         "title": ["Knowledge Engineering for Wind Energy"]}},
        })
        return adapter_for(
            PageServer({url: html(self.fixture), **options.pop("pages", {})}),
            resolver,
            task_pages=[{"iea_task": self.fixture["iea_task"], "url": url}, *options.pop("more", [])],
        )

    def test_the_adapter_keeps_the_table_it_swept(self) -> None:
        adapter = self.adapter()
        assembled(adapter)
        assert adapter.tables == [{
            "url": self.fixture["page_url"],
            "iea_task": self.fixture["expected_iea_task"],
            "rows": self.fixture["expected_rows"],
        }]

    def test_a_page_without_a_citation_table_adds_none(self) -> None:
        prose = load("iea-14-doi-markdown-link")
        adapter = self.adapter(
            pages={prose["page_url"]: html(prose)},
            more=[{"iea_task": prose["iea_task"], "url": prose["page_url"]}],
        )
        assembled(adapter)
        assert [table["url"] for table in adapter.tables] == [self.fixture["page_url"]]

    def test_the_run_report_lists_the_tables_coverage(self, repo: Path, monkeypatch) -> None:
        """End to end: the run reads the table, writes what it may, and says what it holds.

        Through the stages (ADR-0044), with the registries asked directly in
        place of the describe stage's files."""
        from harvest import config
        from harvest.pipeline import Deadline, WorkDir
        from harvest.registry import LiveRegistry
        from harvest.runreport import read_run_report
        from harvest.stages import fetch_source, infer_source, record_stage

        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        events = config.events_dir(repo)
        work = WorkDir.default(repo)
        adapter = self.adapter()
        fetch_source(adapter, work, Deadline(None), 1, events)
        inferred = infer_source(adapter, work, LiveRegistry(adapter.registry_client()), events,
                                set(), max_records=1)
        work.write_report("infer", {"sources": {"ieawind": inferred.as_dict()},
                                    "notices": inferred.notices, "tables": inferred.tables,
                                    "dropped_dois": inferred.dropped_dois})
        assert record_stage(work, root=repo).ok

        report = read_run_report(root=repo)
        [table] = report["task_tables"]
        assert (table["url"], table["iea_task"]) == (self.fixture["page_url"], ["task-43"])
        assert (table["rows"], table["rows_with_doi"], table["rows_with_doi_held"], table["held"]) == (
            10, 8, 1, 1
        )
        causes = {row["doi"]: row["cause"] for row in table["missing"]}
        assert causes[self.KNOWLEDGE] == (
            "deferred: over this run's cap on writes, so the next run writes it"
        )
        assert causes["10.5072/iea-18.501"] == "dropped this run: did-not-resolve"
        assert [row.get("doi") for row in table["unmatched"]] == [self.LIDAR, None, None]
        assert [n["type"] for n in report["notices"]].count("task_table_rows_not_held") == 1


# ---------------------------------------------------------------------------
# The adapter contract
# ---------------------------------------------------------------------------


class TestTheContract:
    def test_it_is_registered_as_a_tier_three_source(self) -> None:
        from harvest.adapters.base import get_adapter

        assert get_adapter("ieawind") is IeaWindAdapter
        assert IeaWindAdapter.source_name == "ieawind"
        assert IeaWindAdapter.tier == 3
        assert "content hash" in IeaWindAdapter.source_key_semantics

    def test_every_doi_on_the_page_is_yielded(self) -> None:
        """No cap on reads (x-26, iea-16): all thirty, not the first five."""
        fixture = load("iea-01-canonical")
        url = fixture["page_url"]
        page_html = (FIXTURES / "raw" / "iea-01-canonical.html").read_text(encoding="utf-8")
        dois = extract_dois(main_text(page_html))
        assert len(dois) == 30, "the real page cites thirty"
        adapter = adapter_for(
            PageServer({url: page_html}),
            Resolver(datacite={doi: {"data": {"attributes": {}}} for doi in dois}),
            task_pages=[{"iea_task": "task-43", "url": url}],
        )
        assert [o.source_id for o in assembled(adapter)] == dois

    def test_map_is_pure(self) -> None:
        """No network, no clock, no filesystem: the same input, twice, identically."""
        fixture = load("iea-01-canonical")
        payload = json.loads((FIXTURES / fixture["raw"]).read_text(encoding="utf-8"))
        raw = RawObservation(
            source_system="ieawind",
            source_id=fixture["source_id"],
            source_key=fixture["source_key"],
            fetched_at="2026-08-31T00:00:00Z",
            payload=payload,
        )
        first = IeaWindAdapter().map(raw)
        second = IeaWindAdapter().map(raw)
        assert first.model_dump(mode="json") == second.model_dump(mode="json")
        assert first.fetched_at == "2026-08-31T00:00:00Z", "'now' is raw.fetched_at"

    def test_unchanged_content_writes_no_event(self, events_dir: Path) -> None:
        fixture = load("iea-05-invalid-doi")
        url = fixture["page_url"]
        good = fixture["expected_resolved"][0]

        def once() -> None:
            adapter = adapter_for(
                PageServer({url: html(fixture)}),
                Resolver(crossref={good: {"message": {"DOI": good, "title": ["ok"]}}}),
                task_pages=[{"iea_task": fixture["iea_task"], "url": url}],
            )
            return run_adapter(adapter, max_records=5, events_dir=events_dir)

        first = once()
        assert first.changed == 1 and first.skipped_unchanged == 0
        second = once()
        assert second.changed == 0 and second.skipped_unchanged == 1, (
            "ADR-0026: an unchanged content hash writes NOTHING"
        )
        assert len(read_events(good, events_dir)) == 1

    def test_close_releases_only_clients_it_opened(self) -> None:
        server, resolver = PageServer({}), Resolver()
        adapter = adapter_for(server, resolver)
        adapter.close()
        assert server.closed is False and resolver.closed is False, (
            "an injected client belongs to the caller"
        )


# ---------------------------------------------------------------------------
# #53 — a Task table row's title, only when it names the work the DOI is
# ---------------------------------------------------------------------------


class TestTheTableRow:
    """iea-01's table gives each DOI a title and a year; iea-18's gives some a
    DOI belonging to another work, whose title is not this record's."""

    URL = "https://iea-wind.org/task43/t43-publications/"
    DOI = "10.5194/wes-9-883-2024"

    def harvest(self, registered: str) -> RawObservation:
        page = (FIXTURES / "raw" / "iea-01-canonical.html").read_text(encoding="utf-8")
        resolver = Resolver(crossref={self.DOI: {"message": {"DOI": self.DOI, "title": [registered]}}})
        adapter = adapter_for(PageServer({self.URL: page}), resolver,
                              task_pages=[{"iea_task": "task-43", "url": self.URL}])
        (raw,) = assembled(adapter)
        return raw

    def test_the_row_beside_the_doi_gives_the_title_and_year(self) -> None:
        raw = self.harvest("Knowledge engineering for wind energy")
        assert raw.payload["row"] == {
            "url": self.URL, "title": "Knowledge Engineering for Wind Energy", "year": "2024",
        }
        source = IeaWindAdapter().map(raw).source
        assert (source.title, source.published_date) == (
            "Knowledge Engineering for Wind Energy", "2024"
        )

    def test_a_row_naming_another_work_gives_nothing(self) -> None:
        """The row's DOI resolves to a work with another title: not this record's title."""
        raw = self.harvest("Wake steering field campaign at a commercial wind farm")
        assert "row" not in raw.payload
        source = IeaWindAdapter().map(raw).source
        assert source.title is None and source.published_date is None
        assert source.iea_task == ["task-43"], "the page's Task still counts"

    def test_the_page_is_the_lowest_precedence(self) -> None:
        precedence = {name: entry["precedence"] for name, entry in config.load_sources().items()}
        assert precedence["ieawind"] == max(precedence.values())

    def test_the_private_mappers_are_gone(self) -> None:
        import harvest.adapters.ieawind as module

        assert not hasattr(module, "map_datacite") and not hasattr(module, "map_crossref")
