"""Access, from the strongest evidence a record carries (#55, #3; ADR-0041 §3 as amended).

``harvest.access.derive_access`` runs when a record is materialised. These tests
drive it through :func:`harvest.events.resolve`, from events shaped the way the
adapters write them, so ``by_system`` is filled the way a real replay fills it.
The end-to-end replay of every rung is ``x-40-access-evidence``.
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from harvest.access import NOT_STATED, derive_access, registry_statement
from harvest.events import resolve
from harvest.licenses import LICENSE_REGISTER
from harvest.materialize import build_extras
from harvest.models import Event

IDENTITY = "10.5072/example.55"
CC_BY = "http://creativecommons.org/licenses/by/4.0/"


def scraped(system: str, source: dict[str, Any], at: str = "2026-12-01T00:00:00Z") -> Event:
    return Event(
        observed_at=at,
        event_type="scraped",
        identity_key=IDENTITY,
        source_key=f"{system}-key",
        source_system=system,
        source_id=f"{system}-id",
        source={"title": "A work", **source},
        actor=f"harvest/{system}",
    )


def curator(local: dict[str, Any], at: str = "2026-12-02T00:00:00Z") -> Event:
    return Event(
        observed_at=at,
        event_type="annotated",
        identity_key=IDENTITY,
        local=local,
        actor="curator:test",
        note="the curator's reason",
    )


def access(*events: Event):
    return derive_access(resolve(IDENTITY, events=list(events)))


def github(license_id: str | None, **more: Any) -> Event:
    source: dict[str, Any] = {"publisher": "GitHub", "resource_kind": "software", **more}
    if license_id is not None:
        source["license_id"] = license_id
    return scraped("github", source)


def datacite(rights_list: list[dict] | None = None, license_id: str = "notspecified") -> Event:
    extra = {"rights_list": rights_list} if rights_list else {}
    return scraped("datacite", {"license_id": license_id, "extra": extra})


def crossref(entries: list[dict] | None, license_id: str = "cc-by") -> Event:
    extra = {"crossref_type": "journal-article"}
    if entries is not None:
        extra["crossref_license"] = entries
    return scraped("crossref", {"license_id": license_id, "extra": extra})


def vor(delay: int = 0, url: str = CC_BY, version: str = "vor") -> dict[str, Any]:
    return {"URL": url, "content-version": version, "delay-in-days": delay}


class TestGitHubTakesAccessFromItsLicence:
    """The user's decision: a licence the register marks open means open; being
    public means nothing, because every repository the harvest sees is public."""

    def test_an_mit_licence_reads_open_with_the_licence_as_its_basis(self) -> None:
        result = access(github("mit"))
        assert result.status == "open"
        assert "MIT License" in result.basis
        assert result.basis.startswith("Derived by the catalogue from the licence: GitHub")
        assert result.provenance.extraction_method == "pattern"
        assert result.provenance.source_system == "github"

    def test_no_licence_reads_not_stated(self) -> None:
        result = access(github("notspecified"))
        assert result.status == NOT_STATED
        assert result.basis.startswith("GitHub states no licence for this repository")
        assert "not from its being public" in result.basis
        assert result.provenance is None

    def test_the_old_public_means_open_in_the_log_is_not_read(self) -> None:
        """Every GitHub event written before #55 says ``access_status: open``."""
        result = access(github(None, access_status="open"))
        assert result.status == NOT_STATED

    def test_a_licence_that_is_not_open_is_named_and_reads_not_stated(self) -> None:
        result = access(github("cc-nc"))
        assert result.status == NOT_STATED
        assert LICENSE_REGISTER["cc-nc"].title in result.basis
        assert "which is not an open licence" in result.basis


