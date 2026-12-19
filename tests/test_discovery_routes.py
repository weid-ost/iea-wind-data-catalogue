"""Discovery routes: why each record was fetched (ADR-0043).

The scope rule runs on the routes in the log, so the log's routes are held to
what ``sources.yaml`` declares: a route a source runs, a route declared
generic, or a route that source has retired. A new kind of route, or a query
that stops, fails here until the register says what it means.
"""

from __future__ import annotations

import importlib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
import yaml

from harvest.adapters.base import SourceConfig
from harvest.adapters.osti import OstiAdapter
from harvest.describe import DESCRIBE_ROUTE
from harvest.events import record_scrape
from harvest.http import FetchResult
from harvest.inclusion import generic_routes, retired_routes

REPO = Path(__file__).resolve().parent.parent
EVENTS = REPO / "data" / "events"


@lru_cache(maxsize=1)
def register() -> dict[str, dict[str, Any]]:
    return yaml.safe_load((REPO / "sources.yaml").read_text(encoding="utf-8"))["sources"]


def runs(system: str) -> tuple[set[str], tuple[str, ...]]:
    """``(routes, prefixes)`` the source runs, as ``sources.yaml`` configures it.

    The prefixes are routes whose value the source itself supplies: the
    sections of iea-wind.org's publications library.
    """
    cfg = register().get(system) or {}
    routes: set[str] = set()
    prefixes: tuple[str, ...] = ()
    if system in ("datacite", "osti"):
        routes |= {f"query:{query}" for query in cfg.get("queries") or []}
    elif system == "crossref":
        routes |= {
            f"query:{query['name'] if isinstance(query, dict) else query}"
            for query in cfg.get("queries") or []
        }
    elif system == "zenodo":
        routes |= {f"community:{c['slug']}" for c in cfg.get("communities") or []}
        routes |= {f"subject:{subject}" for subject in cfg.get("subjects") or []}
    elif system == "github":
        for org in cfg.get("orgs") or []:
            routes.add(f"org:{org['login']}")
            if org.get("renamed_from"):
                routes.add(f"org:{org['renamed_from']['login']}")
        routes |= {f"topic:{topic}" for topic in cfg.get("topics") or []}
        routes |= {f"repo:{path}" for path in cfg.get("repos") or []}
    elif system == "ieawind":
        routes |= {f"task-page:{page['iea_task']}" for page in cfg.get("task_pages") or []}
        routes |= {"task-page:iea-wind.org", "publications:iea-wind.org"}
        # The publications library's tags name a Task with no page configured
        # here (#91), and the work is credited to that Task's page.
        groups = yaml.safe_load((REPO / "groups.yaml").read_text(encoding="utf-8"))
        routes |= {f"task-page:{task['name']}" for task in groups.get("groups") or []}
        prefixes = ("publications:",)
    elif system == "wdh":
        routes.add("listing:wdh")
    return routes, prefixes


