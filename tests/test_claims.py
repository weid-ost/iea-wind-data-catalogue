"""The claims that place a work, and the Tasks its own metadata names (#59).

ADR-0043 §3 as amended: every route, every Task a work's own title, keywords or
publisher names, every annotation and every citation is a claim with a label, a
link a reader can open and, when it supports one, a Task. ``inclusion_evidence``
is rendered from them, and every Task on a record has at least one.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from harvest import config
from harvest.claims import collect, known_tasks, named_tasks, render_evidence
from harvest.events import record_scrape, resolve

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tests"))

import test_crosscutting as cross  # noqa: E402


class TestOneTaskNameMatcher:
    """The one matcher every source shares, replacing DataCite's, Crossref's and OSTI's."""

    @pytest.mark.parametrize(
        "text, expected",
        [
            ("IEA Wind Task 43", ["task-43"]),
            ("IEA Wind TCP Task 49: Reference Site Conditions", ["task-49"]),
            ("IEA-Wind Task 43 digitalisation", ["task-43"]),
            ("run under the International Energy Agency (IEA) Wind Task 30", ["task-30"]),
            ("activities in the IEA Wind TCT Task 25", ["task-25"]),
            ("IEA Wind Task 25/63 reporting", ["task-25"]),
            ("IEA Wind Technology Collaboration Programme Task 11", ["task-11"]),
            ("IEA Wind Energy Task 37 - System Engineering", ["task-37"]),
            ("IEA Wind Task 32 and Task 37", ["task-32", "task-37"]),
            ("IEA Task 32", ["task-32"]),
            ("iea-task-43", ["task-43"]),
            ("IEAWindTask52", ["task-52"]),
        ],
    )
    def test_it_reads_every_spelling_the_sources_use(self, text: str, expected: list[str]) -> None:
        assert known_tasks(named_tasks(text)) == expected

    @pytest.mark.parametrize(
        "text",
        [
            "the IEA-Wind 15MW Reference Wind Turbine",
            "the IEA Wind 15 MW Reference Wind Turbine",
            "a new IEA Wind Task with a much broader scope",
            "Task 49 without the programme name",
            "IEA PVPS Task 13",
            "IEA Wind Task 2023",
            "17 WIND ENERGY",
        ],
    )
    def test_it_reads_nothing_that_is_not_an_iea_wind_task(self, text: str) -> None:
        assert known_tasks(named_tasks(text)) == []

    def test_a_bare_task_counts_when_the_work_names_iea_wind(self) -> None:
        assert named_tasks("Task 25 Summary Report") == []
        assert named_tasks("Task 25 Summary Report", about_iea_wind=True) == ["task-25"]

    def test_renumbered_tasks_resolve_to_the_current_group(self) -> None:
        assert known_tasks(named_tasks("IEA Wind Task 19 cold climates")) == ["task-54"]
        assert known_tasks(named_tasks("IEA Wind Task 34 WREN")) == ["task-59"]
        assert known_tasks(named_tasks("IEA Wind Task 63")) == ["task-25"]

    def test_an_unknown_task_is_dropped_not_guessed(self) -> None:
        """scrape-02: a group groups.yaml does not know fails the CKAN gate."""
        assert named_tasks("IEA Wind Task 23") == ["task-23"]
        assert known_tasks(named_tasks("IEA Wind Task 23")) == []

    def test_first_mention_order_is_kept_and_repeats_dropped(self) -> None:
        assert named_tasks("IEA Wind Task 43 and IEA Wind Task 25 and IEA Wind Task 43") == [
            "task-43", "task-25"
        ]

    def test_no_adapter_keeps_a_matcher_of_its_own(self) -> None:
        for name in ("datacite", "crossref", "osti"):
            text = (REPO / "harvest" / "adapters" / f"{name}.py").read_text(encoding="utf-8")
            assert "_TASK_RE" not in text and "iea_task_candidates" not in text, name


@pytest.fixture(scope="module")
def records(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict]:
    """x-38, replayed and materialised once."""
    _, raw = cross.load("x-38-tasks-from-own-metadata")
    root = cross.build_root(tmp_path_factory.mktemp("x36"))
    cross.replay(raw, root)
    out = {}
    for name, package in cross.materialised(root).items():
        extras = {extra["key"]: extra["value"] for extra in package["extras"]}
        out[name] = {
            "tasks": json.loads(extras.get("iea_task", "[]")),
            "claims": json.loads(extras.get("claims", "[]")),
            "basis": extras["inclusion_basis"],
            "evidence": extras["inclusion_evidence"],
            "groups": [group["name"] for group in package["groups"]],
            "task_provenance": json.loads(extras["provenance"]).get("iea_task"),
        }
    return out


