"""``data/state/last-run.json`` and the CLI.

The report is the cron keepalive (ADR-0029): it must be written on **every**
run, including a run in which nothing changed and every source failed, or the
scheduled workflow eventually goes dormant.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harvest import config
from harvest.adapters.base import SourceResult
from harvest.cli import main
from harvest.runreport import (
    NOT_READ,
    READ_IN_FULL,
    READ_IN_PART,
    READ_STATES,
    RunReport,
    actions_run_url,
    carried_last_read,
    read_run_report,
    read_state,
)

from conftest import EVERY_SOURCE, stub_sources

#: A source name deliberately absent from ``sources.yaml``. Used only if every
#: adapter has been implemented, so that a CLI test narrowed to "the sources
#: that cannot talk to anything" still has something inert to run.
NO_SUCH_SOURCE = "__no_adapter__"


def only_stubs() -> list[str]:
    """``["--source", name, ...]`` for every still-stubbed source.

    ``python -m harvest run`` with no ``--source`` walks all seven adapters,
    which for the tests that only care about the heartbeat is a lot of blocked
    requests and a lot of politeness throttling for nothing.
    """
    names = stub_sources() or [NO_SUCH_SOURCE]
    return [argument for name in names for argument in ("--source", name)]


class TestRunReport:
    def test_is_written_even_for_a_complete_no_op(self, repo: Path) -> None:
        path = RunReport().write(root=repo)
        assert path.exists()
        payload = json.loads(path.read_text())
        assert payload["started_at"] and payload["finished_at"]

    def test_shape(self, repo: Path) -> None:
        report = RunReport(max_records=5)
        report.add_source("zenodo", SourceResult("zenodo", seen=5, changed=2,
                                                 skipped_unchanged=3))
        report.add_source("wdh", SourceResult("wdh", reachable=False,
                                              errors=["listing needs a token"]))
        report.cache_hits, report.cache_misses = 18, 2
        report.pending_extraction = 4
        report.records_total = 5
        report.add_notices([{"type": "displacement", "field": "resource_kind"}])
        report.dropped_dois = [{"doi": "10.5281/zenodo.9", "reason": "did-not-resolve"}]
        report.unmapped_licenses = [{"name": "x", "license_raw": "ask the author"}]

        payload = json.loads(report.write(root=repo).read_text())
        assert payload["sources"]["zenodo"]["changed"] == 2
        assert payload["sources"]["zenodo"]["skipped_unchanged"] == 3
        assert payload["unreachable_sources"] == ["wdh"]
        assert payload["cache"] == {"hits": 18, "misses": 2, "hit_rate": 0.9}
        assert payload["pending_extraction"] == 4
        assert payload["records"]["total"] == 5
        assert payload["notices"][0]["field"] == "resource_kind"
        assert payload["dropped_dois"][0]["reason"] == "did-not-resolve"
        assert payload["unmapped_licenses"][0]["license_raw"] == "ask the author"

    def test_a_disabled_source_is_not_called_unreachable(self, repo: Path) -> None:
        report = RunReport()
        report.add_source("wdh", SourceResult("wdh", enabled=False, reachable=True))
        assert json.loads(report.write(root=repo).read_text())["unreachable_sources"] == []

    def test_deferred_records_are_counted_and_noticed(self) -> None:
        """ADR-0044: a source with a backlog says so where the curator reads."""
        report = RunReport(max_records=50)
        report.add_source("zenodo", {"seen": 50, "changed": 40, "deferred": 10, "pending": 50,
                                     "stopped": "max_records",
                                     "deferred_reasons": {"awaiting description": 10}})
        report.add_source("crossref", SourceResult("crossref", seen=40, changed=3))
        payload = report.as_dict()
        assert payload["max_records"] == 50
        assert payload["sources"]["zenodo"]["deferred"] == 10
        assert payload["events_appended"] == 43
        assert [(n["type"], n["source"], n["pending"]) for n in payload["notices"]] == [
            ("records_deferred", "zenodo", 50)
        ]
        assert "max_records of 50" in payload["notices"][0]["detail"]
        assert "10 awaiting description" in payload["notices"][0]["detail"]

    def test_x27_paced_hosts_are_reported_and_a_refusal_is_noticed(self) -> None:
        report = RunReport()
        report.add_hosts({
            "api.crossref.org": {
                "min_request_interval_seconds": 0.5, "requests": 140, "refused": 3,
                "retried": 2, "gave_up": 1, "advertised_limits": {"polite-array": "3 per 1s"},
            },
        })
        payload = report.as_dict()
        assert payload["hosts"]["api.crossref.org"]["refused"] == 3
        [notice] = payload["notices"]
        assert (notice["type"], notice["host"], notice["gave_up"]) == (
            "rate_limited", "api.crossref.org", 1,
        )
        assert "refused 3 of 140" in notice["detail"]
        assert "missing from this run" in notice["detail"], "a give-up costs answers: say so"

    def test_x27_a_host_that_refused_nothing_raises_no_notice(self) -> None:
        report = RunReport()
        report.add_hosts({"api.crossref.org": {"requests": 140, "refused": 0}})
        assert report.as_dict()["notices"] == []

    def test_a_host_a_deadline_stopped_is_noticed(self) -> None:
        report = RunReport()
        report.add_hosts({
            "zenodo.org": {
                "min_request_interval_seconds": 0.0, "requests": 14, "refused": 0,
                "request_seconds": 300.4, "failed": 9, "skipped": 112,
            },
        })
        [notice] = report.as_dict()["notices"]
        assert (notice["type"], notice["host"], notice["skipped"], notice["failed"]) == (
            "deadline_passed", "zenodo.org", 112, 9,
        )
        assert "14 were, taking 300 s" in notice["detail"]
        assert "waits for the next run" in notice["detail"]

    def test_a_host_no_deadline_stopped_raises_no_notice(self) -> None:
        report = RunReport()
        report.add_hosts({"zenodo.org": {"requests": 40, "request_seconds": 41.0, "skipped": 0}})
        assert report.as_dict()["notices"] == []

    def test_cache_hit_rate_with_no_calls(self) -> None:
        assert RunReport().cache_hit_rate == 0.0

    def test_json_is_sorted_and_newline_terminated(self) -> None:
        payload = RunReport().to_json()
        assert payload.endswith("\n")
        assert payload.index('"cache"') < payload.index('"started_at"')

    def test_read_returns_empty_when_there_has_never_been_a_run(self, repo: Path) -> None:
        assert read_run_report(root=repo) == {}


#: Three successive runs, a week apart.
OCT_19, DEC_07, DEC_14 = "2026-10-19T09:58:08Z", "2026-12-07T15:26:47Z", "2026-12-14T23:27:43Z"


class TestHowEachSourceWasRead:
    """#40: each source is read in full, read in part, or not read.

    iea-wind.org was not read by a scheduled run for seven weeks in 2026 and
    nobody saw it: the only place that said so was this file (F7).
    """

    @pytest.mark.parametrize(("source", "expected"), [
        ({"enabled": False}, None),
        ({"enabled": True, "implemented": False, "reachable": True}, NOT_READ),
        ({"enabled": True, "reachable": False}, NOT_READ),
        ({"enabled": True, "reachable": True, "unread": []}, READ_IN_FULL),
        ({"enabled": True, "reachable": True, "unread": ["query:x page 2: HTTP 503"]}, READ_IN_PART),
        ({"enabled": True, "reachable": True}, READ_IN_FULL),  # a report from before #40
    ])
    def test_the_read_state(self, source: dict, expected: str | None) -> None:
        assert read_state(source) == expected

    def test_each_source_says_how_it_was_read(self) -> None:
        report = RunReport()
        report.add_source("zenodo", SourceResult("zenodo", seen=5))
        report.add_source("osti", SourceResult("osti", seen=3, unread=["query:x page 2: HTTP 503"]))
        report.add_source("ieawind", SourceResult("ieawind", reachable=False))
        report.add_source("wdh", {"enabled": True, "reachable": False, "implemented": False})
        sources = report.as_dict()["sources"]
        assert {name: source["read"] for name, source in sources.items()} == {
            "ieawind": NOT_READ, "osti": READ_IN_PART, "wdh": NOT_READ, "zenodo": READ_IN_FULL,
        }
        assert sources["osti"]["unread"] == ["query:x page 2: HTTP 503"]

    def test_a_source_read_in_part_is_not_called_unreachable(self) -> None:
        report = RunReport()
        report.add_source("osti", SourceResult("osti", unread=["query:x page 2: HTTP 503"]))
        assert report.as_dict()["unreachable_sources"] == []

    def test_every_read_state_is_a_defined_term(self) -> None:
        """The site names them (ADR-0040): each must be in vocabulary.yaml."""
        terms = {term["name"] for term in config.load_vocabulary()["terms"]}
        assert set(READ_STATES) <= terms


class TestWhenEachSourceWasLastRead:
    """#40: ``last_read`` carries forward, because the report is rewritten every run."""

    def test_a_source_read_this_run_was_last_read_when_it_finished(self) -> None:
        report = RunReport(finished_at=DEC_14, last_read={"zenodo": DEC_07})
        report.add_source("zenodo", SourceResult("zenodo", seen=5))
        assert report.as_dict()["last_read"] == {"zenodo": DEC_14}

    def test_a_source_read_in_part_was_read(self) -> None:
        report = RunReport(finished_at=DEC_14, last_read={"osti": DEC_07})
        report.add_source("osti", SourceResult("osti", unread=["query:x page 2: HTTP 503"]))
        assert report.as_dict()["last_read"] == {"osti": DEC_14}

    def test_a_source_not_read_keeps_the_date_it_had(self) -> None:
        report = RunReport(finished_at=DEC_14, last_read={"ieawind": OCT_19, "zenodo": DEC_07})
        report.add_source("ieawind", SourceResult("ieawind", reachable=False))
        report.add_source("zenodo", SourceResult("zenodo", seen=5))
        assert report.as_dict()["last_read"] == {"ieawind": OCT_19, "zenodo": DEC_14}

    def test_a_source_never_read_has_no_date(self) -> None:
        report = RunReport(finished_at=DEC_14)
        report.add_source("wdh", SourceResult("wdh", reachable=False))
        assert report.as_dict()["last_read"] == {}

    def test_a_source_this_run_did_not_ask_keeps_its_date(self) -> None:
        """`harvest run --source zenodo` says nothing about the other six."""
        report = RunReport(finished_at=DEC_14, last_read={"crossref": DEC_07})
        report.add_source("zenodo", SourceResult("zenodo", seen=5))
        assert report.as_dict()["last_read"] == {"crossref": DEC_07, "zenodo": DEC_14}

    def test_a_failed_run_moves_no_date(self) -> None:
        """The workflow keeps none of a failed run's events (#48), so nothing it
        read reached the catalogue."""
        report = RunReport(finished_at=DEC_14, last_read={"zenodo": DEC_07}, ok=False)
        report.add_source("zenodo", SourceResult("zenodo", seen=5))
        assert report.as_dict()["last_read"] == {"zenodo": DEC_07}

    def test_a_dry_run_moves_no_date(self) -> None:
        """It reads, and appends no events: nothing it read reached the catalogue."""
        report = RunReport(finished_at=DEC_14, last_read={"zenodo": DEC_07}, dry_run=True)
        report.add_source("zenodo", SourceResult("zenodo", seen=5))
        payload = report.as_dict()
        assert payload["last_read"] == {"zenodo": DEC_07}
        assert payload["dry_run"] is True

    def test_the_dates_carry_from_the_previous_report(self) -> None:
        previous = {"finished_at": DEC_07, "last_read": {"ieawind": OCT_19, "zenodo": DEC_07}}
        assert carried_last_read(previous) == {"ieawind": OCT_19, "zenodo": DEC_07}

    def test_a_report_from_before_the_dates_starts_them_at_its_own_run(self) -> None:
        """The first run after #40 has no map to carry, but the report it
        replaces still says which sources its run read, and when it finished."""
        previous = {
            "ok": True,
            "finished_at": DEC_07,
            "sources": {
                "ieawind": {"enabled": True, "reachable": False, "implemented": True},
                "wdh": {"enabled": True, "reachable": False, "implemented": True},
                "zenodo": {"enabled": True, "reachable": True, "implemented": True},
            },
        }
        assert carried_last_read(previous) == {"zenodo": DEC_07}

    def test_nothing_carries_from_a_failed_report_or_none(self) -> None:
        failed = {"ok": False, "finished_at": DEC_07,
                  "sources": {"zenodo": {"enabled": True, "reachable": True}}}
        assert carried_last_read(failed) == {}
        assert carried_last_read({}) == {}

    def test_a_report_of_the_wrong_shape_carries_nothing_and_raises_nothing(self) -> None:
        """The run that reads it still has to write its own heartbeat."""
        assert carried_last_read([1, 2]) == {}  # type: ignore[arg-type]
        assert carried_last_read({"ok": True, "finished_at": DEC_07, "sources": ["zenodo"]}) == {}

    def test_the_actions_run_is_named_from_githubs_environment(self) -> None:
        env = {"GITHUB_SERVER_URL": "https://github.com/", "GITHUB_REPOSITORY": "weid-ost/x",
               "GITHUB_RUN_ID": "47853684773"}
        assert actions_run_url(env) == "https://github.com/weid-ost/x/actions/runs/47853684773"
        assert actions_run_url({**env, "GITHUB_RUN_ID": ""}) is None
        assert actions_run_url({}) is None

    def test_the_report_records_the_run(self) -> None:
        url = "https://github.com/weid-ost/x/actions/runs/1"
        assert RunReport(run_url=url).as_dict()["run_url"] == url
        assert RunReport().as_dict()["run_url"] is None


