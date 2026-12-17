"""The committed event log, held to its shape and its rules (ADR-0037, ADR-0026).

``data/events/`` is the source of truth, and nothing else checks it: the replay
gate in CI shows ``data/records/`` follows from it, not that it is well formed.
So every committed line is validated here against :mod:`harvest.schemas`, and
each log against the rules a log obeys — one identity per file, named by its
slug, in observation order, appended to only, and only on change.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from harvest.events import annotate, raise_notice, record_scrape, withdraw
from harvest.identity import disambiguated_slug, slug_for_identity
from harvest.models import EventType, Event, FieldProvenance
from harvest.schemas import EVENT_LINE, EventLine

REPO = Path(__file__).resolve().parent.parent
EVENTS = REPO / "data" / "events"
RECORDS = REPO / "data" / "records"


@lru_cache(maxsize=1)
def committed() -> dict[str, list[str]]:
    """``{file name: [line, ...]}`` for every committed log, raw text."""
    return {
        path.name: path.read_text(encoding="utf-8").split("\n")
        for path in sorted(EVENTS.glob("*.jsonl"))
    }


def lines() -> list[tuple[str, int, str]]:
    return [
        (name, number, line)
        for name, text in committed().items()
        for number, line in enumerate(text[:-1], start=1)
    ]


def parsed(name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in committed()[name][:-1]]


def test_there_is_a_log_to_check() -> None:
    assert len(committed()) > 100


# ---------------------------------------------------------------------------
# Every line
# ---------------------------------------------------------------------------


class TestEveryCommittedLine:
    def test_it_has_the_shape_of_its_event_type(self) -> None:
        refused = []
        for name, number, line in lines():
            try:
                EVENT_LINE.validate_python(json.loads(line))
            except (ValidationError, ValueError) as exc:
                refused.append(f"{name}:{number}: {str(exc).splitlines()[-2:]}")
        assert refused == [], f"{len(refused)} line(s) refused, first: {refused[:5]}"

    def test_the_reader_would_not_skip_it(self) -> None:
        """``read_events`` skips, and reports, a line that is not an ``Event``."""
        refused = []
        for name, number, line in lines():
            try:
                Event.from_jsonl(line)
            except Exception as exc:  # noqa: BLE001
                refused.append(f"{name}:{number}: {exc}")
        assert refused == []

    def test_it_is_serialised_as_the_writer_serialises_it(self) -> None:
        """Sorted keys, no spaces, UTF-8 unescaped, no nulls, one line each."""
        drifted = []
        for name, number, line in lines():
            obj = json.loads(line)
            canonical = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            # What Event.to_jsonl() writes, but for ``discovered_via``, which
            # lines written before the field existed lack and a re-write adds.
            rewritten = json.loads(Event.from_jsonl(line).to_jsonl())
            if (
                line != canonical
                or any(value is None for value in obj.values())
                or rewritten != {"discovered_via": [], **obj}
            ):
                drifted.append(f"{name}:{number}")
        assert drifted == []

    def test_every_file_is_whole_lines_with_none_blank(self) -> None:
        broken = [
            name for name, text in committed().items()
            if text[-1] != "" or any(not line.strip() for line in text[:-1])
        ]
        assert broken == []


# ---------------------------------------------------------------------------
# Every log
# ---------------------------------------------------------------------------


class TestEachLog:
    def test_holds_one_identity(self) -> None:
        mixed = [name for name in committed() if len({e["identity_key"] for e in parsed(name)}) != 1]
        assert mixed == []

    def test_is_named_by_its_identitys_slug(self) -> None:
        """ADR-0037's ``<identity-key>.jsonl``, spelled so a filesystem can hold it."""
        misnamed = []
        for name in committed():
            key = parsed(name)[0]["identity_key"]
            if name[: -len(".jsonl")] not in (slug_for_identity(key), disambiguated_slug(key)):
                misnamed.append((name, key))
        assert misnamed == []

    def test_one_identity_has_one_log(self) -> None:
        seen: dict[str, str] = {}
        twice = []
        for name in committed():
            key = parsed(name)[0]["identity_key"]
            if key in seen:
                twice.append((key, seen[key], name))
            seen[key] = name
        assert twice == []

    def test_lines_are_in_the_order_we_observed_them(self) -> None:
        """Ordered by *our* observation time, and a line is only ever appended."""
        disordered = []
        for name in committed():
            stamps = [event["observed_at"] for event in parsed(name)]
            if stamps != sorted(stamps):
                disordered.append(name)
        assert disordered == []

    #: Two GitHub repositories whose README badges named one Zenodo DOI shared
    #: one identity until #53, and each wrote an event every run with its key
    #: unchanged, because the other's had replaced it (ADR-0026, amended for
    #: #30, notes the collision). ``scripts/migrate_badge_dois.py`` moved each
    #: repository's scrapes to a log of its own, where the repeats now sit side
    #: by side. Since mapping version 5 a repository is keyed on itself, so the
    #: repeats stop at that version; any other repeat fails.
    LEGACY_REPEATS = {
        "github-iea-wind-task-32-white-paper-openlidar.jsonl",
        "github-iea-wind-task-32-wind-lidar-ontology.jsonl",
    }
    LEGACY_UNTIL = "2026-12-16T00:00:00Z"

    def test_a_scrape_is_written_only_when_something_changed(self) -> None:
        """Append-on-change (ADR-0026): a scrape repeats neither its source's
        last key nor only routes that source already recorded for the work (x-30)."""
        repeats = []
        for name in committed():
            last: dict[str, tuple[str, set[str]]] = {}
            for number, event in enumerate(parsed(name), start=1):
                if event["event_type"] != "scraped":
                    continue
                system, key = event["source_system"], event["source_key"]
                routes = set(event.get("discovered_via") or [])
                before_key, before_routes = last.get(system, (None, set()))
                if key == before_key and routes <= before_routes:
                    if not (name in self.LEGACY_REPEATS and event["observed_at"] < self.LEGACY_UNTIL):
                        repeats.append(f"{name}:{number} ({system} {key})")
                last[system] = (key, before_routes | routes)
        assert repeats == []

    def test_the_legacy_repeats_are_still_there_to_be_excused(self) -> None:
        """If the two logs are ever repaired, the excuse above goes with them."""
        for name in self.LEGACY_REPEATS:
            keys = [e["source_key"] for e in parsed(name) if e["event_type"] == "scraped"]
            assert len(keys) != len(set(keys)), name

    @pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
    def test_nothing_committed_is_rewritten_or_deleted(self) -> None:
        """Append-only (ADR-0037 §1): against a base, every log only grew.

        The base is ``$EVENTS_BASE``, else ``HEAD`` (the working tree against
        the last commit). CI's "the event log only grows" gate sets it to the
        pull request's base, or the commit before a push, which is where this
        can fail on a commit. ``git diff --numstat`` counts each file's added
        and deleted lines; an appended line deletes none, and a deleted log
        deletes all of its lines. A migration that has to rewrite the log is a
        decision that relitigates ADR-0037, and fails here.
        """
        base = os.environ.get("EVENTS_BASE") or "HEAD"
        result = subprocess.run(
            ["git", "diff", "--numstat", base, "--", "data/events/*.jsonl"],
            cwd=REPO, capture_output=True, text=True, check=False,
        )
        if result.returncode != 0:
            pytest.skip(f"not a git checkout: {result.stderr.strip()}")
        rewritten = [
            row for row in result.stdout.splitlines()
            if row.split("\t")[1] not in ("0", "-")
        ]
        assert rewritten == []


