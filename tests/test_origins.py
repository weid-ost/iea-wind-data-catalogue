"""Every value the record page shows has an origin (#60, ADR-0028 as amended).

The page names who said each value: the system that stated it, "derived" for a
catalogue rule, "AI-inferred" for a model, "curator" for a person. It reads that
from ``extras.provenance``, so every field the page shows must have an entry
there on every committed record. ``site/src/lib/provenance.ts`` lists the
fields (``ORIGIN_FIELDS``); this file reads the list from there, so the two
cannot drift apart.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from harvest import config
from harvest.events import record_scrape, resolve, annotate

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tests"))

import test_crosscutting as cross  # noqa: E402
ORIGIN_TS = REPO / "site" / "src" / "lib" / "provenance.ts"

#: Fields held on the package itself rather than in its extras.
TOP_LEVEL = {"title", "notes", "version", "license_id", "owner_org", "resources"}


def origin_fields() -> list[str]:
    source = ORIGIN_TS.read_text(encoding="utf-8")
    block = re.search(r"ORIGIN_FIELDS = \[(.*?)\] as const", source, re.S)
    assert block, "site/src/lib/provenance.ts no longer declares ORIGIN_FIELDS"
    return re.findall(r"'([a-z_]+)'", block.group(1))


#: The licence id the record page never shows: "not specified" is no statement,
#: so there is no Licence row, and nothing for an origin to explain.
UNSHOWN_LICENCE = "notspecified"


def shown(package: dict, extras: dict[str, str], field: str) -> bool:
    value = package.get(field) if field in TOP_LEVEL else extras.get(field)
    if field == "license_id" and value == UNSHOWN_LICENCE:
        return False
    return value not in (None, "", [], "[]")


class TestTheListIsTheRecordPagesList:
    def test_the_page_lists_the_fields_it_shows(self) -> None:
        fields = origin_fields()
        assert {"title", "authors", "notes", "published_date", "publisher", "version",
                "resource_type", "access_status", "owner_org"} <= set(fields)

    def test_the_page_shows_no_licence_row_for_notspecified(self) -> None:
        """`shown()` skips a `notspecified` licence because the page does: the
        8 iea-wind.org attachments of 17 December carry one with no origin."""
        source = ORIGIN_TS.read_text(encoding="utf-8")
        assert f"pkg.license_id !== '{UNSHOWN_LICENCE}'" in source


class TestEveryCommittedRecord:
    """The Done-when of #60, held against data/records/."""

    def test_every_value_shown_has_an_origin(self) -> None:
        fields = origin_fields()
        missing: list[tuple[str, str]] = []
        records = sorted(config.records_dir().glob("*.json"))
        assert records, "no committed records to check"
        for path in records:
            package = json.loads(path.read_text(encoding="utf-8"))
            extras = {extra["key"]: extra["value"] for extra in package["extras"]}
            provenance = json.loads(extras.get("provenance", "{}"))
            for field in fields:
                if not shown(package, extras, field) or field in provenance:
                    continue
                # Access always says what it rests on, and "Not stated" rests on
                # nothing a source said (harvest/access.py): its basis is its origin.
                if field == "access_status" and extras.get("access_basis"):
                    continue
                # The licence as stated is the licence's own statement.
                if field == "license_raw" and "license_id" in provenance:
                    continue
                missing.append((package["name"], field))
        assert missing == [], f"{len(missing)} value(s) with no origin, e.g. {missing[:5]}"


class TestAValueStatedWithoutAnEntry:
    """Zenodo's publication date, publisher and version came with no entry (24 records)."""

    def test_is_stated_by_the_system_that_stated_it(self, tmp_path: Path) -> None:
        key = "10.5072/zenodo.60"
        record_scrape(key, "zenodo", "60", "k1",
                      {"title": "T", "published_date": "2026-01-30", "publisher": "Zenodo", "version": "v3.2"},
                      events_dir=tmp_path, observed_at="2026-01-01T00:00:00Z")
        provenance = resolve(key, events_dir=tmp_path).provenance
        for field in ("title", "published_date", "publisher", "version"):
            assert provenance[field].extraction_method == "api", field
            assert provenance[field].source_system == "zenodo", field

    @pytest.mark.parametrize("actor, method", [("migration", "pattern"), ("curator:tom", "curator")])
    def test_an_annotation_without_one_is_the_catalogues_or_a_curators(
        self, tmp_path: Path, actor: str, method: str
    ) -> None:
        key = "10.5072/zenodo.61"
        record_scrape(key, "datacite", key, "k1", {"title": "T"},
                      events_dir=tmp_path, observed_at="2026-01-01T00:00:00Z")
        annotate(key, {"alias_dois": ["10.5072/zenodo.62"]}, actor=actor,
                 events_dir=tmp_path, observed_at="2026-01-02T00:00:00Z")
        assert resolve(key, events_dir=tmp_path).provenance["alias_dois"].extraction_method == method


class TestX60:
    """The fixture: Zenodo's date, publisher and version, and a migrated version DOI."""

    def test_every_value_shown_has_an_origin(self, tmp_path: Path) -> None:
        _, raw = cross.load("x-60-every-value-has-an-origin")
        root = cross.build_root(tmp_path)
        cross.replay(raw, root)
        package = cross.materialised(root)["doi-10-5072-zenodo-3500411"]
        extras = {extra["key"]: extra["value"] for extra in package["extras"]}
        provenance = json.loads(extras["provenance"])
        assert [f for f in origin_fields() if shown(package, extras, f) and f not in provenance] == []
        for field in ("published_date", "publisher", "version"):
            assert provenance[field] == {"extraction_method": "api", "source_system": "zenodo"}, field
        assert provenance["alias_dois"] == {"extraction_method": "pattern"}
        assert provenance["owner_org"] == {"extraction_method": "pattern", "basis": "fallback"}
