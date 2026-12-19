"""Shared fixtures.

Every test that touches the filesystem works in a throwaway repository root
built by the ``repo`` fixture. Nothing in the suite writes into the real
``data/events/``, ``data/records/`` or ``data/state/``, and nothing touches the network — the
DOI resolver and every adapter take an injected client for exactly that reason.
"""

from __future__ import annotations

import importlib
import json
import shutil
from pathlib import Path

import httpx
import pytest

REAL_ROOT = Path(__file__).resolve().parent.parent

#: The sources in ``sources.yaml``: the seven tracks, then arXiv (#65).
EVERY_SOURCE = ("zenodo", "datacite", "crossref", "github", "osti", "ieawind", "wdh", "arxiv")


def assembled(adapter, registry=None) -> list:  # noqa: ANN001
    """What an adapter's fetch and infer halves make of its routes, in memory.

    ``harvest()`` (the fetch stage), then ``assemble()`` (the infer stage)
    against ``registry``, or against the registries asked directly through the
    adapter's own client (:class:`harvest.registry.LiveRegistry`), as
    ``run_adapter`` does. Observations only: a :class:`Deferral` is dropped.
    """
    from harvest.adapters.base import Deferral
    from harvest.registry import LiveRegistry

    raws = list(adapter.harvest())
    if registry is None:
        registry = LiveRegistry(adapter.registry_client())
    return [item for item in adapter.assemble(raws, registry) if not isinstance(item, Deferral)]