class TestTasksFromTheWorksOwnMetadata:
    """x-38: every authority's title, keywords and publisher are read."""

    @pytest.mark.parametrize(
        "name, task, label",
        [
            ("doi-10-1088-1742-6596-3224-4-042046", "task-47", "Its keywords name Task 47"),
            ("doi-10-5194-wes-11-4521-2026", "task-46", "Its title names Task 46"),
            ("doi-10-5281-zenodo-20211172", "task-49", "Its publisher names Task 49"),
            ("osti-1891471", "task-25", "Its title names Task 25"),
            ("github-example-lab-wind-metadata-tools", "task-43", "Its keywords name Task 43"),
        ],
    )
    def test_the_task_is_carried_with_a_pattern_claim(
        self, records: dict[str, dict], name: str, task: str, label: str
    ) -> None:
        record = records[name]
        assert task in record["tasks"] and task in record["groups"]
        [claim] = [claim for claim in record["claims"] if claim["label"] == label]
        assert claim["task"] == task
        assert claim["provenance"] == "pattern"
        assert claim["url"].startswith("https://")

    def test_a_task_the_metadata_names_is_grounds_on_its_own(self, records: dict[str, dict]) -> None:
        """Found only through a retired query, it is listed for its own keywords."""
        record = records["doi-10-1088-1742-6596-3224-4-042046"]
        assert record["basis"] == "direct"
        assert record["evidence"] == "Its keywords name Task 47."

    def test_an_unknown_task_gives_no_task_and_no_claim(self, records: dict[str, dict]) -> None:
        record = records["doi-10-13140-2-1-3576-5768"]
        assert record["tasks"] == [] and record["groups"] == []
        assert not any(claim.get("task") for claim in record["claims"])


class TestTheTaskProvenanceFollowsTheClaims:
    """#54 meets #59: the Tasks shown are the claims', so their provenance is too.

    ``resolve()`` attributes the union the sources stated; a Task only the
    work's own metadata names was stated by no source, and showing it without
    the ``pattern`` badge would pass a match off as a statement (ADR-0028).
    """

    @pytest.mark.parametrize(
        "name",
        [
            "doi-10-1088-1742-6596-3224-4-042046",
            "doi-10-5194-wes-11-4521-2026",
            "doi-10-5281-zenodo-20211172",
            "osti-1891471",
            "github-example-lab-wind-metadata-tools",
        ],
    )
    def test_a_task_only_the_metadata_names_is_badged_pattern(
        self, records: dict[str, dict], name: str
    ) -> None:
        assert records[name]["task_provenance"] == {"extraction_method": "pattern"}

    def test_no_task_shown_means_no_task_provenance(self, records: dict[str, dict]) -> None:
        assert records["doi-10-13140-2-1-3576-5768"]["task_provenance"] is None

    def test_a_stated_union_stands_when_every_task_was_stated(self) -> None:
        from harvest.materialize import task_provenance

        stated = {"extraction_method": "api", "source_systems": ["zenodo", "ieawind"]}
        claims = [{"label": "In the Task 43 Zenodo community", "task": "task-43", "provenance": "api"},
                  {"label": "Its title names Task 43", "task": "task-43", "provenance": "pattern"}]
        assert task_provenance(stated, {"task-43"}, claims) == stated

    def test_a_matched_task_beside_stated_ones_weakens_the_method(self) -> None:
        from harvest.materialize import task_provenance

        stated = {"extraction_method": "api", "source_systems": ["zenodo"]}
        claims = [{"label": "In the Task 43 Zenodo community", "task": "task-43", "provenance": "api"},
                  {"label": "Its title names Task 49", "task": "task-49", "provenance": "pattern"}]
        assert task_provenance(stated, {"task-43"}, claims) == {
            "extraction_method": "pattern", "source_systems": ["zenodo"]}

    def test_a_model_inferred_task_keeps_its_badge(self) -> None:
        from harvest.materialize import task_provenance

        stated = {"extraction_method": "llm", "source_systems": ["ieawind"], "model": "m", "confidence": 0.7}
        claims = [{"label": "Its title names Task 49", "task": "task-49", "provenance": "pattern"}]
        assert task_provenance(stated, {"task-43"}, claims + [
            {"label": "x", "task": "task-43", "provenance": "llm"}]) == stated


