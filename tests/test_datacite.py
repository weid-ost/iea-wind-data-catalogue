"""Track B — the DataCite adapter.

Everything here runs offline. ``map()`` is pure by contract, and ``harvest()``
is exercised against a fake client that replays the captured payloads, so the
suite never touches api.datacite.org.

The fixture inventory these tests enforce is ``data/fixtures/fixtures-catalogue.md``
rows ``dc-01`` .. ``dc-09``; ``dc-08`` is a reconciliation case (fuzzy merge
across two registrations of one work) rather than a mapping one and belongs to
the reconciler track.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest

from harvest import config
from harvest import http as harvest_http
from harvest.adapters.base import (
    SourceConfig,
    SourceUnreachable,
    get_adapter,
    run_adapter,
)
from harvest.adapters.base import stamp
from harvest.adapters.datacite import MAPPING_VERSION, REQUIRED_STATE, DataCiteAdapter
from harvest.cli import main
from harvest.events import read_events
from harvest.http import FetchResult
from harvest.identity import slug_for_identity
from harvest.materialize import materialize_all
from harvest.models import RawObservation
from harvest.runreport import read_run_report

FIXTURES = config.fixtures_dir() / "datacite"


# ---------------------------------------------------------------------------
# Fixture plumbing
# ---------------------------------------------------------------------------


def load_fixtures() -> list[dict]:
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(FIXTURES.glob("*.json"))
    ]


def raw_payload(fixture: dict) -> dict:
    return json.loads((FIXTURES / fixture["raw"]).read_text(encoding="utf-8"))


def observation(fixture: dict) -> RawObservation:
    payload = raw_payload(fixture)
    return RawObservation(
        source_system="datacite",
        source_id=payload["attributes"]["doi"],
        source_key=fixture["source_key"],
        url=payload["attributes"].get("url"),
        fetched_at="2026-08-31T00:00:00Z",
        payload=payload,
    )


ALL = load_fixtures()
IDS = [fixture["fixture_id"] for fixture in ALL]

#: dc-06's DOI is a Zenodo version of CONCEPT, whose own record is dc-10's payload.
CONCEPT, VERSION = "10.5281/zenodo.4033072", "10.5281/zenodo.4033073"


def concept_record() -> dict:
    return json.loads((FIXTURES / "raw" / "dc-10-version-listed-alone.json").read_text("utf-8"))
#: The findable fixtures that are not a Zenodo version DOI. A version listed
#: alone is described by its concept's own record, fetched by DOI (#52, dc-10),
#: so the tests of paging and of 304s list these.
VERSIONS = {"dc-02-multi-title", "dc-06-related-identifiers"}
WORKS = [f for f in ALL if f.get("findable") and f["fixture_id"] not in VERSIONS
         and f.get("fixture_kind") != "harvest"]


def fixture_by_id(fixture_id: str) -> dict:
    return next(f for f in ALL if f["fixture_id"] == fixture_id)


class FakeClient:
    """Replays a canned listing document. Records every URL it was asked for."""

    def __init__(self, responses: list[FetchResult]) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []
        #: Whether each request was allowed to be conditional (#29).
        self.conditional: list[bool] = []
        self.headers: list[dict] = []
        #: ``{doi: item}`` served at ``/dois/<doi>``, and 404 for any other DOI
        #: (#52, dc-10). ``None``: a DOI request is answered like a listing.
        self.records: dict[str, dict] | None = None

    def get(self, url: str, conditional: bool = True, headers: dict | None = None,
            **_: object) -> FetchResult:
        self.urls.append(url)
        self.conditional.append(conditional)
        self.headers.append(dict(headers or {}))
        if self.records is not None and "/dois/" in url:
            item = self.records.get(url.split("/dois/", 1)[1])
            if item is None:
                return FetchResult(url=url, status_code=404, changed=False)
            return FetchResult(url=url, status_code=200, changed=True,
                               text=json.dumps({"data": item}))
        if not self.responses:
            return FetchResult(url=url, status_code=200, changed=True, text='{"data": []}')
        result = self.responses.pop(0)
        return FetchResult(
            url=url,
            status_code=result.status_code,
            changed=result.changed,
            text=result.text,
            headers=result.headers,
            error=result.error,
            memo=result.memo,
        )


def listing(*fixture_ids: str) -> FetchResult:
    data = [raw_payload(fixture_by_id(fid)) for fid in fixture_ids]
    return FetchResult(
        url="fake", status_code=200, changed=True,
        text=json.dumps({"data": data, "meta": {"total": len(data)}}),
    )


def adapter_with(responses: list[FetchResult], **options: object) -> DataCiteAdapter:
    settings = {
        "api": "https://api.datacite.org/dois",
        "state": REQUIRED_STATE,
        "page_size": 25,
        "queries": ['"IEA Wind Task"'],
        **options,
    }
    return DataCiteAdapter(
        config=SourceConfig.from_mapping("datacite", {**settings}),
        client=FakeClient(responses),
    )


# ---------------------------------------------------------------------------
# The fixture contract
# ---------------------------------------------------------------------------


def test_every_catalogued_fixture_exists() -> None:
    """fixtures-catalogue.md rows dc-01..dc-09, minus the reconciliation one."""
    expected = {
        "dc-01-canonical",
        "dc-02-multi-title",
        "dc-03-type-mismatch",
        "dc-04-non-findable",
        "dc-05-case-variant",
        "dc-06-related-identifiers",
        "dc-07-publisher-object",
        "dc-09-nonstandard-rights",
        "dc-10-version-listed-alone",
        "dc-11-version-named-by-its-concept",
        "dc-12-concept-with-a-depositors-is-version-of",
    }
    assert expected <= set(IDS)


@pytest.mark.parametrize("fixture", ALL, ids=IDS)
class TestMapMatchesTheFixture:
    def test_identity_key(self, fixture: dict) -> None:
        mapped = DataCiteAdapter().map(observation(fixture))
        assert mapped.identity_key == fixture["identity_key"]

    def test_source_namespace(self, fixture: dict) -> None:
        mapped = DataCiteAdapter().map(observation(fixture))
        assert mapped.source.model_dump(mode="json", exclude_none=True) == fixture["source"]

    def test_provenance(self, fixture: dict) -> None:
        mapped = DataCiteAdapter().map(observation(fixture))
        actual = {
            key: value.model_dump(mode="json", exclude_none=True)
            for key, value in mapped.provenance.items()
        }
        assert actual == fixture["provenance"]

    def test_source_key_is_attributes_updated(self, fixture: dict) -> None:
        payload = raw_payload(fixture)
        assert DataCiteAdapter.source_key_for(payload) == fixture["source_key"]
        assert payload["attributes"]["updated"].startswith(fixture["source_key"][:19])

    def test_slug(self, fixture: dict) -> None:
        assert slug_for_identity(fixture["identity_key"]) == fixture["expected_slug"]

    def test_findable_flag_agrees_with_the_payload(self, fixture: dict) -> None:
        assert DataCiteAdapter.is_findable(raw_payload(fixture)) is fixture["findable"]

    def test_map_is_deterministic(self, fixture: dict) -> None:
        first = DataCiteAdapter().map(observation(fixture))
        second = DataCiteAdapter().map(observation(fixture))
        assert first.model_dump(mode="json") == second.model_dump(mode="json")

    def test_map_does_not_mutate_the_payload(self, fixture: dict) -> None:
        payload = raw_payload(fixture)
        before = copy.deepcopy(payload)
        DataCiteAdapter().map(
            RawObservation(
                source_system="datacite",
                source_id=payload["attributes"]["doi"],
                source_key=fixture["source_key"],
                payload=payload,
            )
        )
        assert payload == before

    def test_licence_is_in_the_register(self, fixture: dict) -> None:
        from harvest.licenses import is_known_license

        mapped = DataCiteAdapter().map(observation(fixture))
        assert is_known_license(mapped.source.license_id)

    def test_resource_kind_is_a_known_kind(self, fixture: dict) -> None:
        from harvest.models import RESOURCE_KINDS

        mapped = DataCiteAdapter().map(observation(fixture))
        assert mapped.source.resource_kind in RESOURCE_KINDS

    def test_no_iea_task_is_asserted_from_free_text(self, fixture: dict) -> None:
        """Candidates only — a group outside groups.yaml would fail the gate."""
        mapped = DataCiteAdapter().map(observation(fixture))
        assert mapped.source.iea_task == []


# ---------------------------------------------------------------------------
# dc-02 — title selection
# ---------------------------------------------------------------------------


class TestTitles:
    def test_primary_title_is_the_untyped_one(self) -> None:
        fixture = fixture_by_id("dc-02-multi-title")
        payload = raw_payload(fixture)
        titles = payload["attributes"]["titles"]
        assert len(titles) > 1 and any(t.get("titleType") for t in titles)

        mapped = DataCiteAdapter().map(observation(fixture))
        assert mapped.source.title == titles[0]["title"]
        assert mapped.source.extra["alternate_titles"] == [
            {"title": titles[1]["title"], "title_type": "AlternativeTitle"}
        ]

    def test_translated_title_is_never_the_primary_title(self) -> None:
        """No live IEA-Wind DOI carries one (verified 2026-08-31), so assert it here."""
        payload = {
            "id": "10.5072/example-translated-1",
            "attributes": {
                "doi": "10.5072/example-translated-1",
                "state": "findable",
                "updated": "2026-01-02T03:04:05Z",
                "titles": [
                    {"title": "Wind lidar measurement campaign, Østerild"},
                    {"titleType": "TranslatedTitle", "title": "Vindlidarmålekampagne, Østerild",
                     "lang": "da"},
                    {"titleType": "Subtitle", "title": "Phase II"},
                ],
                "types": {"resourceTypeGeneral": "Dataset"},
            },
        }
        mapped = DataCiteAdapter().map(
            RawObservation(source_system="datacite", source_id=payload["attributes"]["doi"],
                           source_key="2026-01-02T03:04:05Z", payload=payload)
        )
        assert mapped.source.title == "Wind lidar measurement campaign, Østerild"
        assert mapped.source.extra["alternate_titles"] == [
            {"title": "Vindlidarmålekampagne, Østerild", "title_type": "TranslatedTitle",
             "lang": "da"},
            {"title": "Phase II", "title_type": "Subtitle"},
        ]

    def test_a_wholly_typed_title_list_still_yields_a_title(self) -> None:
        payload = {
            "id": "10.5072/example-typed-only",
            "attributes": {
                "doi": "10.5072/example-typed-only",
                "state": "findable",
                "updated": "2026-01-02T03:04:05Z",
                "titles": [{"titleType": "AlternativeTitle", "title": "Only an alternate"}],
            },
        }
        mapped = DataCiteAdapter().map(
            RawObservation(source_system="datacite", source_id=payload["attributes"]["doi"],
                           source_key="x", payload=payload)
        )
        assert mapped.source.title == "Only an alternate"
        assert "alternate_titles" not in mapped.source.extra


# ---------------------------------------------------------------------------
# dc-03 — resource kind
# ---------------------------------------------------------------------------


class TestResourceKind:
    def test_other_is_left_for_classification_with_the_source_type_retained(self) -> None:
        fixture = fixture_by_id("dc-03-type-mismatch")
        payload = raw_payload(fixture)
        assert payload["attributes"]["types"]["resourceTypeGeneral"] == "Other"

        mapped = DataCiteAdapter().map(observation(fixture))
        assert mapped.source.resource_kind == "other"
        # dc-03: the source type is retained verbatim so a classifier can use it.
        assert mapped.source.extra["datacite_types"] == payload["attributes"]["types"]
        # Tier 1 is deterministic; nothing here was inferred by a model.
        assert mapped.provenance["resource_kind"].extraction_method in ("api", "pattern")

    @pytest.mark.parametrize(
        "types,expected,method",
        [
            ({"resourceTypeGeneral": "Dataset"}, "dataset", "api"),
            ({"resourceTypeGeneral": "Software"}, "software", "api"),
            ({"resourceTypeGeneral": "Report"}, "report", "api"),
            ({"resourceTypeGeneral": "JournalArticle"}, "publication", "api"),
            ({"resourceTypeGeneral": "Text"}, "publication", "api"),
            ({"resourceTypeGeneral": "Model"}, "model", "api"),
            ({"resourceTypeGeneral": "Collection"}, "other", "api"),
            ({"resourceTypeGeneral": "Other", "resourceType": "poster"}, "publication", "pattern"),
            ({"resourceTypeGeneral": "Other", "resourceType": "conferenceObject"},
             "publication", "pattern"),
            ({"resourceTypeGeneral": "Other", "resourceType": "Dataset"}, "dataset", "pattern"),
            ({"resourceTypeGeneral": "Other", "schemaOrg": "SoftwareSourceCode"},
             "software", "pattern"),
            ({"resourceTypeGeneral": "Other"}, "other", "api"),
            ({}, "other", "api"),
        ],
    )
    def test_deterministic_mapping(self, types: dict, expected: str, method: str) -> None:
        kind, extraction = DataCiteAdapter._resource_kind({"types": types})
        assert (kind, extraction) == (expected, method)


# ---------------------------------------------------------------------------
# dc-04 — only findable DOIs
# ---------------------------------------------------------------------------


class TestFindableOnly:
    def test_the_fixture_is_not_findable(self) -> None:
        fixture = fixture_by_id("dc-04-non-findable")
        assert fixture["expect_skipped"] is True
        assert DataCiteAdapter.is_findable(raw_payload(fixture)) is False

    def test_harvest_skips_it_and_logs(self, caplog: pytest.LogCaptureFixture) -> None:
        adapter = adapter_with([listing("dc-01-canonical", "dc-04-non-findable")])
        with caplog.at_level(logging.WARNING, logger="harvest.adapters.datacite"):
            observations = list(adapter.harvest())
        assert [o.source_id for o in observations] == ["10.5281/zenodo.20218022"]
        assert any("registered" in record.getMessage() for record in caplog.records)

    @pytest.mark.parametrize("state", ["registered", "draft", "", None])
    def test_no_state_but_findable_is_ever_yielded(self, state: object) -> None:
        payload = copy.deepcopy(raw_payload(fixture_by_id("dc-01-canonical")))
        payload["attributes"]["state"] = state
        response = FetchResult(url="fake", status_code=200, changed=True,
                               text=json.dumps({"data": [payload]}))
        assert list(adapter_with([response]).harvest()) == []


# ---------------------------------------------------------------------------
# dc-05 — DOI case normalisation
# ---------------------------------------------------------------------------


class TestDoiCaseNormalisation:
    def test_the_shouted_doi_is_the_same_record(self) -> None:
        shouted = fixture_by_id("dc-05-case-variant")
        canonical = fixture_by_id("dc-01-canonical")
        assert raw_payload(shouted)["attributes"]["doi"] == "10.5281/ZENODO.20218022"

        a = DataCiteAdapter().map(observation(shouted))
        b = DataCiteAdapter().map(observation(canonical))
        assert a.identity_key == b.identity_key
        assert a.source_id == b.source_id
        assert a.source.doi == b.source.doi
        assert slug_for_identity(a.identity_key) == slug_for_identity(b.identity_key)

    def test_the_millisecond_spelling_is_the_same_source_key(self) -> None:
        """The /dois listing and /dois/{doi} spell one instant two ways."""
        shouted = raw_payload(fixture_by_id("dc-05-case-variant"))
        canonical = raw_payload(fixture_by_id("dc-01-canonical"))
        assert shouted["attributes"]["updated"] != canonical["attributes"]["updated"]
        assert (DataCiteAdapter.source_key_for(shouted)
                == DataCiteAdapter.source_key_for(canonical))

    def test_related_doi_targets_are_normalised_too(self) -> None:
        mapped = DataCiteAdapter().map(observation(fixture_by_id("dc-05-case-variant")))
        assert mapped.source.related_identifiers == [
            {"identifier": "10.5281/zenodo.20218023", "identifier_type": "DOI",
             "relation": "HasVersion"}
        ]

    def test_harvest_dedupes_case_variants_within_a_run(self) -> None:
        adapter = adapter_with(
            [listing("dc-01-canonical", "dc-05-case-variant", "dc-09-nonstandard-rights")]
        )
        observations = list(adapter.harvest())
        assert [o.source_id for o in observations] == [
            "10.5281/zenodo.20218022",
            "10.2314/kxp:1790028361",
        ]

    def test_a_case_variant_writes_no_second_event(self, tmp_path: Path) -> None:
        events = tmp_path / "data" / "events"
        for fixture_id in ("dc-01-canonical", "dc-05-case-variant"):
            adapter = adapter_with([listing(fixture_id)])
            run_adapter(adapter, max_records=5, events_dir=events)
        identity = fixture_by_id("dc-01-canonical")["identity_key"]
        assert len(read_events(identity, events)) == 1
        assert len(list(events.glob("*.jsonl"))) == 1


# ---------------------------------------------------------------------------
# dc-06 — related identifiers are links, not records
# ---------------------------------------------------------------------------


class TestRelatedIdentifiers:
    def test_relations_are_mapped_not_followed(self) -> None:
        fixture = fixture_by_id("dc-06-related-identifiers")
        mapped = DataCiteAdapter().map(observation(fixture))
        relations = {item["relation"] for item in mapped.source.related_identifiers}
        assert {"Cites", "IsVersionOf", "IsPartOf"} <= relations
        assert all("identifier" in item for item in mapped.source.related_identifiers)

    def test_harvest_creates_no_record_for_any_target(self) -> None:
        """The concept this version is keyed on is its identity, not a target (#52)."""
        fixture = fixture_by_id("dc-06-related-identifiers")
        adapter = adapter_with([listing("dc-06-related-identifiers")])
        adapter.client.records = {CONCEPT: concept_record()}
        observations = list(adapter.harvest())
        assert [o.source_id for o in observations] == [fixture["identity_key"]] == [CONCEPT]

        targets = {
            item["relatedIdentifier"].lower()
            for item in raw_payload(fixture)["attributes"]["relatedIdentifiers"]
        } - {CONCEPT}
        asked = {url.split("/dois/", 1)[1] for url in adapter.client.urls if "/dois/" in url}
        assert asked == {CONCEPT}
        assert targets and not targets & {o.source_id for o in observations}

    def test_is_supplement_to_is_carried(self) -> None:
        mapped = DataCiteAdapter().map(observation(fixture_by_id("dc-02-multi-title")))
        assert {
            "identifier": "10.1016/j.rser.2025.115418",
            "identifier_type": "DOI",
            "relation": "IsSupplementTo",
        } in mapped.source.related_identifiers


# ---------------------------------------------------------------------------
# dc-10 (#52) — one record per artifact, whichever of its DOIs a query lists
# ---------------------------------------------------------------------------


#: Four consecutive weeks: every DOI is due a refresh in exactly one of them (#53).
WEEKS = [date(2026, 12, 14) + timedelta(weeks=n) for n in range(4)]


def not_due(doi: str) -> date:
    """A day in a week ``doi`` is not due a refresh, so a test sees only the listing."""
    from harvest.describe import due

    return next(day for day in WEEKS if not due(doi, 4, day))


class TestOneRecordPerArtifact:
    """A Zenodo concept and its versions are one record. The queries list them as
    separate DOIs; the adapter yields the record once, described by its own
    DataCite record and carrying every route any of its DOIs was listed by."""

    def adapter(self, responses: list[FetchResult], records: dict | None = None,
                **options: object) -> DataCiteAdapter:
        adapter = adapter_with(responses, **options)
        adapter.client.records = {CONCEPT: concept_record()} if records is None else records
        return adapter

    def test_a_version_listed_alone_is_described_by_its_concepts_own_record(self) -> None:
        adapter = self.adapter([listing("dc-06-related-identifiers")])
        (raw,) = list(adapter.harvest())
        assert (raw.source_id, raw.payload) == (CONCEPT, concept_record())
        assert raw.discovered_via == ['query:"IEA Wind Task"']
        assert adapter.client.urls[-1] == f"https://api.datacite.org/dois/{CONCEPT}"

        mapped = DataCiteAdapter().map(raw)
        assert (mapped.identity_key, mapped.source.doi) == (CONCEPT, CONCEPT)
        assert mapped.source.alias_dois == [VERSION]

    def test_a_concept_listed_with_its_version_is_yielded_once_with_both_routes(self) -> None:
        concept_page = FetchResult(url="fake", status_code=200, changed=True,
                                   text=json.dumps({"data": [concept_record()]}))
        adapter = self.adapter([listing("dc-06-related-identifiers"), concept_page], records={},
                               queries=["first", "second"])
        (raw,) = list(adapter.harvest())
        assert (raw.source_id, raw.payload) == (CONCEPT, concept_record())
        assert raw.discovered_via == ["query:first", "query:second"]
        assert not any("/dois/" in url for url in adapter.client.urls)

    def test_a_record_held_by_every_route_is_not_fetched_again(self, tmp_path: Path) -> None:
        events = tmp_path / "events"
        run_adapter(self.adapter([listing("dc-06-related-identifiers")]), max_records=5,
                    events_dir=events)
        adapter = self.adapter([listing("dc-06-related-identifiers")])
        adapter.events_dir = events
        adapter.today = not_due(CONCEPT)
        assert list(adapter.harvest()) == []
        assert not any("/dois/" in url for url in adapter.client.urls)

    def test_it_is_described_again_in_the_week_it_is_due(self, tmp_path: Path) -> None:
        """#53: a record only its versions list is refreshed on the rotation, not never."""
        from harvest.describe import DESCRIBE_ROUTE, due

        events = tmp_path / "events"
        run_adapter(self.adapter([listing("dc-06-related-identifiers")]), max_records=5,
                    events_dir=events)
        from harvest.describe import describe_stage
        from harvest.models import RawObservation
        from harvest.pipeline import Settings, WorkDir

        adapter = self.adapter([listing("dc-06-related-identifiers")])
        work = WorkDir(tmp_path / "work")
        describe_stage(work, settings=Settings(), events_dir=events, adapters={"datacite": adapter},
                       today=next(day for day in WEEKS if due(CONCEPT, 4, day)))
        raw = RawObservation.model_validate(work.described_entry("datacite", CONCEPT)["raw"])
        assert (raw.source_id, raw.discovered_via) == (CONCEPT, [DESCRIBE_ROUTE])

    def test_a_new_route_to_a_version_reaches_its_record(self, tmp_path: Path) -> None:
        """x-30, through a version: the route is evidence the scope rule reads."""
        from harvest.events import recorded_routes

        events = tmp_path / "events"
        for query in ("first", "second"):
            result = run_adapter(
                self.adapter([listing("dc-06-related-identifiers")], queries=[query]),
                max_records=5, events_dir=events,
            )
            assert result.changed == 1
        assert recorded_routes(CONCEPT, "datacite", events) == {"query:first", "query:second"}
        assert [path.stem for path in events.glob("*.jsonl")] == ["doi-10-5281-zenodo-4033072"]

    def test_one_artifact_listed_twice_writes_one_event_and_then_none(self, tmp_path: Path) -> None:
        """Two DOIs for one record in one run must not take turns as its DataCite block."""
        events = tmp_path / "events"

        def run():
            concept_page = FetchResult(url="fake", status_code=200, changed=True,
                                       text=json.dumps({"data": [concept_record()]}))
            return run_adapter(
                self.adapter([listing("dc-06-related-identifiers"), concept_page], records={},
                             queries=["first", "second"]),
                max_records=5, events_dir=events,
            )

        assert (run().changed, run().changed) == (1, 0)
        assert len(read_events(CONCEPT, events)) == 1

    def test_a_record_that_cannot_be_fetched_is_tried_again_next_run(self) -> None:
        adapter = self.adapter([tagged(listing("dc-06-related-identifiers"))], records={})
        assert list(adapter.harvest()) == []
        assert adapter.unread == [
            f"the DataCite record of {CONCEPT}, whose versions were listed: HTTP 404"
        ]
        assert adapter.fetch_state.kept == {}  # so the page is read in full next run


# ---------------------------------------------------------------------------
# dc-11 (#63) — another repository's versions, whichever record names them
# ---------------------------------------------------------------------------

#: 4TU.ResearchData's dataset and its .v1: the dataset's record states
#: ``IsVersionOf`` the .v1, the .v1's states no version relation (dc-11).
FOUR_TU = "10.4121/eb05e4b2-989c-4508-b912-8145fd40b5b1"
FOUR_TU_V1 = f"{FOUR_TU}.v1"


def four_tu() -> dict:
    return raw_payload(fixture_by_id("dc-11-version-named-by-its-concept"))


def four_tu_v1() -> dict:
    fixture = fixture_by_id("dc-11-version-named-by-its-concept")
    return json.loads((FIXTURES / fixture["version_raw"]).read_text(encoding="utf-8"))


def items_page(*items: dict) -> FetchResult:
    return FetchResult(url="fake", status_code=200, changed=True,
                       text=json.dumps({"data": list(items), "meta": {"total": len(items)}}))


def restated(item: dict, *relations: tuple[str, str]) -> dict:
    """``item`` stating only ``relations``: how DTU Data's and Mendeley Data's pairs
    differ from 4TU's, on a payload that is otherwise a real one."""
    changed = copy.deepcopy(item)
    changed["attributes"]["relatedIdentifiers"] = [
        {"relationType": relation, "relatedIdentifier": target, "relatedIdentifierType": "DOI"}
        for relation, target in relations
    ]
    return changed


class TestEveryRepositorysVersions:
    """#63: a version DOI is keyed on its concept wherever the registry says so,
    not only Zenodo's. The queries list both DOIs of 4TU.ResearchData's dataset;
    the adapter yields one record, the dataset, with the .v1 as its alias."""

    def test_the_concept_alone_is_keyed_on_itself_with_its_version_as_an_alias(self) -> None:
        mapped = DataCiteAdapter().map(observation(fixture_by_id(
            "dc-11-version-named-by-its-concept")))
        assert (mapped.identity_key, mapped.source.doi) == (FOUR_TU, FOUR_TU)
        assert mapped.source.alias_dois == [FOUR_TU_V1]

    @pytest.mark.parametrize("order", ["version-first", "concept-first"])
    def test_a_version_listed_with_its_concept_is_folded_into_it(self, order: str) -> None:
        items = [four_tu_v1(), four_tu()]
        adapter = adapter_with([items_page(*(items if order == "version-first" else items[::-1]))])
        (raw,) = list(adapter.harvest())
        assert (raw.source_id, raw.payload) == (FOUR_TU, four_tu())
        assert raw.folded == {FOUR_TU_V1: four_tu_v1()}
        mapped = DataCiteAdapter().map(raw)
        assert (mapped.identity_key, mapped.source.alias_dois) == (FOUR_TU, [FOUR_TU_V1])

    def test_two_queries_listing_one_each_give_one_record_with_both_routes(self) -> None:
        adapter = adapter_with([items_page(four_tu_v1()), items_page(four_tu())],
                               queries=["first", "second"])
        (raw,) = list(adapter.harvest())
        assert raw.source_id == FOUR_TU
        assert raw.discovered_via == ["query:first", "query:second"]

    def test_a_version_listed_alone_reads_the_concept_the_catalogue_holds(
        self, tmp_path: Path
    ) -> None:
        """The concept's page answered 304, or another query listed it last run."""
        events = tmp_path / "events"
        run_adapter(adapter_with([items_page(four_tu())]), max_records=5, events_dir=events)

        adapter = adapter_with([items_page(four_tu_v1())])
        adapter.events_dir = events
        adapter.client.records = {}
        assert list(adapter.harvest()) == [], "the concept is held, by this route"

        adapter = adapter_with([items_page(four_tu_v1())], queries=["another"])
        adapter.events_dir = events
        adapter.client.records = {FOUR_TU: four_tu()}
        (raw,) = list(adapter.harvest())
        assert (raw.source_id, raw.folded) == (FOUR_TU, {FOUR_TU_V1: four_tu_v1()})
        assert raw.discovered_via == ["query:another"]
        assert [path.stem for path in events.glob("*.jsonl")] == [slug_for_identity(FOUR_TU)]

    def test_a_silent_version_whose_concept_nothing_names_is_its_own_record(self) -> None:
        """The suffix alone is no statement: ``10.1016/j.renene.2025.123424`` has one."""
        (raw,) = list(adapter_with([items_page(four_tu_v1())]).harvest())
        assert raw.source_id == FOUR_TU_V1
        assert DataCiteAdapter().map(raw).identity_key == FOUR_TU_V1

    @pytest.mark.parametrize(
        "relation, suffix",
        [("IsIdenticalTo", ".v1"), ("IsVersionOf", ".1")],
        ids=["dtu-data", "mendeley-data"],
    )
    def test_a_version_naming_its_concept_is_its_alias_though_the_concept_names_none(
        self, relation: str, suffix: str
    ) -> None:
        """DTU Data's .v1 ``IsIdenticalTo`` its dataset, Mendeley Data's .1
        ``IsVersionOf`` it, and neither dataset names a version."""
        version = FOUR_TU + suffix
        concept_item = restated(four_tu())
        version_item = restated(four_tu_v1(), (relation, FOUR_TU))
        version_item["id"] = version_item["attributes"]["doi"] = version
        (raw,) = list(adapter_with([items_page(version_item, concept_item)]).harvest())
        assert raw.source_id == FOUR_TU
        mapped = DataCiteAdapter().map(raw)
        assert (mapped.identity_key, mapped.source.alias_dois) == (FOUR_TU, [version])

        # Listed alone, the version's own statement is enough, and the concept's
        # own record describes the record (dc-10).
        adapter = adapter_with([items_page(version_item)])
        adapter.client.records = {FOUR_TU: concept_item}
        (alone,) = list(adapter.harvest())
        assert (alone.source_id, alone.folded) == (FOUR_TU, {version: version_item})
        assert DataCiteAdapter().map(alone).source.alias_dois == [version]

    def test_a_version_to_version_relation_names_no_concept(self) -> None:
        version_item = restated(four_tu_v1(), ("IsNewVersionOf", FOUR_TU))
        (raw,) = list(adapter_with([items_page(version_item)]).harvest())
        assert DataCiteAdapter().map(raw).identity_key == FOUR_TU_V1


# ---------------------------------------------------------------------------
# dc-07 — publisher as string and as object
# ---------------------------------------------------------------------------


class TestPublisher:
    def test_object_publisher_yields_the_same_field_as_a_string_one(self) -> None:
        obj = raw_payload(fixture_by_id("dc-07-publisher-object"))
        string = raw_payload(fixture_by_id("dc-01-canonical"))
        assert isinstance(obj["attributes"]["publisher"], dict)
        assert isinstance(string["attributes"]["publisher"], str)

        mapped_obj = DataCiteAdapter().map(observation(fixture_by_id("dc-07-publisher-object")))
        mapped_str = DataCiteAdapter().map(observation(fixture_by_id("dc-01-canonical")))
        assert mapped_obj.source.publisher == mapped_str.source.publisher == "IEA Wind Task 49"

    def test_the_object_is_retained_verbatim(self) -> None:
        fixture = fixture_by_id("dc-07-publisher-object")
        mapped = DataCiteAdapter().map(observation(fixture))
        assert (mapped.source.extra["datacite_publisher"]
                == raw_payload(fixture)["attributes"]["publisher"])

    def test_a_string_publisher_records_no_object(self) -> None:
        mapped = DataCiteAdapter().map(observation(fixture_by_id("dc-01-canonical")))
        assert "datacite_publisher" not in mapped.source.extra


# ---------------------------------------------------------------------------
# dc-09 — unmappable rights
# ---------------------------------------------------------------------------


class TestRights:
    def test_unmappable_rights_are_flagged_not_dropped(self) -> None:
        from harvest.licenses import map_license

        mapped = DataCiteAdapter().map(observation(fixture_by_id("dc-09-nonstandard-rights")))
        assert mapped.source.license_raw == "Open Access"      # kept verbatim
        assert mapped.source.license_id == "notspecified"      # never guessed
        assert map_license(mapped.source.license_raw) == ("notspecified", False)

    def test_the_run_report_flags_it(self, tmp_path: Path) -> None:
        events = tmp_path / "data" / "events"
        records = tmp_path / "data" / "records"
        run_adapter(adapter_with([listing("dc-09-nonstandard-rights")]),
                    max_records=5, events_dir=events)
        outcome = materialize_all(events_directory=events, records_directory=records,
                                  validate=False)
        assert any("Open Access" in str(entry) for entry in outcome.unmapped_licenses)

    def test_an_absent_rights_list_is_notspecified_but_not_flagged(self) -> None:
        payload = copy.deepcopy(raw_payload(fixture_by_id("dc-01-canonical")))
        payload["attributes"]["rightsList"] = []
        mapped = DataCiteAdapter().map(
            RawObservation(source_system="datacite", source_id=payload["attributes"]["doi"],
                           source_key="k", payload=payload)
        )
        assert mapped.source.license_raw is None
        assert mapped.source.license_id == "notspecified"

    def test_licence_raw_and_id_come_from_one_rights_entry(self) -> None:
        """cc-by-nc-nd-4.0 (SPDX) wins over the eu-repo access statement beside it."""
        mapped = DataCiteAdapter().map(observation(fixture_by_id("dc-03-type-mismatch")))
        assert mapped.source.license_raw == "cc-by-nc-nd-4.0"
        assert mapped.source.license_id == "cc-nc-nd"

    def test_access_status_is_never_inferred_from_a_licence(self) -> None:
        mapped = DataCiteAdapter().map(observation(fixture_by_id("dc-01-canonical")))
        assert mapped.source.license_id == "cc-by"
        assert mapped.source.access_status is None

    def test_the_rights_list_is_kept_for_the_access_to_be_read_later(self) -> None:
        """#55: the adapter states no access; the record is materialised from
        the rights list it keeps verbatim (harvest.access), so a better reading
        of it reaches every record without a re-harvest (ADR-0040)."""
        fixture = fixture_by_id("dc-03-type-mismatch")
        mapped = DataCiteAdapter().map(observation(fixture))
        assert mapped.source.access_status is None
        assert "access_status" not in mapped.provenance
        assert mapped.source.extra["rights_list"] == raw_payload(fixture)["attributes"]["rightsList"]


# ---------------------------------------------------------------------------
# harvest(): the cap, degradation, change detection
# ---------------------------------------------------------------------------


class TestHarvest:
    def test_every_findable_doi_on_the_page_is_yielded(self) -> None:
        """No cap on reads (x-26): a page's every DOI reaches change detection."""
        ids = [f["fixture_id"] for f in WORKS]
        adapter = adapter_with([listing(*ids)], queries=['"IEA Wind Task"'])
        yielded = [raw.source_id for raw in adapter.harvest()]
        # dc-05 is dc-01's DOI in another case, so one page holds one work fewer.
        assert len(ids) == 8
        assert len(yielded) == len(set(yielded)) == 7

    def test_the_source_key_is_attributes_updated(self) -> None:
        adapter = adapter_with([listing("dc-01-canonical")])
        observed = list(adapter.harvest())[0]
        payload = raw_payload(fixture_by_id("dc-01-canonical"))
        assert observed.source_key == DataCiteAdapter.source_key_for(payload)
        assert observed.payload == payload      # verbatim

    def test_only_configured_queries_are_requested(self) -> None:
        adapter = adapter_with(
            [listing("dc-01-canonical"), listing("dc-09-nonstandard-rights")],
            queries=['"IEA Wind Task"', 'subjects.subject:"IEA Wind Task"'],
        )
        list(adapter.harvest())
        assert len(adapter.client.urls) == 2
        assert all(url.startswith("https://api.datacite.org/dois?") for url in adapter.client.urls)
        assert "sort=name" in adapter.client.urls[0]

    def test_a_transport_failure_disables_the_source_without_crashing(self) -> None:
        broken = FetchResult(url="fake", status_code=None, changed=False,
                             error="connection reset")
        adapter = adapter_with([broken])
        with pytest.raises(SourceUnreachable):
            list(adapter.harvest())

        result = run_adapter(adapter_with([broken]), max_records=5)
        assert result.reachable is False
        assert result.errors and "connection reset" in result.errors[0]

    def test_one_failed_query_does_not_lose_the_other(self) -> None:
        broken = FetchResult(url="fake", status_code=500, changed=False)
        adapter = adapter_with(
            [broken, listing("dc-01-canonical")],
            queries=['"IEA Wind Task"', '"IEA Wind TCP"'],
        )
        assert len(list(adapter.harvest())) == 1

    def test_a_304_with_nothing_kept_for_the_page_is_read_again_in_full(self) -> None:
        """A 304 has no body: before #29 it read as an empty page, and a listing
        that stopped there lost every record after it."""
        not_modified = FetchResult(url="fake", status_code=304, changed=False)
        adapter = adapter_with([not_modified, listing("dc-01-canonical")])
        assert [raw.source_id for raw in adapter.harvest()] == ["10.5281/zenodo.20218022"]
        assert adapter.client.conditional == [True, False]

    def test_a_malformed_body_is_survived(self) -> None:
        garbage = FetchResult(url="fake", status_code=200, changed=True, text="<html>nope")
        adapter = adapter_with([garbage, listing("dc-01-canonical")],
                               queries=["a", "b"])
        assert len(list(adapter.harvest())) == 1

    def test_an_item_with_no_doi_is_skipped(self) -> None:
        payload = copy.deepcopy(raw_payload(fixture_by_id("dc-01-canonical")))
        payload["attributes"]["doi"] = ""
        payload["id"] = ""
        response = FetchResult(url="fake", status_code=200, changed=True,
                               text=json.dumps({"data": [payload]}))
        assert list(adapter_with([response]).harvest()) == []

    def test_no_queries_configured_yields_nothing_and_does_not_raise(self) -> None:
        adapter = adapter_with([], queries=[])
        assert list(adapter.harvest()) == []


# ---------------------------------------------------------------------------
# Change detection and the end-to-end pipeline (ADR-0026, ADR-0037)
# ---------------------------------------------------------------------------


class TestEndToEnd:
    #: dc-05 is dc-01 shouted, so these five ids are four identities. Five is
    #: also the prototype cap, so a longer list could not be harvested anyway.
    CAPPED = [
        "dc-01-canonical",
        "dc-07-publisher-object",
        "dc-03-type-mismatch",
        "dc-05-case-variant",
        "dc-09-nonstandard-rights",
    ]

    def _run(self, tmp_path: Path, fixture_ids: list[str]):
        events = tmp_path / "data" / "events"
        return run_adapter(adapter_with([listing(*fixture_ids)]), max_records=5, events_dir=events)

    def test_a_second_identical_run_writes_no_event(self, tmp_path: Path) -> None:
        first = self._run(tmp_path, self.CAPPED)
        assert first.changed == len(self.CAPPED) - 1     # dc-05 is dc-01 shouted

        before = sorted(
            (p.name, p.read_bytes()) for p in (tmp_path / "data" / "events").glob("*.jsonl")
        )
        second = self._run(tmp_path, self.CAPPED)
        after = sorted(
            (p.name, p.read_bytes()) for p in (tmp_path / "data" / "events").glob("*.jsonl")
        )
        assert second.changed == 0
        assert second.skipped_unchanged == first.changed
        assert before == after

    def test_a_new_source_key_appends_exactly_one_event(self, tmp_path: Path) -> None:
        events = tmp_path / "data" / "events"
        run_adapter(adapter_with([listing("dc-01-canonical")]), max_records=5, events_dir=events)

        bumped = copy.deepcopy(raw_payload(fixture_by_id("dc-01-canonical")))
        bumped["attributes"]["updated"] = "2026-09-01T00:00:00Z"
        bumped["attributes"]["titles"] = [{"title": "The IEA Wind RFA3 Deep-Water Reference "
                                                   "Array Design (corrected)"}]
        response = FetchResult(url="fake", status_code=200, changed=True,
                               text=json.dumps({"data": [bumped]}))
        run_adapter(adapter_with([response]), max_records=5, events_dir=events)

        identity = fixture_by_id("dc-01-canonical")["identity_key"]
        events_written = read_events(identity, events)
        assert len(events_written) == 2
        assert events_written[-1].source_key == stamp("2026-09-01T00:00:00Z", MAPPING_VERSION)
        assert events_written[-1].source["title"].endswith("(corrected)")

    def test_records_pass_the_ckan_gate(self, tmp_path: Path) -> None:
        events = tmp_path / "data" / "events"
        records = tmp_path / "data" / "records"
        run_adapter(adapter_with([listing(*self.CAPPED)]), max_records=5, events_dir=events)

        outcome = materialize_all(events_directory=events, records_directory=records)
        assert outcome.violations == [], [str(v) for v in outcome.violations]
        assert outcome.total == len(self.CAPPED) - 1

        for path in records.glob("*.json"):
            package = json.loads(path.read_text(encoding="utf-8"))
            assert path.stem == package["name"]
            assert package["state"] == "active"
            extras = {extra["key"]: extra["value"] for extra in package["extras"]}
            assert extras["source_system"] == "datacite"
            assert all(isinstance(extra["value"], str) for extra in package["extras"])
            # A Task DataCite's free text names is matched, never stated: each
            # group it gives is a claim with pattern provenance (#59).
            claims = json.loads(extras.get("claims", "[]"))
            for group in package["groups"]:
                assert any(
                    claim.get("task") == group["name"] and claim["provenance"] == "pattern"
                    for claim in claims
                ), group

    def test_materialisation_is_byte_stable(self, tmp_path: Path) -> None:
        events = tmp_path / "data" / "events"
        records = tmp_path / "data" / "records"
        run_adapter(adapter_with([listing("dc-01-canonical")]), max_records=5, events_dir=events)
        materialize_all(events_directory=events, records_directory=records)
        first = {p.name: p.read_bytes() for p in records.glob("*.json")}
        outcome = materialize_all(events_directory=events, records_directory=records)
        assert outcome.written == []
        assert {p.name: p.read_bytes() for p in records.glob("*.json")} == first


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------


class TestRegistration:
    def test_the_registry_knows_the_adapter(self) -> None:
        assert get_adapter("datacite") is DataCiteAdapter

    def test_names_agree_in_four_places(self) -> None:
        assert DataCiteAdapter.source_name == "datacite"
        assert Path(DataCiteAdapter.__module__.replace(".", "/")).name == "datacite"
        assert "datacite" in config.load_sources()

    def test_it_is_tier_one(self) -> None:
        assert DataCiteAdapter.tier == 1
        assert config.load_sources()["datacite"]["tier"] == 1

    def test_the_configured_source_key_describes_attributes_updated(self) -> None:
        declared = config.load_sources()["datacite"]["source_key"]
        assert "attributes.updated" in declared
        assert "attributes.updated" in DataCiteAdapter.source_key_semantics

    def test_the_config_declares_queries_and_findable_only(self) -> None:
        block = config.load_sources()["datacite"]
        assert block["state"] == "findable"
        assert block["queries"], "the query strategy lives in sources.yaml"
        assert block["api"] == "https://api.datacite.org/dois"

    def test_close_is_safe_without_a_client(self) -> None:
        DataCiteAdapter().close()


# ---------------------------------------------------------------------------
# #28 — every page of every query
# ---------------------------------------------------------------------------


def page_of(fixture_ids: list[str], total_pages: int) -> FetchResult:
    data = [raw_payload(fixture_by_id(fid)) for fid in fixture_ids]
    return FetchResult(
        url="fake", status_code=200, changed=True,
        text=json.dumps({"data": data, "meta": {"total": 999, "totalPages": total_pages}}),
    )


class TestEveryPage:
    """Each query is read to its last page every run. In December 2026 the four
    queries matched 378, 85, 31 and 391 DOIs, and each run read the first 25."""

    def _ids(self) -> list[str]:
        # dc-05 is dc-01's DOI in another case, and dc-02 and dc-06 are Zenodo
        # versions folded into their concepts' records (dc-10), so they are left out.
        return [f["fixture_id"] for f in WORKS if f["fixture_id"] != "dc-05-case-variant"]

    def test_it_reads_a_query_to_its_last_page(self) -> None:
        ids = self._ids()[:3]
        adapter = adapter_with([page_of(ids[:2], total_pages=2), page_of(ids[2:], total_pages=2)],
                               page_size=2)
        assert len(list(adapter.harvest())) == 3
        assert len(adapter.client.urls) == 2
        assert "page%5Bnumber%5D=2" in adapter.client.urls[1]
        assert "page%5Bnumber%5D" not in adapter.client.urls[0]

    def test_it_stops_at_the_stated_last_page(self) -> None:
        ids = self._ids()[:2]
        adapter = adapter_with([page_of(ids, total_pages=1)], page_size=2)
        list(adapter.harvest())
        assert len(adapter.client.urls) == 1

    def test_a_query_answering_the_same_page_again_cannot_loop(self) -> None:
        ids = self._ids()[:2]
        adapter = adapter_with([page_of(ids, total_pages=50) for _ in range(5)], page_size=2)
        assert len(list(adapter.harvest())) == 2
        assert len(adapter.client.urls) == 2

    def test_a_failed_later_page_keeps_the_pages_already_read(self) -> None:
        ids = self._ids()[:2]
        broken = FetchResult(url="fake", status_code=503, changed=False, error="HTTP 503")
        adapter = adapter_with([page_of(ids, total_pages=3), broken], page_size=2)
        assert len(list(adapter.harvest())) == 2

    def test_a_failed_later_page_is_named_as_unread(self) -> None:
        """#40: the source was read in part, and the run report says where."""
        ids = self._ids()[:2]
        broken = FetchResult(url="fake", status_code=503, changed=False, error="HTTP 503")
        adapter = adapter_with([page_of(ids, total_pages=3), broken], page_size=2)
        list(adapter.harvest())
        assert adapter.unread == ['query:"IEA Wind Task" page 2: HTTP 503']

    def test_a_query_read_to_its_last_page_leaves_nothing_unread(self) -> None:
        adapter = adapter_with([page_of(self._ids()[:2], total_pages=1)], page_size=2)
        list(adapter.harvest())
        assert adapter.unread == []


# ---------------------------------------------------------------------------
# x-34 (#29) — a page that has not changed answers 304
# ---------------------------------------------------------------------------

#: DC02 is dc-07's DOI: dc-02 is a Zenodo version, and a version is folded into
#: its concept's record (#52, dc-10), which is not what these tests are about.
DC01, DC02, DC03 = (
    "10.5281/zenodo.20218022", "10.5072/example-iea-wind-publisher-object-1", "10.5281/zenodo.4322584"
)
DC04 = "10.5072/example-iea-wind-registered-1"


def unchanged(yielded=(), deduped=(), withheld=(), last: bool = True) -> FetchResult:
    """A 304, with what the last committed run kept for the page."""
    return FetchResult(url="fake", status_code=304, changed=False, memo={
        "yielded": list(yielded), "deduped": list(deduped), "withheld": list(withheld),
        "last": last,
    })


def tagged(result: FetchResult, etag: str = 'W/"page"') -> FetchResult:
    result.headers = {"ETag": etag}
    return result


class TestUnchangedPages:
    """x-34: an unchanged page answers 304, and is served from what was kept with it.

    The records it listed were written when it was last read, by a run whose
    changes were all committed, so they are counted as seen and unchanged
    without a body. What the page left to an earlier query has to be one this
    run has seen, or the page is read again (``x-30``).
    """

    def test_an_unchanged_page_is_served_from_what_was_kept(self) -> None:
        adapter = adapter_with([unchanged(yielded=[DC01, DC02], withheld=[DC04])])
        assert list(adapter.harvest()) == []
        assert adapter.fetch_state.not_modified == 2
        assert len(adapter.client.urls) == 1

    def test_a_served_page_that_was_not_the_last_goes_on_to_the_next(self) -> None:
        adapter = adapter_with(
            [unchanged(yielded=[DC01, DC02], last=False), page_of(["dc-03-type-mismatch"], 2)],
            page_size=2,
        )
        assert [raw.source_id for raw in adapter.harvest()] == [DC03]
        assert adapter.fetch_state.not_modified == 2
        assert "page%5Bnumber%5D=2" in adapter.client.urls[1]

    def test_a_doi_left_to_an_earlier_query_this_run_has_seen_is_served(self) -> None:
        adapter = adapter_with(
            [listing("dc-01-canonical"), unchanged(yielded=[DC02], deduped=[DC01])],
            queries=["first", "second"],
        )
        assert [raw.source_id for raw in adapter.harvest()] == [DC01]
        assert adapter.fetch_state.not_modified == 1
        assert len(adapter.client.urls) == 2

    def test_a_doi_left_to_an_earlier_query_this_run_has_not_seen_is_read_again(self) -> None:
        """The first query no longer lists it: only reading the second page writes its route."""
        adapter = adapter_with(
            [listing("dc-07-publisher-object"),
             unchanged(yielded=[DC03], deduped=[DC01]),
             listing("dc-01-canonical", "dc-03-type-mismatch")],
            queries=["first", "second"],
        )
        found = {raw.source_id: raw.discovered_via for raw in adapter.harvest()}
        assert found == {DC02: ["query:first"], DC01: ["query:second"], DC03: ["query:second"]}
        assert adapter.client.conditional == [True, True, False]
        assert adapter.fetch_state.not_modified == 0

    def test_a_doi_listed_twice_on_one_page_is_served(self) -> None:
        """dc-05: the second row of a DOI is left to the first, on the same page."""
        adapter = adapter_with([unchanged(yielded=[DC01], deduped=[DC01])])
        assert list(adapter.harvest()) == []
        assert adapter.fetch_state.not_modified == 1

    def test_a_doi_an_earlier_query_yielded_this_run_is_not_counted_twice(self) -> None:
        adapter = adapter_with(
            [listing("dc-01-canonical"), unchanged(yielded=[DC01, DC02])],
            queries=["first", "second"],
        )
        assert [raw.source_id for raw in adapter.harvest()] == [DC01]
        assert adapter.fetch_state.not_modified == 1

    @pytest.mark.parametrize("memo", [None, {}, {"yielded": DC01, "deduped": [], "withheld": [],
                                                 "last": True}, {"yielded": [], "last": "yes"}])
    def test_a_page_kept_in_any_other_shape_is_read_again(self, memo: object) -> None:
        not_modified = FetchResult(url="fake", status_code=304, changed=False, memo=memo)
        adapter = adapter_with([not_modified, listing("dc-01-canonical")])
        assert [raw.source_id for raw in adapter.harvest()] == [DC01]
        assert adapter.client.conditional == [True, False]

    def test_a_page_read_in_full_is_kept_with_what_became_of_each_doi(self) -> None:
        adapter = adapter_with([tagged(listing(
            "dc-01-canonical", "dc-04-non-findable", "dc-05-case-variant", "dc-07-publisher-object",
        ))])
        list(adapter.harvest())
        (url, kept), = adapter.fetch_state.kept.items()
        assert url == adapter.client.urls[0]
        assert kept == {"etag": 'W/"page"', "memo": {
            "yielded": [DC01, DC02], "deduped": [DC01], "withheld": [DC04], "last": True,
        }}

    def test_a_page_is_kept_only_once_everything_it_yielded_was_dealt_with(self) -> None:
        """run_adapter writes each record before it asks for the next."""
        adapter = adapter_with([tagged(listing("dc-01-canonical", "dc-07-publisher-object"))])
        records = iter(adapter.harvest())
        next(records)
        next(records)
        assert adapter.fetch_state.kept == {}
        assert list(records) == []
        assert len(adapter.fetch_state.kept) == 1

    def test_a_served_page_is_kept_again_for_the_next_run(self) -> None:
        adapter = adapter_with([unchanged(yielded=[DC01])])
        adapter.fetch_state.previous = {adapter._search_urls(25)[0][1]: {"etag": 'W/"page"'}}
        list(adapter.harvest())
        assert list(adapter.fetch_state.kept.values()) == [{"etag": 'W/"page"', "memo": {
            "yielded": [DC01], "deduped": [], "withheld": [], "last": True,
        }}]

    def test_a_page_that_could_not_be_read_is_not_kept(self) -> None:
        broken = FetchResult(url="fake", status_code=503, changed=False, error="HTTP 503",
                             headers={"ETag": 'W/"page"'})
        adapter = adapter_with([broken, tagged(listing("dc-01-canonical"))], queries=["a", "b"])
        list(adapter.harvest())
        assert list(adapter.fetch_state.kept) == [adapter.client.urls[1]]

    def test_every_listing_page_is_asked_uncompressed(self) -> None:
        """DataCite sends no ETag on a gzipped page, so it could never answer 304."""
        adapter = adapter_with([unchanged(yielded=[DC01]), listing("dc-01-canonical")],
                               queries=["a", "b"])
        adapter.client.responses.insert(1, unchanged(deduped=["10.5072/not-seen"]))
        list(adapter.harvest())
        assert adapter.client.conditional == [True, True, False]
        assert all(sent == {"Accept-Encoding": "identity"} for sent in adapter.client.headers)

    def test_pages_are_sorted_by_doi_unless_sources_yaml_says_otherwise(self) -> None:
        """-updated is not a total order: tied records swap places between requests."""
        adapter = adapter_with([], sort=None)
        assert adapter._search_urls(25)[0][1].endswith("&sort=name")
        assert config.load_sources()["datacite"]["sort"] == "name"


class FakeDataCite:
    """api.datacite.org behind ``httpx.HTTPTransport``: one page per query, with a weak ETag.

    The ETag is a hash of the body, as DataCite's is, and ``If-None-Match``
    with it gets a 304. As on the live API (2026-12-15), a page sent
    compressed has no ETag. ``answered`` is the status of every listing request.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, pages: dict[str, list[str]]) -> None:
        self.pages = pages
        self.answered: list[int] = []
        server = self

        def handle_request(transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
            return server.answer(request)

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle_request)

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != "/dois":
            return httpx.Response(404, request=request)  # robots.txt: none, so allowed
        fixture_ids = self.pages.get(request.url.params.get("query", ""), self.pages.get("*", []))
        data = [raw_payload(fixture_by_id(fid)) for fid in fixture_ids]
        body = json.dumps({"data": data, "meta": {"total": len(data), "totalPages": 1}}).encode()
        if "gzip" in request.headers.get("accept-encoding", ""):
            self.answered.append(200)
            return httpx.Response(200, headers={"Cache-Control": "no-cache"}, content=body,
                                  request=request)
        etag = f'W/"{hashlib.md5(body).hexdigest()}"'
        if request.headers.get("if-none-match") == etag:
            self.answered.append(304)
            return httpx.Response(304, headers={"ETag": etag}, request=request)
        self.answered.append(200)
        return httpx.Response(200, headers={"ETag": etag, "Content-Type": "application/json"},
                              content=body, request=request)


class TestASecondRunAnswers304:
    """x-34, end to end: the adapter's own HarvestClient, run_adapter and the committed file."""

    CONFIG = {"queries": ["a", "b"], "page_size": 25, "state": REQUIRED_STATE}

    def _run(self, events: Path, states: dict, max_records: int = 50):
        adapter = DataCiteAdapter(config=SourceConfig.from_mapping("datacite", self.CONFIG))
        return run_adapter(adapter, max_records=max_records, events_dir=events, fetch_states=states)

    def test_unchanged_pages_answer_304_and_write_nothing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        server = FakeDataCite(monkeypatch, {"a": ["dc-01-canonical", "dc-07-publisher-object"],
                                            "b": ["dc-03-type-mismatch", "dc-01-canonical"]})
        events, states = tmp_path / "events", {}
        first = self._run(events, states)
        second = self._run(events, states)

        assert server.answered == [200, 200, 304, 304]
        assert (first.seen, first.changed, first.not_modified) == (3, 3, 0)
        assert (second.seen, second.changed, second.skipped_unchanged, second.not_modified) == (
            3, 0, 3, 3
        )
        assert len(read_events(DC01, events)) == 1

    def test_a_page_that_changed_is_read_and_its_new_record_written(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        server = FakeDataCite(monkeypatch, {"a": ["dc-01-canonical"], "b": ["dc-07-publisher-object"]})
        events, states = tmp_path / "events", {}
        self._run(events, states)
        server.pages["b"] = ["dc-07-publisher-object", "dc-03-type-mismatch"]
        second = self._run(events, states)

        assert server.answered == [200, 200, 304, 200]
        assert (second.changed, second.not_modified) == (1, 1)
        assert len(read_events(DC03, events)) == 1

    def test_what_a_run_deferred_is_read_in_full_next_run_and_written(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """x-26: had the first run kept its validators, the second would get 304s
        for pages whose records it never wrote, and never write them."""
        server = FakeDataCite(monkeypatch, {"a": ["dc-01-canonical", "dc-07-publisher-object"],
                                            "b": ["dc-03-type-mismatch"]})
        events, states = tmp_path / "events", {}
        first = self._run(events, states, max_records=1)
        assert (first.changed, first.deferred, states) == (1, 1, {})

        second = self._run(events, states)
        third = self._run(events, states)
        assert server.answered == [200, 200, 200, 200, 304, 304]
        assert (second.changed, second.not_modified) == (2, 0)
        assert (third.changed, third.not_modified) == (0, 3)
        assert all(len(read_events(doi, events)) == 1 for doi in (DC01, DC02, DC03))

    def test_a_304_is_charged_to_the_host_and_counted(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        FakeDataCite(monkeypatch, {"a": ["dc-01-canonical"], "b": []})
        harvest_http.PACER.configure({})
        events, states = tmp_path / "events", {}
        self._run(events, states)
        self._run(events, states)
        host = harvest_http.PACER.report()["api.datacite.org"]
        assert host["not_modified"] == 2
        assert host["requests"] >= 4


class TestTheCommittedFetchState:
    """x-34 through ``python -m harvest run``: the file is written only beside its events."""

    def _repo_run(self, repo: Path, *extra: str) -> dict:
        assert main(["--root", str(repo), "run", "--source", "datacite", *extra]) == 0
        return read_run_report(root=repo)

    def test_the_second_run_answers_from_the_committed_file(
        self, monkeypatch: pytest.MonkeyPatch, repo: Path
    ) -> None:
        server = FakeDataCite(monkeypatch, {"*": ["dc-01-canonical", "dc-07-publisher-object"]})
        queries = len(config.load_sources(repo)["datacite"]["queries"])

        self._repo_run(repo)
        state = json.loads((repo / "data" / "state" / "fetch-state.json").read_text("utf-8"))
        assert len(state["sources"]["datacite"]["urls"]) == queries
        report = self._repo_run(repo)

        assert server.answered == [200] * queries + [304] * queries
        assert report["sources"]["datacite"]["not_modified"] == 2
        assert report["sources"]["datacite"]["changed"] == 0
        assert report["hosts"]["api.datacite.org"]["not_modified"] == queries

    def test_a_dry_run_writes_no_fetch_state(
        self, monkeypatch: pytest.MonkeyPatch, repo: Path
    ) -> None:
        FakeDataCite(monkeypatch, {"*": ["dc-01-canonical"]})
        self._repo_run(repo, "--dry-run")
        assert not (repo / "data" / "state" / "fetch-state.json").exists()

    def test_events_put_back_after_the_run_mean_a_full_read(
        self, monkeypatch: pytest.MonkeyPatch, repo: Path
    ) -> None:
        """What the workflow does when the harvest fails, or a person discarding a run."""
        server = FakeDataCite(monkeypatch, {"*": ["dc-01-canonical"]})
        queries = len(config.load_sources(repo)["datacite"]["queries"])
        self._repo_run(repo)
        for path in (repo / "data" / "events").glob("*.jsonl"):
            path.unlink()

        report = self._repo_run(repo)
        assert server.answered == [200] * queries * 2
        assert report["sources"]["datacite"]["changed"] == 1
