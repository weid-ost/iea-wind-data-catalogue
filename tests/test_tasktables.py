"""A Task's publication table, reconciled against the catalogue (#41, ``iea-18``).

Each row is matched by its DOI, then by its title, and is never guessed: a row
nothing matches is reported as missing, with its cause, or as unmatched, with
the reason. The adapter keeping the table, and the run reporting it, are tested
with the other iea-wind.org fixtures in ``test_ieawind.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harvest import config
from harvest.extract import main_text
from harvest.identity import slug_for_identity
from harvest.runreport import RunReport
from harvest.tasktables import load_records, read_tables, reconcile

FIXTURES = config.fixtures_dir() / "ieawind"


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


IEA18 = load("iea-18-task-table-coverage")
PAGE = IEA18["page_url"]


def text_of(raw: str) -> str:
    return main_text((FIXTURES / raw).read_text(encoding="utf-8"))


def record(key: str, title: str, **extras: str) -> dict:
    """A materialised record, reduced to what the reconciliation reads."""
    values = {"identity_key": key, "inclusion_basis": "direct", "doi": key, **extras}
    return {
        "name": slug_for_identity(key),
        "title": title,
        "extras": [{"key": k, "value": v} for k, v in sorted(values.items())],
    }


def merged(key: str, title: str, into: str) -> dict:
    """A version record folded into another (ADR-0042). It displays its concept DOI."""
    return record(key, title, doi=into, suppressed="true", merged_into=into)


def coverage(rows: list[dict], records: list[dict], **causes) -> dict:
    [table] = reconcile([{"url": PAGE, "iea_task": ["task-43"], "rows": rows}], records, **causes)
    return table


def outcome(row: dict, records: list[dict], **causes) -> tuple[str, dict]:
    table = coverage([row], records, **causes)
    if table["held"]:
        return "held", {}
    for name in ("held_under_another_doi", "missing", "unmatched"):
        if table[name]:
            return name, table[name][0]
    raise AssertionError("a row must land somewhere")


# ---------------------------------------------------------------------------
# Reading the table from the page's main text
# ---------------------------------------------------------------------------


class TestReadingATable:
    def test_iea18_every_row_is_read_in_page_order(self) -> None:
        assert read_tables(text_of(IEA18["raw"])) == IEA18["expected_rows"]

    def test_a_doi_only_in_the_url_cell_is_the_rows_doi(self) -> None:
        rows = {row["title"]: row for row in read_tables(text_of(IEA18["raw"]))}
        assert rows["Knowledge Engineering for Wind Energy"]["doi"] == "10.5072/iea-18.1000"

    def test_the_task_43_capture_has_37_rows_32_with_a_doi(self) -> None:
        """The table #11 asked about, as captured on 31 August 2026 (``iea-01``)."""
        rows = read_tables(text_of(load("iea-01-canonical")["pages"][0]))
        assert len(rows) == 37
        assert sum(1 for row in rows if "doi" in row) == 32
        assert all(row["title"] for row in rows)

    def test_a_table_with_no_title_or_doi_column_is_not_citations(self) -> None:
        """Task 52's deliverables table and Task 25's member list (live, 15 December 2026)."""
        text = (
            "| No. | Deliverable | Lead Organization | Month Due |\n"
            "|---|---|---|---|\n"
            "| D1.1 | State of the art report on 10.5072/x.1 | DTU | 12 |\n"
        )
        assert read_tables(text) == []

    def test_a_linked_title_reads_as_its_text(self) -> None:
        text = (
            "| Title | DOI |\n|---|---|\n"
            "| [Grand challenges in wind energy](https://example.org/gc) | 10.5072/x.1 |\n"
        )
        assert read_tables(text) == [{"title": "Grand challenges in wind energy", "doi": "10.5072/x.1"}]

    def test_every_table_on_a_page_is_read(self) -> None:
        text = (
            "Reports\n| Title | DOI |\n|---|---|\n| One | 10.5072/x.1 |\n"
            "Talks, listed below.\n"
            "| Publication Title | Link |\n|:--|:--|\n| Two | https://doi.org/10.5072/x.2 |\n"
        )
        assert read_tables(text) == [
            {"title": "One", "doi": "10.5072/x.1"},
            {"title": "Two", "doi": "10.5072/x.2"},
        ]

    def test_prose_and_empty_rows_give_nothing(self) -> None:
        assert read_tables("A list in prose: Smith (2024), doi:10.5072/x.1.") == []
        assert read_tables("| Title | DOI |\n|---|---|\n| | |\n") == []
        assert read_tables("") == []


# ---------------------------------------------------------------------------
# iea-18: the fixture pins every outcome
# ---------------------------------------------------------------------------


