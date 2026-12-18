"""The GitHub adapter (Track D) — fixtures gh-01 .. gh-13.

Everything here is offline. ``map()`` is pure by contract, and the two things
that are not — GitHub itself and the DOI resolver — are injected as fakes, so
this suite never touches the network and never touches the real ``data/events/``.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import itertools
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from harvest import config
from harvest import http
from harvest.adapters.base import SourceConfig, SourceUnreachable, payload_hash, run_adapter
from harvest.adapters.base import stamp
from harvest.adapters.github import (
    MAPPING_VERSION,
    BADGE_MARKER,
    GitHubAdapter,
    ReadLimitReached,
    badge_doi_candidates,
    content_bytes,
    exclusion_reason,
    known_repository_paths,
    readme_text,
    source_key_for,
)
from harvest.events import read_events
from harvest.http import FetchResult, HarvestClient, build_client
from harvest.identity import slug_for_identity
from harvest.materialize import materialize_all
from harvest.models import RawObservation
from harvest.runreport import READ_IN_FULL, READ_IN_PART, RunReport

FIXTURES = config.fixtures_dir() / "github"


# ---------------------------------------------------------------------------
# Fixture loading
# ---------------------------------------------------------------------------


def load_fixtures() -> list[dict]:
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(FIXTURES.glob("gh-*.json"))
    ]


def raw_payload(fixture: dict) -> dict:
    return json.loads((FIXTURES / fixture["raw"]).read_text(encoding="utf-8"))


def observation(fixture: dict) -> RawObservation:
    return RawObservation(
        source_system="github",
        source_id=fixture["source_id"],
        source_key=fixture["source_key"],
        fetched_at="2026-08-31T00:00:00Z",
        payload=raw_payload(fixture),
    )


ALL = load_fixtures()


def fixture_by_id(fixture_id: str) -> dict:
    for fixture in ALL:
        if fixture["fixture_id"] == fixture_id:
            return fixture
    raise AssertionError(f"fixture {fixture_id} is missing")


#: windIO's badge carries the version DOI; DataCite says it is a version of the concept DOI.
VERSION_DOI, CONCEPT_DOI = "10.5281/zenodo.15191297", "10.5281/zenodo.15191296"


def _zenodo_registry(fake_client: type, concept_resolves: bool = True) -> Any:
    """A DOI resolver that knows windIO's badge DOI and the concept DOI it is a version of.

    ``concept_resolves=False`` serves no record for the concept: since #52 the
    badge DOI's own record names it, and nothing more is asked of the registry.
    """

    class Registry(fake_client):
        def get(self, url: str, **kwargs: Any):
            response = super().get(url, **kwargs)
            if url.endswith(VERSION_DOI) and response.status_code == 200:
                response._payload = {
                    "data": {
                        "attributes": {
                            "relatedIdentifiers": [
                                {
                                    "relationType": "IsVersionOf",
                                    "relatedIdentifier": CONCEPT_DOI,
                                    "relatedIdentifierType": "DOI",
                                }
                            ]
                        }
                    }
                }
            return response

    known = {VERSION_DOI: "datacite"}
    if concept_resolves:
        known[CONCEPT_DOI] = "datacite"
    return Registry(known=known)


def test_every_catalogued_fixture_exists() -> None:
    """The catalogue rows this track owns are a required set, not a menu."""
    have = {fixture["fixture_id"] for fixture in ALL}
    assert {
        "gh-01-canonical",
        "gh-02-zenodo-badge",
        "gh-03-stale-badge",
        "gh-04-fork",
        "gh-05-archived",
        "gh-06-no-license",
        "gh-07-renamed",
        "gh-08-personal-account",
        "gh-09-monorepo",
        "gh-10-empty",
        "gh-11-push-only",
    } <= have


# ---------------------------------------------------------------------------
# map() against every fixture — raw payload in, expectation out
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fixture", ALL, ids=lambda f: f["fixture_id"])
class TestMapEveryFixture:
    def test_identity_and_source_namespace(self, fixture: dict) -> None:
        mapped = GitHubAdapter().map(observation(fixture))
        assert mapped.identity_key == fixture["identity_key"]
        assert mapped.source.model_dump(mode="json", exclude_none=True) == fixture["source"]

    def test_provenance(self, fixture: dict) -> None:
        mapped = GitHubAdapter().map(observation(fixture))
        got = {
            key: value.model_dump(mode="json", exclude_none=True)
            for key, value in mapped.provenance.items()
        }
        assert got == fixture["provenance"]

    def test_the_source_key_is_recomputable_from_the_raw_payload(self, fixture: dict) -> None:
        assert source_key_for(raw_payload(fixture)) == fixture["source_key"]

    def test_the_slug_follows_from_the_identity_key_alone(self, fixture: dict) -> None:
        assert slug_for_identity(fixture["identity_key"]) == fixture["expected_slug"]

    def test_inclusion_matches_the_declared_expectation(self, fixture: dict) -> None:
        reason = exclusion_reason(raw_payload(fixture))
        assert (reason is None) is fixture["expected_included"], reason
        if not fixture["expected_included"]:
            assert reason == fixture["expected_exclusion_reason"]

    def test_everything_is_typed_software(self, fixture: dict) -> None:
        assert fixture["source"]["resource_kind"] == "software"   # gh-01

    def test_map_is_pure_enough_to_run_twice_identically(self, fixture: dict) -> None:
        first = GitHubAdapter().map(observation(fixture))
        second = GitHubAdapter().map(observation(fixture))
        assert first.model_dump(mode="json") == second.model_dump(mode="json")


# ---------------------------------------------------------------------------
# The named cases
# ---------------------------------------------------------------------------


class TestGh01Canonical:
    def test_a_live_repo_maps_to_a_software_record(self) -> None:
        fixture = fixture_by_id("gh-01-canonical")
        source = fixture["source"]
        assert fixture["identity_key"] == "github|IEA-Task-43/digital_wra_data_standard"
        assert source["url"] == "https://github.com/IEA-Task-43/digital_wra_data_standard"
        assert source["license_id"] == "bsd-3-clause"
        assert not source.get("iea_task"), "the org's Task is read from sources.yaml at materialise (H4)"
        assert source["resources"], "the repository itself is a link resource"
        assert all(resource["url"] for resource in source["resources"])

    def test_the_catalogue_links_and_never_mirrors(self) -> None:
        fixture = fixture_by_id("gh-01-canonical")
        for resource in fixture["source"]["resources"]:
            assert resource["url"].startswith("https://github.com/")


class TestGh02ZenodoBadge:
    """#53: the repository and the deposit its badge names are two records,
    and the repository's record cites the deposit."""

    def test_the_repository_keeps_its_own_identity(self) -> None:
        fixture = fixture_by_id("gh-02-zenodo-badge")
        assert fixture["identity_key"] == "github|IEAWindSystems/windIO"
        assert fixture["expected_slug"] == "github-ieawindsystems-windio"
        assert "doi" not in fixture["source"] and "alias_dois" not in fixture["source"]

    def test_its_record_cites_the_badges_concept_doi(self) -> None:
        fixture = fixture_by_id("gh-02-zenodo-badge")
        assert fixture["source"]["related_identifiers"] == [
            {"relation": "Cites", "identifier": CONCEPT_DOI, "identifier_type": "DOI"}
        ]

    def test_the_citation_is_marked_as_pattern_extracted_not_api(self) -> None:
        fixture = fixture_by_id("gh-02-zenodo-badge")
        assert fixture["provenance"]["related_identifiers"] == {"extraction_method": "pattern"}

    def test_two_repositories_with_one_badge_are_two_records(self) -> None:
        """IEA-Wind-Task-32's white-paper-openLidar and wind-lidar-ontology show one
        badge; keyed on it, they were one record that took turns between them."""
        payload = raw_payload(fixture_by_id("gh-02-zenodo-badge"))
        keys = set()
        for name in ("IEA-Wind-Task-32/white-paper-openLidar", "IEA-Wind-Task-32/wind-lidar-ontology"):
            mapped = GitHubAdapter().map(RawObservation(
                source_system="github", source_id=name, source_key="k",
                payload={**payload, "_resolved": {"doi": CONCEPT_DOI}},
            ))
            keys.add(mapped.identity_key)
        assert keys == {"github|IEA-Wind-Task-32/white-paper-openLidar",
                        "github|IEA-Wind-Task-32/wind-lidar-ontology"}

    def test_the_describe_step_holds_the_badge_doi(self, tmp_path: Path) -> None:
        """The deposit is described by its registry because the repository cites it."""
        from harvest.describe import held_dois
        from harvest.events import record_scrape

        fixture = fixture_by_id("gh-02-zenodo-badge")
        record_scrape(identity_key=fixture["identity_key"], source_system="github",
                      source_id=fixture["source_id"], source_key=fixture["source_key"],
                      source=fixture["source"], events_dir=tmp_path)
        assert held_dois(tmp_path) == {CONCEPT_DOI: frozenset()}

    def test_the_badge_line_is_the_only_doi_source(self) -> None:
        """windIO's README also cites 10.2172/1868328. It is not the identity."""
        text = readme_text(raw_payload(fixture_by_id("gh-02-zenodo-badge")))
        assert "10.2172/1868328" in text
        assert badge_doi_candidates(text) == ["10.5281/zenodo.15191297"]

    def test_the_badge_image_suffix_is_stripped_before_resolution(self) -> None:
        line = f"[![DOI](https://{BADGE_MARKER}/DOI/10.5281/zenodo.15191297.svg)]"
        assert badge_doi_candidates(line) == ["10.5281/zenodo.15191297"]

    def test_a_doi_outside_a_badge_is_never_a_candidate(self) -> None:
        assert badge_doi_candidates("See https://doi.org/10.5072/zenodo.1234567") == []

    def test_a_markdown_badge_does_not_match_as_one_long_doi(self) -> None:
        """The real IEAWindSystems/IEA-22-280-RWT badge. Brackets and
        parentheses are all legal DOI characters, so the whole line matches as
        one malformed DOI unless the markup is tokenised away first."""
        line = (
            "[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.10944127.svg)]"
            "(https://doi.org/10.5281/zenodo.10944127)"
        )
        assert badge_doi_candidates(line) == ["10.5281/zenodo.10944127"]

    def test_an_rst_badge_directive_works_too(self) -> None:
        block = (
            ".. image:: https://zenodo.org/badge/DOI/10.5281/zenodo.15191297.svg\n"
            "  :target: https://doi.org/10.5281/zenodo.15191297\n"
            "  :alt: DOI\n"
        )
        assert badge_doi_candidates(block) == ["10.5281/zenodo.15191297"]


