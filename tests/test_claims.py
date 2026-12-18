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
from harvest.claims import collect, contributed_tasks, known_tasks, named_tasks, render_evidence, task_number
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
        assert named_tasks("IEA Wind Task 777") == ["task-777"]
        assert known_tasks(named_tasks("IEA Wind Task 777")) == []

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

    def test_a_completed_task_is_carried_with_its_claim(self, records: dict[str, dict]) -> None:
        """Task 23 finished in 2011; until #66 groups.yaml did not know it."""
        record = records["doi-10-13140-2-1-3576-5768"]
        assert record["tasks"] == ["task-23"] and record["groups"] == ["task-23"]
        assert [claim["label"] for claim in record["claims"] if claim.get("task")] == ["Its title names Task 23"]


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

    def test_no_task_shown_means_no_task_provenance(self, tmp_path: Path) -> None:
        _, raw = cross.load("x-46-tasks-from-descriptions")
        root = cross.build_root(tmp_path)
        cross.replay(raw, root)
        package = cross.materialised(root)["doi-10-48550-arxiv-2610-35975"]
        extras = {extra["key"]: extra["value"] for extra in package["extras"]}
        assert "iea_task" not in json.loads(extras["provenance"])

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

    def promoted(self, tmp_path: Path, system: str, source: dict) -> list[dict]:
        """A Task an old adapter matched in a description, promoted by the reconciler."""
        from harvest.events import annotate
        from harvest.models import FieldProvenance

        key = "10.5281/zenodo.4242"
        record_scrape(key, system, key, "k1", {"doi": key, **source},
                      events_dir=tmp_path, observed_at="2026-01-01T00:00:00Z")
        annotate(key, {"iea_task": ["task-43"]},
                 provenance={"iea_task": FieldProvenance(extraction_method="pattern")},
                 actor="reconcile", events_dir=tmp_path, observed_at="2026-01-02T00:00:00Z")
        return collect(key, resolve(key, events_dir=tmp_path))

    def test_a_reconciler_promotion_of_a_bare_mention_is_no_claim(self, tmp_path: Path) -> None:
        """#66 (HM-1): promotions written before #59 are re-read by today's rule."""
        claims = self.promoted(tmp_path, "datacite", {
            "title": "WINPACT", "notes": "A reference case based on the IEA Wind Task 43 array is included.",
            "extra": {"iea_task_candidates": ["task-43"]},
        })
        assert [claim for claim in claims if claim.get("task")] == []

    def test_a_reconciler_promotion_today_s_rule_finds_keeps_today_s_claim(self, tmp_path: Path) -> None:
        claims = self.promoted(tmp_path, "datacite", {
            "title": "A dataset", "notes": "Produced within IEA Wind Task 43.",
            "extra": {"iea_task_candidates": ["task-43"]},
        })
        assert [claim["label"] for claim in claims if claim.get("task")] == [
            "Its description says “within IEA Wind Task 43”"
        ]

    def test_osti_s_old_description_match_is_no_claim(self, tmp_path: Path) -> None:
        """OSTI's adapter wrote its description matches as ``iea_task`` until #59."""
        key = "osti|2323276"
        record_scrape(key, "osti", "2323276", "k1", {
            "title": "FAD Toolset", "iea_task": ["task-49"],
            "notes": "The toolset works with the IEA Wind Task 49 Ontology.",
        }, events_dir=tmp_path, observed_at="2026-01-01T00:00:00Z")
        assert [claim for claim in collect(key, resolve(key, events_dir=tmp_path)) if claim.get("task")] == []

    def test_osti_s_title_still_names_its_task(self, tmp_path: Path) -> None:
        key = "osti|1369132"
        record_scrape(key, "osti", "1369132", "k1", {
            "title": "IEA Wind Task 32 workshop report", "iea_task": ["task-32"],
        }, events_dir=tmp_path, observed_at="2026-01-01T00:00:00Z")
        [claim] = [c for c in collect(key, resolve(key, events_dir=tmp_path)) if c.get("task")]
        assert claim["label"] == "Its title names Task 32"


