"""The adapter interface, asserted for every adapter ``sources.yaml`` names.

:mod:`harvest.adapters.base` explains the interface; ADR-0026, ADR-0041 and
ADR-0044 give the reasons. Each test here is one rule an adapter keeps, run
over every registered adapter and, for ``map()``, over every
``source_namespace`` fixture its source has, so a new adapter or a new fixture
is held to the rules without anyone adding a test.
"""

from __future__ import annotations

import ast
import builtins
import datetime as _dt
import importlib
import io
import json
import sys
from pathlib import Path
from typing import Any, Iterable

import httpx
import pytest

from harvest import USER_AGENT, config
from harvest.adapters.base import (
    ADAPTERS,
    Adapter,
    SourceConfig,
    load_adapters,
    register,
)
from harvest.events import record_scrape
from harvest.http import HarvestClient, build_client
from harvest.licenses import LICENSE_IDS, UNMAPPED_LICENSE_ID, map_license
from harvest.models import MappedObservation, RawObservation
from harvest.registry import AUTHORITIES

ROOT = Path(__file__).resolve().parent.parent
HARVEST = ROOT / "harvest"
SOURCES = config.load_sources()
load_adapters(list(SOURCES))
NAMES = sorted(SOURCES)

#: The one source whose observation states which Task a work belongs to: an
#: iea-wind.org Task page names its Task itself. Every other Task is read at
#: materialise time (ADR-0040), from the register, so editing it needs no
#: re-harvest.
STATES_ITS_TASK = {"ieawind"}

#: The call sites that keep conditional-GET validators (#29): DataCite's
#: listing pages, and GitHub's READMEs and release lists. Zenodo, Crossref,
#: OSTI and iea-wind.org send no validator a 304 can answer (checked
#: 2026-12-15), and a DOI description is described from a full answer or not
#: at all. A new call site that keeps validators needs its own fixture.
KEEPS_VALIDATORS = {"datacite", "github"}


def adapter_of(name: str, client: Any = None) -> Adapter:
    return ADAPTERS[name](config=SourceConfig.from_mapping(name, SOURCES[name]), client=client)


def fixture_cases() -> list[tuple[str, str, RawObservation]]:
    """Every ``source_namespace`` fixture, as the ``RawObservation`` ``harvest()`` yields."""
    cases = []
    for name in NAMES:
        directory = config.fixtures_dir() / name
        for path in sorted(directory.glob("*.json")):
            fixture = json.loads(path.read_text(encoding="utf-8"))
            if fixture.get("fixture_kind") != "source_namespace":
                continue
            payload = json.loads((directory / fixture["raw"]).read_text(encoding="utf-8"))
            cases.append((name, fixture["fixture_id"], RawObservation(
                source_system=name, source_id=fixture["source_id"],
                source_key=fixture["source_key"], fetched_at="2026-08-31T00:00:00Z",
                payload=payload,
            )))
    return cases


CASES = fixture_cases()
CASE_IDS = [case_id for _name, case_id, _raw in CASES]


def module_tree(name: str) -> ast.Module:
    return ast.parse((HARVEST / "adapters" / f"{name}.py").read_text(encoding="utf-8"))