UI_FIXTURES = config.fixtures_dir() / "rendering" / "ui"
READ_FIXTURES = (
    "r-10-every-source-read",
    "r-11-source-not-read",
    "r-12-source-never-read",
    "r-13-source-read-in-part",
)


@pytest.mark.parametrize("fixture_id", READ_FIXTURES)
class TestTheGalleryShowsWhatTheHarvestWrites:
    """r-10 to r-13 are the gallery's run reports. Each is rebuilt here from its
    sources and the dates the run before it carried, so the site is tested
    against what :class:`RunReport` writes, not against a guess at it."""

    def test_the_fixture_is_what_the_run_report_writes(self, fixture_id: str) -> None:
        fixture = json.loads((UI_FIXTURES / f"{fixture_id}.json").read_text(encoding="utf-8"))
        written = fixture["last_run"]
        report = RunReport(
            started_at=written["started_at"],
            finished_at=written["finished_at"],
            ok=written["ok"],
            run_url=written["run_url"],
            last_read=carried_last_read({"last_read": fixture["previous_last_read"]}),
        )
        for name, source in written["sources"].items():
            report.add_source(name, {key: value for key, value in source.items() if key != "read"})
        rebuilt = report.as_dict()
        assert rebuilt["last_read"] == written["last_read"]
        assert rebuilt["unreachable_sources"] == written["unreachable_sources"]
        assert {name: source["read"] for name, source in rebuilt["sources"].items()} == {
            name: source["read"] for name, source in written["sources"].items()
        }