class TestOldTaskMatchesAreReReadByTodaysRule:
    """x-47: what the adapters matched before #59 counts only where today's rule finds it."""

    def test_the_fixture(self, tmp_path: Path) -> None:
        _, raw = cross.load("x-47-old-task-matches-re-read")
        root = cross.build_root(tmp_path)
        cross.replay(raw, root)
        tasks = {
            name: json.loads({e["key"]: e["value"] for e in package["extras"]}.get("iea_task", "[]"))
            for name, package in cross.materialised(root).items()
        }
        assert tasks == {
            "doi-10-1016-b978-0-44-318681-3-00047-7": ["task-36", "task-51"],
            "doi-10-5281-zenodo-17641605": [],
            "osti-2323276": [],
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


class TestAContradictedListing:
    """#89, fixture zen-16: a community route counts only when the work's own
    Zenodo record names the community. On 17 December 2026 the coldclimatewind
    listing served d-SEAMS, which names only d-seams, and the route alone made
    it Task 54 work."""

    KEY = "10.5281/zenodo.3874291"

    def scrape(self, tmp_path: Path, communities: list[str] | None) -> list[dict]:
        extra = {} if communities is None else {"zenodo_communities": communities}
        record_scrape(self.KEY, "zenodo", "25330198", "k1",
                      {"title": "d-SEAMS", "doi": self.KEY, "extra": extra},
                      discovered_via=["community:coldclimatewind"], events_dir=tmp_path,
                      observed_at="2026-12-17T14:11:02Z")
        return collect(self.KEY, resolve(self.KEY, events_dir=tmp_path))

    def test_the_route_is_discounted_and_places_the_work_in_no_task(self, tmp_path: Path) -> None:
        [claim] = self.scrape(tmp_path, ["d-seams"])
        assert claim["discounted"] == "contradicted"
        assert claim["basis"] == "none"
        assert "task" not in claim
        assert claim["label"] == (
            "Listed by Zenodo under the Task 54 community, which its Zenodo record does not name"
        )
        assert claim["url"] == "https://zenodo.org/communities/coldclimatewind"

    def test_the_work_is_then_not_listed(self, tmp_path: Path) -> None:
        from harvest.inclusion import decide

        claims = self.scrape(tmp_path, ["d-seams"])
        basis, _ = decide(self.KEY, resolve(self.KEY, events_dir=tmp_path), {}, {}, set(),
                          claims=claims)
        assert basis == "none"

    def test_a_member_s_route_still_counts(self, tmp_path: Path) -> None:
        claims = self.scrape(tmp_path, ["coldclimatewind"])
        assert {(c["task"], c["basis"]) for c in claims} == {("task-54", "direct")}
        assert not any(c.get("discounted") for c in claims)

    def test_a_record_that_states_no_communities_yet_is_not_contradicted(
        self, tmp_path: Path
    ) -> None:
        """A scrape from before MAPPING_VERSION 5 says nothing about membership."""
        [claim] = self.scrape(tmp_path, None)
        assert claim["basis"] == "direct" and claim["task"] == "task-54"

    def test_the_discount_is_a_defined_term(self) -> None:
        import yaml

        terms = {t["name"] for t in yaml.safe_load(
            (REPO / "vocabulary.yaml").read_text(encoding="utf-8"))["terms"]}
        assert "contradicted-route" in terms
        site = (REPO / "site" / "src" / "lib" / "notIncluded.ts").read_text(encoding="utf-8")
        assert "contradicted: 'contradicted-route'" in site


class TestALibraryTagIsTheEvidence:
    """#91: IEA Wind's publications library tags an entry with its Task (iea-21).
    With no Task page behind it, the library entry is the evidence, linked."""

    def claims(self, tmp_path: Path, extra: dict) -> list[dict]:
        key = "ieawind|wp-18442"
        record_scrape(key, "ieawind", "wp-18442", "k1",
                      {"title": "RP 17", "iea_task": ["task-33"], "extra": extra},
                      discovered_via=["publications:recommended-practices"], events_dir=tmp_path,
                      observed_at="2026-12-17T14:10:27Z")
        return [c for c in collect(key, resolve(key, events_dir=tmp_path)) if c.get("task")]

    def test_the_tag_is_claimed_and_linked_to_the_entry(self, tmp_path: Path) -> None:
        page = "https://iea-wind.org/publications/iea-wind-tcp-rp-17-reliability-data-20171/"
        [claim] = self.claims(tmp_path, {"listed_on": [page]})
        assert claim == {"label": "Tagged Task 33 in IEA Wind's publications", "url": page,
                         "task": "task-33", "provenance": "api", "basis": "direct"}

    def test_a_task_page_that_lists_it_is_still_the_task_page_s_claim(self, tmp_path: Path) -> None:
        [claim] = self.claims(tmp_path, {"listed_on": ["https://iea-wind.org/publications/x/"],
                                         "cited_on": ["https://iea-wind.org/task33/"]})
        assert claim["label"].startswith("On the Task 33 ")


class TestATaskPageClaimLinksItsOwnTasksPage:
    def test_a_doi_cited_on_two_task_pages_links_each_claim_to_its_task_s_page(
        self, tmp_path: Path
    ) -> None:
        """HM-9: every Task-page claim linked cited_on[0], whichever Task it was for."""
        key = "10.5072/zenodo.90"
        pages = ["https://iea-wind.org/task-43/t43-publications/", "https://iea-wind.org/task49/"]
        record_scrape(key, "ieawind", key, "k1",
                      {"title": "A shared report", "doi": key, "iea_task": ["task-43", "task-49"],
                       "extra": {"cited_on": pages}},
                      discovered_via=["task-page:task-43", "task-page:task-49"], events_dir=tmp_path,
                      observed_at="2026-01-01T00:00:00Z")
        claims = {c["task"]: c["url"] for c in collect(key, resolve(key, events_dir=tmp_path))
                  if c.get("task")}
        assert claims == {"task-43": pages[0], "task-49": pages[1]}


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
            # HM-11: one register names each system, access.SOURCE_LABELS; a name
            # of several words takes "the".
            ("wdh", "listing:wdh", "Listed by the Wind Data Hub"),
            ("ieawind", "backfill:doi", "Looked up at iea-wind.org by its DOI"),
            ("wdh", "query:wind", "Found by the Wind Data Hub search wind"),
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


class TestRomanNumerals:
    """#66: IEA Wind numbered its Tasks in Roman numerals until the 2000s."""

    @pytest.mark.parametrize(
        "text, expected",
        [
            ("Verification of aero-elastic offshore wind turbine design codes under IEA Wind Task XXIII",
             ["task-23"]),
            ("IEA Wind Task XI: Base Technology Information Exchange", ["task-11"]),
            ("IEA Wind Task XIX Wind Energy in Cold Climates", ["task-54"]),
            ("IEA Wind Task XXIV", ["task-24"]),
            ("IEA Wind Task XIV and XVIII", ["task-14", "task-18"]),
            ("IEA Wind Task XIV/XVIII", ["task-14", "task-18"]),
            ("IEA Wind Task XXXVII", ["task-37"]),
            ("IEA Wind Task 44/Task 52", ["task-44", "task-52"]),
            ("IEA TCP Wind Task 53 Wind Energy Economics", ["task-53"]),
            ("(IEA Wind) Task 49 on Integrated Design", ["task-49"]),
            ("IEAWind Task 19", ["task-54"]),
        ],
    )
    def test_the_forms_iea_wind_uses_are_read(self, text: str, expected: list[str]) -> None:
        assert known_tasks(named_tasks(text)) == expected

    @pytest.mark.parametrize(
        "text",
        [
            "IEA Wind Task iv",              # lower case is running text, not a numeral
            "IEA Wind Task Vestas",          # a word that starts like one
            "IEA Wind Task IIII",            # not a numeral
            "IEA Wind Task 45, Subtask 2.1",  # a subtask is not Task 2
        ],
    )
    def test_what_only_looks_like_a_numeral_is_not(self, text: str) -> None:
        assert [task for task in known_tasks(named_tasks(text)) if task != "task-45"] == []

    def test_a_task_number_after_a_comma_must_be_named_a_task(self) -> None:
        """"IEA Wind Task 37, 15 MW" is not Task 15, now that Task 15 is known."""
        assert known_tasks(named_tasks("the IEA Wind Task 37, 15 MW turbine")) == ["task-37"]
        assert known_tasks(named_tasks("IEA Wind Task 37, Task 55")) == ["task-37", "task-55"]

    @pytest.mark.parametrize(
        "text, expected",
        [
            ("About the IEA Wind TCP and Task 36 and 51", ["task-36", "task-51"]),
            ("a joint Workshop by IEA Wind Tasks 51 and 63", ["task-51", "task-25"]),
            ("IEA Wind Task 11 and 32", ["task-11", "task-32"]),
            ("the IEA Wind Task 37 and 15 MW reference turbines", ["task-37"]),
        ],
    )
    def test_a_second_task_joined_by_and_is_read(self, text: str, expected: list[str]) -> None:
        """HM-4: #59's "every Task its own metadata names" includes the second of two."""
        assert known_tasks(named_tasks(text)) == expected

    @pytest.mark.parametrize("text, task", [("IEA Wind Task XL", "task-40"), ("IEA Wind Task XLIV", "task-44"),
                                            ("IEA Wind Task XIX", "task-19"), ("IEA Wind Task L", "task-50")])
    def test_every_numeral_up_to_lxxxix_is_read(self, text: str, task: str) -> None:
        """HM-12: XL to XLIX are Tasks 40 to 49."""
        assert named_tasks(text) == [task]

    @pytest.mark.parametrize("numeral, number", [("I", 1), ("IV", 4), ("IX", 9), ("XIV", 14),
                                                  ("XIX", 19), ("XXIII", 23), ("XL", 40), ("LXVI", 66)])
    def test_numerals_are_converted(self, numeral: str, number: int) -> None:
        assert task_number(numeral) == number


class TestADescriptionCountsWhereItSaysTheWorkWasDoneInATask:
    """#66: "a contribution to IEA Wind Task 52" counts; "uses the Task 37 turbine" does not."""

    @pytest.mark.parametrize(
        "text, task",
        [
            ("This is a contribution to IEA Wind Task 52.", "task-52"),
            ("Ireland's contribution to the IEA Wind Task 49.", "task-49"),
            ("This work was done as part of IEA Wind Task 43 on Digitalisation.", "task-43"),
            ("conducted by multiple partners within the framework of the International Energy Agency "
             "(IEA) Wind TCP Task 47 TURBINIA", "task-47"),
            ("conducted from 2019 to 2022 in the framework of IEA Wind Task 32/52", "task-32"),
            ("the challenge will continue in the frame of the IEA-Wind Task 31", "task-31"),
            ("developed in the context of the IEA TCP Wind Task 53 Wind Energy Economics project", "task-53"),
            ("The OC5 project is run under the International Energy Agency (IEA) Wind Task 30.", "task-30"),
            ("The project is organized under International Energy Agency Wind Technology Collaboration "
             "Programme (IEA Wind) Task 49.", "task-49"),
            ("This work falls under the IEA Wind Task 48 activity.", "task-48"),
            ("a unified research program under the umbrella of the IEA-Wind Task 31.", "task-31"),
            ("This report, prepared within Work package 1 of IEA Wind Task 49, presents", "task-49"),
            ("This document was created as part of Working Group 1 of the IEA Wind Task 43", "task-43"),
            ("prepared within Work Package (WP) 3 of the International Energy AgencyWind Technology "
             "Collaboration Programme (IEA Wind) Task 49 on", "task-49"),
            ("The two plants have been developed within the second work package of IEA Wind Task 37", "task-37"),
            ("This document has been prepared in support of IEA Wind Task 45, Subtask 2.1", "task-45"),
            ("This document represents the second deliverable from the IEA Wind Task 45 Work Package 4",
             "task-45"),
            ("The Baseline Offshore Wind Farm established within IEA Wind Task 26--Cost of Wind Energy.", "task-26"),
            ("<p>carried out in IEA Wind Task XXIII</p>", "task-23"),
        ],
    )
    def test_a_sentence_that_says_where_the_work_was_done_counts(self, text: str, task: str) -> None:
        found = contributed_tasks(text)
        assert task in [found_task for found_task, _ in found]
        assert all(len(quote.split()) <= 9 for _, quote in found)

    @pytest.mark.parametrize(
        "text",
        [
            "It uses the IEA Wind Task 37 reference turbine.",
            "achieves competitive solutions for the IEA Wind Task 37 benchmark",
            "IEA Wind Task 32 exists to identify and mitigate barriers to the adoption of lidar.",
            "The IEA Wind TCP Task 54 deals with \"Cold Climate Wind Power\".",
            "IEA Wind Task 52 was formed to investigate the challenges.",
            "as tested in the UNAFLOW and IEA Wind Task 30 OC6 Phase III campaigns.",
            "A new capability accepts input from the International Energy Agency (IEA) Wind Task 37 blade ontology.",
            "Ergänzende Datensätze wurden über den IEA Wind TCP Task 52 bereitgestellt.",
            "This deliverable is aligned with the scope of work defined in the (IEA Wind TCP) Task 49.",
            "Presentation at the IEA Wind Task 52 Working Group on Lidar-Assisted Control",
            "developed as part of the CHORD-IEA project and in collaboration with IEA Wind Task 43.",
            "Under the International Energy Agency Wind Implementing Agreement (IEA Wind) Task 11, "
            "researchers started examining novel applications.",
            "This report is part of the project. IEA Wind Task 52 was formed in 2022.",
            "a contribution to IEA PVPS Task 13",
        ],
    )
    def test_a_bare_mention_does_not(self, text: str) -> None:
        assert contributed_tasks(text) == []

    def test_the_label_quotes_the_phrase_briefly(self) -> None:
        [(task, quote)] = contributed_tasks(
            "This report has been prepared within Work Package (WP) 3 of the International Energy Agency "
            "Wind Technology Collaboration Programme (IEA Wind) Task 49 on Integrated Design."
        )
        assert task == "task-49"
        assert quote.startswith("within Work Package") and quote.endswith("Task 49")
        assert len(quote.split()) <= 9


@pytest.fixture(scope="module")
def x46(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict]:
    """x-46, replayed and materialised once."""
    _, raw = cross.load("x-46-tasks-from-descriptions")
    root = cross.build_root(tmp_path_factory.mktemp("x46"))
    cross.replay(raw, root)
    return cross.materialised(root)


def _extras(package: dict) -> dict:
    return {extra["key"]: extra["value"] for extra in package["extras"]}


class TestTasksFromDescriptionsAndCompletedTasks:
    """x-46: the four gaps #66 closes."""

    def test_a_roman_numeral_in_the_title_gives_the_completed_task(self, x46: dict) -> None:
        extras = _extras(x46["doi-10-1002-we-1588"])
        assert json.loads(extras["iea_task"]) == ["task-23"]
        [claim] = [claim for claim in json.loads(extras["claims"]) if claim.get("task")]
        assert claim == {"basis": "direct", "label": "Its title names Task 23", "provenance": "pattern",
                         "task": "task-23", "url": "https://api.crossref.org/works/10.1002/we.1588"}

    def test_a_description_that_says_where_the_work_was_done_is_a_claim(self, x46: dict) -> None:
        extras = _extras(x46["doi-10-11583-dtu-31889632"])
        assert json.loads(extras["iea_task"]) == ["task-53"]
        [claim] = [claim for claim in json.loads(extras["claims"]) if claim.get("task")]
        assert claim["label"] == "Its description says “in the context … IEA TCP Wind Task 53”"
        assert claim["provenance"] == "pattern" and claim["basis"] == "direct"
        assert claim["url"] == "https://commons.datacite.org/doi.org/10.11583/dtu.31889632"

    def test_a_bare_mention_gives_no_task(self, x46: dict) -> None:
        extras = _extras(x46["doi-10-48550-arxiv-2610-35975"])
        assert "iea_task" not in extras
        assert not any(claim.get("task") for claim in json.loads(extras["claims"]))

    def test_a_scene_set_by_under_is_not_where_the_work_was_done(self, x46: dict) -> None:
        extras = _extras(x46["doi-10-2172-1255206"])
        assert json.loads(extras["iea_task"]) == ["task-32"]

    def test_two_completed_tasks_in_one_title(self, x46: dict) -> None:
        extras = _extras(x46["doi-10-5281-zenodo-10619555"])
        assert json.loads(extras["iea_task"]) == ["task-14", "task-18"]

    def test_a_task_org_without_a_separator_is_owned_by_iea_wind(self, x46: dict) -> None:
        package = x46["github-ieawindtask49-example-array-layouts"]
        assert package["owner_org"] == "iea-wind"
        assert json.loads(_extras(package)["iea_task"]) == ["task-49"]


class TestTheCompletedTasksAreKnown:
    """#66: groups.yaml holds every completed Task iea-wind.org's directory lists."""

    def test_the_completed_tasks_are_groups(self) -> None:
        names = config.group_names()
        listed = {*range(1, 10), *range(11, 19), *range(20, 25), 26, 27, 28, 29, 30, 31, 32, 33, 35,
                  36, 37, 39, 40, 52}
        assert {f"task-{n}" for n in listed} <= names

    def test_each_is_marked_completed(self) -> None:
        groups = {group["name"]: group for group in config.load_groups()}
        for name in ("task-14", "task-18", "task-23", "task-24", "task-37", "task-52"):
            assert groups[name]["state"] == "completed", name
            assert groups[name]["title"].startswith(f"Task {name.split('-')[1]} — "), name

    def test_the_renumbered_tasks_are_not_groups_of_their_own(self) -> None:
        assert config.canonical_group("task-19") == "task-54"
        assert config.canonical_group("task-34") == "task-59"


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

    def test_no_claim_shows_a_route_s_code(self) -> None:
        """A reader sees "Looked up at Zenodo by its DOI", never ``describe:doi``."""
        coded = []
        for package, extras in self._records():
            for claim in json.loads(extras.get("claims", "[]")):
                route = claim.get("route") or ""
                if claim["label"].startswith("Found through ") or (route and route in claim["label"]):
                    coded.append((package["name"], claim["label"]))
        assert coded == []

    def test_the_groups_are_the_tasks(self) -> None:
        for package, extras in self._records():
            assert [g["name"] for g in package["groups"]] == json.loads(extras.get("iea_task", "[]"))