@pytest.fixture
def requests_sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every request any httpx client tries to send. Each one fails.

    The conftest already blocks the real transport, but ``HarvestClient``
    turns a transport error into a failed result, so a request made where none
    may be would pass unseen without this.
    """
    sent: list[str] = []

    def refuse(self: httpx.Client, request: httpx.Request, **_: Any) -> httpx.Response:
        sent.append(str(request.url))
        raise httpx.ConnectError("no request may be sent here", request=request)

    monkeypatch.setattr(httpx.Client, "send", refuse)
    return sent


# ---------------------------------------------------------------------------
# Registration: the source name is the module name, the class's source_name
# and the sources.yaml key
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", NAMES)
def test_every_source_has_an_adapter_registered_under_its_own_name(name: str) -> None:
    adapter = ADAPTERS.get(name)
    assert adapter is not None, f"sources.yaml names {name!r}, and no adapter registered it"
    assert adapter.source_name == name
    assert adapter.__module__ == f"harvest.adapters.{name}"


def test_an_adapter_module_that_fails_to_import_is_skipped_not_fatal() -> None:
    before = dict(ADAPTERS)
    assert load_adapters(["no_such_source"]) == before


def test_register_refuses_a_nameless_adapter_and_a_second_claim_to_a_name() -> None:
    class Nameless(Adapter):
        def harvest(self) -> Iterable[RawObservation]:
            return []

        def map(self, raw: RawObservation) -> MappedObservation:
            raise NotImplementedError

    class Impostor(Nameless):
        source_name = "zenodo"

    before = dict(ADAPTERS)
    with pytest.raises(ValueError, match="source_name"):
        register(Nameless)
    with pytest.raises(ValueError, match="two adapters claim"):
        register(Impostor)
    assert ADAPTERS == before


# ---------------------------------------------------------------------------
# What every adapter declares
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", NAMES)
class TestDeclarations:
    def test_its_tier_is_the_tier_sources_yaml_gives_it(self, name: str) -> None:
        """1 structured API, 2 structured-ish, 3 heterogeneous HTML (the only tier a model may read)."""
        assert ADAPTERS[name].tier in (1, 2, 3)
        assert ADAPTERS[name].tier == SourceConfig.from_mapping(name, SOURCES[name]).tier

    def test_only_a_tier_three_adapter_imports_the_model(self, name: str) -> None:
        imports = {
            node.module for node in ast.walk(module_tree(name))
            if isinstance(node, ast.ImportFrom) and node.module
        } | {
            alias.name for node in ast.walk(module_tree(name))
            if isinstance(node, ast.Import) for alias in node.names
        }
        if ADAPTERS[name].tier != 3:
            assert "harvest.extract" not in imports, f"{name} is tier {ADAPTERS[name].tier}"

    def test_it_declares_what_its_source_key_means(self, name: str) -> None:
        """ADR-0026: the adapter owns its change token, and says what it is."""
        adapter = ADAPTERS[name]
        assert "source_key_semantics" in vars(adapter), f"{name} inherits the base's description"
        assert adapter.source_key_semantics.strip()
        assert str(SOURCES[name].get("source_key") or "").strip(), "sources.yaml documents it too"

    def test_it_has_a_mapping_version(self, name: str) -> None:
        """ADR-0041: folded into every source key, so a bump reaches the existing corpus."""
        version = getattr(importlib.import_module(f"harvest.adapters.{name}"), "MAPPING_VERSION", None)
        assert isinstance(version, int) and not isinstance(version, bool) and version >= 1

    def test_its_fetch_unit_is_one_the_stages_know(self, name: str) -> None:
        """Anything but ``"record"`` is treated as a crawl, so a typo would lift its cap."""
        assert ADAPTERS[name].fetch_unit in ("record", "crawl")
        assert isinstance(ADAPTERS[name].describes_work, bool)

    def test_it_writes_nothing_to_disk(self, name: str) -> None:
        """Metadata and links only, never a mirrored file. The stages write; an adapter yields."""
        writes = []
        for node in ast.walk(module_tree(name)):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in {
                "write_text", "write_bytes", "mkdir", "touch", "unlink", "rmdir",
            }:
                writes.append(f"line {node.lineno}: .{func.attr}()")
            if isinstance(func, ast.Name) and func.id == "open":
                modes = [a.value for a in node.args[1:2] if isinstance(a, ast.Constant)]
                modes += [k.value.value for k in node.keywords
                          if k.arg == "mode" and isinstance(k.value, ast.Constant)]
                if any(set(str(mode)) & set("wax+") for mode in modes):
                    writes.append(f"line {node.lineno}: open(..., {modes[0]!r})")
        assert writes == [], f"{name} writes to disk"

    def test_constructing_it_asks_nothing_and_conditions_nothing(
        self, name: str, requests_sent: list[str]
    ) -> None:
        injected = object()
        adapter = adapter_of(name, client=injected)
        assert adapter.config.name == name and adapter.client is injected
        assert adapter.events_dir is None, "told nothing of the catalogue until a stage says"
        assert adapter.fetch_state.previous == {}, "constructed directly, nothing is conditional"
        assert adapter.unread == []
        assert requests_sent == []

    def test_close_is_safe_before_anything_is_opened_and_twice(self, name: str) -> None:
        """The stages call ``close()`` on every path, including after a failure."""
        adapter = adapter_of(name)
        adapter.close()
        adapter.close()


def test_every_doi_authority_describes_the_works_it_lists() -> None:
    """Only a source that is not an authority may be ``describes_work = False`` (#78)."""
    for authority in AUTHORITIES:
        assert ADAPTERS[authority].describes_work is True, authority


def test_the_base_defaults_suit_a_source_that_describes_what_it_lists() -> None:
    class Plain(Adapter):
        source_name = "plain"

        def harvest(self) -> Iterable[RawObservation]:
            return []

        def map(self, raw: RawObservation) -> MappedObservation:
            raise NotImplementedError

    raw = RawObservation(source_system="plain", source_id="1", source_key="k", payload={})
    adapter = Plain()
    assert (adapter.fetch_unit, adapter.describes_work) == ("record", True)
    assert (adapter.cites(raw), adapter.title_queries(raw)) == ([], [])
    assert list(adapter.assemble([raw], registry=None)) == [raw], "nothing cited: passed through"


# ---------------------------------------------------------------------------
# map(): pure, total, and faithful to what was fetched
# ---------------------------------------------------------------------------


class _NoClock(_dt.datetime):
    @classmethod
    def now(cls, tz: Any = None) -> "_NoClock":
        raise AssertionError("map() read the clock; 'now' is raw.fetched_at")

    @classmethod
    def utcnow(cls) -> "_NoClock":
        raise AssertionError("map() read the clock; 'now' is raw.fetched_at")

    @classmethod
    def today(cls) -> "_NoClock":
        raise AssertionError("map() read the clock; 'now' is raw.fetched_at")


class _NoClockDate(_dt.date):
    @classmethod
    def today(cls) -> "_NoClockDate":
        raise AssertionError("map() read the clock; 'now' is raw.fetched_at")


def _no_filesystem(*_: Any, **__: Any) -> Any:
    raise AssertionError("map() touched the filesystem")


@pytest.mark.parametrize(("name", "case_id", "raw"), CASES, ids=CASE_IDS)
class TestMap:
    def test_it_is_pure(self, name: str, case_id: str, raw: RawObservation,
                        monkeypatch: pytest.MonkeyPatch, requests_sent: list[str]) -> None:
        """No network, no clock, no filesystem: the same reading, the same observation.

        The first call may load a repository register (``groups.yaml``) into
        its cache; after that, nothing.
        """
        expected = adapter_of(name).map(raw).model_dump(mode="json")
        for module in [m for n, m in sys.modules.items() if n.split(".")[0] == "harvest"]:
            if getattr(module, "datetime", None) is _dt.datetime:
                monkeypatch.setattr(module, "datetime", _NoClock)
            if getattr(module, "date", None) is _dt.date:
                monkeypatch.setattr(module, "date", _NoClockDate)
        monkeypatch.setattr(builtins, "open", _no_filesystem)
        monkeypatch.setattr(io, "open", _no_filesystem)
        monkeypatch.setattr(Path, "open", _no_filesystem)
        again = adapter_of(name).map(raw).model_dump(mode="json")
        assert again == expected
        assert requests_sent == []

    def test_it_carries_the_reading_s_identifiers_and_change_token(
        self, name: str, case_id: str, raw: RawObservation
    ) -> None:
        mapped = adapter_of(name).map(raw)
        assert (mapped.source_system, mapped.source_id, mapped.source_key, mapped.fetched_at) == (
            name, raw.source_id, raw.source_key, raw.fetched_at
        )

    def test_the_change_token_carries_the_current_mapping_version(
        self, name: str, case_id: str, raw: RawObservation
    ) -> None:
        version = importlib.import_module(f"harvest.adapters.{name}").MAPPING_VERSION
        assert adapter_of(name).map(raw).source_key.endswith(f"~m{version}")

    def test_it_does_not_edit_what_was_fetched(
        self, name: str, case_id: str, raw: RawObservation
    ) -> None:
        before = raw.model_dump(mode="json")
        adapter_of(name).map(raw)
        assert raw.model_dump(mode="json") == before

    def test_it_states_a_task_only_where_the_source_names_it(
        self, name: str, case_id: str, raw: RawObservation
    ) -> None:
        if name not in STATES_ITS_TASK:
            assert adapter_of(name).map(raw).source.iea_task == [], (
                "a Task a title, keyword, community or org implies is read at materialise time"
            )

    def test_it_never_guesses_a_licence(self, name: str, case_id: str, raw: RawObservation) -> None:
        """Absent: ``notspecified`` (or unstated, for a source that does not speak to
        licences). Unrecognised: ``notspecified``. Never an inferred open licence."""
        source = adapter_of(name).map(raw).source
        assert source.license_id is None or source.license_id in LICENSE_IDS
        if source.license_raw is None:
            assert source.license_id in (None, UNMAPPED_LICENSE_ID)
        else:
            assert source.license_id == map_license(source.license_raw)[0]


# ---------------------------------------------------------------------------
# The stages' hooks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "case_id", "raw"), CASES, ids=CASE_IDS)
def test_cites_and_title_queries_name_strings_and_ask_nothing(
    name: str, case_id: str, raw: RawObservation, requests_sent: list[str]
) -> None:
    """They name what the describe stage is to ask; only it asks."""
    adapter = adapter_of(name)
    for named in (adapter.cites(raw), adapter.title_queries(raw)):
        assert isinstance(named, list) and all(isinstance(item, str) and item for item in named)
    assert requests_sent == []


@pytest.mark.parametrize(("name", "case_id", "raw"), CASES, ids=CASE_IDS)
def test_recorded_is_true_once_the_log_holds_the_reading(
    name: str, case_id: str, raw: RawObservation, tmp_path: Path
) -> None:
    """The fetch stage asks it, so an unchanged observation is neither fetched again nor counted."""
    adapter, events = adapter_of(name), tmp_path / "events"
    assert adapter.recorded(raw, events) is False
    mapped = adapter.map(raw)
    record_scrape(identity_key=mapped.identity_key, source_system=mapped.source_system,
                  source_id=mapped.source_id, source_key=mapped.source_key,
                  source=mapped.source.model_dump(mode="json", exclude_none=True),
                  provenance=mapped.provenance,
                  discovered_via=list(mapped.discovered_via or raw.discovered_via),
                  events_dir=events, observed_at=raw.fetched_at)
    badge = raw.payload.get("_resolved") or {}
    retried = bool(badge.get("pending") and badge.get("badge_candidates") and not badge.get("doi"))
    assert adapter.recorded(raw, events) is (not retried), (
        "only a GitHub badge no read has resolved is tried again (H1)"
    )


# ---------------------------------------------------------------------------
# Network etiquette (harvest.http)
# ---------------------------------------------------------------------------


def test_every_client_names_the_project_and_a_contact() -> None:
    assert "+https://" in USER_AGENT and "@" in USER_AGENT
    with build_client() as client:
        assert client.headers["User-Agent"] == USER_AGENT


def test_a_harvest_client_respects_robots_and_keeps_to_five_requests_a_second() -> None:
    client = HarvestClient(client=httpx.Client())
    try:
        assert client._respect_robots is True
        assert client._min_interval == pytest.approx(0.2)
        assert client.fetch_state.previous == {}, "with no fetch state, nothing is conditional"
    finally:
        client.close()


def test_only_the_call_sites_that_can_serve_a_304_keep_validators() -> None:
    keepers = {
        path.stem for path in (HARVEST / "adapters").glob("*.py")
        if "fetch_state.keep(" in path.read_text(encoding="utf-8")
    }
    assert keepers == KEEPS_VALIDATORS
    for module in ("describe.py", "registry.py", "doi.py"):
        text = (HARVEST / module).read_text(encoding="utf-8")
        assert "fetch_state" not in text and "FetchState" not in text, (
            f"{module}: a DOI is described from a full answer or not at all"
        )
