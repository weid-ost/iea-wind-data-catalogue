"""The Tier-3 boundary, and IEA Wind's own words where the model is not needed.

``tests/test_extract.py`` holds the extractor itself: the cache key, the
committed cache, the queue (one entry per URL), the outage path (``x-07``),
DOIs blanked unless they were in the context, sanitised input. These are the
rules about *where* the model may be used, which no test of the extractor can
see.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from harvest import config
from harvest.extract import SYSTEM_PROMPT

HARVEST = config.repo_root() / "harvest"

#: The sources with a structured API. Tier 1 is deterministic: none of them
#: ever puts a page in front of the model.
STRUCTURED = ("zenodo", "datacite", "crossref", "github", "osti", "arxiv", "wdh")


def _imports_extract(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module == "harvest.extract" or (
                node.module == "harvest" and any(alias.name == "extract" for alias in node.names)
            ):
                return True
        if isinstance(node, ast.Import) and any(alias.name == "harvest.extract" for alias in node.names):
            return True
    return False


class TestNeverWhereAStructuredApiExists:
    @pytest.mark.parametrize("source", STRUCTURED)
    def test_a_structured_source_never_reaches_the_model(self, source: str) -> None:
        assert not _imports_extract(HARVEST / "adapters" / f"{source}.py"), (
            f"harvest/adapters/{source}.py imports harvest.extract: its API returns clean JSON"
        )

    def test_the_iea_wind_adapter_is_the_one_that_may(self) -> None:
        """The check above is not vacuous: it finds the import where there is one."""
        assert _imports_extract(HARVEST / "adapters" / "ieawind.py")

    def test_every_adapter_is_either_structured_or_iea_wind(self) -> None:
        adapters = {p.stem for p in (HARVEST / "adapters").glob("*.py")} - {"__init__", "base"}
        assert adapters == {*STRUCTURED, "ieawind"}, (
            "a new adapter: decide whether its source has a structured API, and list it above"
        )


class TestThePromptAsksForExtractionNotGeneration:
    def test_it_forbids_composing_and_summarising(self) -> None:
        assert "never compose, summarise, translate or invent anything" in SYSTEM_PROMPT

    def test_it_forbids_producing_an_identifier(self) -> None:
        assert "NEVER produce an identifier" in SYSTEM_PROMPT
        assert "KNOWN_DOIS" in SYSTEM_PROMPT


class TestAnIeaWindSectionTheVocabularyDoesNotKnow:
    """A library section ``resource_types.listing_type`` cannot map raises
    ``iea_listing_type_unmapped`` (#56), so the vocabulary is extended rather
    than the type silently falling through."""

    def _notes(self, section: str) -> list[tuple]:
        from harvest.wordpress import Library, publications

        library = Library(
            sections={7: (section, "some-section")},
            documents=[{"id": 1, "title": {"rendered": "A report"}, "doc_categories": [7],
                        "download_url": "https://iea-wind.org/wp-content/uploads/a.pdf",
                        "link": "https://iea-wind.org/document/a/"}],
        )
        notes: list[tuple] = []
        publications(library, [], "https://iea-wind.org/publications/",
                     note=lambda *args, **kwargs: notes.append(args))
        return notes

    def test_an_unknown_section_is_noticed(self) -> None:
        notes = self._notes("Brochures")
        assert [note[0] for note in notes] == ["iea_listing_type_unmapped"]

    def test_a_known_section_is_not(self) -> None:
        assert [n for n in self._notes("Technical Reports") if n[0] == "iea_listing_type_unmapped"] == []


class TestAPinNoticeIsReproducible:
    """A pinned Tier-3 extraction whose page moves fires one ``pin_notice``
    (ADR-0038 §4.3, ``x-09``), stamped with the observation of the scrape
    that moved it and not with the clock, so replaying the log gives the
    same events."""

    def test_the_notice_carries_the_triggering_scrapes_time(self, repo: Path) -> None:
        from harvest.annotations import check_pins
        from harvest.events import annotate, read_events, record_scrape

        events = repo / "data" / "events"
        key = "ieawind|task43/tools"
        for source_key, at in (("a1b2c3d4e5f60718", "2026-08-20T00:00:00Z"),
                               ("6d4e2f80b19c7a35", "2026-08-30T00:00:00Z")):
            record_scrape(identity_key=key, source_system="ieawind", source_id="task43/tools",
                          source_key=source_key, source={"title": "Digital WRA Data Standard"},
                          events_dir=events, observed_at=at)
            if at.startswith("2026-08-20"):
                annotate(key, {"pinned": True, "pin_source_key": source_key},
                         actor="curator:tom", events_dir=events, observed_at="2026-08-25T00:00:00Z")
        check_pins(events, root=repo)
        check_pins(events, root=repo)  # and once only
        pins = [e for e in read_events(key, events) if e.event_type == "pin_notice"]
        assert [e.observed_at for e in pins] == ["2026-08-30T00:00:00Z"]