class TestTheClaimsSayWhyOpenOAIsHere:
    """#10: OpenOA shows Task 43, and nothing on its page said why (x-35)."""

    def test_its_claims_name_the_community_and_the_task_page(self, tmp_path: Path) -> None:
        _, raw = cross.load("x-35-one-key-per-artifact")
        root = cross.build_root(tmp_path)
        cross.replay(raw, root)
        package = cross.materialised(root)["doi-10-5281-zenodo-4549875"]
        extras = {extra["key"]: extra["value"] for extra in package["extras"]}
        claims = {claim["label"]: claim for claim in json.loads(extras["claims"])}

        community = claims["In the Task 43 Zenodo community"]
        assert community["url"] == "https://zenodo.org/communities/iea_wind_task_43"
        assert community["task"] == "task-43" and community["provenance"] == "api"
        page = claims["On the Task 43 publications page"]
        assert page["url"].startswith("https://iea-wind.org/task43/")
        assert page["task"] == "task-43"
        assert extras["inclusion_evidence"].startswith(
            "In the Task 43 Zenodo community; on the Task 43 publications page"
        )


class TestAnnotationsAreClaims:
    def test_a_curators_task_is_a_curator_claim(self, tmp_path: Path) -> None:
        _, raw = cross.load("x-02-annotation-survives")
        root = cross.build_root(tmp_path)
        cross.replay(raw, root)
        package = cross.materialised(root)["doi-10-5281-zenodo-2000001"]
        extras = {extra["key"]: extra["value"] for extra in package["extras"]}
        [claim] = [c for c in json.loads(extras["claims"]) if c.get("task") == "task-31"]
        assert claim["label"] == "A curator attributes it to Task 31"
        assert claim["provenance"] == "curator"
        assert claim["url"].endswith("/data/annotations/doi-10-5281-zenodo-2000001.yaml")

    def test_a_reconciler_promotion_names_whose_metadata_it_was(self, tmp_path: Path) -> None:
        """Promotions written before #59 stay in the log, and keep a claim."""
        from harvest.events import annotate
        from harvest.models import FieldProvenance

        key = "10.5281/zenodo.4242"
        record_scrape(key, "datacite", key, "k1", {
            "title": "A dataset", "doi": key, "extra": {"iea_task_candidates": ["task-43"]},
        }, events_dir=tmp_path, observed_at="2026-01-01T00:00:00Z")
        annotate(key, {"iea_task": ["task-43"]},
                 provenance={"iea_task": FieldProvenance(extraction_method="pattern")},
                 actor="reconcile", events_dir=tmp_path, observed_at="2026-01-02T00:00:00Z")
        [claim] = collect(key, resolve(key, events_dir=tmp_path))
        assert claim == {
            "label": "Its DataCite record names Task 43",
            "url": f"https://commons.datacite.org/doi.org/{key}",
            "task": "task-43", "provenance": "pattern", "basis": "direct",
        }


class TestARenamedOrgKeepsItsTasks:
    """#31 meets #59: IEA-Task-43 is now iea-wind-digitalisation (``renamed_from``).

    The repositories the catalogue found under the former login carry the
    route ``org:IEA-Task-43``. Their Task 43 must keep its organisation claim,
    with a link that answers; what the org publishes now is Task 66's.
    """

    def claims(self, tmp_path: Path, owner: str, route: str) -> list[dict]:
        key = f"github|{owner.lower()}/tool"
        record_scrape(key, "github", f"{owner}/tool", "k1", {"title": "A tool"},
                      discovered_via=[route], events_dir=tmp_path,
                      observed_at="2026-01-01T00:00:00Z")
        return collect(key, resolve(key, events_dir=tmp_path))

    def test_the_former_logins_route_still_claims_its_task(self, tmp_path: Path) -> None:
        [claim] = self.claims(tmp_path, "IEA-Task-43", "org:IEA-Task-43")
        assert claim == {
            "label": "In the Task 43 GitHub organisation IEA-Task-43 (now iea-wind-digitalisation)",
            "url": "https://github.com/iea-wind-digitalisation",
            "task": "task-43", "provenance": "api", "basis": "direct",
            "route": "org:IEA-Task-43", "system": "github", "first_seen": "2026-01-01T00:00:00Z",
        }

    def test_the_org_under_its_new_login_claims_its_own_task(self, tmp_path: Path) -> None:
        [claim] = self.claims(tmp_path, "iea-wind-digitalisation", "org:iea-wind-digitalisation")
        assert claim["task"] == "task-66"
        assert claim["url"] == "https://github.com/iea-wind-digitalisation"


