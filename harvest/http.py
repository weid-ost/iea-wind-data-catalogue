"""HTTP etiquette: one client, one User-Agent, robots respected.

Every outbound request in this project goes through here. The rules are not
optional — this catalogue harvests other people's servers on a schedule and
must be a good citizen about it:

* a **descriptive User-Agent with a contact address**, so an operator who
  dislikes what we are doing can reach a human rather than a firewall rule;
* **robots.txt is respected**, cached per host for the run;
* **conditional GETs, where a call site can use the answer** (#29) — a URL is
  asked with ``If-None-Match`` / ``If-Modified-Since`` only if its source's
  last committed run kept it (:class:`FetchState`), so an unchanged page costs
  a 304 and no body, and a call site that cannot serve a 304 is never sent one;
* **an API's own rate limit is kept** — a host named in ``sources.yaml ->
  hosts`` is paced across the whole run, whichever source is asking, and a
  429 from it is waited out rather than read as an answer (:class:`Pacer`);
* **no host can take the run down with it** — each host has a time budget
  per run (:data:`MAX_SECONDS_PER_HOST`). Once a slow or silent host has spent
  it, further requests to it fail at once, and its source carries on as it
  does after any failed fetch;
* **metadata and links only.** The catalogue never mirrors a file. If you find
  yourself writing bytes from a resource URL to disk, stop.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.robotparser
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from harvest import USER_AGENT

__all__ = [
    "USER_AGENT",
    "DEFAULT_TIMEOUT",
    "MAX_RESPONSE_BYTES",
    "MAX_RETRIES",
    "MAX_SECONDS_PER_HOST",
    "MAX_WAIT_PER_HOST",
    "PACER",
    "FetchResult",
    "FetchState",
    "HostBudgetSpent",
    "HostPace",
    "PacedTransport",
    "Pacer",
    "RobotsCache",
    "HarvestClient",
    "build_client",
    "load_fetch_states",
    "save_fetch_states",
]

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30.0

#: The largest response body this harvester will read into a record. Every
#: byte fetched ends up in an ``data/events/*.jsonl`` line and a
#: ``data/records/*.json`` file, both committed to git on every change, and then
#: in a rendered HTML page. 8 MiB is an order of
#: magnitude more than the largest real metadata response any of the seven
#: sources returns, and small enough that a pathological or hostile upstream
#: cannot inflate the repository (scrape-07, scrape-11).
MAX_RESPONSE_BYTES = 8 * 1024 * 1024

#: How many times one request is retried after a 429, and how long one run may
#: spend waiting on refusals from any one host. The second bound is what keeps
#: a host that refuses everything from stalling the harvest (the job has 30
#: minutes): once it is spent, a 429 comes straight back to the caller, which
#: is how every refusal was handled before pacing existed (x-27).
MAX_RETRIES = 2
MAX_WAIT_PER_HOST = 60.0

#: Wait before the first retry when a 429 carries no ``Retry-After``; it
#: doubles for the second. Crossref documents neither the header nor a wait,
#: only "wait a short while and try your request again at a lower rate".
FIRST_RETRY_WAIT = 2.0

#: How long one run may wait on any one host, counted in request time: from
#: sending a request to its answer, or to its timeout. The job had 30 minutes,
#: and on 15 December 2026 Zenodo timed out on 28 requests at 30 s each, so one
#: slow host used 24 of them and the job was cancelled before anything was
#: materialised (x-28). A normal run spends under a minute on most hosts and
#: two or three on the busiest, so five minutes is ample on a good day and
#: bounds a bad one. Once it is spent, further requests to that host fail at
#: once (:class:`HostBudgetSpent`). A host's entry in ``sources.yaml -> hosts``
#: can set ``max_seconds_per_run`` to change it.
MAX_SECONDS_PER_HOST = 300.0

#: Seconds of wall-clock time the whole harvest may spend asking, from the
#: moment the pacer is configured. The hosts' budgets together are 30 minutes
#: of request time (GitHub 480 s, OSTI and arXiv 60 s each, the rest 300 s,
#: ``sources.yaml -> hosts``), and the pacing and throttle sleeps are charged to
#: none of them: on 15 December 2026 a cold read spent 233 s outside its
#: request time, and 429 waits can add 60 s on each paced host. So a day on
#: which several hosts are slow could still reach the job's limit, and the
#: events would be put back (#48). Past this deadline every host counts as
#: spent: each source stops cleanly and is read in part, and the run has the
#: rest of the job's 50 minutes to materialise, pass the gate and commit (H8).
#: A test holds it 8 minutes inside the workflow's timeout-minutes.
MAX_SECONDS_PER_RUN = 40 * 60.0


class HostBudgetSpent(httpx.TransportError):
    """Raised in place of a request to a host whose time budget for the run is spent.

    A transport error, so every caller treats it as the fetch failure it is:
    :class:`HarvestClient` returns a failed result, DOI resolution reports the
    registry unreachable, and the adapter degrades as it would for a timeout.
    """


@dataclass
class HostPace:
    """The pace set for one host, and what the run saw from it."""

    min_interval: float
    #: False for a host ``sources.yaml -> hosts`` doesn't name: it is timed
    #: against its budget, but not paced, and a 429 from it goes straight back.
    paced: bool = True
    last_request: float | None = None
    requests: int = 0
    refused: int = 0
    retried: int = 0
    gave_up: int = 0
    waited: float = 0.0
    #: ``{pool: "3 per 1s"}`` from ``x-api-pool`` and ``x-rate-limit-*`` on the
    #: host's answers. Crossref sends both on every response, so the run report
    #: shows which pool the harvest was in and the limit that pool had that day.
    advertised: dict[str, str] = field(default_factory=dict)
    #: Seconds of request time this run may spend on the host, and has spent.
    budget: float = MAX_SECONDS_PER_HOST
    spent: float = 0.0
    #: Requests that failed in transit (a timeout, a refused connection), and
    #: requests never sent because the budget was already spent.
    failed: int = 0
    skipped: int = 0
    #: Of ``skipped``, those not sent because the run's deadline had passed (H8).
    after_deadline: int = 0
    #: Requests answered 304 Not Modified (#29). Each is still a request, and
    #: its time is charged to the budget like any other.
    not_modified: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "min_request_interval_seconds": self.min_interval,
            "requests": self.requests,
            "not_modified": self.not_modified,
            "refused": self.refused,
            "retried": self.retried,
            "gave_up": self.gave_up,
            "advertised_limits": dict(sorted(self.advertised.items())),
            "request_seconds": round(self.spent, 1),
            "max_seconds_per_run": self.budget,
            "failed": self.failed,
            "skipped": self.skipped,
            **({"skipped_after_run_deadline": self.after_deadline} if self.after_deadline else {}),
        }


class Pacer:
    """Per-host pacing and 429 handling for every client in the process (x-27).

    A per-client interval cannot keep an API's limit: Crossref counts requests
    per *harvester*, and three sources reach it through separate clients — the
    Crossref adapter, the DOI resolver and the iea-wind.org title search. The
    last of those had no pacing at all, so on 14 December 2026 Crossref refused
    72 of its 83 searches and every one was lost.

    One process is one harvest and the harvest is single-threaded, so one
    module-level instance (:data:`PACER`) is the whole of the shared state.
    ``clock`` and ``sleep`` are injectable so the tests never wait.
    """

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.clock = clock
        self.sleep = sleep
        self.hosts: dict[str, HostPace] = {}
        #: The clock reading past which no host is asked (:data:`MAX_SECONDS_PER_RUN`);
        #: ``None`` until :meth:`configure` starts the run.
        self.deadline: float | None = None
        self.run_seconds = MAX_SECONDS_PER_RUN

    def configure(
        self,
        hosts: Mapping[str, Mapping[str, Any] | None] | None,
        run_seconds: float = MAX_SECONDS_PER_RUN,
    ) -> None:
        """Pace the hosts ``sources.yaml -> hosts`` names, zero the counts, and start the run's clock."""
        self.run_seconds = run_seconds
        self.deadline = self.clock() + run_seconds
        self.hosts = {
            str(host).lower(): HostPace(
                min_interval=float((options or {}).get("min_request_interval_seconds") or 0.0),
                budget=float((options or {}).get("max_seconds_per_run") or MAX_SECONDS_PER_HOST),
            )
            for host, options in (hosts or {}).items()
        }

    def report(self) -> dict[str, dict[str, Any]]:
        """``data/state/last-run.json -> hosts``: every host the run asked or paces."""
        return {host: self.hosts[host].as_dict() for host in sorted(self.hosts)}

    def spent(self, url: str) -> bool:
        """Has the host of ``url`` had its time for this run? A caller with a queue stops there."""
        if self._past_deadline():
            return True
        pace = self.hosts.get((urlsplit(url).hostname or "").lower())
        return pace is not None and pace.spent >= pace.budget

    def _past_deadline(self) -> bool:
        return self.deadline is not None and self.clock() >= self.deadline

    def send(self, request: httpx.Request, transport: httpx.BaseTransport) -> httpx.Response:
        host = request.url.host.lower()
        pace = self.hosts.get(host)
        if pace is None:
            # Not paced, but still on the clock: the budget is for every host.
            pace = self.hosts[host] = HostPace(min_interval=0.0, paced=False)
        attempt = 0
        while True:
            if self._past_deadline():
                pace.skipped += 1
                pace.after_deadline += 1
                raise HostBudgetSpent(
                    f"the run has had its {self.run_seconds:.0f} s of asking; not asking "
                    f"{host} again until the next run",
                    request=request,
                )
            if pace.spent >= pace.budget:
                pace.skipped += 1
                raise HostBudgetSpent(
                    f"{host} has had its {pace.budget:.0f} s for this run; not asking it again "
                    "until the next run",
                    request=request,
                )
            self._wait_turn(pace)
            pace.requests += 1  # attempts: a request that fails in transit still took a turn
            response = self._timed(pace, request, transport)
            self._note_limits(pace, response)
            if response.status_code == 304:
                pace.not_modified += 1
            if response.status_code != 429 or not pace.paced:
                return response
            pace.refused += 1
            wait = _retry_after(response) or FIRST_RETRY_WAIT * 2**attempt
            if attempt >= MAX_RETRIES or pace.waited + wait > MAX_WAIT_PER_HOST:
                pace.gave_up += 1
                log.warning(
                    "%s refused %s with HTTP 429 and the retries are spent; the caller "
                    "gets the refusal", request.url.host, request.url,
                )
                return response
            response.close()
            pace.retried += 1
            pace.waited += wait
            log.info("%s answered HTTP 429; waiting %.1f s before retrying", request.url.host, wait)
            self.sleep(wait)
            attempt += 1

    def _timed(
        self, pace: HostPace, request: httpx.Request, transport: httpx.BaseTransport
    ) -> httpx.Response:
        """Send, and charge the time to the host's budget, whether it answered or not."""
        started = self.clock()
        try:
            return transport.handle_request(request)
        except Exception:
            pace.failed += 1
            raise
        finally:
            pace.spent += self.clock() - started
            if pace.spent >= pace.budget and not pace.skipped:
                log.warning(
                    "%s has taken %.0f s over %d requests this run, its budget; further "
                    "requests to it fail until the next run",
                    request.url.host, pace.spent, pace.requests,
                )

    def _wait_turn(self, pace: HostPace) -> None:
        if pace.last_request is not None:
            wait = pace.last_request + pace.min_interval - self.clock()
            if wait > 0:
                self.sleep(wait)
        pace.last_request = self.clock()

    @staticmethod
    def _note_limits(pace: HostPace, response: httpx.Response) -> None:
        limit = response.headers.get("x-rate-limit-limit")
        if limit:
            pool = response.headers.get("x-api-pool") or "unnamed"
            interval = response.headers.get("x-rate-limit-interval") or "?"
            pace.advertised[pool] = f"{limit} per {interval}"