class TestGh03StaleBadge:
    """Resolve-or-drop applies to badges too."""

    def test_a_non_resolving_badge_falls_back_to_the_repo_identity(self) -> None:
        fixture = fixture_by_id("gh-03-stale-badge")
        assert fixture["identity_key"] == "github|IEAWindSystems/windIO"
        assert "doi" not in fixture["source"]
        assert "doi" not in fixture["provenance"]

    def test_the_drop_is_recorded_on_the_record_not_silently_discarded(self) -> None:
        fixture = fixture_by_id("gh-03-stale-badge")
        assert fixture["source"]["extra"]["github_dropped_badge_dois"] == [
            "10.5281/zenodo.99999999"
        ]

    @staticmethod
    def completed(adapter: GitHubAdapter, envelope: dict, client: Any) -> dict:
        """The badge as the infer stage completes it (ADR-0044): ``_resolved``."""
        from harvest.adapters.github import pending_badge
        from harvest.registry import LiveRegistry

        raw = RawObservation(source_system="github", source_id="IEAWindSystems/windIO",
                             source_key="k", payload={**envelope, "_resolved": pending_badge(envelope)})
        (done,) = adapter.complete(raw, LiveRegistry(client))
        return done.payload["_resolved"]

    def test_the_fetch_stage_only_reads_the_badge(self) -> None:
        from harvest.adapters.github import pending_badge

        badge = pending_badge(raw_payload(fixture_by_id("gh-02-zenodo-badge")))
        assert badge == {"doi": None, "dropped_dois": [], "badge_candidates": [VERSION_DOI],
                         "pending": True}

    def test_the_resolver_decides_not_the_adapter(self, fake_client) -> None:
        """A badge DOI enters a record only after DataCite or Crossref says yes."""
        adapter = GitHubAdapter(doi_client=fake_client(known={}))
        envelope = raw_payload(fixture_by_id("gh-03-stale-badge"))
        outcome = self.completed(adapter, envelope, fake_client(known={}))
        assert outcome["doi"] is None
        assert outcome["dropped_dois"] == ["10.5281/zenodo.99999999"]
        assert len(adapter.drop_log) == 1

    def test_a_resolving_badge_is_followed_to_its_concept_doi(self, fake_client) -> None:
        adapter = GitHubAdapter()
        envelope = raw_payload(fixture_by_id("gh-02-zenodo-badge"))
        outcome = self.completed(adapter, envelope, _zenodo_registry(fake_client))
        assert outcome == {
            "doi": CONCEPT_DOI,
            "dropped_dois": [],
            "badge_candidates": [VERSION_DOI],
        }
        assert len(adapter.drop_log) == 0

    def test_the_badge_dois_own_record_names_the_concept(self, fake_client) -> None:
        """#52: one resolution, and the canonicaliser reads the record it returned.

        The concept DOI is the identity whether or not the registry is asked
        about it, as for every other adapter (x-35): a version is never a
        record of its own because a second request failed.
        """
        registry = _zenodo_registry(fake_client, concept_resolves=False)
        outcome = self.completed(GitHubAdapter(),
                                 raw_payload(fixture_by_id("gh-02-zenodo-badge")), registry)
        assert outcome["doi"] == CONCEPT_DOI
        assert outcome["dropped_dois"] == []
        assert not any(url.endswith(CONCEPT_DOI) for url in registry.calls)


class TestGh04Fork:
    def test_forks_are_excluded_by_default(self) -> None:
        payload = raw_payload(fixture_by_id("gh-04-fork"))
        assert payload["repository"]["fork"] is True
        assert exclusion_reason(payload) == "fork"

    def test_the_exclusion_can_be_turned_off_deliberately(self) -> None:
        payload = raw_payload(fixture_by_id("gh-04-fork"))
        assert exclusion_reason(payload, exclude_forks=False) is None


class TestGh05Archived:
    """Marked and retained, never deleted (ADR-0027)."""

    def test_an_archived_repo_is_not_excluded(self) -> None:
        payload = raw_payload(fixture_by_id("gh-05-archived"))
        assert payload["repository"]["archived"] is True
        assert exclusion_reason(payload) is None

    def test_the_source_namespace_marks_it(self) -> None:
        fixture = fixture_by_id("gh-05-archived")
        assert fixture["source"]["archived"] is True
        assert fixture["source"]["withdrawn"] is False

    def test_the_record_materialises_with_lifecycle_state_archived(
        self, events_dir: Path, records_dir: Path
    ) -> None:
        fixture = fixture_by_id("gh-05-archived")
        adapter = GitHubAdapter(events_directory=events_dir)
        run_adapter(_StaticAdapter(adapter, [observation(fixture)]),
                    max_records=5, events_dir=events_dir)
        result = materialize_all(events_dir, records_dir, validate=False)
        package = json.loads(
            (records_dir / f"{fixture['expected_slug']}.json").read_text(encoding="utf-8")
        )
        extras = {extra["key"]: extra["value"] for extra in package["extras"]}
        assert extras["lifecycle_state"] == "archived"
        assert extras["withdrawn"] == "false"
        assert package["state"] == "active"       # CKAN state is NOT the lifecycle
        assert result.written == [fixture["expected_slug"]]


class TestGh06NoLicense:
    """`license: null` means no licence stated. It never means open."""

    def test_no_licence_is_notspecified_and_nothing_is_inferred(self) -> None:
        fixture = fixture_by_id("gh-06-no-license")
        payload = raw_payload(fixture)
        assert payload["repository"]["license"] is None
        assert fixture["source"]["license_id"] == "notspecified"
        assert "license_raw" not in fixture["source"]

    def test_the_record_omits_license_mapped_because_nothing_went_wrong(
        self, events_dir: Path, records_dir: Path
    ) -> None:
        fixture = fixture_by_id("gh-06-no-license")
        adapter = GitHubAdapter(events_directory=events_dir)
        run_adapter(_StaticAdapter(adapter, [observation(fixture)]),
                    max_records=5, events_dir=events_dir)
        outcome = materialize_all(events_dir, records_dir, validate=False)
        package = json.loads(
            (records_dir / f"{fixture['expected_slug']}.json").read_text(encoding="utf-8")
        )
        extras = {extra["key"]: extra["value"] for extra in package["extras"]}
        assert package["license_id"] == "notspecified"
        assert "license_mapped" not in extras
        assert "license_raw" not in extras
        assert outcome.unmapped_licenses == []

    def test_a_licence_github_could_not_name_is_flagged_not_guessed(self) -> None:
        fixture = fixture_by_id("gh-01-canonical")
        payload = copy.deepcopy(raw_payload(fixture))
        payload["repository"]["license"] = {"spdx_id": "NOASSERTION"}
        mapped = GitHubAdapter().map(
            RawObservation(source_system="github", source_id="x", source_key="k",
                           payload=payload)
        )
        assert mapped.source.license_id == "notspecified"
        assert mapped.source.license_raw == "NOASSERTION"   # flagged by the gate


class TestAccessComesFromTheLicence:
    """#55: a repository's access is its licence, never its being public.

    The adapter states no access at all; the record is materialised with one
    (``harvest.access``), so the rule reaches every repository already held.
    """

    def materialised(self, fixture_id: str, events_dir: Path, records_dir: Path) -> dict:
        fixture = fixture_by_id(fixture_id)
        adapter = GitHubAdapter(events_directory=events_dir)
        run_adapter(_StaticAdapter(adapter, [observation(fixture)]),
                    max_records=5, events_dir=events_dir)
        materialize_all(events_dir, records_dir, validate=False)
        package = json.loads(
            (records_dir / f"{fixture['expected_slug']}.json").read_text(encoding="utf-8")
        )
        return {extra["key"]: extra["value"] for extra in package["extras"]}

    def test_the_adapter_states_no_access(self) -> None:
        for fixture in ALL:
            if fixture.get("fixture_kind") != "source_namespace":
                continue
            assert "access_status" not in fixture["source"], fixture["fixture_id"]
            assert "access_status" not in GitHubAdapter().map(observation(fixture)).provenance

    def test_an_mit_licence_reads_open_with_the_licence_as_its_basis(
        self, events_dir: Path, records_dir: Path
    ) -> None:
        assert raw_payload(fixture_by_id("gh-05-archived"))["repository"]["license"]["spdx_id"] == "MIT"
        extras = self.materialised("gh-05-archived", events_dir, records_dir)
        assert extras["access_status"] == "open"
        assert extras["access_basis"] == (
            "Derived by the catalogue from the licence: GitHub gives the repository's licence "
            "as MIT License, which is an open licence, so anyone may read the work."
        )
        assert json.loads(extras["provenance"])["access_status"] == {
            "extraction_method": "pattern", "source_system": "github"
        }

    def test_no_licence_reads_not_stated_although_the_repository_is_public(
        self, events_dir: Path, records_dir: Path
    ) -> None:
        assert raw_payload(fixture_by_id("gh-06-no-license"))["repository"]["private"] is False
        extras = self.materialised("gh-06-no-license", events_dir, records_dir)
        assert extras["access_status"] == "unknown"
        assert extras["access_basis"].startswith("GitHub states no licence for this repository")
        assert "access_status" not in json.loads(extras["provenance"])