class TestCli:
    def test_validate_on_an_empty_catalogue(self, repo: Path, capsys) -> None:  # noqa: ANN001
        assert main(["--root", str(repo), "validate"]) == 0
        assert "OK — 0 record(s)" in capsys.readouterr().out

    def test_materialize_on_an_empty_catalogue(self, repo: Path, capsys) -> None:  # noqa: ANN001
        assert main(["--root", str(repo), "materialize"]) == 0
        assert "0 record(s)" in capsys.readouterr().out

    def test_run_survives_every_adapter_failing(self, repo: Path) -> None:
        """The whole point of the degradation rule: exit 0, report the failures.

        Every source fails here, in one of the only two ways a source can fail:
        a stub is ``implemented: false``, and an implemented adapter — with the
        network blocked by ``conftest.no_network`` — is ``reachable: false``.
        Neither raises, neither writes an event, and the run still writes its
        heartbeat. As the remaining tracks land, sources move from the first
        column to the second and this test keeps meaning what it means.
        """
        stubs = set(stub_sources())
        assert main(["--root", str(repo), "run", "--max-records", "5"]) == 0
        payload = read_run_report(root=repo)
        assert set(payload["sources"]) == set(EVERY_SOURCE)
        for name, source in payload["sources"].items():
            assert source["implemented"] is (name not in stubs), name
            if name == "arxiv":
                # It only describes the arXiv DOIs the catalogue holds (#65).
                # This one holds none, so it asks nothing, and nothing fails.
                assert source["reachable"] is True, name
            elif name not in stubs:
                assert source["reachable"] is False, name
            assert source["changed"] == 0, name
        assert payload["max_records"] == 5
        assert payload["ok"] is True

    def test_run_writes_the_heartbeat_even_when_nothing_happens(self, repo: Path) -> None:
        main(["--root", str(repo), "run", *only_stubs()])
        assert (repo / "data" / "state" / "last-run.json").exists()

    def test_run_defaults_to_the_default_max_records(self, repo: Path) -> None:
        from harvest import DEFAULT_MAX_RECORDS

        main(["--root", str(repo), "run", *only_stubs()])
        assert read_run_report(root=repo)["max_records"] == DEFAULT_MAX_RECORDS

    def test_run_can_target_one_source(self, repo: Path) -> None:
        main(["--root", str(repo), "run", "--source", "zenodo"])
        assert set(read_run_report(root=repo)["sources"]) == {"zenodo"}

    def test_x27_the_run_paces_the_hosts_sources_yaml_names_and_reports_them(
        self, repo: Path
    ) -> None:
        main(["--root", str(repo), "run", "--source", "crossref"])
        hosts = read_run_report(root=repo)["hosts"]
        assert hosts["api.crossref.org"]["min_request_interval_seconds"] == 1.0
        assert hosts["api.crossref.org"]["requests"] > 0, "the crossref adapter was paced"

    def test_extract_drains_an_empty_queue_and_exits_zero(self, repo: Path, capsys) -> None:  # noqa: ANN001
        """The runbook's contract: exit 0, print the count (RUN-drain §3)."""
        assert main(["--root", str(repo), "extract"]) == 0
        assert "extract: resolved 0 pending extraction(s)" in capsys.readouterr().out

    def test_sources_lists_every_adapter(self, repo: Path, capsys) -> None:  # noqa: ANN001
        assert main(["--root", str(repo), "sources"]) == 0
        out = capsys.readouterr().out
        for name in ("zenodo", "datacite", "crossref", "github", "osti", "ieawind", "wdh"):
            assert name in out

    def test_report_without_a_run(self, repo: Path, capsys) -> None:  # noqa: ANN001
        assert main(["--root", str(repo), "report"]) == 1
        assert "no run report yet" in capsys.readouterr().err