@lru_cache(maxsize=1)
def logged_routes() -> list[tuple[str, str, str]]:
    """``(file, source_system, route)`` for every route in the committed log."""
    out = []
    for path in sorted(EVENTS.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            for route in event.get("discovered_via") or []:
                out.append((path.name, event.get("source_system"), route))
    return out


class TestEveryRouteInTheLog:
    def test_is_one_its_source_runs_declared_generic_or_retired(self) -> None:
        """A new route needs a decision, not just code; so does one that stops."""
        generic, retired = generic_routes(REPO), retired_routes(REPO)
        undeclared = set()
        for _name, system, route in logged_routes():
            routes, prefixes = runs(system)
            if (
                route in routes
                or route.startswith(prefixes) and prefixes
                or route in generic
                or route in retired.get(system, set())
            ):
                continue
            undeclared.add((system, route))
        assert sorted(undeclared) == []

    def test_every_scrape_since_its_adapter_recorded_routes_has_one(self) -> None:
        """Routes are set on the raw observation, in ``harvest()``, the only place
        that knows them, and the stages carry them onto the event: the version
        that relied on ``map()`` copying them wrote 574 routeless events."""
        routeless = []
        for path in sorted(EVENTS.glob("*.jsonl")):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                event = json.loads(line)
                if event["event_type"] != "scraped" or event.get("discovered_via"):
                    continue
                stamp = re.search(r"~m(\d+)$", event["source_key"])
                if stamp and int(stamp.group(1)) >= routed_since(event["source_system"]):
                    routeless.append(f"{path.name}:{number}")
        assert routeless == []


def routed_since(system: str) -> int:
    """The mapping version from which ``system`` records its routes: the one its
    changelog says added them, else its first."""
    module = importlib.import_module(f"harvest.adapters.{system}")
    text = Path(module.__file__).read_text(encoding="utf-8")
    added = re.search(r"^#:\s*(\d+)\s*[—-]\s*record the discovery route", text, re.MULTILINE)
    return int(added.group(1)) if added else 1


class TestTheRegister:
    def test_the_describe_step_s_route_is_generic(self) -> None:
        """Asking a registry about a DOI says nothing about why the work is IEA
        Wind's; nor did its name before #53 (x-33)."""
        assert {DESCRIBE_ROUTE, "backfill:doi"} <= generic_routes(REPO)
        assert DESCRIBE_ROUTE == "describe:doi"

    def test_the_route_osti_records_when_nothing_matches_is_generic(self) -> None:
        assert "query:no-match" in generic_routes(REPO)


# ---------------------------------------------------------------------------
# A source with a rolling window owes a route backfill
# ---------------------------------------------------------------------------

API = "https://www.osti.gov/api/v1/records"
QUERIES = ['title:"IEA Wind"', 'subject:"wind"']
PAYLOAD = {"osti_id": "123", "title": "A report", "entry_date": "2024-01-01T00:00:00Z"}


class RollingWindow:
    """Lists nothing (the record has fallen out of every listing), and answers a
    query scoped to one record with that record when the query matches it."""

    def __init__(self, matching: set[str]):
        self.matching = matching

    def get(self, url: str, **kwargs: Any) -> FetchResult:
        params = parse_qs(urlparse(url).query)
        hit = "osti_id" in params and params["q"][0] in self.matching
        return FetchResult(url=url, status_code=200, changed=True,
                           text=json.dumps([PAYLOAD] if hit else []))


def backfilled(events_dir: Path, matching: set[str]) -> list[list[str]]:
    record_scrape("osti|123", "osti", "123", "2023-01-01T00:00:00Z", {"title": "A report"},
                  events_dir=events_dir, observed_at="2026-01-01T00:00:00Z")
    adapter = OstiAdapter(
        config=SourceConfig.from_mapping("osti", {"enabled": True, "api": API, "queries": QUERIES}),
        client=RollingWindow(matching),
    )
    adapter.events_dir = events_dir
    return [raw.discovered_via for raw in adapter.harvest()]


class TestOstiAsksAgain:
    def test_a_record_with_no_route_is_given_the_queries_osti_says_it_matches(
        self, events_dir: Path
    ) -> None:
        assert backfilled(events_dir, {QUERIES[0]}) == [[f"query:{QUERIES[0]}"]]

    @pytest.mark.xfail(
        strict=True,
        reason="confirm_routes() returns the payload only from a query that matched, "
        "so with none matching _backfill_routes() has no payload and yields nothing: "
        "the record stays routeless (unassessed) and query:no-match is never written",
    )
    def test_one_matching_none_is_recorded_as_no_match(self, events_dir: Path) -> None:
        """An assessment on evidence, not an absence of one."""
        assert backfilled(events_dir, set()) == [["query:no-match"]]

    def test_a_record_with_a_route_is_not_asked_about(self, events_dir: Path) -> None:
        record_scrape("osti|9", "osti", "9", "k", {"title": "Routed"}, events_dir=events_dir,
                      observed_at="2026-01-01T00:00:00Z", discovered_via=[f"query:{QUERIES[0]}"])
        assert OstiAdapter().routeless_identities(events_dir) == []
