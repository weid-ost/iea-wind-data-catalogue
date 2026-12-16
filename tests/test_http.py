"""x-27 and x-28: per-host pacing, 429 handling and time budgets (``harvest.http.Pacer``).

Crossref limits the *harvester*, not a source: three sources reach it through
separate clients, and the iea-wind.org title search, which had no pacing at
all, was refused 72 times in 83 on 2026-12-14. These tests pin the pace, the
retry and the bound on waiting, with a clock that only moves when something
sleeps, so nothing here waits.

x-28: on 2026-12-15 Zenodo timed out on 28 requests at 30 s each and the job
was cancelled at its 30-minute limit. Every host now has a time budget per run.
"""

from __future__ import annotations

import httpx
from pathlib import Path

import pytest

from harvest import config
from harvest.events import fingerprint
from harvest.http import (
    FIRST_RETRY_WAIT,
    MAX_RETRIES,
    MAX_SECONDS_PER_HOST,
    MAX_WAIT_PER_HOST,
    PACER,
    FetchResult,
    FetchState,
    HarvestClient,
    HostBudgetSpent,
    PacedTransport,
    Pacer,
    build_client,
    load_fetch_states,
    save_fetch_states,
)

CROSSREF = "api.crossref.org"
SEARCH = "https://api.crossref.org/works?query.bibliographic=wake"
LOOKUP = "https://api.crossref.org/works/10.5072/x-27"

#: The tightest limit Crossref's answers advertised to the harvest, in requests
#: a second: its public pool's for searches and lists (``x-api-pool:
#: public-array``, ``x-rate-limit-limit: 1``, ``x-rate-limit-interval: 1s``),
#: beside the polite pool's 3 and the public pool's 5 for single DOIs, in
#: ``data/state/last-run.json -> hosts`` on 2026-12-15. Paced at one request
#: every 0.5 s, Crossref refused about 8% of the harvest's requests.
TIGHTEST_ADVERTISED_LIMIT = 1