class TestTheRunCarriesTheLastReadDates:
    """#40 at the CLI boundary: the report a run replaces is where the dates
    come from. With the network blocked, Zenodo cannot be read."""

    def _previous(self, repo: Path, payload: dict) -> None:
        (repo / "data" / "state" / "last-run.json").write_text(json.dumps(payload), encoding="utf-8")

    def test_a_source_the_run_cannot_read_keeps_its_date(self, repo: Path) -> None:
        self._previous(repo, {"ok": True, "finished_at": DEC_07,
                              "last_read": {"crossref": DEC_07, "zenodo": OCT_19}})
        main(["--root", str(repo), "run", "--source", "zenodo"])
        payload = read_run_report(root=repo)
        assert payload["sources"]["zenodo"]["read"] == NOT_READ
        assert payload["last_read"] == {"crossref": DEC_07, "zenodo": OCT_19}

    def test_the_first_run_after_the_change_starts_from_the_old_report(self, repo: Path) -> None:
        self._previous(repo, {"ok": True, "finished_at": DEC_07, "sources": {
            "zenodo": {"enabled": True, "reachable": True, "implemented": True}}})
        main(["--root", str(repo), "run", "--source", "zenodo"])
        assert read_run_report(root=repo)["last_read"] == {"zenodo": DEC_07}

    def test_an_unreadable_previous_report_costs_the_dates_not_the_heartbeat(
        self, repo: Path
    ) -> None:
        (repo / "data" / "state" / "last-run.json").write_text('{"truncated', encoding="utf-8")
        assert main(["--root", str(repo), "run", *only_stubs()]) == 0
        assert read_run_report(root=repo)["last_read"] == {}

        (repo / "data" / "state" / "last-run.json").write_text("[1, 2]", encoding="utf-8")
        assert main(["--root", str(repo), "run", *only_stubs()]) == 0
        assert read_run_report(root=repo)["last_read"] == {}

    def test_a_run_in_github_actions_records_its_url(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
        monkeypatch.setenv("GITHUB_REPOSITORY", "weid-ost/iea-wind-data-catalogue")
        monkeypatch.setenv("GITHUB_RUN_ID", "47853684773")
        main(["--root", str(repo), "run", *only_stubs()])
        assert read_run_report(root=repo)["run_url"] == (
            "https://github.com/weid-ost/iea-wind-data-catalogue/actions/runs/47853684773"
        )

    def test_a_local_run_records_none(self, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
        main(["--root", str(repo), "run", *only_stubs()])
        assert read_run_report(root=repo)["run_url"] is None


class TestTheHeartbeatSurvivesTheRunFailing:
    """eventlog-02 / compliance-04 / ADR-0031 (nothing fails the run), at the CLI boundary.

    ``data/state/last-run.json`` is the cron keepalive: GitHub disables a scheduled
    workflow after 60 days with no commits, and this file is what every run
    commits. It is also the site's freshness banner. So a run that dies in the
    middle is the worst possible time *not* to write it — a frozen heartbeat
    beside a cron that is still firing is the one failure nobody would notice,
    because the page still says a date and the workflow still shows green.

    Before this, a single truncated line in ``data/events/`` or one malformed
    ``data/annotations/*.yaml`` raised out of ``cmd_run`` before ``report.write()``.
    """

    def _corrupt_event_log(self, repo: Path) -> None:
        (repo / "data" / "events").mkdir(exist_ok=True)
        (repo / "data" / "events" / "doi-10-5281-zenodo-1.jsonl").write_text(
            '{"observed_at": "2026-01-01T00:00:00Z", "event_type": "scraped", '
            '"identity_key": "10.5281/zenodo.1", "source": {"title": "ok", '
            '"url": "https://example.org/1"}}\n'
            '{"observed_at": "2026-01-02T00:0\n',
            encoding="utf-8",
        )

    def test_a_truncated_event_line_does_not_stop_the_heartbeat(self, repo: Path) -> None:
        self._corrupt_event_log(repo)

        main(["--root", str(repo), "run", *only_stubs()])

        assert (repo / "data" / "state" / "last-run.json").exists()

    def test_the_skipped_line_is_named_in_the_run_report(self, repo: Path) -> None:
        """Skipping quietly would be worse than crashing. It must be loud."""
        self._corrupt_event_log(repo)

        main(["--root", str(repo), "run", *only_stubs()])

        notices = read_run_report(root=repo)["notices"]
        assert any(notice.get("type") == "event_log_problem" for notice in notices)

    def test_the_good_records_still_materialise(self, repo: Path) -> None:
        self._corrupt_event_log(repo)

        main(["--root", str(repo), "run", *only_stubs()])

        assert (repo / "data" / "records" / "doi-10-5281-zenodo-1.json").exists()

    def test_a_malformed_annotation_file_does_not_stop_the_heartbeat(
        self, repo: Path
    ) -> None:
        (repo / "data" / "annotations").mkdir(exist_ok=True)
        (repo / "data" / "annotations" / "broken.yaml").write_text(
            "identity_key: x\nannotations: [unclosed\n", encoding="utf-8"
        )

        assert main(["--root", str(repo), "run", *only_stubs()]) == 0
        assert (repo / "data" / "state" / "last-run.json").exists()

    def test_an_unexpected_crash_still_leaves_a_report_behind(
        self, repo: Path, monkeypatch
    ) -> None:  # noqa: ANN001
        """Belt and braces: whatever breaks, the cron must not go dormant.

        The record stage is the one that writes the heartbeat (ADR-0044), so
        it is the one whose crash must still leave a report behind."""
        import harvest.stages as stages

        def explode(*args, **kwargs):  # noqa: ANN002, ANN003
            raise RuntimeError("upstream changed everything at once")

        monkeypatch.setattr(stages, "record_stage", explode)

        assert main(["--root", str(repo), "run", *only_stubs()]) == 1
        payload = read_run_report(root=repo)
        assert payload["ok"] is False
        assert any(notice.get("type") == "run_failed" for notice in payload["notices"])


class TestAnAlarmMakesAHumanLook:
    """#89: a source that answers something the catalogue refuses to believe.

    The run still completes, writes its report and passes the gate, so the
    workflow commits and deploys it. ``harvest run`` exits 3, and the workflow
    then fails its ``alarm`` job, so the run goes red and someone looks.
    """

    ALARM = {
        "type": "implausible_listing", "source": "zenodo", "route": "community:coldclimatewind",
        "detail": "Zenodo listed 8,105,037 records for the community coldclimatewind.",
        "action": "If the community really holds this many records, raise max_community_records.",
        "total": 8105037,
    }

    def alarming(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from harvest.adapters.zenodo import ZenodoAdapter

        alarm = self.ALARM

        def harvest(self):  # noqa: ANN001, ANN202
            self.alarms.append(dict(alarm))
            return iter(())

        monkeypatch.setattr(ZenodoAdapter, "harvest", harvest)

    def test_the_run_exits_3_and_the_report_carries_the_alarm(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from harvest.cli import ALARM_EXIT

        self.alarming(monkeypatch)
        assert ALARM_EXIT == 3
        assert main(["--root", str(repo), "run", "--source", "zenodo"]) == ALARM_EXIT
        payload = read_run_report(root=repo)
        assert payload["alarms"] == [self.ALARM]
        assert payload["ok"] is True, "an alarm is not a failed run: it is committed and deployed"

    def test_a_run_without_one_reports_none(self, repo: Path) -> None:
        assert main(["--root", str(repo), "run", *only_stubs()]) == 0
        assert read_run_report(root=repo)["alarms"] == []

    def test_in_github_actions_it_is_an_error_annotation_saying_what_to_do(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        self.alarming(monkeypatch)
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
        main(["--root", str(repo), "run", "--source", "zenodo"])
        out = capsys.readouterr()
        [line] = [line for line in out.out.splitlines() if line.startswith("::error ")]
        assert line.startswith(
            "::error title=zenodo%3A implausible_listing (community%3Acoldclimatewind)::"
        )
        assert "8,105,037" in line and "What to do: If the community really holds" in line
        assert "ALARM" in out.err

    def test_a_failed_gate_still_exits_1(self, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The gate is the stronger failure: the workflow must not commit its records."""
        import harvest.materialize as materialize

        self.alarming(monkeypatch)
        real = materialize.materialize_all

        def failing(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
            outcome = real(*args, **kwargs)
            outcome.violations.append("a violation")
            return outcome

        monkeypatch.setattr(materialize, "materialize_all", failing)
        assert main(["--root", str(repo), "run", "--source", "zenodo"]) == 1