class TestGh07Renamed:
    """The redirect is followed and the identity key survives it."""

    def test_the_fixture_maps_the_old_path_onto_the_new_metadata(self) -> None:
        fixture = fixture_by_id("gh-07-renamed")
        assert fixture["identity_key"] == "github|IEA-Task-43/digital_wra_data_standard"
        assert fixture["source"]["url"] == "https://github.com/IEA-Task-43/wra-data-standard"
        assert (
            fixture["source"]["extra"]["github_full_name"]
            == "IEA-Task-43/wra-data-standard"
        )

    def test_the_slug_and_therefore_the_url_do_not_move(self) -> None:
        before = fixture_by_id("gh-01-canonical")
        after = fixture_by_id("gh-07-renamed")
        assert before["expected_slug"] == after["expected_slug"]

    def test_harvest_looks_the_repo_id_up_in_the_event_log(self, events_dir: Path) -> None:
        before, after = fixture_by_id("gh-01-canonical"), fixture_by_id("gh-07-renamed")
        old_path = before["source_id"]

        first = _github_adapter(_fake_github({old_path: raw_payload(before)}), events_dir)
        run_adapter(first, max_records=5, events_dir=events_dir)
        assert known_repository_paths(events_dir) == {
            str(after["github_repo_id"]): old_path
        }

        renamed = _github_adapter(
            _fake_github({old_path: raw_payload(after)}), events_dir
        )
        observations = list(renamed.harvest())
        assert [obs.source_id for obs in observations] == [old_path]
        assert renamed.map(observations[0]).identity_key == before["identity_key"]

    def test_an_unknown_repo_keeps_its_current_path(self, events_dir: Path) -> None:
        after = fixture_by_id("gh-07-renamed")
        adapter = _github_adapter(
            _fake_github({after["renamed_from"]: raw_payload(after)}), events_dir
        )
        observations = list(adapter.harvest())
        assert [obs.source_id for obs in observations] == [after["renamed_to"]]


class TestGh10Empty:
    def test_a_meta_repo_with_no_description_and_no_readme_is_excluded(self) -> None:
        payload = raw_payload(fixture_by_id("gh-10-empty"))
        assert exclusion_reason(payload) == "GitHub meta-repository, not an artifact"

    def test_a_tiny_repo_is_below_the_content_threshold(self) -> None:
        payload = copy.deepcopy(raw_payload(fixture_by_id("gh-01-canonical")))
        payload["repository"]["size"] = 1
        assert content_bytes(payload["repository"]) == 1024
        assert "below the content threshold" in (exclusion_reason(payload) or "")

    def test_a_template_repo_is_excluded(self) -> None:
        payload = copy.deepcopy(raw_payload(fixture_by_id("gh-01-canonical")))
        payload["repository"]["is_template"] = True
        assert exclusion_reason(payload) == "template repository"

    def test_a_repo_with_no_description_and_no_readme_is_excluded(self) -> None:
        payload = copy.deepcopy(raw_payload(fixture_by_id("gh-01-canonical")))
        payload["repository"]["name"] = "something"
        payload["repository"]["description"] = None
        payload["readme"] = None
        assert exclusion_reason(payload) == "no description and no README"


class TestGh08PersonalAccount:
    """Org enumeration alone does not reach it; topic search does."""

    def test_it_lives_in_a_user_account_not_an_org(self) -> None:
        payload = raw_payload(fixture_by_id("gh-08-personal-account"))
        assert payload["repository"]["owner"]["type"] == "User"
        assert "iea-wind" in payload["repository"]["topics"]

    def test_no_task_is_attributed_because_no_org_claims_it(self) -> None:
        fixture = fixture_by_id("gh-08-personal-account")
        assert fixture["source"]["iea_task"] == []
        assert "iea_task" not in fixture["provenance"]

    def test_it_is_still_a_full_record(self) -> None:
        fixture = fixture_by_id("gh-08-personal-account")
        assert fixture["expected_included"] is True
        assert fixture["source"]["license_id"] == "apache"
        assert "iea-wind" in fixture["source"]["keywords"]


class TestGh09Monorepo:
    def test_one_record_per_repository_is_a_documented_limitation(self) -> None:
        import harvest.adapters.github as module

        assert "gh-09" in (module.__doc__ or "")
        assert "One record per repository" in (module.__doc__ or "")

    def test_a_repo_of_three_turbines_is_one_record(self) -> None:
        fixture = fixture_by_id("gh-09-monorepo")
        assert fixture["identity_key"] == "github|IEAWindSystems/IEA-LB-RWT"
        assert "6.3, 6.9, and 7.2 MW" in fixture["source"]["notes"]
        assert fixture["expected_included"] is True


# ---------------------------------------------------------------------------
# The source key (ADR-0026 as amended by #30): what the record shows
# ---------------------------------------------------------------------------


class TestTheSourceKey:
    def payload(self) -> dict:
        return copy.deepcopy(raw_payload(fixture_by_id("gh-01-canonical")))

    def test_it_is_the_documented_composite(self) -> None:
        payload = self.payload()
        repository = payload["repository"]
        tag = payload["latest_release"]["tag_name"]
        readme_sha = payload["readme"]["sha"]
        digest = payload_hash(
            {
                "description": repository["description"],
                "topics": sorted(repository["topics"]),
                "license": repository["license"]["spdx_id"],
                "full_name": repository["full_name"],
                "archived": repository["archived"],
            }
        )
        assert source_key_for(payload) == stamp(f"{tag}:{readme_sha}:{digest}", MAPPING_VERSION)

    def test_the_mapping_version_was_bumped_for_it(self) -> None:
        """ADR-0041: without the bump no held record would ever be re-keyed.

        3 is #30's key on what the record shows; 4 is #52's ``alias_dois``; 5
        keys the repository on itself and cites its badge's DOI (#53).
        """
        assert MAPPING_VERSION == 5

    def test_it_is_stable_across_runs(self) -> None:
        assert source_key_for(self.payload()) == source_key_for(self.payload())

    @pytest.mark.parametrize(
        "field, value",
        [
            ("pushed_at", "2030-01-01T00:00:00Z"),
            ("updated_at", "2030-01-01T00:00:00Z"),
            ("size", 99999),
            ("stargazers_count", 99999),
            ("forks_count", 4242),
            ("open_issues_count", 7),
            ("subscribers_count", 11),
        ],
    )
    def test_churn_does_not_move_it(self, field: str, value: Any) -> None:
        """Including any of these turns append-on-change into append-always."""
        payload = self.payload()
        before = source_key_for(payload)
        payload["repository"][field] = value
        assert source_key_for(payload) == before

    def test_the_default_branch_head_is_not_in_it(self) -> None:
        """gh-11: every push moved the head SHA, and the record shows none of it."""
        payload = self.payload()
        before = source_key_for(payload)
        payload["head_ref"] = {"ref": "refs/heads/master", "object": {"sha": "0" * 40}}
        assert source_key_for(payload) == before

    @pytest.mark.parametrize(
        "mutate",
        [
            pytest.param(lambda p: p["repository"].update(description="new"), id="description"),
            pytest.param(lambda p: p["repository"].update(topics=["lidar"]), id="topics"),
            pytest.param(lambda p: p["repository"].update(license={"spdx_id": "MIT"}),
                         id="licence"),
            pytest.param(lambda p: p["latest_release"].update(tag_name="v9.9.9"), id="tag"),
            pytest.param(lambda p: p["readme"].update(sha="0" * 40), id="readme"),
            pytest.param(lambda p: p["repository"].update(archived=True), id="archived"),
            pytest.param(lambda p: p["repository"].update(full_name="IEA-Task-43/renamed"),
                         id="name"),
        ],
    )
    def test_real_change_moves_it(self, mutate) -> None:
        payload = self.payload()
        before = source_key_for(payload)
        mutate(payload)
        assert source_key_for(payload) != before

    def test_it_survives_a_repo_with_no_release_and_no_readme(self) -> None:
        payload = self.payload()
        payload["readme"] = None
        payload["latest_release"] = None
        assert source_key_for(payload).startswith("::")

    def test_the_separator_cannot_occur_in_a_git_tag(self) -> None:
        tag = fixture_by_id("gh-01-canonical")["source_key"].split(":")[0]
        assert tag == raw_payload(fixture_by_id("gh-01-canonical"))["latest_release"]["tag_name"]


# ---------------------------------------------------------------------------
# harvest(): discovery, the cap, and clean degradation
# ---------------------------------------------------------------------------


class _FakeGitHub:
    """A stand-in for ``HarvestClient`` speaking just enough of the GitHub API."""

    def __init__(self, routes: dict[str, tuple[int, Any, dict]]):
        self.routes = routes
        self.calls: list[str] = []

    def get(self, url: str, **kwargs: Any) -> FetchResult:
        self.calls.append(url)
        status, body, headers = self.routes.get(url, (404, None, {}))
        return FetchResult(
            url=url,
            status_code=status,
            changed=True,
            text=json.dumps(body) if body is not None else "",
            headers=headers,
        )

    def close(self) -> None:
        pass


API = "https://api.github.com"


def org_listing_url(org: str = "IEA-Task-43", page: int = 1) -> str:
    url = f"{API}/orgs/{org}/repos?per_page=100&type=public&sort=full_name&direction=asc"
    return url if page == 1 else f"{url}&page={page}"


def topic_search_url(topic: str, page: int = 1) -> str:
    url = f"{API}/search/repositories?q=topic:{topic}&per_page=100&sort=updated&order=desc"
    return url if page == 1 else f"{url}&page={page}"


def _serve(
    routes: dict[str, tuple[int, Any, dict]],
    envelope: dict,
    path: str | None = None,
    head_sha: str | None = None,
) -> None:
    """The routes one repository answers on: itself, its README, its release list and
    its latest release.

    ``head_sha`` also serves its default-branch ref, which the adapter no
    longer asks for (#30): a test that serves it shows what the old one read.
    """
    repository = envelope["repository"]
    full = repository["full_name"]
    for name in {path or full, full}:
        routes[f"{API}/repos/{name}"] = (200, repository, {})
    routes[f"{API}/repos/{full}/readme"] = (
        (200, envelope["readme"], {}) if envelope.get("readme") else (404, None, {})
    )
    routes[f"{API}/repos/{full}/releases?per_page=1"] = (
        200, [envelope["latest_release"]] if envelope.get("latest_release") else [], {}
    )
    routes[f"{API}/repos/{full}/releases/latest"] = (
        (200, envelope["latest_release"], {}) if envelope.get("latest_release")
        else (404, None, {})
    )
    if head_sha:
        branch = repository.get("default_branch") or "main"
        routes[f"{API}/repos/{full}/git/ref/heads/{branch}"] = (
            200, {"ref": f"refs/heads/{branch}", "object": {"sha": head_sha, "type": "commit"}}, {}
        )