class TestIea18TheFixtureReconciles:
    def test_the_coverage_is_the_pinned_coverage(self) -> None:
        assert reconcile(
            [{"url": PAGE, "iea_task": IEA18["expected_iea_task"], "rows": IEA18["expected_rows"]}],
            IEA18["catalogue"],
            dropped=IEA18["dropped_dois"],
        ) == [IEA18["expected_coverage"]]

    def test_it_pins_held_held_under_another_doi_missing_and_unmatched(self) -> None:
        table = IEA18["expected_coverage"]
        assert table["held"] == 2
        assert {row["matched_by"] for row in table["held_under_another_doi"]} == {
            "merge", "version", "title"
        }
        assert [row["cause"].split(":")[0] for row in table["missing"]] == [
            "dropped this run", "suppressed by a curator"
        ]
        assert [row.get("doi") for row in table["unmatched"]] == ["10.5072/iea-18.101", None]

    def test_the_figure_counts_only_rows_with_a_doi(self) -> None:
        table = IEA18["expected_coverage"]
        assert (table["rows"], table["rows_with_doi"], table["rows_with_doi_held"]) == (10, 8, 5)


# ---------------------------------------------------------------------------
# Matching: by DOI first, then by title, never guessed
# ---------------------------------------------------------------------------


class TestMatching:
    CONCEPT, VERSION = "10.5072/m.100", "10.5072/m.101"

    def test_a_version_doi_is_found_by_its_own_record_not_by_the_doi_it_displays(self) -> None:
        """A merged version record displays its concept DOI; the row is still found by the
        version's own identity, as merged, not by luck of the title."""
        records = [
            merged(self.VERSION, "Uncertainty and metadata", into=self.CONCEPT),
            record(self.CONCEPT, "Uncertainty and metadata"),
        ]
        assert outcome({"title": "Uncertainty and metadata", "doi": self.CONCEPT}, records)[0] == "held"
        assert outcome({"title": "Uncertainty and metadata", "doi": self.VERSION}, records) == (
            "held_under_another_doi",
            {"title": "Uncertainty and metadata", "doi": self.VERSION,
             "held_as": self.CONCEPT, "matched_by": "merge"},
        )

    def test_a_chain_of_merges_is_followed_to_the_listed_record(self) -> None:
        records = [
            merged("10.5072/m.102", "Gap analysis", into=self.VERSION),
            merged(self.VERSION, "Gap analysis", into=self.CONCEPT),
            record(self.CONCEPT, "Gap analysis"),
        ]
        assert outcome({"title": "Gap analysis", "doi": "10.5072/m.102"}, records)[1]["held_as"] == self.CONCEPT

    def test_a_cycle_of_merges_ends_and_is_reported(self) -> None:
        records = [merged("10.5072/m.1", "A", into="10.5072/m.2"), merged("10.5072/m.2", "A", into="10.5072/m.1")]
        assert outcome({"title": "", "doi": "10.5072/m.1"}, records) == (
            "missing",
            {"title": "", "doi": "10.5072/m.1", "cause": "merged into 10.5072/m.2, which is not listed"},
        )

    def test_a_title_two_listed_records_share_is_not_guessed(self) -> None:
        records = [record("10.5072/t.1", "e-WindLidar Toolbox"), record("10.5072/t.2", "e-WindLidar toolbox")]
        assert outcome({"title": "e-WindLidar Toolbox"}, records) == (
            "unmatched",
            {"title": "e-WindLidar Toolbox",
             "reason": "2 listed records have this title: 10.5072/t.1, 10.5072/t.2"},
        )

    def test_a_title_held_only_by_an_unlisted_record_is_not_held(self) -> None:
        records = [record("10.5072/t.1", "Wind O&M webinar", inclusion_basis="none")]
        assert outcome({"title": "Wind O&M webinar"}, records)[0] == "unmatched"

    @pytest.mark.parametrize(
        ("row_title", "record_title"),
        [
            ("IEA-Task-43/digital_wra_data_standard: 1.3.0-2024.03",
             "IEA-Task-43/digital_wra_data_standard: 1.4.0-2025.01"),
            ("OpenOA: An Open-Source Codebase For Operational Analysis of Wind Farms", "OpenOA"),
            ("Schema, Taxonomies, and Wind I/O", "Schema, taxonomies and Wind I/O"),
            ("Definition of the IEA 15-Megawatt Offshore Reference Wind Turbine",
             "IEA 15-MW Offshore Reference Wind Turbine"),
        ],
    )
    def test_a_version_or_subtitle_is_the_same_work(self, row_title: str, record_title: str) -> None:
        records = [record("10.5072/w.1", record_title)]
        assert outcome({"title": row_title, "doi": "10.5072/w.1"}, records)[0] == "held"

    @pytest.mark.parametrize(
        ("row_title", "record_title"),
        [
            # The six rows of the 31 August 2026 Task 43 table (iea-01) whose DOI
            # was another work's, against that work's title.
            ("Enabling Risk-Based Maintenance for Blades through Digitalisation",
             "Progress in the Development of a Damage Growth Model for Leading Edge Erosion "
             "Incorporating Inspection Data"),
            ("Wind O&M Digitalization Maturity Model",
             "Leveraging Digitalization to Reduce Blade O&M Costs from IEA Task 43"),
            ("Utilizing Digitalization through Heuristic Risk-Based Blade Maintenance for Leading "
             "Edge Erosion", "Wind O&M Digitalization Maturity Model"),
            ("Wind Energy as a Use Case for General Energy System Integration",
             "Guiding principles for a resilience-enabling environment"),
            ("e-WindLidar Toolbox",
             "FIG. 9 in Typification of Primula L. taxa names (Primulaceae), described in "
             "Hortus Malabaricus"),
            ("Proceedings of the IEA Wind Topical Expert Meeting #92 on Wind Energy and "
             "Digitalization", "Ennomini Duponchel 1845"),
        ],
    )
    def test_another_works_doi_is_not_trusted(self, row_title: str, record_title: str) -> None:
        records = [record("10.5072/w.1", record_title)]
        assert outcome({"title": row_title, "doi": "10.5072/w.1"}, records) == (
            "unmatched",
            {"title": row_title, "doi": "10.5072/w.1",
             "reason": f"the catalogue lists 10.5072/w.1 as “{record_title}”"},
        )

    def test_a_wrong_doi_row_is_still_held_by_its_title(self) -> None:
        records = [
            record("10.5072/w.1", "Wind O&M Digitalization Maturity Model"),
            record("10.5072/w.2", "Leveraging Digitalization to Reduce Blade O&M Costs from IEA Task 43"),
        ]
        assert outcome({"title": "Wind O&M Digitalization Maturity Model", "doi": "10.5072/w.2"}, records) == (
            "held_under_another_doi",
            {"title": "Wind O&M Digitalization Maturity Model", "doi": "10.5072/w.2",
             "held_as": "10.5072/w.1", "matched_by": "title"},
        )


