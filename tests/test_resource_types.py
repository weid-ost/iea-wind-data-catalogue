"""The two-level classification (ADR-0040).

Three questions came back from IEA Wind about what "publication", "report",
"software" and "other" mean on a record. These are the tests that pin the
answers: that the specific type is derived from what the source already
published, that IEA Wind's own publication types are recognised without
grabbing every paper that merely discusses best practice, and that every value
the code can produce is defined in ``vocabulary.yaml``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from harvest import config
from harvest.models import ACCESS_STATUSES, RESOURCE_KINDS
from harvest.resource_types import (
    GENERIC_TYPE_FOR_KIND,
    KIND_OF_TYPE,
    check_vocabulary,
    derive,
    iea_publication_type,
    research_software_type,
)


class TestTheVocabularyRegister:
    def test_the_register_and_the_code_agree(self) -> None:
        """The gate that stops a chip appearing with no definition behind it."""
        assert check_vocabulary() == []

    @pytest.mark.parametrize("term", ["inclusion-basis", "not-included", "ai-inferred", "derived",
                                      "curator", "not-recorded", "origin", "iea-task",
                                      "read-in-full", "read-in-part", "not-read", "access-basis"])
    def test_a_term_for_a_value_the_harvest_produces_cannot_be_deleted(
        self, tmp_path: Path, term: str
    ) -> None:
        """HM-6: vocabulary.yaml promises `make test` fails if the code knows a
        value it does not define; the inclusion bases, the extraction methods'
        origin labels, the read states and the Task field were not checked."""
        import yaml

        vocab = config.load_vocabulary()
        vocab["terms"] = [entry for entry in vocab["terms"] if entry["name"] != term]
        (tmp_path / "vocabulary.yaml").write_text(yaml.safe_dump(vocab), encoding="utf-8")
        problems = check_vocabulary(tmp_path)
        assert any(repr(term) in problem for problem in problems), problems

    def test_every_type_names_a_kind_that_exists(self) -> None:
        for name, kind in KIND_OF_TYPE.items():
            assert kind in RESOURCE_KINDS, name

    def test_every_kind_has_a_generic_type_to_fall_back_to(self) -> None:
        """So a record with a kind always gets a type, and "unspecified" is a
        stated fact rather than a missing field."""
        for kind in RESOURCE_KINDS:
            assert GENERIC_TYPE_FOR_KIND[kind] in KIND_OF_TYPE

    def test_every_definition_is_a_real_sentence(self) -> None:
        vocab = config.load_vocabulary()
        entries = (
            vocab["resource_kinds"] + vocab["resource_types"]
            + vocab["access_statuses"] + vocab["terms"]
        )
        for entry in entries:
            definition = entry["definition"].strip()
            assert len(definition) > 30, entry["name"]
            assert definition[0].isupper() or definition.startswith('"'), entry["name"]
            # A quoted definition ends with the closing quote after the stop.
            assert definition.rstrip('"').endswith("."), entry["name"]

    def test_the_access_statuses_match_the_model(self) -> None:
        named = {e["name"] for e in config.load_vocabulary()["access_statuses"]}
        assert named == set(ACCESS_STATUSES)

    def test_unknown_reads_not_stated(self) -> None:
        """#3 asked what "Access unknown" meant: nothing states it, so it says so.

        The value stays ``unknown``, so the facet's links keep working; only
        the label a reader sees changes, and the definition says why the
        catalogue does not guess.
        """
        entries = {e["name"]: e for e in config.load_vocabulary()["access_statuses"]}
        assert entries["unknown"]["label"] == "Not stated"
        assert "never assumes" in entries["unknown"]["definition"]

    def test_every_term_an_access_basis_uses_is_defined(self) -> None:
        """The basis sentences name a repository, a DOI registry, a curator and
        an open licence; the Definitions page defines each (ADR-0040)."""
        names = {e["name"] for e in config.load_vocabulary()["terms"]}
        assert {"access-basis", "repository", "doi-registry", "curator", "open-licence"} <= names


class TestIeaPublicationTypes:
    """The IEA Wind types live only in a title, so the matcher has to be tight.

    A false positive relabels somebody else's journal paper as an IEA Wind
    Recommended Practice, which is worse than leaving it generic.
    """

    @pytest.mark.parametrize(
        "title,expected",
        [
            # IEA Wind adjacency, phrase in type position.
            ("IEA Wind TCP Recommended practice 13: Wind Energy Projects in Cold Climates",
             "recommended-practice"),
            ("IEA Wind Task 43 Joint Best Practice on Classifying Digital Twins", "best-practice"),
            ("IEA Wind Task 43 Technical Report - Evolving the Wind Energy Sector",
             "technical-report"),
            ("IEA Wind TCP Annual Report 2025", "annual-report"),
            ("IEA-Wind Topical Expert Meeting on Wake Modelling", "tem-proceedings"),
            ("IEA Wind Expert Group Report on Wind Farm Data Collection", "expert-group-report"),
            # The phrase opens the title.
            ("Recommended Practice: Ontology creation, publication and maintenance",
             "recommended-practice"),
            # The phrase closes it, after a separator.
            ("Ontologies for wind energy domain experts – Recommended Practice",
             "recommended-practice"),
        ],
    )
    def test_it_recognises_a_type_claim(self, title: str, expected: str) -> None:
        assert iea_publication_type(title) == expected

    @pytest.mark.parametrize(
        "title",
        [
            # The real example this guard exists for: a paper ABOUT best practice.
            "Definition of Best Practice for Testing Icephobic Surfaces",
            # IEA adjacency, but the phrase names the subject: "…practices FOR…".
            "IEA Wind Task 32 : best practices for the certification of lidar-assisted control",
            "A review of recommended practices in offshore wind resource assessment",
            "Towards best practice in wind farm noise assessment",
            "",
        ],
    )
    def test_it_refuses_a_subject_mention(self, title: str) -> None:
        assert iea_publication_type(title) is None

    def test_a_recommended_practice_wins_over_the_series_wrapper(self) -> None:
        """IEA Wind's RPs are published as "EXPERT GROUP STUDY ON RECOMMENDED
        PRACTICES 15. …" — that document is Recommended Practice 15, and the
        expert-group wording is the series it appears in. Phrase order in the
        matcher is what settles it, so it is pinned here.
        """
        assert (
            iea_publication_type("IEA Wind Expert Group Study on Recommended Practices 15")
            == "recommended-practice"
        )

    def test_it_does_not_override_a_journal_article(self) -> None:
        """Crossref says journal-article; a phrase in the title does not undo that."""
        effective = {
            "title": "IEA Wind Task 43: best practice on data standards",
            "resource_kind": "publication",
            "extra": {"crossref_type": "journal-article"},
        }
        assert derive(effective, ["crossref"]) == ("publication", "journal-article")


class TestSourceVocabularies:
    @pytest.mark.parametrize(
        "extra,expected",
        [
            # Zenodo — the only source with a subtype, so it is tried first.
            ({"zenodo_resource_type": {"type": "publication", "subtype": "deliverable"}},
             ("report", "project-deliverable")),
            ({"zenodo_resource_type": {"type": "presentation"}}, ("other", "presentation")),
            ({"zenodo_resource_type": {"type": "event"}}, ("other", "meeting-record")),
            ({"zenodo_resource_type": {"type": "poster"}}, ("other", "poster")),
            ({"zenodo_resource_type": {"type": "publication", "subtype": "article"}},
             ("publication", "journal-article")),
            # OSTI.
            ({"osti_product_type": "Technical Report"}, ("report", "technical-report")),
            ({"osti_product_type": "Conference"}, ("publication", "conference-paper")),
            # Crossref.
            ({"crossref_type": "proceedings-article"}, ("publication", "conference-paper")),
            ({"crossref_type": "posted-content"}, ("publication", "preprint")),
            # DataCite: the free-text resourceType beats the controlled general one.
            ({"datacite_types": {"resourceType": "Project deliverable",
                                 "resourceTypeGeneral": "Text"}},
             ("report", "project-deliverable")),
            # …and resourceTypeGeneral is the fallback when it says nothing.
            ({"datacite_types": {"resourceType": "", "resourceTypeGeneral": "ConferencePaper"}},
             ("publication", "conference-paper")),
            # "Text" and "Other" say nothing at all; fall through to the kind.
            ({"datacite_types": {"resourceType": "", "resourceTypeGeneral": "Text"}},
             ("publication", "publication")),
        ],
    )
    def test_it_reads_the_source_vocabulary(self, extra: dict, expected: tuple) -> None:
        effective = {"resource_kind": "publication", "title": "A title", "extra": extra}
        assert derive(effective, ["zenodo"]) == expected

    def test_the_specific_type_corrects_the_coarse_kind(self) -> None:
        """A "Project deliverable" the adapter flattened to `publication` is grey
        literature, and `report` is where a reader looking for it will go."""
        effective = {
            "resource_kind": "publication",
            "title": "WP3 deliverable",
            "extra": {"zenodo_resource_type": {"type": "publication", "subtype": "deliverable"}},
        }
        kind, _ = derive(effective, ["zenodo"])
        assert kind == "report"

    def test_a_record_with_no_signal_gets_the_generic_child(self) -> None:
        for kind in RESOURCE_KINDS:
            got_kind, got_type = derive({"resource_kind": kind, "extra": {}}, [])
            assert got_type is not None, kind
            assert KIND_OF_TYPE[got_type] == got_kind

    def test_a_record_with_no_kind_gets_no_invented_type(self) -> None:
        assert derive({"extra": {}}, []) == (None, None)


class TestResearchSoftware:
    """FAIR4RS draws the line at intent, which is in no payload. These are the
    three signals that do travel with a record."""

    def test_a_doi_is_research_provenance(self) -> None:
        assert research_software_type({"doi": "10.5281/zenodo.1"}) == "research-software"

    def test_a_task_attribution_is_research_provenance(self) -> None:
        assert research_software_type({"iea_task": ["task-43"]}) == "research-software"

    def test_a_research_repository_is_research_provenance(self) -> None:
        assert research_software_type({"_source_systems": ["zenodo"]}) == "research-software"
        assert research_software_type({"_source_systems": ["osti"]}) == "research-software"

    def test_a_bare_code_host_repository_is_not(self) -> None:
        """This is what separates windIO and OpenOA from the wind-adjacent
        company repositories a GitHub topic sweep also finds."""
        assert research_software_type({"_source_systems": ["github"]}) == "other-software"
        assert research_software_type({}) == "other-software"

    def test_both_values_sit_under_software(self) -> None:
        """So "all software" still finds them, and either can be asked for alone."""
        assert KIND_OF_TYPE["research-software"] == "software"
        assert KIND_OF_TYPE["other-software"] == "software"

    def test_derive_routes_software_through_the_rule(self) -> None:
        github = {"resource_kind": "software", "extra": {}}
        assert derive(github, ["github"]) == ("software", "other-software")
        deposited = {"resource_kind": "software", "doi": "10.5281/zenodo.1", "extra": {}}
        assert derive(deposited, ["github"]) == ("software", "research-software")


class TestPurity:
    def test_it_is_offline_and_deterministic(self) -> None:
        """The whole reason this is a materialise-time derivation and not a
        re-harvest: it reads only what the event log already holds."""
        effective = {
            "resource_kind": "publication",
            "title": "IEA Wind TCP Recommended practice 13: Cold Climates",
            "extra": {"datacite_types": {"resourceTypeGeneral": "Report"}},
        }
        first = derive(effective, ["datacite"])
        assert first == derive(dict(effective), ["datacite"]) == ("report", "recommended-practice")


# ---------------------------------------------------------------------------
# #56 — IEA Wind's own listing type first (ADR-0040 §3 as amended)
# ---------------------------------------------------------------------------

from harvest.resource_types import (  # noqa: E402
    derive_with_evidence,
    document_name_type,
    listing_type,
)

#: Every value IEA Wind's listings used on 2026-12-15: the six sections of the
#: iea-wind.org/publications library, and the "Publication Type" cells of the
#: one Task table that has the column (Task 43's).
LIVE_LISTING_VALUES = {
    "Annual Reports": "annual-report",
    "Datasheets": "dataset",
    "NEW! AR25": "annual-report",
    "Recommended Practices": "recommended-practice",
    "Technical Reports": "technical-report",
    "Topical Expert Meeting (TEM)": "tem-proceedings",
    "Presentation": "presentation",
    "Poster": "poster",
    "Journal paper": "journal-article",
    "Software": "research-software",
    "Youtube": "video",
    "Presentation on Zenodo": "presentation",
    "Technical note": "technical-report",
    "Report": "report",
    "Conference poster": "poster",
}


class TestIeaWindsOwnListingFirst:
    LISTING = "https://iea-wind.org/publications/"

    @pytest.mark.parametrize("words, expected", sorted(LIVE_LISTING_VALUES.items()))
    def test_every_live_listing_value_has_a_defined_type(self, words: str, expected: str) -> None:
        assert listing_type([{"type": words, "listing": self.LISTING}])[0] == expected
        assert expected in KIND_OF_TYPE

    def test_the_listing_beats_the_registrys_vocabulary(self) -> None:
        effective = {
            "resource_kind": "publication",
            "title": "IEA Wind TCP Recommended practice 13: Wind energy in cold climates",
            "extra": {
                "datacite_types": {"resourceTypeGeneral": "JournalArticle"},
                "iea_listing": [{"type": "Technical Reports", "listing": self.LISTING}],
            },
        }
        assert derive_with_evidence(effective, ["datacite", "ieawind"]) == (
            "report", "technical-report", "api",
            {"listing": self.LISTING, "listed_as": "Technical Reports"},
        )

    def test_an_unknown_listing_word_falls_through_to_the_registry(self) -> None:
        effective = {
            "resource_kind": "publication",
            "extra": {
                "crossref_type": "journal-article",
                "iea_listing": [{"type": "Flyer", "listing": self.LISTING}],
            },
        }
        assert derive_with_evidence(effective, ["crossref"]) == (
            "publication", "journal-article", "api", None,
        )

    def test_a_listed_software_record_is_still_split_by_provenance(self) -> None:
        effective = {
            "resource_kind": "software",
            "iea_task": ["task-43"],
            "extra": {"iea_listing": [{"type": "Software", "listing": self.LISTING}]},
        }
        kind, rtype, method, listing = derive_with_evidence(effective, ["ieawind"])
        assert (kind, rtype, method) == ("software", "research-software", "api")
        assert listing == {"listing": self.LISTING, "listed_as": "Software"}

    @pytest.mark.parametrize("names, expected", [
        (("Shallow Reference Floating Array report",
          "IEAWind_Task49_RFA1_Shallow_Reference_Floating_Array_Report.pdf"), "report"),
        (("IEA_Wind_Task49_WP4_Deliverable_4",), "project-deliverable"),
        (("D2.1-IEA-Wind-Task-46-P2-PIRT-analysis.pdf",), "project-deliverable"),
        (("RP-13-Cold-Climate.pdf",), "recommended-practice"),
        (("Task-25_NetZeroTEM_RecommendedPractices_Holttinen_Apr2024.pdf",), "recommended-practice"),
        (("IEA_Wind_TCP_AR2021_France", "Annual Report 2021, France"), "annual-report"),
        (("IEAWind-Task52_GM-2026_AGENDA-sessions.pdf",), None),
        (("Newsletter-August-2026.pdf",), None),
        (("IEA-Task46-Phase2-Webinar1-12May2026-WP4-materials.pdf",), None),
    ])
    def test_a_documents_name_states_its_type_or_nothing(self, names, expected) -> None:
        assert document_name_type(*names) == expected

    def test_a_document_with_no_doi_is_typed_by_its_name(self) -> None:
        effective = {
            "resource_kind": "report",
            "title": "Shallow Reference Floating Array report",
            "extra": {"wordpress_id": "21272",
                      "filename": "IEAWind_Task49_RFA1_Shallow_Reference_Floating_Array_Report.pdf"},
        }
        assert derive_with_evidence(effective, ["ieawind"]) == ("report", "report", "pattern", None)

    def test_a_kind_tier_3_read_gives_a_type_that_inherits_its_provenance(self) -> None:
        effective = {"resource_kind": "other", "title": "Kickoff", "extra": {"wordpress_id": "1"}}
        assert derive_with_evidence(effective, ["ieawind"]) == ("other", "other", None, None)