def _retry_after(response: httpx.Response) -> float | None:
    """``Retry-After`` in seconds, when the host sends it as a number."""
    try:
        seconds = float(response.headers.get("retry-after", ""))
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


#: The process's pacer. ``harvest run`` configures it from ``sources.yaml``;
#: until then it paces nothing, which is what every test sees.
PACER = Pacer()


class PacedTransport(httpx.BaseTransport):
    """The transport :func:`build_client` installs: every request meets the pacer."""

    def __init__(self, inner: httpx.BaseTransport, pacer: Pacer | None = None) -> None:
        self._inner = inner
        self._pacer = pacer

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return (self._pacer or PACER).send(request, self._inner)

    def close(self) -> None:
        self._inner.close()


def build_client(timeout: float = DEFAULT_TIMEOUT, **kwargs: Any) -> httpx.Client:
    """An ``httpx.Client`` with the project's headers, redirect policy and pacing."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/html;q=0.9, */*;q=0.5",
        **kwargs.pop("headers", {}),
    }
    transport = PacedTransport(kwargs.pop("transport", None) or httpx.HTTPTransport())
    return httpx.Client(
        headers=headers, timeout=timeout, follow_redirects=True, transport=transport, **kwargs
    )


@dataclass
class FetchResult:
    """The outcome of one GET."""

    url: str
    status_code: int | None
    changed: bool
    text: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    error: str | None = None
    #: On a 304: what the call site kept with the validator when it last read
    #: this URL in full (:meth:`FetchState.keep`). A 304 has no body, so this
    #: is all the call site has to act on.
    memo: Any = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.status_code is not None and self.status_code < 400

    def json(self) -> Any:
        return json.loads(self.text)


def _validators(headers: Mapping[str, str] | None) -> dict[str, str]:
    """What makes the next GET of a URL conditional: its ETag, else its Last-Modified.

    One is enough. A server that receives both evaluates ``If-None-Match`` and
    ignores ``If-Modified-Since`` (RFC 9110 §13.2.2), and the fetch state is
    committed every week, so the second would be bytes for nothing.
    """
    lowered = {str(key).lower(): value for key, value in (headers or {}).items()}
    if lowered.get("etag"):
        return {"etag": lowered["etag"]}
    if lowered.get("last-modified"):
        return {"last_modified": lowered["last-modified"]}
    return {}


@dataclass
class FetchState:
    """One source's conditional-GET state, carried from one run to the next (#29).

    ``previous`` is what the source's last committed run kept: ``{url: {"etag"
    or "last_modified": ..., "memo": ...}}``. Only a URL in it is asked
    conditionally, so a call site that never keeps a URL is never sent a 304.

    A 304 has no body. What the call site needs in order to act on one (which
    records the page listed, whether another page follows) is the ``memo`` it
    kept with the validator, and :meth:`HarvestClient.get` hands it back.

    ``kept`` is what this run keeps for the next. A call site adds a URL with
    :meth:`keep` once it has dealt with everything the response yielded. A URL
    that nobody keeps is asked in full next time, which is always safe: it
    costs a body, never a record. Whether ``kept`` is written at all is
    :func:`harvest.adapters.base.run_adapter`'s decision, because only it
    knows whether everything the source yielded was written.

    ``not_modified`` counts the records a call site served from a 304 instead
    of reading them again, for ``data/state/last-run.json``.
    """

    previous: dict[str, dict[str, Any]] = field(default_factory=dict)
    kept: dict[str, dict[str, Any]] = field(default_factory=dict)
    not_modified: int = 0

    def keep(self, result: FetchResult, memo: Any) -> None:
        """Ask for ``result.url`` conditionally next run, and hand ``memo`` back on a 304.

        Call it only after everything the response yielded has been dealt with.
        A response with no validator is not kept: there is nothing to send.
        """
        if not result.ok:
            return
        validators = _validators(result.headers)
        if not validators and result.status_code == 304:
            previous = self.previous.get(result.url) or {}
            validators = {k: previous[k] for k in ("etag", "last_modified") if previous.get(k)}
        if validators:
            self.kept[result.url] = {**validators, "memo": memo}


def load_fetch_states(path: Path, beside: str) -> dict[str, Any]:
    """Each source's entry in ``data/state/fetch-state.json``, if it still holds.

    ``beside`` is the fingerprint of the event log as it stands now
    (:func:`harvest.events.fingerprint`). The file holds only beside the event
    log it was saved with: if anything has put back, removed or edited an event
    since, its validators would answer 304 for pages whose changes are no
    longer in the log, so none is used. A missing or unreadable file is the
    same. Losing the state is always safe: every request goes out in full,
    which costs bodies, never records.
    """
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("%s is unreadable (%s); every request goes out in full this run", path, exc)
        return {}
    if not isinstance(saved, dict) or not isinstance(saved.get("sources"), dict):
        return {}
    if saved.get("events") != beside:
        log.warning("data/events has changed since %s was saved; every request goes out in "
                    "full this run", path.name)
        return {}
    return saved["sources"]


def save_fetch_states(states: Mapping[str, Any], path: Path, beside: str) -> Path:
    """Write ``data/state/fetch-state.json`` beside the event log ``beside`` fingerprints.

    Sorted, so the weekly diff is only the pages that moved.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"events": beside, "sources": states}, indent=2, sort_keys=True,
                   ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return path