class TestTheRepositoryComesFirst:
    def test_zenodo_is_believed_over_datacite_whatever_the_precedence(self) -> None:
        """DataCite outranks Zenodo in sources.yaml, but Zenodo holds the work."""
        result = access(
            datacite([{"rights": "Open Access", "rightsUri": "info:eu-repo/semantics/openAccess"}]),
            scraped("zenodo", {"access_status": "restricted"}),
        )
        assert result.status == "restricted"
        assert result.basis == "Stated by Zenodo, the repository that holds the work."
        assert result.provenance.model_dump(exclude_none=True) == {
            "extraction_method": "api",
            "source_system": "zenodo",
        }

    @pytest.mark.parametrize(
        "system,status,label",
        [("osti", "open", "OSTI"), ("wdh", "registration-required", "Wind Data Hub")],
    )
    def test_osti_and_the_wind_data_hub_are_repositories(
        self, system: str, status: str, label: str
    ) -> None:
        result = access(scraped(system, {"access_status": status}))
        assert result.status == status
        assert result.basis == f"Stated by {label}, the repository that holds the work."

    def test_a_repository_that_says_unknown_has_stated_nothing(self) -> None:
        result = access(scraped("zenodo", {"access_status": "unknown"}), datacite(license_id="cc-by"))
        assert result.status == "open"
        assert result.provenance.source_system == "datacite"


class TestTheRegistryStatesIt:
    @pytest.mark.parametrize(
        "entry,status",
        [
            ({"rightsUri": "info:eu-repo/semantics/openAccess"}, "open"),
            ({"rightsUri": "info:eu-repo/semantics/embargoedAccess"}, "embargoed"),
            ({"rightsUri": "info:eu-repo/semantics/restrictedAccess"}, "restricted"),
            ({"rights": "info:eu-repo/semantics/closedAccess"}, "restricted"),
            ({"rightsUri": "http://purl.org/coar/access_right/c_abf2"}, "open"),
            ({"rightsUri": "https://purl.org/coar/access_right/c_f1cf/"}, "embargoed"),
            ({"rightsUri": "http://purl.org/coar/access_right/c_16ec"}, "restricted"),
            ({"rightsUri": "http://purl.org/coar/access_right/c_14cb"}, "metadata-only"),
            ({"rights": "Open Access"}, "open"),
            ({"rights": "open access."}, "open"),
        ],
    )
    def test_each_access_term(self, entry: dict, status: str) -> None:
        assert registry_statement([entry])[0] == status

    def test_a_licence_is_not_an_access_statement(self) -> None:
        assert registry_statement([{"rights": "Creative Commons Attribution 4.0 International"}]) is None
        assert registry_statement(None) is None

    def test_the_words_are_quoted_before_the_uri(self) -> None:
        result = access(datacite([{"rights": "Open Access", "rightsUri": "info:eu-repo/semantics/openAccess"}]))
        assert result.status == "open"
        assert result.basis.endswith("gives the access as “Open Access”.")
        assert result.provenance.extraction_method == "api"
        assert result.provenance.source_system == "datacite"

    def test_the_registry_comes_before_the_licence(self) -> None:
        result = access(datacite([{"rightsUri": "info:eu-repo/semantics/closedAccess"}], license_id="cc-by"))
        assert result.status == "restricted"


class TestTheCurator:
    def test_a_curator_states_what_no_source_does(self) -> None:
        result = access(crossref(None, license_id="notspecified"), curator({"access_status": "registration-required"}))
        assert result.status == "registration-required"
        assert result.basis.startswith("Set by a curator")
        assert result.provenance.extraction_method == "curator"

    def test_a_repository_displaces_the_curator(self) -> None:
        """ADR-0038: a source that states a scalar displaces the local value."""
        result = access(scraped("zenodo", {"access_status": "open"}), curator({"access_status": "restricted"}))
        assert result.status == "open"
        assert result.provenance.source_system == "zenodo"

    def test_a_curator_outranks_an_inference(self) -> None:
        result = access(datacite(license_id="cc-by"), curator({"access_status": "restricted"}))
        assert result.status == "restricted"
        assert result.provenance.extraction_method == "curator"