# ---------------------------------------------------------------------------
# Why a row is missing
# ---------------------------------------------------------------------------


class TestTheCauseOfAMissingRow:
    DOI = "10.5072/c.1"
    ROW = {"title": "Wind farm flow control", "doi": DOI}

    def cause(self, records: list[dict], **causes) -> str:
        name, entry = outcome(self.ROW, records, **causes)
        assert name == "missing"
        return entry["cause"]

    def test_not_in_the_catalogue(self) -> None:
        assert self.cause([]) == "not in the catalogue"

    def test_dropped_this_run(self) -> None:
        dropped = [{"context": PAGE, "doi": self.DOI.upper(), "reason": "rate-limited"}]
        assert self.cause([], dropped=dropped) == "dropped this run: rate-limited"

    def test_deferred_by_the_cap_on_writes(self) -> None:
        assert self.cause([], deferred=[self.DOI]) == (
            "deferred: over this run's cap on writes, so the next run writes it"
        )

    def test_suppressed_by_a_curator(self) -> None:
        records = [record(self.DOI, "Wind farm flow control", suppressed="true",
                          suppressed_reason="Not IEA Wind work.")]
        assert self.cause(records) == "suppressed by a curator: Not IEA Wind work."

    def test_merged_into_a_record_that_is_not_listed(self) -> None:
        records = [merged(self.DOI, "Wind farm flow control", into="10.5072/c.0"),
                   record("10.5072/c.0", "Wind farm flow control", inclusion_basis="none")]
        assert self.cause(records) == "merged into 10.5072/c.0, which is not listed"

    def test_out_of_scope(self) -> None:
        records = [record(self.DOI, "Wind farm flow control", inclusion_basis="none",
                          inclusion_evidence="No IEA Wind attribution.")]
        assert self.cause(records) == "not listed: No IEA Wind attribution."


# ---------------------------------------------------------------------------
# The run report
# ---------------------------------------------------------------------------


class TestTheRunReport:
    def test_each_table_is_reported_and_a_shortfall_is_noticed(self) -> None:
        report = RunReport()
        report.add_task_tables([IEA18["expected_coverage"]])
        payload = report.as_dict()

        assert payload["task_tables"] == [IEA18["expected_coverage"]]
        [notice] = payload["notices"]
        assert {key: notice[key] for key in IEA18["expected_notice"]} == IEA18["expected_notice"]
        assert "holds 5 of the 8 rows with a DOI" in notice["detail"]

    def test_rows_without_a_doi_raise_no_notice(self) -> None:
        """A video or a talk the catalogue has no record of is reported, not noticed."""
        table = coverage([{"title": "One", "doi": "10.5072/x.1"}, {"title": "A webinar"}],
                         [record("10.5072/x.1", "One")])
        assert (table["rows_with_doi_held"], len(table["unmatched"])) == (1, 1)
        report = RunReport()
        report.add_task_tables([table])
        assert report.as_dict()["notices"] == []

    def test_a_run_that_read_no_table_reports_none(self) -> None:
        assert RunReport().as_dict()["task_tables"] == []


def test_load_records_reads_the_materialised_records(tmp_path: Path) -> None:
    assert load_records(tmp_path / "absent") == []
    for item in (record("10.5072/r.2", "Two"), record("10.5072/r.1", "One")):
        (tmp_path / f"{item['name']}.json").write_text(json.dumps(item), encoding="utf-8")
    assert [item["title"] for item in load_records(tmp_path)] == ["One", "Two"]