# ---------------------------------------------------------------------------
# One slug everywhere
# ---------------------------------------------------------------------------


class TestOneSlugEverywhere:
    """The identity's slug is the CKAN ``package.name``, the record's file stem,
    the log's file stem and the site URL segment, all four."""

    @staticmethod
    def _records() -> dict[str, dict[str, Any]]:
        return {
            path.stem: json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(RECORDS.glob("*.json"))
        }

    def test_each_record_is_named_by_its_file_stem(self) -> None:
        assert [stem for stem, record in self._records().items() if record["name"] != stem] == []

    def test_each_record_and_its_log_share_the_slug(self) -> None:
        logs = {name[: -len(".jsonl")] for name in committed()}
        assert set(self._records()) == logs

    def test_the_record_names_the_identity_its_log_holds(self) -> None:
        wrong = []
        for stem, record in self._records().items():
            extras = {extra["key"]: extra["value"] for extra in record["extras"]}
            if extras.get("identity_key") != parsed(f"{stem}.jsonl")[0]["identity_key"]:
                wrong.append(stem)
        assert wrong == []

    def test_the_site_routes_a_record_by_its_name(self) -> None:
        page = (REPO / "site" / "src" / "pages" / "record" / "[name].astro").read_text(encoding="utf-8")
        assert "params: { name: entry.pkg.name }" in page


# ---------------------------------------------------------------------------
# The schema matches what the code writes, and it can fail
# ---------------------------------------------------------------------------


KEY = "10.5281/zenodo.1234"
AT = "2026-01-01T00:00:00Z"


