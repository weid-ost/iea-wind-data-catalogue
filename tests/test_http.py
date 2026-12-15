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
import pytest

from harvest import config
from harvest.http import (
    FIRST_RETRY_WAIT,
    MAX_RETRIES,
    MAX_SECONDS_PER_HOST,
    MAX_WAIT_PER_HOST,
    PACER,
    HarvestClient,
    HostBudgetSpent,
    PacedTransport,
    Pacer,
    build_client,
)

CROSSREF = "api.crossref.org"
SEARCH = "https://api.crossref.org/works?query.bibliographic=wake"
LOOKUP = "https://api.crossref.org/works/10.5072/x-27"

#: Crossref's polite-pool limit for searches and filtered lists, in requests a
#: second (crossref.org/documentation/retrieve-metadata/rest-api/
#: access-and-authentication, checked 2026-12-15). The tighter of its two.
POLITE_SEARCH_LIMIT = 3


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
            "min_request_interval_seconds": 1.0, "requests": 0, "refused": 0,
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
    def test_sources_yaml_paces_crossref_under_its_polite_search_limit(self) -> None:
        hosts = config.load_hosts()
        interval = float(hosts[CROSSREF]["min_request_interval_seconds"])

        assert 1 / interval < POLITE_SEARCH_LIMIT, (
            "the pace must stay under 3 requests a second, Crossref's limit for searches"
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