class Clock:
    """Monotonic time that moves only when something sleeps or a request runs."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 6))
        self.now += seconds


def paced(interval: float = 0.5) -> tuple[Pacer, Clock]:
    clock = Clock()
    pacer = Pacer(clock=clock, sleep=clock.sleep)
    pacer.configure({CROSSREF: {"min_request_interval_seconds": interval}})
    return pacer, clock


def client(pacer: Pacer, handler) -> httpx.Client:
    return httpx.Client(transport=PacedTransport(httpx.MockTransport(handler), pacer))


def ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"message": {"items": []}})


def answers(*statuses: int, headers: dict[str, str] | None = None):
    """A handler that answers with ``statuses`` in turn, then keeps the last."""
    queue = list(statuses)

    def handler(request: httpx.Request) -> httpx.Response:
        status = queue.pop(0) if len(queue) > 1 else queue[0]
        if status == 429:
            return httpx.Response(429, text="Rate limit exceeded", headers=headers or {})
        return httpx.Response(status, json={"message": {"items": []}})

    return handler


class TestThePace:
    def test_requests_to_a_paced_host_wait_their_turn(self) -> None:
        pacer, clock = paced(0.5)
        with client(pacer, ok) as http:
            for _ in range(4):
                http.get(SEARCH)

        assert clock.slept == [0.5, 0.5, 0.5], "the first request never waits"
        assert pacer.report()[CROSSREF]["requests"] == 4

    def test_the_time_a_request_takes_counts_towards_its_turn(self) -> None:
        """The pace is between request starts: a slow answer is not waited for twice."""
        pacer, clock = paced(0.5)

        def slow(request: httpx.Request) -> httpx.Response:
            clock.now += 0.3
            return ok(request)

        with client(pacer, slow) as http:
            for _ in range(3):
                http.get(LOOKUP)

        assert clock.slept == [0.2, 0.2]

    def test_a_host_that_is_not_named_is_never_paced(self) -> None:
        pacer, clock = paced(0.5)
        with client(pacer, ok) as http:
            for _ in range(3):
                http.get("https://api.datacite.org/dois/10.5072/x-27")

        assert clock.slept == []
        assert pacer.report()[CROSSREF]["requests"] == 0

    def test_every_client_shares_one_pace(self) -> None:
        """The point of a per-host pacer: the limit is per harvester, not per client."""
        pacer, clock = paced(0.5)
        with client(pacer, ok) as resolver, client(pacer, ok) as adapter:
            resolver.get(LOOKUP)
            adapter.get(SEARCH)
            resolver.get(LOOKUP)

        assert clock.slept == [0.5, 0.5]
        assert pacer.report()[CROSSREF]["requests"] == 3

    def test_the_advertised_limit_is_recorded_per_pool(self) -> None:
        pacer, _clock = paced(0.5)

        def advertised(request: httpx.Request) -> httpx.Response:
            pool = "polite-array" if request.url.params else "polite-single"
            limit = "3" if request.url.params else "10"
            return httpx.Response(200, json={}, headers={
                "x-api-pool": pool, "x-rate-limit-limit": limit, "x-rate-limit-interval": "1s",
            })

        with client(pacer, advertised) as http:
            http.get(SEARCH)
            http.get(LOOKUP)

        assert pacer.report()[CROSSREF]["advertised_limits"] == {
            "polite-array": "3 per 1s", "polite-single": "10 per 1s",
        }

    def test_configuring_again_zeroes_the_counts(self) -> None:
        pacer, _clock = paced(0.5)
        with client(pacer, ok) as http:
            http.get(SEARCH)
        pacer.configure({CROSSREF: {"min_request_interval_seconds": 1.0}})

        assert pacer.report() == {CROSSREF: {
            "min_request_interval_seconds": 1.0, "requests": 0, "not_modified": 0, "refused": 0,
            "retried": 0, "gave_up": 0, "advertised_limits": {},
            "request_seconds": 0.0, "max_seconds_per_run": MAX_SECONDS_PER_HOST,
            "failed": 0, "skipped": 0,
        }}


class TestARefusal:
    def test_a_429_is_waited_out_and_retried(self) -> None:
        pacer, clock = paced(0.5)
        with client(pacer, answers(429, 200)) as http:
            response = http.get(SEARCH)

        assert response.status_code == 200
        assert FIRST_RETRY_WAIT in clock.slept
        counts = pacer.report()[CROSSREF]
        assert (counts["requests"], counts["refused"], counts["retried"], counts["gave_up"]) == (
            2, 1, 1, 0,
        )

    def test_retry_after_is_honoured(self) -> None:
        pacer, clock = paced(0.5)
        with client(pacer, answers(429, 200, headers={"Retry-After": "5"})) as http:
            assert http.get(SEARCH).status_code == 200

        assert 5.0 in clock.slept

    def test_a_host_that_keeps_refusing_gets_two_retries_then_the_caller_gets_the_429(
        self,
    ) -> None:
        pacer, clock = paced(0.5)
        with client(pacer, answers(429)) as http:
            response = http.get(SEARCH)

        assert response.status_code == 429, "the refusal reaches the caller, never a fake answer"
        assert MAX_RETRIES == 2
        assert [w for w in clock.slept if w >= FIRST_RETRY_WAIT] == [2.0, 4.0]
        counts = pacer.report()[CROSSREF]
        assert (counts["requests"], counts["refused"], counts["retried"], counts["gave_up"]) == (
            3, 3, 2, 1,
        )

    def test_waiting_is_bounded_so_a_refusing_host_cannot_stall_the_run(self) -> None:
        """At most MAX_WAIT_PER_HOST seconds of waiting on refusals per host per run."""
        pacer, clock = paced(0.5)
        with client(pacer, answers(429, headers={"Retry-After": "40"})) as http:
            first = http.get(SEARCH)
            second = http.get(SEARCH)

        assert first.status_code == second.status_code == 429
        refusal_waits = [w for w in clock.slept if w > 1]
        assert refusal_waits == [40.0], "a second 40 s wait would pass the 60 s budget"
        assert sum(refusal_waits) <= MAX_WAIT_PER_HOST
        counts = pacer.report()[CROSSREF]
        assert (counts["requests"], counts["retried"], counts["gave_up"]) == (3, 1, 2)


class TestTheRealConfiguration:
    def test_sources_yaml_paces_crossref_within_every_limit_it_advertised(self) -> None:
        """Whichever pool Crossref serves a request from, one request a second
        keeps its limit: the public pool's for lists is the tightest."""
        hosts = config.load_hosts()
        interval = float(hosts[CROSSREF]["min_request_interval_seconds"])

        assert 1 / interval <= TIGHTEST_ADVERTISED_LIMIT, (
            "the pace must stay within 1 request a second, the public pool's limit for lists"
        )

    def test_build_client_puts_every_request_through_the_process_pacer(self) -> None:
        PACER.configure(config.load_hosts())
        with build_client(transport=httpx.MockTransport(ok)) as http:
            http.get(SEARCH)
            http.get(LOOKUP)
            http.get("https://zenodo.org/api/records/1")

        assert PACER.report()[CROSSREF]["requests"] == 2

    @pytest.mark.parametrize("status", [404, 500])
    def test_only_a_429_is_retried(self, status: int) -> None:
        pacer, _clock = paced(0.5)
        with client(pacer, answers(status, 200)) as http:
            assert http.get(LOOKUP).status_code == status

        assert pacer.report()[CROSSREF]["retried"] == 0