class RobotsCache:
    """Per-host ``robots.txt``, fetched once per run.

    A host we cannot reach robots.txt for is treated as **allowed** — the
    convention when robots.txt is absent — but a host that serves a robots.txt
    disallowing us is obeyed without argument.
    """

    def __init__(self, client: httpx.Client | None = None, user_agent: str = USER_AGENT) -> None:
        self._client = client
        self._user_agent = user_agent
        self._parsers: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    def _parser(self, url: str) -> urllib.robotparser.RobotFileParser | None:
        parts = urlsplit(url)
        host = f"{parts.scheme}://{parts.netloc}"
        if host in self._parsers:
            return self._parsers[host]
        robots_url = urlunsplit((parts.scheme, parts.netloc, "/robots.txt", "", ""))
        parser: urllib.robotparser.RobotFileParser | None = None
        try:
            client = self._client or build_client()
            response = client.get(robots_url, timeout=10.0)
            if response.status_code == 200:
                parser = urllib.robotparser.RobotFileParser()
                parser.parse(response.text.splitlines())
        except Exception as exc:
            log.info("robots.txt unavailable for %s (%s); assuming allowed", host, exc)
        self._parsers[host] = parser
        return parser

    def allowed(self, url: str) -> bool:
        parser = self._parser(url)
        if parser is None:
            return True
        return parser.can_fetch(self._user_agent, url)