class TestTheWritersWriteThisShape:
    def test_every_event_type_has_a_line_shape(self) -> None:
        shapes = {
            value
            for model in get_args(get_args(EventLine)[0])
            for value in get_args(model.model_fields["event_type"].annotation)
        }
        assert shapes == set(get_args(EventType))

    def test_each_convenience_writer_writes_a_valid_line(self, events_dir: Path) -> None:
        record_scrape(KEY, "zenodo", "1234", "3@10.5281/zenodo.1235~m5",
                      {"title": "T", "doi": KEY, "alias_dois": ["10.5281/zenodo.1235"]},
                      provenance={"title": FieldProvenance(extraction_method="api")},
                      discovered_via=["community:iea_wind_task_43"],
                      events_dir=events_dir, observed_at=AT)
        annotate(KEY, {"iea_task": ["task-49"]}, actor="curator:someone", note="n",
                 events_dir=events_dir, observed_at=AT)
        annotate(KEY, {"merged_from": ["zenodo|1"]}, actor="reconcile",
                 events_dir=events_dir, observed_at=AT)
        withdraw(KEY, "zenodo", events_dir=events_dir, observed_at=AT)
        withdraw(KEY, events_dir=events_dir, observed_at=AT)
        for event_type in ("displacement_notice", "pin_notice", "merge_proposal"):
            raise_notice(KEY, event_type, {"reason": "r"}, events_dir=events_dir, observed_at=AT)
        written = (events_dir / f"{slug_for_identity(KEY)}.jsonl").read_text("utf-8").splitlines()
        assert len(written) == 8
        for line in written:
            EVENT_LINE.validate_python(json.loads(line))


SCRAPE = {
    "observed_at": AT, "event_type": "scraped", "identity_key": KEY, "actor": "harvest/zenodo",
    "source_system": "zenodo", "source_id": "1234", "source_key": "3@10.5281/zenodo.1235~m5",
    "source": {"title": "T", "doi": KEY}, "local": {}, "provenance": {},
    "discovered_via": ["community:iea_wind_task_43"],
}
ANNOTATION = {
    "observed_at": AT, "event_type": "annotated", "identity_key": KEY, "actor": "curator:someone",
    "local": {"iea_task": ["task-49"]}, "source": {}, "provenance": {}, "discovered_via": [],
}


class TestTheSchemaRefuses:
    def test_the_valid_examples_pass(self) -> None:
        EVENT_LINE.validate_python(SCRAPE)
        EVENT_LINE.validate_python(ANNOTATION)

    @pytest.mark.parametrize(
        "change",
        [
            {"observed_at": "2026-01-01T00:00:00+00:00"},
            {"observed_at": "2026-01-01T00:00:00.123Z"},
            {"event_type": "edited"},
            {"identity_key": "10.5281/ZENODO.1234"},
            {"identity_key": "Zenodo|1234"},
            {"local": {"iea_task": ["task-1"]}},
            {"source_key": ""},
            {"source_system": "figshare", "actor": "harvest/figshare"},
            {"actor": "curator:someone"},
            {"discovered_via": ["IEA Wind"]},
            {"source": {"title": "T", "doi": "10.5281/zenodo.9999"}},
            {"source": {"title": "T", "doi": KEY, "resource_kind": "thesis"}},
            {"source": {"title": "T", "doi": KEY, "access_status": "free"}},
            {"source": {"title": "T", "doi": KEY, "license_id": "CC-BY-4.0"}},
            {"source": {"title": "T", "doi": KEY, "published_date": "June 2024"}},
            {"source": {"title": "T", "doi": KEY, "alias_dois": ["10.5281/ZENODO.1235"]}},
            {"source": {"title": "T"}},
            {"unexpected": True},
        ],
        ids=lambda change: next(iter(change)) + "=" + str(next(iter(change.values())))[:30],
    )
    def test_a_broken_scrape(self, change: dict) -> None:
        with pytest.raises(ValidationError):
            EVENT_LINE.validate_python({**SCRAPE, **change})

    def test_a_repository_keyed_on_its_badge(self) -> None:
        with pytest.raises(ValidationError):
            EVENT_LINE.validate_python({
                **SCRAPE, "source_system": "github", "actor": "harvest/github",
                "source_id": "owner/repo", "source": {"title": "T"},
            })

    @pytest.mark.parametrize(
        "change",
        [
            {"source": {"title": "T"}},
            {"source_system": "zenodo"},
            {"local": {}},
            {"local": {"title": "a source claim"}},
            {"local": {"merged_into": KEY}},
            {"local": {"suppressed": True}},
            {"local": {"suppressed": True, "suppressed_reason": "  "}},
            {"local": {"links": [{"label": "no url"}]}},
            {"actor": "someone"},
            {"discovered_via": ["community:x"]},
        ],
        ids=lambda change: next(iter(change)) + "=" + str(next(iter(change.values())))[:30],
    )
    def test_a_broken_annotation(self, change: dict) -> None:
        with pytest.raises(ValidationError):
            EVENT_LINE.validate_python({**ANNOTATION, **change})

    def test_a_notice_without_its_payload(self) -> None:
        with pytest.raises(ValidationError):
            EVENT_LINE.validate_python({
                "observed_at": AT, "event_type": "merge_proposal", "identity_key": KEY,
                "actor": "reconcile", "notice": {},
            })