ZENODO = "https://zenodo.org/api/records/1"


def taking(clock: Clock, seconds: float, then=ok):
    """A handler whose host takes ``seconds`` to answer each request."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        clock.now += seconds
        return then(request)

    handler.calls = calls  # type: ignore[attr-defined]
    return handler


def timing_out(clock: Clock, after: float = 30.0):
    """A handler whose host never answers: each request times out after ``after`` s."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        clock.now += after
        raise httpx.ReadTimeout("The read operation timed out", request=request)

    handler.calls = calls  # type: ignore[attr-defined]
    return handler


class TestTheTimeBudget:
    """x-28: a slow or silent host costs its own source the rest of the run, never the run."""

    def test_the_run_as_a_whole_stops_asking_before_the_job_s_limit(self) -> None:
        """H8: the hosts' budgets together pass the job's 30 minutes, and pacing
        sleeps are charged to none of them, so the run has a deadline too."""
        clock = Clock()
        pacer = Pacer(clock=clock, sleep=clock.sleep)
        pacer.configure({}, run_seconds=600)
        hosts = [f"https://host{n}.example/api" for n in range(4)]
        with client(pacer, taking(clock, 250.0)) as http:
            http.get(hosts[0])
            http.get(hosts[1])
            clock.sleep(150.0)  # pacing and throttle waits, charged to no host
            assert pacer.spent(hosts[2])
            with pytest.raises(HostBudgetSpent, match="the run"):
                http.get(hosts[2])
        assert pacer.report()["host2.example"]["skipped"] == 1
        assert pacer.report()["host2.example"]["skipped_after_run_deadline"] == 1
        from harvest.runreport import RunReport

        report = RunReport()
        report.add_hosts(pacer.report())
        [notice] = [n for n in report.notices if n["type"] == "host_time_budget_spent"]
        assert notice["detail"].startswith("the run reached its deadline")

    def test_the_run_s_deadline_fits_the_harvest_job(self) -> None:
        """Request time plus what comes after the harvest (materialise, the gate,
        the commit) must fit the job's timeout-minutes."""
        import re

        from harvest.http import MAX_SECONDS_PER_RUN

        workflow = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "catalogue.yml")
        job = workflow.read_text(encoding="utf-8").split("timeout-minutes:", 1)[1]
        minutes = int(re.match(r"\s*(\d+)", job).group(1))
        assert MAX_SECONDS_PER_RUN <= minutes * 60 - 8 * 60, "leave 8 minutes for the rest of the job"

    def test_the_hosts_budgets_fit_inside_the_run_s_deadline(self) -> None:
        """The deadline is the backstop, not the plan: on a slow day every host
        the harvest asks spends its budget, and the waits charged to none of
        them come on top. A cold read on 2026-12-15 spent 233 s outside its
        request time with Crossref paced at one request every 0.5 s; at one a
        second, each Crossref request can wait up to 0.5 s longer, about 2
        minutes for the 245 the last full run made. 429 waits can add 60 s on
        each of the four hosts ``sources.yaml -> hosts`` names, so the budgets
        leave all 10 minutes of the deadline for them."""
        from harvest import config
        from harvest.http import MAX_SECONDS_PER_HOST, MAX_SECONDS_PER_RUN

        hosts = config.load_hosts()
        asked = ("api.github.com", "api.datacite.org", "api.crossref.org", "zenodo.org",
                 "iea-wind.org", "www.osti.gov", "export.arxiv.org")
        budgets = sum(float((hosts.get(h) or {}).get("max_seconds_per_run") or MAX_SECONDS_PER_HOST)
                      for h in asked)
        assert budgets == 30 * 60
        assert budgets + 10 * 60 <= MAX_SECONDS_PER_RUN

    def test_a_host_that_has_had_its_time_is_not_asked_again(self) -> None:
        pacer, clock = paced(0.5)
        handler = taking(clock, 100.0)
        with client(pacer, handler) as http:
            for _ in range(3):
                http.get(ZENODO)
            with pytest.raises(HostBudgetSpent):
                http.get(ZENODO)

        assert len(handler.calls) == 3, "the fourth request was never sent"
        report = pacer.report()["zenodo.org"]
        assert (report["requests"], report["skipped"], report["request_seconds"]) == (3, 1, 300.0)

    def test_a_request_that_times_out_is_charged_to_the_budget(self) -> None:
        """The 15 December pattern: 30 s timeouts, one after another."""
        pacer, clock = paced(0.5)
        handler = timing_out(clock, after=30.0)
        with client(pacer, handler) as http:
            for _ in range(int(MAX_SECONDS_PER_HOST // 30)):
                with pytest.raises(httpx.ReadTimeout):
                    http.get(ZENODO)
            with pytest.raises(HostBudgetSpent):
                http.get(ZENODO)

        report = pacer.report()["zenodo.org"]
        assert report["failed"] == MAX_SECONDS_PER_HOST // 30
        assert report["skipped"] == 1
        assert len(handler.calls) == MAX_SECONDS_PER_HOST // 30

    def test_one_slow_host_costs_only_itself(self) -> None:
        pacer, clock = paced(0.5)
        slow = taking(clock, MAX_SECONDS_PER_HOST)
        with client(pacer, slow) as http:
            http.get(ZENODO)
            with pytest.raises(HostBudgetSpent):
                http.get(ZENODO)
        with client(pacer, ok) as http:
            assert http.get(SEARCH).status_code == 200

    def test_a_host_sources_yaml_does_not_name_is_timed_but_neither_paced_nor_retried(self) -> None:
        pacer, clock = paced(0.5)
        with client(pacer, answers(429, 200)) as http:
            assert http.get(ZENODO).status_code == 429, "a 429 goes straight back, as before"
            http.get(ZENODO)

        assert clock.slept == []
        assert pacer.report()["zenodo.org"]["requests"] == 2
        assert pacer.report()["zenodo.org"]["retried"] == 0

    def test_a_host_can_be_given_its_own_budget(self) -> None:
        clock = Clock()
        pacer = Pacer(clock=clock, sleep=clock.sleep)
        pacer.configure({"zenodo.org": {"max_seconds_per_run": 60}})
        with client(pacer, taking(clock, 30.0)) as http:
            http.get(ZENODO)
            http.get(ZENODO)
            with pytest.raises(HostBudgetSpent):
                http.get(ZENODO)

        assert pacer.report()["zenodo.org"]["max_seconds_per_run"] == 60.0

    def test_a_spent_budget_reaches_an_adapter_as_a_failed_fetch(self) -> None:
        """HarvestClient never raises, so the adapter degrades as it does for a timeout."""
        clock = Clock()
        pacer = Pacer(clock=clock, sleep=clock.sleep)
        pacer.configure({"zenodo.org": {"max_seconds_per_run": 10}})
        http = httpx.Client(transport=PacedTransport(httpx.MockTransport(taking(clock, 10.0)), pacer))
        harvest_client = HarvestClient(client=http, respect_robots=False, min_interval=0)

        assert harvest_client.get(ZENODO).ok
        result = harvest_client.get(ZENODO)
        assert not result.ok
        assert "zenodo.org" in (result.error or "")



# ---------------------------------------------------------------------------
# x-34 (#29): conditional GETs, kept between runs
# ---------------------------------------------------------------------------

LISTING = "https://api.datacite.org/dois?query=%22IEA+Wind+Task%22&page%5Bsize%5D=100&sort=name"
ETAG = 'W/"8cda4c4e8b25b8581516191fad9e7aa8"'


def conditional(handler, previous: dict | None = None) -> HarvestClient:
    """A HarvestClient over ``handler`` whose source kept ``previous`` last run."""
    return HarvestClient(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        respect_robots=False,
        min_interval=0,
        fetch_state=FetchState(previous=previous or {}),
    )


def recording(status: int = 200, headers: dict[str, str] | None = None):
    """A handler that answers ``status`` and records the validators each request sent."""
    sent: list[tuple[str | None, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((request.headers.get("if-none-match"), request.headers.get("if-modified-since")))
        return httpx.Response(status, json={"data": []} if status == 200 else None,
                              headers=headers or {"etag": ETAG})

    handler.sent = sent  # type: ignore[attr-defined]
    return handler


class TestAConditionalGet:
    """x-34: a URL is asked conditionally only if its source kept it in a committed run.

    A 304 has no body, so a call site that is sent one must have kept what it
    needs to act on it. Before #29 every response's validator was remembered
    and every later GET of the URL was conditional, whoever asked: a DOI that
    two records cite, resolved twice in one run through one client, could have
    come back 304, which ``resolve_doi`` reads as "did not resolve".
    """

    def test_a_url_nobody_kept_is_asked_in_full_every_time(self) -> None:
        handler = recording()
        http = conditional(handler)
        http.get(LISTING)
        http.get(LISTING)
        assert handler.sent == [(None, None), (None, None)]

    def test_a_kept_url_is_asked_with_its_etag_and_a_304_brings_back_its_memo(self) -> None:
        handler = recording(304)
        http = conditional(handler, {LISTING: {"etag": ETAG, "memo": {"last": True}}})
        result = http.get(LISTING)
        assert handler.sent == [(ETAG, None)]
        assert (result.status_code, result.ok, result.text, result.memo) == (
            304, True, "", {"last": True}
        )

    def test_last_modified_stands_in_when_there_was_no_etag(self) -> None:
        stamp = "Wed, 18 Nov 2026 13:31:23 GMT"
        handler = recording(304, headers={"last-modified": stamp})
        result = conditional(handler, {LISTING: {"last_modified": stamp, "memo": 1}}).get(LISTING)
        assert handler.sent == [(None, stamp)]
        assert result.memo == 1

    def test_a_changed_page_comes_back_whole(self) -> None:
        result = conditional(recording(200), {LISTING: {"etag": 'W/"old"', "memo": 1}}).get(LISTING)
        assert (result.status_code, result.memo) == (200, None)
        assert result.json() == {"data": []}

    def test_a_call_site_that_cannot_serve_a_304_can_ask_in_full(self) -> None:
        handler = recording()
        conditional(handler, {LISTING: {"etag": ETAG, "memo": 1}}).get(LISTING, conditional=False)
        assert handler.sent == [(None, None)]

    def test_a_304_to_a_request_that_was_not_conditional_is_a_failed_fetch(self) -> None:
        """No body and no memo: an empty page here would read as an empty listing."""
        result = conditional(recording(304)).get(LISTING)
        assert result.ok is False
        assert "not conditional" in (result.error or "")

    def test_a_304_is_a_request_and_is_charged_to_its_host(self) -> None:
        """#46 still applies: a 304 is cheap, not free."""
        clock = Clock()
        pacer = Pacer(clock=clock, sleep=clock.sleep)
        pacer.configure({})

        def answer(request: httpx.Request) -> httpx.Response:
            clock.now += 0.4
            return httpx.Response(304, headers={"etag": ETAG})

        http = HarvestClient(
            client=httpx.Client(transport=PacedTransport(httpx.MockTransport(answer), pacer)),
            respect_robots=False, min_interval=0,
            fetch_state=FetchState(previous={LISTING: {"etag": ETAG, "memo": 1}}),
        )
        http.get(LISTING)
        http.get(LISTING)
        report = pacer.report()["api.datacite.org"]
        assert (report["requests"], report["not_modified"], report["request_seconds"]) == (2, 2, 0.8)


class TestKeepingAUrl:
    def _result(self, status: int = 200, **headers: str) -> FetchResult:
        return FetchResult(url=LISTING, status_code=status, changed=status == 200, headers=headers)

    def test_it_keeps_the_etag_and_the_memo(self) -> None:
        state = FetchState()
        state.keep(self._result(etag=ETAG, **{"last-modified": "Wed, 18 Nov 2026 13:31:23 GMT"}),
                   {"yielded": ["10.5072/a"]})
        assert state.kept == {LISTING: {"etag": ETAG, "memo": {"yielded": ["10.5072/a"]}}}

    def test_last_modified_is_kept_when_there_is_no_etag(self) -> None:
        state = FetchState()
        state.keep(self._result(**{"last-modified": "Wed, 18 Nov 2026 13:31:23 GMT"}), None)
        assert state.kept == {
            LISTING: {"last_modified": "Wed, 18 Nov 2026 13:31:23 GMT", "memo": None}
        }

    def test_a_response_with_nothing_to_send_back_is_not_kept(self) -> None:
        """Zenodo's listings, Crossref and OSTI send no validator at all (2026-12-15)."""
        state = FetchState()
        state.keep(self._result(), {"yielded": []})
        assert state.kept == {}

    def test_a_failed_response_is_not_kept(self) -> None:
        state = FetchState()
        state.keep(FetchResult(url=LISTING, status_code=503, changed=False, headers={"etag": ETAG}), 1)
        assert state.kept == {}

    def test_a_304_with_no_etag_keeps_the_one_it_answered(self) -> None:
        state = FetchState(previous={LISTING: {"etag": ETAG, "memo": 1}})
        state.keep(self._result(304), 1)
        assert state.kept == {LISTING: {"etag": ETAG, "memo": 1}}

    def test_nothing_kept_this_run_is_sent_this_run(self) -> None:
        """Keeping is for the next run; this run asks only what the last one kept."""
        handler = recording()
        http = conditional(handler)
        http.fetch_state.keep(http.get(LISTING), 1)
        http.get(LISTING)
        assert handler.sent == [(None, None), (None, None)]


class TestTheFetchStateFile:
    """``data/state/fetch-state.json``, and the event log it was saved beside."""

    STATES = {"datacite": {"urls": {LISTING: {"etag": ETAG, "memo": 1}}, "code": "c0de"}}

    def test_a_missing_file_is_an_empty_state(self, tmp_path) -> None:  # noqa: ANN001
        assert load_fetch_states(tmp_path / "fetch-state.json", beside="log") == {}

    def test_an_unreadable_file_costs_bodies_not_the_run(self, tmp_path) -> None:  # noqa: ANN001
        path = tmp_path / "fetch-state.json"
        path.write_text('{"events": "log", "sources": {', encoding="utf-8")
        assert load_fetch_states(path, beside="log") == {}

    def test_it_round_trips_sorted_and_newline_terminated(self, tmp_path) -> None:  # noqa: ANN001
        path = save_fetch_states(self.STATES, tmp_path / "state" / "fetch-state.json", beside="log")
        text = path.read_text(encoding="utf-8")
        assert text.endswith("}\n")
        assert text.index('"code"') < text.index('"urls"')
        assert load_fetch_states(path, beside="log") == self.STATES

    def test_it_holds_only_beside_the_event_log_it_was_saved_with(self, tmp_path) -> None:  # noqa: ANN001
        """Events put back, deleted or edited since: its 304s would skip what they lost."""
        path = save_fetch_states(self.STATES, tmp_path / "fetch-state.json", beside="log")
        assert load_fetch_states(path, beside="another log") == {}

    def test_it_lives_in_data_state(self, tmp_path) -> None:  # noqa: ANN001
        assert config.fetch_state_path(tmp_path) == tmp_path / "data" / "state" / "fetch-state.json"


class TestTheEventLogFingerprint:
    def _log(self, directory, **files: str):  # noqa: ANN001, ANN202
        directory.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (directory / f"{name}.jsonl").write_text(text, encoding="utf-8")
        return directory

    def test_the_same_log_has_the_same_fingerprint(self, tmp_path) -> None:  # noqa: ANN001
        one = self._log(tmp_path / "one", a="{}\n", b="{}\n")
        two = self._log(tmp_path / "two", b="{}\n", a="{}\n")
        assert fingerprint(one) == fingerprint(two)

    @pytest.mark.parametrize("change", ["an event appended", "an event put back", "a file removed",
                                        "an edit of the same length"])
    def test_any_change_to_the_log_changes_it(self, tmp_path, change: str) -> None:  # noqa: ANN001
        before = fingerprint(self._log(tmp_path, a='{"k": "1"}\n', b="{}\n"))
        if change == "an event appended":
            self._log(tmp_path, a='{"k": "1"}\n{"k": "2"}\n')
        elif change == "an event put back":
            self._log(tmp_path, a="")
        elif change == "a file removed":
            (tmp_path / "b.jsonl").unlink()
        else:
            self._log(tmp_path, a='{"k": "2"}\n')
        assert fingerprint(tmp_path) != before

    def test_an_empty_or_missing_log_has_one(self, tmp_path) -> None:  # noqa: ANN001
        assert fingerprint(tmp_path / "nowhere") == fingerprint(tmp_path)