class TestARouteClaimSaysWhichRouteAndSinceWhen:
    """#39: the Not included page lists each record's routes, with the date each
    first found it, and says why a route does not count (fixtures x-13, x-29)."""

    def test_a_generic_route_is_discounted_as_generic(self, tmp_path: Path) -> None:
        key = "github|someone/wind-game"
        for day, sha in (("01", "k1"), ("08", "k2")):
            record_scrape(key, "github", "someone/wind-game", sha, {"title": "A wind farm game"},
                          discovered_via=["topic:wind-energy"], events_dir=tmp_path,
                          observed_at=f"2026-01-{day}T00:00:00Z")
        [claim] = collect(key, resolve(key, events_dir=tmp_path), generic={"topic:wind-energy"})
        assert claim["basis"] == "none"
        assert (claim["route"], claim["system"]) == ("topic:wind-energy", "github")
        assert claim["first_seen"] == "2026-01-01T00:00:00Z"
        assert claim["discounted"] == "generic"

    def test_each_source_dates_its_own_route_and_only_the_retired_one_is_discounted(
        self, tmp_path: Path
    ) -> None:
        key = "10.5072/osti.1"
        record_scrape(key, "osti", "1", "k1", {"title": "A report", "doi": key},
                      discovered_via=['query:"IEA Wind Task"'], events_dir=tmp_path,
                      observed_at="2026-01-01T00:00:00Z")
        record_scrape(key, "datacite", key, "k2", {"title": "A report", "doi": key},
                      discovered_via=['query:"IEA Wind Task"'], events_dir=tmp_path,
                      observed_at="2026-02-01T00:00:00Z")
        claims = collect(key, resolve(key, events_dir=tmp_path),
                         retired={"osti": {'query:"IEA Wind Task"'}})
        by_system = {claim["system"]: claim for claim in claims}
        assert by_system["osti"]["first_seen"] == "2026-01-01T00:00:00Z"
        assert by_system["osti"]["discounted"] == "retired"
        assert by_system["datacite"]["first_seen"] == "2026-02-01T00:00:00Z"
        assert "discounted" not in by_system["datacite"]

    def test_a_claim_no_route_made_names_no_route(self, tmp_path: Path) -> None:
        key = "10.5072/zenodo.2"
        record_scrape(key, "datacite", key, "k1", {"title": "IEA Wind Task 43 data", "doi": key},
                      discovered_via=["query:x"], events_dir=tmp_path,
                      observed_at="2026-01-01T00:00:00Z")
        [title] = [c for c in collect(key, resolve(key, events_dir=tmp_path)) if c.get("task")]
        assert not {"route", "system", "first_seen", "discounted"} & set(title)


class TestTheEvidenceIsRenderedFromTheClaims:
    def test_one_clause_per_claim(self) -> None:
        claims = [
            {"label": "In the Task 43 Zenodo community", "basis": "direct"},
            {"label": "On the Task 43 publications page", "basis": "direct"},
            {"label": "Tagged wind-energy on GitHub", "basis": "none"},
        ]
        assert render_evidence(claims, "direct") == (
            "In the Task 43 Zenodo community; on the Task 43 publications page."
        )
        assert render_evidence(claims, "cites") is None

    def test_citations_name_what_the_catalogue_holds(self) -> None:
        claims = [{"label": f"Cites 10.5281/zenodo.{n}", "basis": "cites"} for n in range(5)]
        assert render_evidence(claims, "cites") == (
            "Cites 10.5281/zenodo.0, 10.5281/zenodo.1, 10.5281/zenodo.2 and 2 more, "
            "which the catalogue holds."
        )