class TestAnOpenLicence:
    @pytest.mark.parametrize("license_id", ["cc-by", "cc-zero", "cc-by-sa", "odc-by"])
    def test_an_open_licence_in_datacite_is_open(self, license_id: str) -> None:
        result = access(datacite(license_id=license_id))
        assert result.status == "open"
        assert LICENSE_REGISTER[license_id].title in result.basis
        assert result.provenance.model_dump(exclude_none=True) == {
            "extraction_method": "pattern",
            "source_system": "datacite",
        }

    @pytest.mark.parametrize("license_id", ["cc-nc", "cc-nc-nd", "cc-by-nd", "other-closed", "notspecified"])
    def test_a_licence_that_is_not_open_proves_nothing(self, license_id: str) -> None:
        result = access(datacite(license_id=license_id))
        assert result.status == NOT_STATED
        assert result.provenance is None

    def test_crossref_counts_the_version_of_record_from_publication(self) -> None:
        result = access(crossref([vor(0)]))
        assert result.status == "open"
        assert "from the day of publication" in result.basis
        assert result.provenance.source_system == "crossref"

    @pytest.mark.parametrize(
        "entries",
        [
            [vor(365)],
            [vor(0, version="am")],
            [vor(0, version="tdm")],
            [vor(0, url="https://example.org/publisher-terms")],
            [],
        ],
        ids=["a-year-late", "accepted-manuscript", "text-mining", "not-an-open-licence", "none"],
    )
    def test_crossref_counts_nothing_else(self, entries: list[dict]) -> None:
        result = access(crossref(entries))
        assert result.status == NOT_STATED

    def test_a_crossref_record_harvested_before_the_licence_was_kept_says_why(self) -> None:
        """MAPPING_VERSION 2 kept the licence URL but not its delay: no evidence yet."""
        result = access(crossref(None))
        assert result.status == NOT_STATED
        assert "Crossref does not say that its licence" in result.basis

    def test_a_licence_only_iea_wind_org_read_is_not_evidence(self) -> None:
        """Its licence is the registry's, re-read and misattributed (F1); #53 fixes it."""
        result = access(scraped("ieawind", {"license_id": "cc-by", "access_status": "open"}))
        assert result.status == NOT_STATED
        assert "by way of iea-wind.org" in result.basis


class TestNeverInferRestricted:
    @pytest.mark.parametrize("license_id", sorted(LICENSE_REGISTER))
    @pytest.mark.parametrize("system", ["datacite", "crossref", "github", "ieawind"])
    def test_a_licence_makes_a_record_open_or_not_stated_and_nothing_else(
        self, system: str, license_id: str
    ) -> None:
        source: dict[str, Any] = {"license_id": license_id}
        if system == "crossref":
            source["extra"] = {"crossref_license": [vor(0, url=LICENSE_REGISTER[license_id].url or "x")]}
        result = access(scraped(system, source))
        assert result.status in {"open", NOT_STATED}


class TestTheBasisIsOneSentence:
    @pytest.mark.parametrize(
        "events",
        [
            [github("mit")],
            [github("notspecified")],
            [github("cc-nc")],
            [scraped("zenodo", {"access_status": "open"})],
            [datacite([{"rights": "Open Access"}])],
            [datacite(license_id="cc-by")],
            [datacite(license_id="cc-nc-nd")],
            [crossref([vor(0)])],
            [crossref([vor(30)])],
            [scraped("ieawind", {"license_id": "cc-by"})],
            [crossref(None, license_id="notspecified"), curator({"access_status": "restricted"})],
        ],
    )
    def test_it_is_a_sentence(self, events: list[Event]) -> None:
        basis = access(*events).basis
        assert basis[0].isupper() and basis.endswith(".")
        assert "\n" not in basis
        assert len(re.findall(r"[.!?](?:\s|$)", basis)) == 1, basis


class TestTheRecordCarriesIt:
    def extras(self, *events: Event) -> dict[str, str]:
        resolved = resolve(IDENTITY, events=list(events))
        return {entry["key"]: entry["value"] for entry in build_extras(resolved)}

    def test_an_open_record_carries_its_basis_and_its_provenance(self) -> None:
        extras = self.extras(github("mit"))
        assert extras["access_status"] == "open"
        assert "MIT License" in extras["access_basis"]
        assert json.loads(extras["provenance"])["access_status"] == {
            "extraction_method": "pattern",
            "source_system": "github",
        }

    def test_not_stated_is_written_with_its_reason_and_no_provenance(self) -> None:
        """Like the inclusion basis: "nothing states it" is a finding, not a gap."""
        extras = self.extras(github("notspecified", access_status="open"))
        assert extras["access_status"] == NOT_STATED
        assert extras["access_basis"].startswith("GitHub states no licence")
        assert "access_status" not in json.loads(extras.get("provenance", "{}"))


