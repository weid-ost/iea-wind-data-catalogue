"""The source key, per source: its format, and its mapping version (ADR-0026, ADR-0041).

Each adapter owns its key's semantics, and its own test file checks the key it
computes from a payload. This file checks the two things no single adapter's
tests can: that every key in the committed log has its source's shape, and
that the mapping version folded into it is one the adapter has declared, with
the changelog line that says what that version added. (That each adapter
declares its key's meaning and a mapping version at all is
``tests/test_adapter_conformance.py``'s.)
"""

from __future__ import annotations

import importlib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import pytest

from harvest.adapters.base import stamp

REPO = Path(__file__).resolve().parent.parent
EVENTS = REPO / "data" / "events"

_STAMP = re.compile(r"~m(\d+)$")
_TIME = r"\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:?\d{2})?)?"
_HASH = r"[0-9a-f]{16}"

#: What each source's key is, before its ``~m<n>`` stamp. ``sources.yaml``
#: says the same in words (``source_key:``), and each adapter's
#: ``source_key_semantics`` in a phrase.
KEY_SHAPES: dict[str, re.Pattern[str]] = {
    # "<revision>@<version DOI>": the version DOI is load-bearing, because the
    # identity is the concept and a new version's revision counter restarts.
    # A deposit can carry its publisher's DOI instead of a Zenodo one.
    "zenodo": re.compile(rf"^(\d+@10\.\d{{4,9}}/\S+|\d+|10\.\d{{4,9}}/zenodo\.\d+|{_HASH})$"),
    # attributes.updated, to the second: the listing and the single-record
    # endpoint spell it differently, and a key must not change with the endpoint.
    "datacite": re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"),
    # deposited, never indexed; else the date parts; else a content hash.
    "crossref": re.compile(rf"^({_TIME}|\d{{10,13}}|{_HASH})$"),
    # entry_date, else a hash of the fields that mean something.
    "osti": re.compile(rf"^({_TIME}|{_HASH})$"),
    "wdh": re.compile(rf"^({_TIME}|{_HASH})$"),
    # the normalised main-content hash, the LLM cache key's input.
    "ieawind": re.compile(rf"^{_HASH}$"),
    # "<latest release tag>:<README blob SHA>:<hash of what the record shows>";
    # before mapping version 3, "<default-branch head SHA>:<tag>:<hash>" (#30).
    "github": re.compile(rf"^[^:]*:([0-9a-f]{{40}})?:{_HASH}$"),
    "arxiv": re.compile(rf"^\S+v\d+\|{_TIME}$"),
}
#: GitHub's key before #30 put the branch head first; version 3 replaced it.
GITHUB_BEFORE_30 = re.compile(rf"^[0-9a-f]{{40}}:[^:]*:{_HASH}$")


def mapping_version(system: str) -> int:
    return int(importlib.import_module(f"harvest.adapters.{system}").MAPPING_VERSION)


def split(key: str) -> tuple[str, int]:
    """``("<key>", n)`` for a stamped key, ``("<key>", 0)`` for one written before stamps."""
    match = _STAMP.search(key)
    return (key[: match.start()], int(match.group(1))) if match else (key, 0)


@lru_cache(maxsize=1)
def scrapes() -> list[tuple[str, int, dict[str, Any]]]:
    out = []
    for path in sorted(EVENTS.glob("*.jsonl")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            event = json.loads(line)
            if event["event_type"] == "scraped":
                out.append((path.name, number, event))
    return out


def adapter_modules() -> list[str]:
    return sorted(
        path.stem for path in (REPO / "harvest" / "adapters").glob("*.py")
        if path.stem not in ("__init__", "base")
    )


# ---------------------------------------------------------------------------
# The committed log
# ---------------------------------------------------------------------------


class TestEveryCommittedKey:
    def test_every_source_in_the_log_has_a_declared_shape(self) -> None:
        assert {event["source_system"] for _, _, event in scrapes()} <= set(KEY_SHAPES)

    def test_has_its_sources_shape(self) -> None:
        wrong = []
        for name, number, event in scrapes():
            system = event["source_system"]
            body, version = split(event["source_key"])
            shape = KEY_SHAPES[system]
            if system == "github" and version < 3:
                shape = GITHUB_BEFORE_30
            if not shape.match(body):
                wrong.append(f"{name}:{number} {system} {event['source_key']!r}")
        assert wrong == []

    def test_is_stamped_with_a_mapping_version_the_adapter_has_declared(self) -> None:
        beyond = [
            f"{name}:{number}"
            for name, number, event in scrapes()
            if split(event["source_key"])[1] > mapping_version(event["source_system"])
        ]
        assert beyond == []

    def test_a_sources_mapping_version_never_goes_back(self) -> None:
        """A bump re-scrapes each record once; nothing writes an older mapping after it."""
        regressed = []
        last: dict[tuple[str, str], int] = {}
        for name, number, event in scrapes():
            version = split(event["source_key"])[1]
            where = (name, event["source_system"])
            if version < last.get(where, 0):
                regressed.append(f"{name}:{number}")
            last[where] = version
        assert regressed == []

    def test_zenodos_key_names_the_version_the_scrape_describes(self) -> None:
        """The concept is the identity; the key's DOI is the version Zenodo served."""
        stray = []
        for name, number, event in scrapes():
            if event["source_system"] != "zenodo":
                continue
            body, _ = split(event["source_key"])
            if "@" not in body:
                continue
            doi = body.split("@", 1)[1]
            source = event["source"]
            described = {
                event["identity_key"],
                *(source.get("alias_dois") or []),
                (source.get("extra") or {}).get("zenodo_version_doi"),
            }
            if doi not in described:
                stray.append(f"{name}:{number} {doi}")
        assert stray == []


# ---------------------------------------------------------------------------
# The adapters
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("module", adapter_modules())
class TestEveryAdapter:
    def test_has_a_key_shape_here(self, module: str) -> None:
        assert module in KEY_SHAPES, "say here what its source key looks like"

    def test_declares_its_mapping_version_with_a_changelog(self, module: str) -> None:
        """ADR-0041: bump when ``map()`` starts preserving something new, and say
        what each version added in a line beside the constant."""
        text = (REPO / "harvest" / "adapters" / f"{module}.py").read_text(encoding="utf-8")
        declared = re.search(r"^MAPPING_VERSION = (\d+)$", text, re.MULTILINE)
        assert declared, "declare MAPPING_VERSION = <int> at module level"
        version = int(declared.group(1))
        assert version == mapping_version(module) >= 1
        preamble = text[: declared.start()].splitlines()[-40:]
        logged = {int(n) for n in re.findall(r"^#:\s*(\d+)\s*[—-]", "\n".join(preamble), re.MULTILINE)}
        assert set(range(2, version + 1)) <= logged, (
            f"MAPPING_VERSION {version}: changelog lines for {sorted(set(range(2, version + 1)) - logged)} missing"
        )


def test_a_stamped_key_reads_back() -> None:
    assert split(stamp("4@10.5281/zenodo.2", 5)) == ("4@10.5281/zenodo.2", 5)
    assert split("2026-01-01T00:00:00Z") == ("2026-01-01T00:00:00Z", 0)