class HarvestClient:
    """A polite HTTP client: robots-aware, rate-limited, conditional where asked.

    ``fetch_state`` is the source's :class:`FetchState`. A GET is conditional
    only for a URL the source's last committed run kept in it, and a 304 comes
    back with the memo kept beside the validator. With no fetch state, nothing
    is ever conditional. Nothing here writes to disk.
    """

    def __init__(
        self,
        client: httpx.Client | None = None,
        robots: RobotsCache | None = None,
        min_interval: float = 0.2,
        respect_robots: bool = True,
        fetch_state: FetchState | None = None,
    ) -> None:
        self._client = client or build_client()
        self._robots = robots if robots is not None else RobotsCache(self._client)
        self._min_interval = min_interval
        self._respect_robots = respect_robots
        self._last_request = 0.0
        self.fetch_state = fetch_state if fetch_state is not None else FetchState()

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request
        if elapsed < self._min_interval:
            time.sleep(self._min_interval - elapsed)
        self._last_request = time.monotonic()

    def get(self, url: str, conditional: bool = True, **kwargs: Any) -> FetchResult:
        """Robots-respecting GET. Never raises on transport error.

        Conditional when the fetch state holds a validator for ``url``, unless
        ``conditional=False``: that is for a call site that got a 304 it cannot
        serve, and has to read the page after all.
        """
        if self._respect_robots and not self._robots.allowed(url):
            log.warning("robots.txt disallows %s; skipping", url)
            return FetchResult(url=url, status_code=None, changed=False,
                               error="disallowed-by-robots")

        headers = dict(kwargs.pop("headers", {}))
        kept = (self.fetch_state.previous.get(url) or {}) if conditional else {}
        if kept.get("etag"):
            headers["If-None-Match"] = kept["etag"]
        elif kept.get("last_modified"):
            headers["If-Modified-Since"] = kept["last_modified"]
        asked = "If-None-Match" in headers or "If-Modified-Since" in headers

        self._throttle()
        try:
            response = self._client.get(url, headers=headers, **kwargs)
        except Exception as exc:
            log.warning("fetch failed for %s: %s", url, exc)
            return FetchResult(url=url, status_code=None, changed=False, error=str(exc))

        # Redirects are followed, so the URL that robots.txt was consulted for
        # is not necessarily the URL that answered. Re-check the final one: a
        # redirect onto a host that disallows us is exactly the case a polite
        # crawler has to notice (scrape-11).
        final = str(response.url)
        if self._respect_robots and final != url and not self._robots.allowed(final):
            log.warning("robots.txt disallows %s (redirected from %s); discarding", final, url)
            return FetchResult(url=url, status_code=response.status_code, changed=False,
                               error="disallowed-by-robots-after-redirect")

        if response.status_code == 304:
            if not asked:
                # A 304 answers a conditional request, and this was not one:
                # there is no body, and no memo to stand in for it.
                log.warning("%s answered 304 to a request that was not conditional", url)
                return FetchResult(url=url, status_code=304, changed=False,
                                   headers=dict(response.headers),
                                   error="HTTP 304 to a request that was not conditional")
            log.info("304 Not Modified: %s", url)
            return FetchResult(url=url, status_code=304, changed=False,
                               headers=dict(response.headers), memo=kept.get("memo"))

        body = response.content
        if len(body) > MAX_RESPONSE_BYTES:
            # An unbounded body is an unbounded event line and an unbounded
            # record file, committed to git on every change (scrape-07). A
            # response this size is a bug or an attack, never wind metadata.
            log.warning(
                "%s returned %s bytes, over the %s-byte ceiling; treating it as unusable",
                url, len(body), MAX_RESPONSE_BYTES,
            )
            return FetchResult(url=url, status_code=response.status_code, changed=False,
                               error=f"response-too-large ({len(body)} bytes)")

        return FetchResult(
            url=url,
            status_code=response.status_code,
            changed=True,
            text=response.text,
            headers=dict(response.headers),
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "HarvestClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