def arxiv(resources: list[dict] | None = None, **more: Any) -> Event:
    """arXiv's description, as its adapter writes it: no ``access_status``."""
    return scraped("arxiv", {"publisher": "arXiv", "resources": resources or [], **more})


PDF = {"url": "https://arxiv.org/pdf/2006.07598v2", "name": "Full text at arXiv", "format": "PDF"}


class TestARepositoryThatServesTheFilesStatesThemOpen:
    """#65: access is decided case by case, from whether the repository that holds
    the work serves its files. Never from which repository it is."""

    def test_arxiv_serving_the_pdf_reads_open_with_arxiv_as_its_basis(self) -> None:
        result = access(arxiv([PDF]), datacite(license_id="other-closed"))
        assert result.status == "open"
        assert result.basis == (
            "Stated by arXiv, the repository that holds the work, which serves its full "
            "text as a PDF."
        )
        assert result.provenance.model_dump(exclude_none=True) == {
            "extraction_method": "api",
            "source_system": "arxiv",
        }

    def test_an_arxiv_paper_with_no_files_states_nothing(self) -> None:
        """A withdrawn paper: arXiv serves no full text of it (fixture ``arx-02``)."""
        result = access(arxiv([]), datacite(license_id="other-closed"))
        assert result.status == NOT_STATED
        assert result.provenance is None

    def test_with_no_files_the_next_rung_decides(self) -> None:
        result = access(arxiv([]), datacite(license_id="cc-by"))
        assert result.status == "open"
        assert result.provenance.source_system == "datacite"
        assert result.provenance.extraction_method == "pattern"

    def test_osti_serving_the_full_text_names_it(self) -> None:
        full_text = {"url": "https://www.osti.gov/servlets/purl/1", "name": "Full text at OSTI"}
        result = access(scraped("osti", {"access_status": "open", "resources": [full_text]}))
        assert result.status == "open"
        assert result.basis == (
            "Stated by OSTI, the repository that holds the work, which serves its full text."
        )

    def test_osti_linking_no_full_text_states_nothing(self) -> None:
        """OSTI indexes articles it does not hold: no copy at OSTI is not "metadata only"."""
        crossref_cc_by = crossref([vor()])
        result = access(scraped("osti", {"access_status": "metadata-only", "resources": []}), crossref_cc_by)
        assert result.status == "open"
        assert result.provenance.source_system == "crossref"
        alone = access(scraped("osti", {"access_status": "metadata-only", "resources": []}))
        assert alone.status == NOT_STATED

    @pytest.mark.parametrize(
        "files,named",
        [
            ([{"url": "https://zenodo.org/records/1/files/a.csv", "name": "a.csv", "format": "csv"}],
             "its file “a.csv”"),
            ([{"url": "https://zenodo.org/records/1/files/a.csv", "name": "a.csv"},
              {"url": "https://zenodo.org/records/1/files/b.pdf", "name": "b.pdf"}],
             "its 2 files, “a.csv” among them"),
        ],
    )
    def test_zenodo_serving_files_names_them(self, files: list[dict], named: str) -> None:
        result = access(scraped("zenodo", {"access_status": "open", "resources": files}))
        assert result.status == "open"
        assert result.basis == f"Stated by Zenodo, the repository that holds the work, which serves {named}."

    def test_a_restriction_the_repository_states_stands_over_its_files(self) -> None:
        files = [{"url": "https://zenodo.org/records/1/files/a.csv", "name": "a.csv"}]
        result = access(scraped("zenodo", {"access_status": "embargoed", "resources": files}))
        assert result.status == "embargoed"
        assert result.basis == "Stated by Zenodo, the repository that holds the work."

    def test_the_wind_data_hubs_dataset_page_is_not_a_file(self) -> None:
        page = [{"url": "https://wdh.energy.gov/ds/a/b", "name": "Dataset page"}]
        result = access(scraped("wdh", {"access_status": "registration-required", "resources": page}))
        assert result.status == "registration-required"
