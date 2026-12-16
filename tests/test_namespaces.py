"""The two namespaces (ADR-0038): the rules ``tests/test_events.py`` does not already hold.

``test_events.py`` holds resolution itself: wholesale replacement, displacement
with its notice, union, latest-local-wins, the licence pair, provenance
following the value. This file holds what is left: the namespaces' own
shape, what the committed log's ``source`` blocks must already be when
written, the precedence register, and two provenance rules.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import yaml

from harvest.events import DEFAULT_SOURCE_PRECEDENCE, record_scrape, resolve
from harvest.models import SET_VALUED_FIELDS, FieldProvenance, LocalNamespace, SourceNamespace
from harvest.sanitize import sanitize_html

REPO = Path(__file__).resolve().parent.parent
EVENTS = REPO / "data" / "events"
KEY = "10.5281/zenodo.1234"
AT = "2026-01-01T00:00:00Z"


def committed_scrapes() -> list[tuple[str, dict]]:
    out = []
    for path in sorted(EVENTS.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            if event["event_type"] == "scraped":
                out.append((path.name, event))
    return out


class TestTheNamespaces:
    def test_every_source_field_is_optional_and_unknown_ones_are_kept(self) -> None:
        """The mapping degrades rather than fails; nothing upstream sends is lost."""
        assert SourceNamespace().model_dump(exclude_defaults=True) == {}
        assert SourceNamespace.model_config["extra"] == "allow"
        assert SourceNamespace(report_number="R-1").model_dump()["report_number"] == "R-1"

    def test_a_curator_may_add_any_local_key(self) -> None:
        assert LocalNamespace.model_config["extra"] == "allow"

    def test_the_set_valued_fields_are_the_ones_that_union(self) -> None:
        assert {"iea_task", "source_urls", "keywords", "related_identifiers",
                "alias_dois", "curator_notes", "links"} == SET_VALUED_FIELDS


class TestWhatTheLogsSourceBlocksAlreadyAre:
    def test_a_description_is_sanitised_before_it_is_stored(self) -> None:
        unsafe = [
            name for name, event in committed_scrapes()
            if "notes" in event["source"] and sanitize_html(event["source"]["notes"]) != event["source"]["notes"]
        ]
        assert unsafe == []

    def test_only_a_repository_that_holds_the_work_states_its_access(self) -> None:
        """Zenodo, OSTI and the Wind Data Hub state access; DataCite, Crossref,
        GitHub, arXiv and iea-wind.org state none, and what they say about it
        stays in ``extra`` or the licence (#55, #65). Held for scrapes at each
        adapter's current mapping version: older ones predate the rule."""
        stated = []
        for name, event in committed_scrapes():
            system = event["source_system"]
            if system in ("zenodo", "osti", "wdh") or "access_status" not in event["source"]:
                continue
            current = importlib.import_module(f"harvest.adapters.{system}").MAPPING_VERSION
            if event["source_key"].endswith(f"~m{current}"):
                stated.append(f"{name} ({system})")
        assert stated == []


class TestPrecedence:
    def test_the_register_and_the_fallback_agree(self) -> None:
        sources = yaml.safe_load((REPO / "sources.yaml").read_text(encoding="utf-8"))["sources"]
        assert {name: cfg["precedence"] for name, cfg in sources.items()} == DEFAULT_SOURCE_PRECEDENCE

    def test_registries_outrank_repositories_outrank_pages(self) -> None:
        rank = DEFAULT_SOURCE_PRECEDENCE
        assert max(rank["datacite"], rank["crossref"]) < min(
            rank["zenodo"], rank["osti"], rank["arxiv"], rank["wdh"], rank["github"]
        )
        assert max(rank[name] for name in rank if name != "ieawind") < rank["ieawind"]


class TestProvenanceFollowsTheValue:
    def test_extra_and_the_lifecycle_flags_get_no_stated_entry(self, events_dir: Path) -> None:
        """A value stated with no entry is ``api`` from its system, except ``extra``
        (each source's own keys) and ``withdrawn``/``archived``, which keep only
        what their systems recorded."""
        record_scrape(KEY, "zenodo", "1234", "r1",
                      {"title": "T", "extra": {"k": "v"}, "withdrawn": True, "archived": True},
                      events_dir=events_dir, observed_at=AT)
        provenance = resolve(KEY, events_dir=events_dir).provenance
        assert provenance["title"] == FieldProvenance(extraction_method="api", source_system="zenodo")
        assert not {"extra", "withdrawn", "archived"} & set(provenance)

    def test_resolve_stamps_the_system_whatever_the_adapter_wrote(self, events_dir: Path) -> None:
        record_scrape(KEY, "zenodo", "1234", "r1", {"title": "T"},
                      provenance={"title": FieldProvenance(extraction_method="pattern", source_system="datacite")},
                      events_dir=events_dir, observed_at=AT)
        assert resolve(KEY, events_dir=events_dir).provenance["title"] == FieldProvenance(
            extraction_method="pattern", source_system="zenodo"
        )

    def test_the_committed_log_records_no_union_contributors(self) -> None:
        """``source_systems`` is written by ``resolve()`` only, never by an adapter."""
        written = [
            name for name, event in committed_scrapes()
            if any("source_systems" in entry for entry in event["provenance"].values())
        ]
        assert written == []