def _fake_github(
    repos: dict[str, dict],
    org: str = "IEA-Task-43",
    listing_status: int = 200,
    head_shas: dict[str, str] | None = None,
) -> _FakeGitHub:
    """Routes for one org whose listing offers ``repos`` keyed by path.

    A listing gives whole repository objects, which is what the adapter reads.
    """
    listing = [envelope["repository"] for envelope in repos.values()]
    routes: dict[str, tuple[int, Any, dict]] = {
        org_listing_url(org): (listing_status, listing, {})
    }
    for path, envelope in repos.items():
        _serve(routes, envelope, path, (head_shas or {}).get(path))
    return _FakeGitHub(routes)


def _listed(index: int, owner: str = "someone") -> dict:
    """The least a listing says about a repository that belongs in the catalogue."""
    name = f"repo-{index}"
    return {
        "id": 5_000_000 + index,
        "name": name,
        "full_name": f"{owner}/{name}",
        "html_url": f"https://github.com/{owner}/{name}",
        "description": "A wind energy model.",
        "size": 100,
        "fork": False,
        "private": False,
        "topics": ["wind-energy"],
    }


def _search_pages(
    routes: dict[str, tuple[int, Any, dict]],
    topic: str,
    repositories: list[dict],
    total: int | None = None,
) -> None:
    """A topic search over ``repositories``, 100 a page, stating ``total``."""
    total = len(repositories) if total is None else total
    for start in range(0, max(len(repositories), 1), 100):
        routes[topic_search_url(topic, start // 100 + 1)] = (
            200,
            {"total_count": total, "incomplete_results": False,
             "items": repositories[start:start + 100]},
            {},
        )


def _github_adapter(
    client: Any,
    events_directory: Path,
    org: str = "IEA-Task-43",
    tasks: list[str] | None = None,
    doi_client: Any = None,
    **options: Any,
) -> GitHubAdapter:
    source_config = SourceConfig.from_mapping(
        "github",
        {
            "enabled": True,
            "tier": 1,
            "api": API,
            "orgs": [{"login": org, "iea_task": tasks or ["task-43"]}],
            "exclude_forks": True,
            "min_content_bytes": 2048,
            **options,
        },
    )
    return GitHubAdapter(
        config=source_config,
        client=client,
        doi_client=doi_client or _NoDois(),
        events_directory=events_directory,
    )


class _DownDois:
    """A DOI resolver that never answers: an outage, not a DOI that does not resolve."""

    def get(self, url: str, **kwargs: Any):
        raise httpx.ConnectError("registry down")


class _NoDois:
    """A DOI resolver that knows nothing, so no badge ever resolves."""

    def get(self, url: str, **kwargs: Any):
        class _R:
            status_code = 404

            @staticmethod
            def json() -> dict:
                return {}

        return _R()


class _StaticAdapter(GitHubAdapter):
    """The real ``map()``, a canned ``harvest()``. For materialisation tests."""

    def __init__(self, inner: GitHubAdapter, observations: list[RawObservation]):
        super().__init__(config=inner.config, events_directory=inner._events_directory)
        self._observations = observations

    def harvest(self):
        return self._observations


class TestHarvest:
    def test_forks_and_empty_repos_never_become_observations(
        self, events_dir: Path
    ) -> None:
        keep = fixture_by_id("gh-01-canonical")
        client = _fake_github(
            {
                fixture_by_id("gh-04-fork")["source_id"]: raw_payload(
                    fixture_by_id("gh-04-fork")
                ),
                keep["source_id"]: raw_payload(keep),
                fixture_by_id("gh-10-empty")["source_id"]: raw_payload(
                    fixture_by_id("gh-10-empty")
                ),
            }
        )
        adapter = _github_adapter(client, events_dir)
        assert [obs.source_id for obs in adapter.harvest()] == [keep["source_id"]]

    def test_every_repository_an_org_lists_is_read(self, events_dir: Path) -> None:
        """No cap on reads (x-26): an org's ninth repository is read like its first."""
        base = raw_payload(fixture_by_id("gh-01-canonical"))
        repos = {}
        for index in range(9):
            envelope = copy.deepcopy(base)
            path = f"IEA-Task-43/repo-{index}"
            envelope["repository"]["id"] = 1000 + index
            envelope["repository"]["full_name"] = path
            envelope["repository"]["name"] = f"repo-{index}"
            repos[path] = envelope
        adapter = _github_adapter(_fake_github(repos), events_dir)
        assert len(list(adapter.harvest())) == 9

    def test_the_iea_task_is_the_org_configuration_as_it_stands_now(
        self, events_dir: Path, tmp_path: Path
    ) -> None:
        """H4: an org's Task edited in sources.yaml reaches its records with no re-harvest.

        The adapter froze the org's Task into the source block, and neither
        the key nor the routes moved when it was edited, so the old Task stayed
        on the record beside the new one.
        """
        import shutil

        import yaml

        from harvest.claims import collect, tasks_of
        from harvest.events import resolve

        payload = copy.deepcopy(raw_payload(fixture_by_id("gh-01-canonical")))
        path = "windlab/wra-tools"
        payload["repository"].update(full_name=path, html_url=f"https://github.com/{path}",
                                     description="Tools for wind resource assessment data.")
        run_adapter(_github_adapter(_fake_github({path: payload}, org="windlab"), events_dir,
                                    org="windlab", tasks=["task-43"]),
                    max_records=5, events_dir=events_dir)
        [event] = read_events(f"github|{path}", events_dir)
        assert not event.source.get("iea_task")

        def root_where_windlab_is(task: str) -> Path:
            root = tmp_path / task
            root.mkdir()
            for name in ("groups.yaml", "organizations.yaml"):
                shutil.copy(config.repo_root() / name, root / name)
            sources = yaml.safe_load((config.repo_root() / "sources.yaml").read_text(encoding="utf-8"))
            sources["sources"]["github"]["orgs"].append({"login": "windlab", "iea_task": [task]})
            (root / "sources.yaml").write_text(yaml.safe_dump(sources), encoding="utf-8")
            return root

        resolved = resolve(f"github|{path}", events_dir=events_dir)
        assert tasks_of(collect(f"github|{path}", resolved, root=root_where_windlab_is("task-43"))) == [
            "task-43"
        ]
        assert tasks_of(collect(f"github|{path}", resolved, root=root_where_windlab_is("task-52"))) == [
            "task-52"
        ]

    def test_a_missing_org_is_reported_not_a_failure(self, events_dir: Path) -> None:
        """A configured org that is gone or renamed reads nothing, and says so every run."""
        adapter = _github_adapter(_fake_github({}, listing_status=404), events_dir)
        result = run_adapter(adapter, max_records=5, events_dir=events_dir)
        assert (result.reachable, result.seen) == (True, 0)
        [notice] = adapter.notices
        assert notice["type"] == "source_read_incomplete"
        assert "org:IEA-Task-43 answered HTTP 404" in notice["detail"]

    def test_a_missing_org_leaves_the_source_read_in_part(self, events_dir: Path) -> None:
        """#40: a configured route that lists nothing is a route not read, as a
        configured iea-wind.org Task page that fails is."""
        adapter = _github_adapter(_fake_github({}, listing_status=404), events_dir)
        result = run_adapter(adapter, max_records=5, events_dir=events_dir)
        assert result.unread == ["org:IEA-Task-43 answered HTTP 404, so nothing it holds was read"]
        report = RunReport()
        report.add_source("github", result)
        assert report.sources["github"]["read"] == READ_IN_PART

    def test_topic_search_follows_the_orgs(self, events_dir: Path) -> None:
        fixture = fixture_by_id("gh-01-canonical")
        client = _fake_github({fixture["source_id"]: raw_payload(fixture)})
        found = fixture_by_id("gh-06-no-license")
        payload = raw_payload(found)
        _search_pages(client.routes, "iea-wind", [payload["repository"]])
        _serve(client.routes, payload)

        adapter = _github_adapter(client, events_dir, topics=["iea-wind"])
        observations = list(adapter.harvest())
        assert [obs.source_id for obs in observations] == [
            fixture["source_id"],
            found["source_id"],
        ]
        assert [obs.discovered_via for obs in observations] == [
            ["org:IEA-Task-43"], ["topic:iea-wind"]
        ]

    def test_a_repo_reachable_two_ways_is_harvested_once(self, events_dir: Path) -> None:
        fixture = fixture_by_id("gh-01-canonical")
        client = _fake_github({fixture["source_id"]: raw_payload(fixture)})
        _search_pages(client.routes, "iea-wind", [raw_payload(fixture)["repository"]])
        adapter = _github_adapter(client, events_dir, topics=["iea-wind"])
        assert len(list(adapter.harvest())) == 1

    def test_a_listed_repository_costs_its_readme_and_its_release_and_nothing_else(
        self, events_dir: Path
    ) -> None:
        """#30: the listing's object is the repository; no head ref is asked for.

        #67: the release list is asked first, because it answers a repository
        with no release with an ETag, and ``/releases/latest`` with a 404.
        """
        fixture = fixture_by_id("gh-01-canonical")
        payload = raw_payload(fixture)
        full = payload["repository"]["full_name"]
        client = _fake_github({fixture["source_id"]: payload},
                              head_shas={fixture["source_id"]: "1" * 40})
        assert len(list(_github_adapter(client, events_dir).harvest())) == 1
        assert client.calls == [
            org_listing_url(),
            f"{API}/repos/{full}/readme",
            f"{API}/repos/{full}/releases?per_page=1",
            f"{API}/repos/{full}/releases/latest",
        ]

    def test_a_repository_with_no_release_is_not_asked_for_its_latest(
        self, events_dir: Path
    ) -> None:
        """#67: an empty release list is the answer; ``/releases/latest`` would be a 404."""
        envelope = copy.deepcopy(raw_payload(fixture_by_id("gh-01-canonical")))
        envelope["latest_release"] = None
        full = envelope["repository"]["full_name"]
        client = _fake_github({full: envelope})
        [found] = list(_github_adapter(client, events_dir).harvest())
        assert found.payload["latest_release"] is None
        assert f"{API}/repos/{full}/releases/latest" not in client.calls

    def test_a_fork_costs_no_request_of_its_own(self, events_dir: Path) -> None:
        fork = fixture_by_id("gh-04-fork")
        client = _fake_github({fork["source_id"]: raw_payload(fork)})
        assert list(_github_adapter(client, events_dir).harvest()) == []
        assert client.calls == [org_listing_url()]

    def test_a_repository_its_readme_excludes_costs_no_release_request(
        self, events_dir: Path
    ) -> None:
        envelope = copy.deepcopy(raw_payload(fixture_by_id("gh-01-canonical")))
        envelope["repository"].update(description=None, name="something")
        envelope["readme"] = None
        full = envelope["repository"]["full_name"]
        client = _fake_github({full: envelope})
        assert list(_github_adapter(client, events_dir).harvest()) == []
        assert client.calls == [org_listing_url(), f"{API}/repos/{full}/readme"]

    def test_a_named_repository_is_fetched_by_its_path(self, events_dir: Path) -> None:
        """Only a repository no listing gave is asked for itself: the path follows a rename."""
        fixture = fixture_by_id("gh-08-personal-account")
        client = _fake_github({})
        _serve(client.routes, raw_payload(fixture))
        adapter = _github_adapter(client, events_dir, repos=[fixture["source_id"]])
        observations = list(adapter.harvest())
        assert [obs.source_id for obs in observations] == [fixture["source_id"]]
        assert f"{API}/repos/{fixture['source_id']}" in client.calls

    def test_metadata_only_no_archive_is_ever_downloaded(self, events_dir: Path) -> None:
        fixture = fixture_by_id("gh-01-canonical")
        adapter = _github_adapter(
            _fake_github({fixture["source_id"]: raw_payload(fixture)}), events_dir
        )
        list(adapter.harvest())
        for url in adapter.client.calls:
            assert "zipball" not in url and "tarball" not in url
            assert url.startswith("https://api.github.com/")


class TestDegradation:
    """A limit or a failure stops the read; it never crashes the run."""

    def rate_limited(self, status: int = 403) -> _FakeGitHub:
        url = (
            "https://api.github.com/orgs/IEA-Task-43/repos"
            "?per_page=100&type=public&sort=full_name&direction=asc"
        )
        return _FakeGitHub(
            {
                url: (
                    status,
                    {"message": "API rate limit exceeded"},
                    {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1788211505"},
                )
            }
        )

    def test_a_rate_limit_403_raises_source_unreachable(self, events_dir: Path) -> None:
        adapter = _github_adapter(self.rate_limited(), events_dir)
        with pytest.raises(SourceUnreachable, match="rate limit exhausted"):
            list(adapter.harvest())

    def test_a_429_is_treated_the_same_way(self, events_dir: Path) -> None:
        adapter = _github_adapter(self.rate_limited(status=429), events_dir)
        with pytest.raises(SourceUnreachable, match="rate limit"):
            list(adapter.harvest())

    def test_the_run_reports_it_and_does_not_raise(self, events_dir: Path) -> None:
        adapter = _github_adapter(self.rate_limited(), events_dir)
        result = run_adapter(adapter, max_records=5, events_dir=events_dir)
        assert result.reachable is False
        assert result.seen == 0
        assert "rate limit exhausted" in result.errors[0]
        assert "GITHUB_TOKEN" in result.errors[0]

    def test_a_plain_403_is_still_unreachable(self, events_dir: Path) -> None:
        url = (
            "https://api.github.com/orgs/IEA-Task-43/repos"
            "?per_page=100&type=public&sort=full_name&direction=asc"
        )
        adapter = _github_adapter(
            _FakeGitHub({url: (403, {"message": "forbidden"}, {"x-ratelimit-remaining": "42"})}),
            events_dir,
        )
        result = run_adapter(adapter, max_records=5, events_dir=events_dir)
        assert result.reachable is False

    def test_a_transport_error_degrades_cleanly(self, events_dir: Path) -> None:
        class Broken(_FakeGitHub):
            def get(self, url: str, **kwargs: Any) -> FetchResult:
                return FetchResult(url=url, status_code=None, changed=False,
                                   error="connection reset by peer")

        adapter = _github_adapter(Broken({}), events_dir)
        result = run_adapter(adapter, max_records=5, events_dir=events_dir)
        assert result.reachable is False
        assert "connection reset" in result.errors[0]

    def test_a_500_from_one_repo_stops_that_source_not_the_process(
        self, events_dir: Path
    ) -> None:
        fixture = fixture_by_id("gh-01-canonical")
        client = _fake_github({fixture["source_id"]: raw_payload(fixture)})
        client.routes[f"{API}/repos/{fixture['source_id']}/readme"] = (
            500, {"message": "boom"}, {}
        )
        result = run_adapter(_github_adapter(client, events_dir), max_records=5,
                             events_dir=events_dir)
        assert result.reachable is False
        assert result.changed == 0

    def test_a_server_error_after_some_reads_keeps_them_and_says_so(
        self, events_dir: Path
    ) -> None:
        """As a failed later page does (#28): unreachable only if nothing was read."""
        repositories = [_listed(i, owner="IEA-Task-43") for i in range(3)]
        client = _FakeGitHub({org_listing_url(): (200, repositories, {})})
        client.routes[f"{API}/repos/{repositories[1]['full_name']}/readme"] = (
            502, {"message": "Server Error"}, {}
        )
        adapter = _github_adapter(client, events_dir)
        result = run_adapter(adapter, max_records=5, events_dir=events_dir)
        assert (result.reachable, result.seen, result.changed) == (True, 1, 1)
        assert "HTTP 502" in adapter.notices[0]["detail"]

    def test_a_304_nothing_asked_for_is_not_read_as_a_missing_readme(
        self, events_dir: Path
    ) -> None:
        """Nothing is asked conditionally, so a 304 has no body to stand for."""
        repositories = [_listed(i, owner="IEA-Task-43") for i in range(2)]
        client = _FakeGitHub({org_listing_url(): (200, repositories, {})})
        client.routes[f"{API}/repos/{repositories[1]['full_name']}/readme"] = (304, None, {})
        adapter = _github_adapter(client, events_dir)
        result = run_adapter(adapter, max_records=5, events_dir=events_dir)
        assert (result.seen, result.changed) == (1, 1)
        assert "HTTP 304" in adapter.notices[0]["detail"]

    def test_a_limit_hit_before_anything_is_read_is_an_unreachable_source(
        self, events_dir: Path
    ) -> None:
        """A clean stop needs something read; a run that read nothing reached nothing."""
        adapter = _github_adapter(self.rate_limited(), events_dir)
        with pytest.raises(ReadLimitReached):
            list(adapter.harvest())
        assert adapter.notices == []


class TestChangeDetection:
    def test_a_second_identical_run_writes_no_event(self, events_dir: Path) -> None:
        fixture = fixture_by_id("gh-01-canonical")
        routes = {fixture["source_id"]: raw_payload(fixture)}

        first = run_adapter(_github_adapter(_fake_github(routes), events_dir),
                            max_records=5, events_dir=events_dir)
        second = run_adapter(_github_adapter(_fake_github(routes), events_dir),
                             max_records=5, events_dir=events_dir)

        assert (first.seen, first.changed, first.skipped_unchanged) == (1, 1, 0)
        assert (second.seen, second.changed, second.skipped_unchanged) == (1, 0, 1)
        assert len(read_events(fixture["identity_key"], events_dir)) == 1

    def test_a_new_release_appends_one_event(self, events_dir: Path) -> None:
        fixture = fixture_by_id("gh-01-canonical")
        run_adapter(
            _github_adapter(_fake_github({fixture["source_id"]: raw_payload(fixture)}),
                            events_dir),
            max_records=5, events_dir=events_dir,
        )
        moved = copy.deepcopy(raw_payload(fixture))
        moved["latest_release"]["tag_name"] = "v2.0.0"
        run_adapter(
            _github_adapter(_fake_github({fixture["source_id"]: moved}), events_dir),
            max_records=5, events_dir=events_dir,
        )
        assert len(read_events(fixture["identity_key"], events_dir)) == 2

    def test_a_push_that_changes_nothing_shown_writes_no_event(
        self, events_dir: Path, fake_client
    ) -> None:
        """gh-11: windIO between two real captures, pushed to and starred in between.

        Before #30 the key carried the default-branch head SHA, so this push
        wrote an event although the record shows nothing it changed.
        """
        before, after = fixture_by_id("gh-02-zenodo-badge"), fixture_by_id("gh-11-push-only")
        path = after["source_id"]

        def harvest(fixture: dict, head_sha: str):
            client = _fake_github({path: raw_payload(fixture)}, org="IEAWindSystems",
                                  head_shas={path: head_sha})
            adapter = _github_adapter(client, events_dir, org="IEAWindSystems",
                                      tasks=["task-37"], doi_client=_zenodo_registry(fake_client))
            return run_adapter(adapter, max_records=5, events_dir=events_dir)

        first = harvest(before, after["head_sha_before"])
        pushed = harvest(after, after["head_sha_after"])

        assert (first.changed, pushed.changed, pushed.skipped_unchanged) == (1, 0, 1)
        events = read_events(after["identity_key"], events_dir)
        assert [event.source_key for event in events] == [after["source_key"]]


# ---------------------------------------------------------------------------
# gh-12: every page of every listing (#44)
# ---------------------------------------------------------------------------


class TestEveryPage:
    """Read to the end: a short page, the stated total, or a page already listed."""

    def searched(self, count: int, total: int | None = None) -> _FakeGitHub:
        client = _fake_github({})  # the org lists nothing
        _search_pages(client.routes, "wind-energy", [_listed(i) for i in range(count)], total)
        return client

    def adapter(self, client: _FakeGitHub, events_dir: Path) -> GitHubAdapter:
        return _github_adapter(client, events_dir, topics=["wind-energy"])

    @staticmethod
    def pages_asked(client: _FakeGitHub, *numbers: int) -> bool:
        asked = [url for url in client.calls if "/search/" in url]
        return asked == [topic_search_url("wind-energy", number) for number in numbers]

    def test_every_page_of_a_topic_search_is_read(self, events_dir: Path) -> None:
        client = self.searched(250)
        adapter = self.adapter(client, events_dir)
        assert len(list(adapter.harvest())) == 250
        assert self.pages_asked(client, 1, 2, 3)
        assert adapter.notices == []
        assert adapter.unread == []

    def test_the_stated_total_ends_the_read_without_an_empty_page(self, events_dir: Path) -> None:
        client = self.searched(200)
        assert len(list(self.adapter(client, events_dir).harvest())) == 200
        assert self.pages_asked(client, 1, 2)

    def test_a_short_page_ends_the_read(self, events_dir: Path) -> None:
        """The search's total is an estimate: a page with room to spare is the last."""
        client = self.searched(150, total=400)
        assert len(list(self.adapter(client, events_dir).harvest())) == 150
        assert self.pages_asked(client, 1, 2)

    def test_a_page_of_repositories_already_listed_ends_the_read(self, events_dir: Path) -> None:
        """A server that ignores the page number cannot loop the run."""
        hundred = [_listed(i, owner="IEA-Task-43") for i in range(100)]
        client = _FakeGitHub({org_listing_url(page=page): (200, hundred, {}) for page in range(1, 5)})
        assert len(list(_github_adapter(client, events_dir).harvest())) == 100
        assert [url for url in client.calls if "/orgs/" in url] == [
            org_listing_url(page=1), org_listing_url(page=2)
        ]

    def test_an_org_of_more_than_a_hundred_repositories_is_read_to_the_end(
        self, events_dir: Path
    ) -> None:
        repositories = [_listed(i, owner="IEA-Task-43") for i in range(130)]
        client = _FakeGitHub({
            org_listing_url(page=1): (200, repositories[:100], {}),
            org_listing_url(page=2): (200, repositories[100:], {}),
        })
        assert len(list(_github_adapter(client, events_dir).harvest())) == 130

    def test_a_failed_later_page_keeps_the_pages_read_and_says_so(self, events_dir: Path) -> None:
        client = self.searched(250)
        client.routes[topic_search_url("wind-energy", 2)] = (502, {"message": "Server Error"}, {})
        adapter = self.adapter(client, events_dir)
        result = run_adapter(adapter, max_records=1000, events_dir=events_dir)
        assert (result.reachable, result.seen) == (True, 100)
        [notice] = adapter.notices
        assert notice["type"] == "source_read_incomplete"
        assert "topic:wind-energy page 2 could not be read" in notice["detail"]
        assert result.unread == [
            "topic:wind-energy page 2 could not be read (HTTP 502 from "
            f"{topic_search_url('wind-energy', 2)})"
        ]

    def test_the_search_serves_a_thousand_and_a_bigger_topic_is_reported(
        self, events_dir: Path
    ) -> None:
        client = self.searched(1100, total=1500)
        adapter = self.adapter(client, events_dir)
        assert len(list(adapter.harvest())) == 1000
        assert topic_search_url("wind-energy", 11) not in client.calls
        [notice] = adapter.notices
        assert "lists 1500 repositories" in notice["detail"]
        assert "split the query" in notice["detail"]


# ---------------------------------------------------------------------------
# gh-13: within the limits — stop cleanly, keep what was read, pick up next run
# ---------------------------------------------------------------------------


class _MeteredGitHub(_FakeGitHub):
    """GitHub's rate-limit headers: the hourly allowance falls by one a request."""

    def __init__(self, routes: dict[str, tuple[int, Any, dict]], remaining: int,
                 limit: int = 1000):
        super().__init__(routes)
        self.remaining, self.limit = remaining, limit

    def get(self, url: str, **kwargs: Any) -> FetchResult:
        result = super().get(url, **kwargs)
        if "/search/" in url:  # the search has an allowance of its own, 30 a minute
            result.headers = {**result.headers, "x-ratelimit-resource": "search",
                              "x-ratelimit-limit": "30", "x-ratelimit-remaining": "29"}
            return result
        self.remaining -= 1
        result.headers = {
            **result.headers,
            "x-ratelimit-resource": "core",
            "x-ratelimit-limit": str(self.limit),
            "x-ratelimit-remaining": str(self.remaining),
            "x-ratelimit-reset": "1797000000",
        }
        return result


class _GitHubServer:
    """GitHub behind ``httpx.MockTransport``, for the real ``HarvestClient`` and pacer."""

    def __init__(self, routes: dict[str, tuple[int, Any, dict]]):
        self.routes = routes

    def __call__(self, request: httpx.Request) -> httpx.Response:
        status, body, headers = self.routes.get(str(request.url), (404, None, {}))
        if body is None:
            return httpx.Response(status, headers=headers)
        return httpx.Response(status, json=body, headers=headers)

    def client(self) -> HarvestClient:
        return HarvestClient(
            client=build_client(transport=httpx.MockTransport(self)),
            respect_robots=False,
            min_interval=0,
        )


class TestTheReadBudget:
    def org_of(self, count: int, client_class: type = _FakeGitHub, **options: Any):
        repositories = [_listed(i, owner="IEA-Task-43") for i in range(count)]
        client = client_class({org_listing_url(): (200, repositories, {})}, **options)
        return client, repositories

    def test_the_read_stops_at_the_reserve_and_keeps_what_it_read(self, events_dir: Path) -> None:
        client, _ = self.org_of(5, _MeteredGitHub, remaining=110)
        adapter = _github_adapter(client, events_dir)
        result = run_adapter(adapter, max_records=50, events_dir=events_dir)
        assert (result.reachable, result.seen, result.changed) == (True, 4, 4)
        assert client.remaining == 100  # the deploy job's share is never spent
        [notice] = adapter.notices
        assert (notice["type"], notice["read"], notice["listed"]) == (
            "source_read_incomplete", 4, 5
        )
        assert "kept for the deploy job" in notice["detail"]

    def test_a_read_the_limits_stop_is_read_in_part(self, events_dir: Path) -> None:
        """#40: the run report says GitHub was read in part, and what was not read.

        The notice is the curator's summary of the same lines.
        """
        client, _ = self.org_of(5, _MeteredGitHub, remaining=110)
        adapter = _github_adapter(client, events_dir)
        result = run_adapter(adapter, max_records=50, events_dir=events_dir)
        [line] = result.unread
        assert line.startswith("stopped after 4 of the 5 repositories its routes listed")
        assert adapter.notices[0]["detail"] == line
        report = RunReport()
        report.add_source("github", result)
        assert report.sources["github"]["read"] == READ_IN_PART

    def test_the_next_run_picks_up_what_the_last_one_did_not_read(
        self, events_dir: Path
    ) -> None:
        client, _ = self.org_of(5, _MeteredGitHub, remaining=110)
        run_adapter(_github_adapter(client, events_dir), max_records=50, events_dir=events_dir)
        fresh, _ = self.org_of(5, _MeteredGitHub, remaining=1000)
        adapter = _github_adapter(fresh, events_dir)
        result = run_adapter(adapter, max_records=50, events_dir=events_dir)
        assert (result.seen, result.changed, result.skipped_unchanged) == (5, 1, 4)
        assert adapter.notices == []
        report = RunReport()
        report.add_source("github", result)
        assert (result.unread, report.sources["github"]["read"]) == ([], READ_IN_FULL)

    def test_an_unauthenticated_run_reads_what_its_hour_allows_and_says_why(
        self, events_dir: Path
    ) -> None:
        """60 an hour, 6 kept back: a few repositories read, and the remedy named."""
        client, _ = self.org_of(40, _MeteredGitHub, remaining=60, limit=60)
        adapter = _github_adapter(client, events_dir)
        result = run_adapter(adapter, max_records=50, events_dir=events_dir)
        assert (result.reachable, result.seen, client.remaining) == (True, 26, 6)
        assert "set $GITHUB_TOKEN" in adapter.notices[0]["detail"]

    def test_the_reserve_is_configurable_and_never_more_than_a_tenth(
        self, events_dir: Path
    ) -> None:
        assert _github_adapter(_FakeGitHub({}), events_dir)._reserve(1000) == 100
        assert _github_adapter(_FakeGitHub({}), events_dir, rate_limit_reserve=40)._reserve(1000) == 40
        assert _github_adapter(_FakeGitHub({}), events_dir)._reserve(60) == 6  # unauthenticated

    def test_a_rate_limit_refusal_mid_run_stops_cleanly(self, events_dir: Path) -> None:
        client, repositories = self.org_of(3)
        client.routes[f"{API}/repos/{repositories[2]['full_name']}/readme"] = (
            403, {"message": "API rate limit exceeded"},
            {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1797000000"},
        )
        adapter = _github_adapter(client, events_dir)
        result = run_adapter(adapter, max_records=50, events_dir=events_dir)
        assert (result.reachable, result.seen) == (True, 2)
        assert "rate limit exhausted" in adapter.notices[0]["detail"]

    @pytest.mark.parametrize(
        "status, headers, message",
        [
            pytest.param(403, {"retry-after": "60"},
                         "You have exceeded a secondary rate limit.", id="403-retry-after"),
            pytest.param(429, {}, "Too Many Requests", id="429"),
        ],
    )
    def test_a_secondary_rate_limit_stops_cleanly(
        self, events_dir: Path, status: int, headers: dict, message: str
    ) -> None:
        client, repositories = self.org_of(3)
        client.routes[f"{API}/repos/{repositories[1]['full_name']}/readme"] = (
            status, {"message": message}, headers
        )
        adapter = _github_adapter(client, events_dir)
        result = run_adapter(adapter, max_records=50, events_dir=events_dir)
        assert (result.reachable, result.seen) == (True, 1)
        assert "secondary rate limit" in adapter.notices[0]["detail"]

    def test_the_stage_s_deadline_stops_the_read_cleanly(
        self, events_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """ADR-0044's deadline through the real client and pacer."""
        ticks = itertools.count()
        monkeypatch.setattr(http.PACER, "clock", lambda: float(next(ticks)))
        http.PACER.configure({"api.github.com": {}})
        _, repositories = self.org_of(5)
        server = _GitHubServer({org_listing_url(): (200, repositories, {})})
        adapter = _github_adapter(server.client(), events_dir)
        # The clock ticks once each time it is read, several times a request:
        # this deadline falls inside the third repository's reads.
        with http.PACER.until(23.5):
            result = run_adapter(adapter, max_records=50, events_dir=events_dir)
        assert (result.reachable, result.seen) == (True, 2)
        assert "deadline" in adapter.notices[0]["detail"]
        assert http.PACER.hosts["api.github.com"].skipped == 1
        # #40: GitHub's own line, and run_adapter's for the request the pacer refused.
        assert result.unread[0].startswith("stopped after 2 of the 5 repositories")
        assert result.unread[-1] == (
            "api.github.com: 1 request(s) not sent, because the deadline passed"
        )


class TestReadingOrder:
    """Attributed repositories first, every run; a generic route's from alternating ends."""

    def harvest(self, events_dir: Path, day: date) -> list[str]:
        org = [_listed(i, owner="IEA-Task-43") for i in (7, 3)]
        client = _FakeGitHub({org_listing_url(): (200, org, {})})
        _search_pages(client.routes, "iea-wind", [_listed(40, owner="ksk5429")])
        _search_pages(client.routes, "wind-energy", [_listed(i) for i in (20, 10, 30)] + org[:1])
        adapter = _github_adapter(client, events_dir, topics=["iea-wind", "wind-energy"],
                                  generic_routes=["topic:wind-energy"])
        adapter.today = lambda: day
        return [observation.source_id for observation in adapter.harvest()]

    def test_attributed_repositories_are_read_first(self, events_dir: Path) -> None:
        order = self.harvest(events_dir, date(2026, 12, 14))
        assert order[:3] == ["IEA-Task-43/repo-7", "IEA-Task-43/repo-3", "ksk5429/repo-40"]
        assert sorted(order[3:]) == ["someone/repo-10", "someone/repo-20", "someone/repo-30"]

    def test_a_generic_route_is_read_from_the_other_end_the_week_after(
        self, events_dir: Path
    ) -> None:
        monday = date(2026, 12, 14)
        this_week = self.harvest(events_dir, monday)[3:]
        assert this_week in (
            ["someone/repo-10", "someone/repo-20", "someone/repo-30"],
            ["someone/repo-30", "someone/repo-20", "someone/repo-10"],
        )
        assert self.harvest(events_dir, monday + timedelta(days=6))[3:] == this_week
        assert self.harvest(events_dir, monday + timedelta(days=7))[3:] == this_week[::-1]


class TestTheRecordItPromotes:
    def test_the_canonical_record_passes_the_ckan_gate(
        self, repo: Path, events_dir: Path, records_dir: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("HARVEST_ROOT", str(repo))
        fixture = fixture_by_id("gh-01-canonical")
        run_adapter(
            _github_adapter(_fake_github({fixture["source_id"]: raw_payload(fixture)}),
                            events_dir),
            max_records=5, events_dir=events_dir,
        )
        outcome = materialize_all(events_dir, records_dir, root=repo)
        assert outcome.violations == []
        package = json.loads(
            (records_dir / f"{fixture['expected_slug']}.json").read_text(encoding="utf-8")
        )
        extras = {extra["key"]: extra["value"] for extra in package["extras"]}
        assert package["groups"] == [{"name": "task-43"}]
        assert extras["resource_kind"] == "software"
        assert extras["source_system"] == "github"
        assert extras["source_key"] == fixture["source_key"]
        assert all(isinstance(extra["value"], str) for extra in package["extras"])

    def test_materialisation_is_byte_stable(
        self, repo: Path, events_dir: Path, records_dir: Path
    ) -> None:
        fixture = fixture_by_id("gh-01-canonical")
        run_adapter(
            _github_adapter(_fake_github({fixture["source_id"]: raw_payload(fixture)}),
                            events_dir),
            max_records=5, events_dir=events_dir,
        )
        materialize_all(events_dir, records_dir, root=repo, validate=False)
        again = materialize_all(events_dir, records_dir, root=repo, validate=False)
        assert again.written == []


class TestConfiguration:
    def test_the_configured_orgs_are_the_ones_that_exist(self) -> None:
        """Checked live on 2026-12-15 (#31). `IEAWindTask43` never existed, and
        `IEA-Task-43` answers 404: it was renamed `iea-wind-digitalisation`."""
        tasks = {
            org["login"]: org["iea_task"] for org in config.load_sources()["github"]["orgs"]
        }
        assert tasks == {
            "IEAWindSystems": ["task-37"],
            "iea-wind-digitalisation": ["task-66"],
            "IEAWindTask37": ["task-37"],
            "IEAWindTask52": ["task-52"],
            "IEA-Wind-Task-32": ["task-32"],
            "IEAWindTask49": ["task-49"],
            "IEAWind-Task19": ["task-54"],
            "IEAWindTask50": ["task-50"],
            "IEAWindTask44": ["task-44"],
            "IEAWindTask48": ["task-48"],
        }

    def test_a_full_read_has_the_largest_share_of_the_fetch_stage(self) -> None:
        """#31, #67: a full read is 941 requests and 336 s of request time from a
        laptop with no fetch state, 841 and 264 s with it, the 304s included.
        ADR-0044: GitHub's weight gives it the most of the fetch stage's time."""
        from harvest.pipeline import load_settings

        weights = load_settings().fetch_weights
        assert weights["github"] == max(weights.values()) > 1

    def test_every_configured_task_is_in_the_register(self) -> None:
        known = config.group_names()
        for org in config.load_sources()["github"]["orgs"]:
            assert set(org["iea_task"]) <= known, org

    def test_the_source_key_string_matches_the_adapter(self) -> None:
        declared = config.load_sources()["github"]["source_key"]
        assert declared == GitHubAdapter.source_key_semantics

    def test_the_harvest_leaves_the_deploy_job_its_share_of_the_hour(self) -> None:
        github = config.load_sources()["github"]
        assert github["rate_limit_reserve"] == 100
        assert github["generic_routes"] == ["topic:wind-energy"]

    def test_the_token_env_var_is_used_when_present(self, monkeypatch) -> None:
        adapter = GitHubAdapter(config=SourceConfig.from_mapping("github", {}))
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        assert "Authorization" not in adapter._headers()
        monkeypatch.setenv("GITHUB_TOKEN", "ghs_example")
        assert adapter._headers()["Authorization"] == "Bearer ghs_example"

    def test_the_api_version_header_is_pinned(self) -> None:
        headers = GitHubAdapter(config=SourceConfig.from_mapping("github", {}))._headers()
        assert headers["X-GitHub-Api-Version"] == "2022-11-28"
        assert headers["Accept"] == "application/vnd.github+json"


class TestReadmeDecoding:
    def test_base64_is_decoded(self) -> None:
        payload = {"readme": {"content": base64.b64encode(b"# hello").decode(),
                              "encoding": "base64"}}
        assert readme_text(payload) == "# hello"

    def test_a_missing_readme_is_empty_not_an_error(self) -> None:
        assert readme_text({"readme": None}) == ""
        assert readme_text({}) == ""

    def test_undecodable_content_costs_the_badge_not_the_record(self) -> None:
        assert readme_text({"readme": {"content": "!!!not base64!!!"}}) == ""


class TestTheRenamedOrg:
    """#31: `IEA-Task-43` became `iea-wind-digitalisation`, Task 66's org."""

    def test_a_repository_keeps_its_identity_and_both_tasks(self, events_dir: Path) -> None:
        """The org is read under its new login, as Task 66's. A repository it
        held as `IEA-Task-43` keeps its first-seen identity (gh-07) and, through
        the org's `renamed_from`, its Task 43 attribution: a scrape replaces
        the source block, so the org's Task alone would drop Task 43."""
        from harvest.events import resolve

        before = copy.deepcopy(raw_payload(fixture_by_id("gh-01-canonical")))
        old_path = before["repository"]["full_name"]
        assert old_path.startswith("IEA-Task-43/")
        after = copy.deepcopy(before)
        new_path = "iea-wind-digitalisation/" + old_path.split("/", 1)[1]
        after["repository"]["full_name"] = new_path
        after["repository"]["html_url"] = f"https://github.com/{new_path}"

        run_adapter(_github_adapter(_fake_github({old_path: before}), events_dir),
                    max_records=5, events_dir=events_dir)
        renamed = config.load_sources()["github"]["orgs"][1]
        assert renamed["login"] == "iea-wind-digitalisation"
        adapter = _github_adapter(_fake_github({new_path: after}, org="iea-wind-digitalisation"),
                                  events_dir, orgs=[renamed])
        result = run_adapter(adapter, max_records=5, events_dir=events_dir)
        assert result.unread == []
        identity = f"github|{old_path}"
        assert [event.source_id for event in read_events(identity, events_dir)] == [old_path] * 2
        from harvest.claims import collect, tasks_of

        resolved = resolve(identity, events_dir=events_dir)
        assert tasks_of(collect(identity, resolved)) == ["task-43", "task-66"]
        assert set(resolved.discovered_via) == {"org:IEA-Task-43", "org:iea-wind-digitalisation"}

    def test_a_repository_first_seen_under_the_new_login_is_task_66_only(
        self, events_dir: Path
    ) -> None:
        payload = copy.deepcopy(raw_payload(fixture_by_id("gh-01-canonical")))
        path = "iea-wind-digitalisation/wind-energy-system-ontology"
        payload["repository"].update(full_name=path, id=1454576104,
                                     html_url=f"https://github.com/{path}")
        adapter = _github_adapter(_fake_github({path: payload}, org="iea-wind-digitalisation"),
                                  events_dir, orgs=[config.load_sources()["github"]["orgs"][1]])
        from harvest.claims import collect, tasks_of
        from harvest.events import resolve

        run_adapter(adapter, max_records=5, events_dir=events_dir)
        identity = f"github|{path}"
        assert tasks_of(collect(identity, resolve(identity, events_dir=events_dir))) == ["task-66"]


# ---------------------------------------------------------------------------
# gh-15: READMEs and releases asked conditionally (#67)
# ---------------------------------------------------------------------------


class _ConditionalGitHub:
    """api.github.com behind ``httpx.HTTPTransport``, with GitHub's validators.

    Every 200 carries a strong ``ETag`` of its body, and ``If-None-Match`` with
    it gets a 304; a 404 carries none, as on the live API (2026-12-15).
    ``X-RateLimit-Remaining`` falls by one for every answer except a 304,
    which an authenticated request is not charged for. ``routes`` maps a URL
    to its body, and a URL it does not hold answers 404.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, routes: dict[str, Any]) -> None:
        self.routes = routes
        self.counted: list[str] = []
        self.not_modified: list[str] = []
        server = self

        def handle_request(transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
            return server.answer(request)

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle_request)

    def answer(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.url.path == "/robots.txt":
            return httpx.Response(404, request=request)
        body = self.routes.get(url)
        if body is not None:
            content = json.dumps(body, sort_keys=True).encode()
            etag = f'"{hashlib.sha256(content).hexdigest()}"'
            if request.headers.get("if-none-match") == etag:
                self.not_modified.append(url)
                return httpx.Response(304, headers={"ETag": etag, **self.allowance()},
                                      request=request)
        self.counted.append(url)
        if body is None:
            return httpx.Response(404, headers=self.allowance(), request=request)
        return httpx.Response(200, headers={"ETag": etag, "Content-Type": "application/json",
                                            **self.allowance()},
                              content=content, request=request)

    def allowance(self) -> dict[str, str]:
        return {"X-RateLimit-Resource": "core", "X-RateLimit-Limit": "5000",
                "X-RateLimit-Remaining": str(5000 - len(self.counted)),
                "X-RateLimit-Reset": "1797000000"}

    def serve(self, envelope: dict, listing: list | None = None) -> None:
        """One repository's README, release list and latest release; ``listing`` lists it."""
        full = envelope["repository"]["full_name"]
        release = envelope.get("latest_release")
        self.routes[f"{API}/repos/{full}/readme"] = envelope.get("readme")
        self.routes[f"{API}/repos/{full}/releases?per_page=1"] = [release] if release else []
        self.routes[f"{API}/repos/{full}/releases/latest"] = release
        if listing is not None:
            listing.append(envelope["repository"])


def _comparable_events(events: Path) -> list[dict]:
    """Every event in ``events``, without the time it was observed at."""
    found = []
    for path in sorted(events.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            event.pop("observed_at", None)
            found.append(event)
    return found


class TestConditionalReads:
    """gh-15: an unchanged repository costs only 304s, and writes what a full read writes."""

    CONFIG = {"enabled": True, "tier": 1, "api": API, "min_request_interval_seconds": 0.001,
              "orgs": [{"login": "IEA-Task-43", "iea_task": ["task-43"]}],
              "topics": ["iea-wind"], "exclude_forks": True, "min_content_bytes": 2048}

    def world(self, monkeypatch: pytest.MonkeyPatch) -> tuple[_ConditionalGitHub, dict, list]:
        """An org listing four repositories, and a topic listing a fifth.

        gh-01 and gh-02 (whose badge resolves) have releases; gh-06 has none;
        one has a description and no README. gh-05 only the topic lists.
        """
        org: list = []
        server = _ConditionalGitHub(monkeypatch, {org_listing_url(): org})
        envelopes = {fixture: copy.deepcopy(raw_payload(fixture_by_id(fixture)))
                     for fixture in ("gh-01-canonical", "gh-02-zenodo-badge", "gh-06-no-license",
                                     "gh-05-archived")}
        for name in ("gh-01-canonical", "gh-02-zenodo-badge", "gh-06-no-license"):
            server.serve(envelopes[name], org)
        org.append(_listed(1, owner="IEA-Task-43"))
        server.routes[f"{API}/repos/IEA-Task-43/repo-1/releases?per_page=1"] = []
        topic: list = []
        server.serve(envelopes["gh-05-archived"], topic)
        server.routes[topic_search_url("iea-wind")] = {
            "total_count": 1, "incomplete_results": False, "items": topic
        }
        return server, envelopes, org

    def run(self, events: Path, states: dict | None, registry: Any):
        adapter = GitHubAdapter(config=SourceConfig.from_mapping("github", self.CONFIG),
                                doi_client=registry, events_directory=events)
        return run_adapter(adapter, max_records=50, events_dir=events, fetch_states=states)

    def test_a_second_run_costs_only_its_listing_and_the_404s(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_client
    ) -> None:
        server, _, _ = self.world(monkeypatch)
        registry = _zenodo_registry(fake_client)
        events, states = tmp_path / "events", {}
        first = self.run(events, states, registry)
        written = _comparable_events(events)
        resolved = len(registry.calls)
        server.counted.clear()
        second = self.run(events, states, registry)

        assert (first.changed, first.not_modified) == (5, 0)
        assert (second.seen, second.changed, second.skipped_unchanged, second.not_modified) == (
            5, 0, 5, 4
        )
        # The listing, and the README that is not there: a 404 has no validator.
        # The search is not counted against the core allowance on GitHub.
        assert [url for url in server.counted if "/search/" not in url] == [
            org_listing_url(), f"{API}/repos/IEA-Task-43/repo-1/readme"
        ]
        assert not any(url.endswith("/releases/latest") for url in server.not_modified)
        assert len(registry.calls) == resolved  # an unchanged README's badge is not resolved again
        assert _comparable_events(events) == written

    def test_a_run_served_from_memos_writes_the_same_events_as_one_without_them(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_client
    ) -> None:
        """The Done-when of #67: memos change what is asked, never what is written."""
        server, envelopes, org = self.world(monkeypatch)
        registry = _zenodo_registry(fake_client)
        served, full = tmp_path / "served" / "events", tmp_path / "full" / "events"
        states: dict = {}
        self.run(served, states, registry)
        self.run(full, None, registry)
        assert _comparable_events(served) == _comparable_events(full)

        # A week later: a description edited (its README and releases answer 304),
        # a new release, a README rewritten, and gh-05 listed by the org as well,
        # a route this source has not recorded for it (x-30).
        org[0]["description"] = "The WRA data model, edited."
        moved = envelopes["gh-02-zenodo-badge"]
        moved["latest_release"] = {**moved["latest_release"], "id": 1, "tag_name": "v9.0.0",
                                   "published_at": "2026-12-14T00:00:00Z"}
        server.serve(moved)
        rewritten = envelopes["gh-06-no-license"]
        rewritten["readme"] = {**rewritten["readme"], "sha": "f" * 40,
                               "content": base64.b64encode(b"# Rewritten").decode()}
        server.serve(rewritten)
        org.append(envelopes["gh-05-archived"]["repository"])

        server.counted.clear()
        with_memos = self.run(served, states, registry)
        counted_with_memos = len(server.counted)
        server.counted.clear()
        without = self.run(full, None, registry)

        assert (with_memos.changed, without.changed) == (4, 4)
        assert with_memos.not_modified == 0  # the one unchanged repository has no README
        assert counted_with_memos < len(server.counted)
        assert _comparable_events(served) == _comparable_events(full)
        assert [event.discovered_via for event in read_events(
            fixture_by_id("gh-05-archived")["identity_key"], served
        )] == [["topic:iea-wind"], ["org:IEA-Task-43"]]

    def test_a_release_list_that_moved_only_in_its_counts_asks_nothing_more(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_client
    ) -> None:
        """A download count is in the list's body, so it moves the ETag, not the latest release."""
        server, envelopes, _ = self.world(monkeypatch)
        registry = _zenodo_registry(fake_client)
        events, states = tmp_path / "events", {}
        self.run(events, states, registry)
        full = envelopes["gh-01-canonical"]["repository"]["full_name"]
        listed = copy.deepcopy(server.routes[f"{API}/repos/{full}/releases?per_page=1"])
        listed[0]["assets"] = [{"name": "model.zip", "download_count": 1234}]
        server.routes[f"{API}/repos/{full}/releases?per_page=1"] = listed
        server.counted.clear()
        second = self.run(events, states, registry)

        assert f"{API}/repos/{full}/releases?per_page=1" in server.counted
        assert f"{API}/repos/{full}/releases/latest" not in server.counted
        assert (second.changed, second.not_modified) == (0, 3)

    def cites(self, events: Path, envelopes: dict) -> list:
        key = fixture_by_id("gh-02-zenodo-badge")["identity_key"]
        [*_, last] = [e for e in read_events(key, events) if e.event_type == "scraped"]
        return last.source.get("related_identifiers") or []

    def test_a_badge_that_resolves_later_reaches_the_record(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_client
    ) -> None:
        """H1: the badge's resolved DOI is in the source key, so its record follows it."""
        _, envelopes, _ = self.world(monkeypatch)
        events = tmp_path / "events"
        self.run(events, None, _NoDois())
        assert self.cites(events, envelopes) == []
        second = self.run(events, None, _zenodo_registry(fake_client))
        assert second.changed == 1
        assert self.cites(events, envelopes) == [
            {"identifier": "10.5281/zenodo.15191296", "relation": "Cites", "identifier_type": "DOI"}
        ]

    def test_a_badge_that_stops_resolving_leaves_the_record_when_it_is_next_read(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_client
    ) -> None:
        """A badge DOI that resolved stands, read after read, until the repository
        changes and the badge is resolved again (ADR-0044); then a registry's
        "no such DOI" takes it off the record."""
        _, envelopes, _ = self.world(monkeypatch)
        events = tmp_path / "events"
        self.run(events, None, _zenodo_registry(fake_client))
        assert self.cites(events, envelopes) != []
        self.run(events, None, _NoDois())
        assert self.cites(events, envelopes) != [], "unchanged, so not resolved again"
        envelopes["gh-02-zenodo-badge"]["repository"]["description"] = "A new description"
        self.run(events, None, _NoDois())
        assert self.cites(events, envelopes) == []

    def test_a_registry_that_does_not_answer_keeps_the_badge_it_resolved(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_client
    ) -> None:
        """An outage is not a DOI that stopped resolving: nothing is written for it."""
        _, envelopes, _ = self.world(monkeypatch)
        events = tmp_path / "events"
        self.run(events, None, _zenodo_registry(fake_client))
        before = self.cites(events, envelopes)
        outage = self.run(events, None, _DownDois())
        assert outage.changed == 0
        assert self.cites(events, envelopes) == before

    def test_a_badge_that_did_not_resolve_is_tried_again_from_its_readme_s_304(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_client
    ) -> None:
        """The registry may have been wrong, or late: the badge is resolved again
        every run until it resolves (H1), from the README's memo, not a new read."""

        class Counting(_NoDois):
            asked = 0

            def get(self, url: str, **kwargs: Any):
                Counting.asked += 1
                return super().get(url, **kwargs)

        server, envelopes, _ = self.world(monkeypatch)
        events, states = tmp_path / "events", {}
        self.run(events, states, _NoDois())
        server.counted.clear()
        second = self.run(events, states, Counting())
        full = envelopes["gh-02-zenodo-badge"]["repository"]["full_name"]
        assert f"{API}/repos/{full}/readme" not in server.counted, "its README answered 304"
        assert Counting.asked > 0
        assert second.not_modified == 3
