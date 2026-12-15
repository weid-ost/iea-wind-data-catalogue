"""HTTP etiquette: one client, one User-Agent, robots respected.

Every outbound request in this project goes through here. The rules are not
optional — this catalogue harvests other people's servers on a schedule and
must be a good citizen about it:

* a **descriptive User-Agent with a contact address**, so an operator who
  dislikes what we are doing can reach a human rather than a firewall rule;
* **robots.txt is respected**, cached per host for the run;
* **conditional GETs** — ETag and Last-Modified are stored per URL in the
  fetch state, so an unchanged page costs a 304 and no body;
* **an API's own rate limit is kept** — a host named in ``sources.yaml ->
  hosts`` is paced across the whole run, whichever source is asking, and a
  429 from it is waited out rather than read as an answer (:class:`Pacer`);
* **metadata and links only.** The catalogue never mirrors a file. If you find
  yourself writing bytes from a resource URL to disk, stop.
"""

from __future__ import annotations

import logging
import time
import urllib.robotparser
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from harvest import USER_AGENT

__all__ = [
    "USER_AGENT",
    "DEFAULT_TIMEOUT",
    "MAX_RESPONSE_BYTES",
    "MAX_RETRIES",
    "MAX_WAIT_PER_HOST",
    "PACER",
    "FetchResult",
    "HostPace",
    "PacedTransport",
    "Pacer",
    "RobotsCache",
    "HarvestClient",
    "build_client",
]

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30.0

#: The largest response body this harvester will read into a record. Every
#: byte fetched ends up in an ``data/events/*.jsonl`` line and a
#: ``data/records/*.json`` file, both committed to git on every change, and then
#: in a rendered HTML page and a Pagefind index entry. 8 MiB is an order of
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


@dataclass
class HostPace:
    """The pace set for one host, and what the run saw from it."""

    min_interval: float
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

    def as_dict(self) -> dict[str, Any]:
        return {
            "min_request_interval_seconds": self.min_interval,
            "requests": self.requests,
            "refused": self.refused,
            "retried": self.retried,
            "gave_up": self.gave_up,
            "advertised_limits": dict(sorted(self.advertised.items())),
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

    def configure(self, hosts: Mapping[str, Mapping[str, Any] | None] | None) -> None:
        """Pace the hosts ``sources.yaml -> hosts`` names, and zero the counts."""
        self.hosts = {
            str(host).lower(): HostPace(
                min_interval=float((options or {}).get("min_request_interval_seconds") or 0.0)
            )
            for host, options in (hosts or {}).items()
        }

    def report(self) -> dict[str, dict[str, Any]]:
        """``data/state/last-run.json -> hosts``: one entry per paced host."""
        return {host: self.hosts[host].as_dict() for host in sorted(self.hosts)}

    def send(self, request: httpx.Request, transport: httpx.BaseTransport) -> httpx.Response:
        pace = self.hosts.get(request.url.host.lower())
        if pace is None:
            return transport.handle_request(request)
        attempt = 0
        while True:
            self._wait_turn(pace)
            pace.requests += 1  # attempts: a request that fails in transit still took a turn
            response = transport.handle_request(request)
            self._note_limits(pace, response)
            if response.status_code != 429:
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
    """The outcome of one conditional GET."""

    url: str
    status_code: int | None
    changed: bool
    text: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.status_code is not None and self.status_code < 400

    def json(self) -> Any:
        import json as _json

        return _json.loads(self.text)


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
    """A polite HTTP client: robots-aware, rate-limited, conditional.

    ``fetch_state`` is a mutable ``{url: {"etag": ..., "last_modified": ...}}``
    map that an adapter may persist between runs to make its GETs conditional.
    Nothing here writes to disk.
    """

    def __init__(
        self,
        client: httpx.Client | None = None,
        robots: RobotsCache | None = None,
        min_interval: float = 0.2,
        respect_robots: bool = True,
        fetch_state: dict[str, dict[str, str]] | None = None,
    ) -> None:
        self._client = client or build_client()
        self._robots = robots if robots is not None else RobotsCache(self._client)
        self._min_interval = min_interval
        self._respect_robots = respect_robots
        self._last_request = 0.0
        self.fetch_state: dict[str, dict[str, str]] = fetch_state if fetch_state is not None else {}

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request
        if elapsed < self._min_interval:
            time.sleep(self._min_interval - elapsed)
        self._last_request = time.monotonic()

    def get(self, url: str, **kwargs: Any) -> FetchResult:
        """Conditional, robots-respecting GET. Never raises on transport error."""
        if self._respect_robots and not self._robots.allowed(url):
            log.warning("robots.txt disallows %s; skipping", url)
            return FetchResult(url=url, status_code=None, changed=False,
                               error="disallowed-by-robots")

        headers = dict(kwargs.pop("headers", {}))
        cached = self.fetch_state.get(url, {})
        if cached.get("etag"):
            headers["If-None-Match"] = cached["etag"]
        if cached.get("last_modified"):
            headers["If-Modified-Since"] = cached["last_modified"]

        self._throttle()
        try:
            response = self._client.get(url, headers=headers, **kwargs)
        except Exception as exc:
            log.warning("fetch failed for %s: %s", url, exc)
            return FetchResult(url=url, status_code=None, changed=False, error=str(exc))

        state: dict[str, str] = {}
        if response.headers.get("ETag"):
            state["etag"] = response.headers["ETag"]
        if response.headers.get("Last-Modified"):
            state["last_modified"] = response.headers["Last-Modified"]
        if state:
            self.fetch_state[url] = state

        if response.status_code == 304:
            return FetchResult(url=url, status_code=304, changed=False,
                               headers=dict(response.headers))

        # Redirects are followed, so the URL that robots.txt was consulted for
        # is not necessarily the URL that answered. Re-check the final one: a
        # redirect onto a host that disallows us is exactly the case a polite
        # crawler has to notice (scrape-11).
        final = str(response.url)
        if self._respect_robots and final != url and not self._robots.allowed(final):
            log.warning("robots.txt disallows %s (redirected from %s); discarding", final, url)
            return FetchResult(url=url, status_code=response.status_code, changed=False,
                               error="disallowed-by-robots-after-redirect")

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