def stub_sources() -> list[str]:
    """The sources whose adapter is still the foundation stub.

    A stub module carries **two** markers: the module attribute ``_TODO`` and
    the word ``STUB.`` in its docstring. A track that implements its adapter
    removes both. Either one is enough to recognise a stub here, because the
    five adapter tracks each keyed off a different one and the two Tier-3
    tracks have not landed yet — accepting both keeps this correct however the
    remaining tracks are written.

    Tests about stub behaviour iterate over this rather than over all seven, so
    that they keep testing what they mean as adapters land — and so that no
    test in this suite accidentally calls a live API.
    """
    stubs = []
    for name in EVERY_SOURCE:
        module = importlib.import_module(f"harvest.adapters.{name}")
        if hasattr(module, "_TODO") or "STUB" in (module.__doc__ or ""):
            stubs.append(name)
    return stubs


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the "nothing touches the network" rule enforceable, not aspirational.

    Once a track ships a real adapter, ``python -m harvest run`` in the CLI
    tests would otherwise reach out to a live API. Blocking happens at the
    **real transport**, which is deliberate on two counts:

    * ``httpx.MockTransport`` still works, so an adapter test can inject a fake
      upstream and exercise the whole client stack offline;
    * an adapter that reaches for the network anyway sees a transport error,
      which :class:`harvest.http.HarvestClient` turns into an unreachable
      source — the degradation path every adapter must already handle, rather
      than a flaky, impolite test that depends on somebody else's uptime.

    Adapters under test get their client injected (``Adapter(client=...)``).
    """

    def blocked(self, request: httpx.Request, **kwargs: object) -> httpx.Response:
        raise httpx.ConnectError(
            f"network access is blocked in tests (attempted {request.url}); "
            "inject an httpx.MockTransport instead"
        )

    async def blocked_async(self, request: httpx.Request, **kwargs: object) -> httpx.Response:
        raise httpx.ConnectError(
            f"network access is blocked in tests (attempted {request.url}); "
            "inject an httpx.MockTransport instead"
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked_async)


@pytest.fixture(autouse=True)
def no_pacing_waits(monkeypatch: pytest.MonkeyPatch):
    """``harvest run`` paces Crossref (x-27); no test waits for it.

    The CLI tests run the real pipeline against the real ``sources.yaml``, which
    configures the process-wide pacer. Its waits are skipped, and its hosts are
    cleared afterwards so one test's counts never reach the next. The pacer's
    own tests build a :class:`harvest.http.Pacer` with a fake clock instead.
    """
    from harvest import http

    monkeypatch.setattr(http.PACER, "sleep", lambda seconds: None)
    yield
    http.PACER.configure({})


#: Every credential the harvester can pick up from the environment. Cleared for
#: every test, so that a developer with a real ``GITHUB_TOKEN`` exported (or a
#: CI job that has one) never gets a different suite from everyone else. The
#: Tier-3 tests in particular assert what happens when there is *no* key.
_CREDENTIAL_ENV = (
    "HARVEST_LLM_TOKEN",
    "HARVEST_LLM_ENDPOINT",
    "HARVEST_LLM_MODEL",
    "HARVEST_LLM_CACHE_LINEAGE",
    "HARVEST_MAX_EXTRACTIONS",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_API_BASE",
    "OPENAI_MODEL",
    "MODEL_ID",
    "GITHUB_TOKEN",
    "WDH_API_TOKEN",
    "HARVEST_ROOT",
    # Workload Identity Federation (ADR-0030 as amended): the four repository
    # variables, and the two a runner exposes to a job with id-token: write.
    # Cleared so no test can attempt a live token exchange.
    "ANTHROPIC_FEDERATION_RULE_ID",
    "ANTHROPIC_ORGANIZATION_ID",
    "ANTHROPIC_SERVICE_ACCOUNT_ID",
    "ANTHROPIC_WORKSPACE_ID",
    "ACTIONS_ID_TOKEN_REQUEST_URL",
    "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
    "ANTHROPIC_API_KEY",
)


@pytest.fixture(autouse=True)
def no_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test sees a real credential, whatever the developer has exported.

    The companion to :func:`no_network`: that one stops the suite reaching a
    live API, this one stops it *authenticating* to one, and stops a stray
    ``HARVEST_LLM_*`` in the shell turning the deterministic Tier-3 assertions
    into a live inference call (ADR-0031).
    """
    for name in _CREDENTIAL_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A throwaway repository root with the real registers copied in."""
    for name in ("organizations.yaml", "groups.yaml", "sources.yaml"):
        shutil.copy(REAL_ROOT / name, tmp_path / name)
    for name in ("events", "records", "state", "cache"):
        (tmp_path / "data" / name).mkdir(parents=True)
    return tmp_path


@pytest.fixture
def events_dir(repo: Path) -> Path:
    return repo / "data" / "events"


@pytest.fixture
def records_dir(repo: Path) -> Path:
    return repo / "data" / "records"


class FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self) -> dict:
        return self._payload


class FakeClient:
    """A DOI resolver stand-in. ``known`` maps a DOI to the agency that has it."""

    def __init__(
        self,
        known: dict[str, str] | None = None,
        raise_for: set[str] | None = None,
        refuse_for: set[str] | None = None,
    ):
        self.known = known or {}
        self.raise_for = raise_for or set()
        #: Agencies that answer HTTP 429, as a rate-limited registry does (x-27).
        self.refuse_for = refuse_for or set()
        self.calls: list[str] = []

    def get(self, url: str, **kwargs):  # noqa: ANN003
        self.calls.append(url)
        for prefix, agency in (
            ("https://api.datacite.org/dois/", "datacite"),
            ("https://api.crossref.org/works/", "crossref"),
        ):
            if url.startswith(prefix):
                doi = url[len(prefix):]
                if agency in self.raise_for:
                    raise ConnectionError(f"{agency} is down")
                if agency in self.refuse_for:
                    return FakeResponse(429)
                if self.known.get(doi) == agency:
                    return FakeResponse(200, {"data": {"id": doi}})
                return FakeResponse(404)
        return FakeResponse(404)


@pytest.fixture
def fake_client() -> type[FakeClient]:
    return FakeClient


def load_fixtures(source: str, pattern: str = "*.json") -> list[dict]:
    """Every expectation file for one source, parsed, in id order.

    Five adapter tracks each grew their own module-local, zero-argument copy of
    this, which is why the snippet in
    ``docs/runbooks/add-a-source-adapter.md`` §4 — written against a shared
    ``load_fixtures(source)`` — could not be pasted and run (compliance-10).
    This is that helper. It skips ``raw/`` by construction: expectations live in
    ``data/fixtures/<source>/``, payloads one directory down.

    >>> load_fixtures("osti")[0]["fixture_id"]
    'osti-01-canonical'
    """
    from harvest import config

    directory = config.fixtures_dir() / source
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(directory.glob(pattern))
    ]