class TestEveryRouteSpeaksToTheReader:
    """#60: a claim names a route in the reader's words, never by its code or query string."""

    def test_every_query_and_retired_route_has_a_label(self) -> None:
        sources = config.load_sources()
        missing = []
        for name, entry in sources.items():
            if not isinstance(entry, dict):
                continue
            labels = entry.get("route_labels") or {}
            routes = [
                f"query:{query.get('name') if isinstance(query, dict) else query}"
                for query in entry.get("queries") or []
            ] + list(entry.get("retired_routes") or [])
            missing += [(name, route) for route in routes if route not in labels]
        assert missing == []

    def label(self, tmp_path: Path, system: str, route: str) -> str:
        key = "10.5072/zenodo.60"
        record_scrape(key, system, key, "k1", {"title": "A work", "doi": key},
                      discovered_via=[route], events_dir=tmp_path,
                      observed_at="2026-01-01T00:00:00Z")
        [claim] = collect(key, resolve(key, events_dir=tmp_path))
        return claim["label"]

    @pytest.mark.parametrize(
        "system, route, label",
        [
            ("datacite", 'query:creators.affiliation.name:"IEA Wind" OR descriptions.description:"IEA Wind"',
             "Its DataCite record names IEA Wind"),
            ("crossref", "query:iea-wind-task-by-title", "Its Crossref title names IEA Wind"),
            ("zenodo", "subject:IEA Wind", "Its Zenodo keywords name “IEA Wind”"),
            ("datacite", "describe:doi", "Looked up at DataCite by its DOI"),
            ("ieawind", "publications:technical-reports", "In IEA Wind's publications, under Technical reports"),
            ("ieawind", "task-page:iea-wind.org", "On a page at iea-wind.org"),
        ],
    )
    def test_the_label(self, tmp_path: Path, system: str, route: str, label: str) -> None:
        assert self.label(tmp_path, system, route) == label

    def test_a_retired_route_says_so(self, tmp_path: Path) -> None:
        key = "10.5072/osti.60"
        record_scrape(key, "osti", "60", "k1", {"title": "A report", "doi": key},
                      discovered_via=['query:"IEA Wind"'], events_dir=tmp_path,
                      observed_at="2026-01-01T00:00:00Z")
        [claim] = collect(key, resolve(key, events_dir=tmp_path), retired={"osti": {'query:"IEA Wind"'}})
        assert claim["label"] == "Its OSTI full text mentions IEA Wind, which no longer counts"

    def test_a_citation_of_a_repository_names_the_repository(self, tmp_path: Path) -> None:
        key = "10.5072/zenodo.61"
        record_scrape(key, "zenodo", "61", "k1", {"title": "A deposit", "doi": key},
                      events_dir=tmp_path, observed_at="2026-01-01T00:00:00Z")
        [claim] = collect(key, resolve(key, events_dir=tmp_path),
                          cited_by={key: ["github|ieawindsystems/windio"]})
        assert claim["label"] == "Cited by the GitHub repository ieawindsystems/windio"

    def test_no_shipped_claim_names_a_route_by_its_code(self) -> None:
        codes = []
        for path in sorted(config.records_dir().glob("*.json")):
            extras = {e["key"]: e["value"] for e in json.loads(path.read_text("utf-8"))["extras"]}
            for claim in json.loads(extras.get("claims", "[]")):
                if any(code in claim["label"] for code in ("Found through", "Found by the", "|", "query:")):
                    codes.append((path.stem, claim["label"]))
        assert codes == []


class TestTheShippedCatalogue:
    """The Done-when of #59, held against the committed records."""

    def _records(self):
        for path in sorted(config.records_dir().glob("*.json")):
            package = json.loads(path.read_text(encoding="utf-8"))
            yield package, {extra["key"]: extra["value"] for extra in package["extras"]}

    def test_every_task_has_a_claim_with_an_evidence_link(self) -> None:
        missing = []
        for package, extras in self._records():
            claims = json.loads(extras.get("claims", "[]"))
            for task in json.loads(extras.get("iea_task", "[]")):
                if not any(claim.get("task") == task and claim.get("url") for claim in claims):
                    missing.append((package["name"], task))
        assert missing == []

    def test_every_listed_record_carries_the_tasks_its_own_metadata_names(self) -> None:
        missed = []
        for package, extras in self._records():
            if extras.get("suppressed") == "true" or extras.get("inclusion_basis") == "none":
                continue
            texts = [package["title"], extras.get("publisher"), *(tag["name"] for tag in package["tags"])]
            named = set(known_tasks(named_tasks(*texts)))
            missing = named - set(json.loads(extras.get("iea_task", "[]")))
            if missing:
                missed.append((package["name"], sorted(missing)))
        assert missed == []

    def test_the_groups_are_the_tasks(self) -> None:
        for package, extras in self._records():
            assert [g["name"] for g in package["groups"]] == json.loads(extras.get("iea_task", "[]"))
