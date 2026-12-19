"""The rules a record obeys, held against every committed record.

``tests/test_materialize.py`` and ``tests/test_ckan_compat.py`` hold the code
to these rules on synthetic events; this file holds the shipped catalogue to
them, so a record written by an older harvest, or edited by hand, cannot
carry a shape the site and CKAN were never promised. The shapes themselves are
:mod:`harvest.record_schema`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

import pytest
from pydantic import TypeAdapter

from harvest import config
from harvest.claims import render_evidence
from harvest.materialize import EXTRA_KEYS, dump_record
from harvest.models import SET_VALUED_FIELDS, CkanPackage
from harvest.published import RESOLVERS
from harvest.record_schema import EXTRA_TYPES, JSON_EXTRAS

ROOT = config.repo_root()
SITE = ROOT / "site" / "src"


def _paths() -> list[Path]:
    return sorted(config.records_dir().glob("*.json"))


def _rendering_records() -> list[tuple[str, dict[str, Any]]]:
    return [
        (path.stem, json.loads(path.read_text(encoding="utf-8"))["record"])
        for path in sorted((ROOT / "data" / "fixtures" / "rendering").glob("*.json"))
    ]


def _records() -> Iterator[tuple[str, dict[str, Any], dict[str, str]]]:
    for path in _paths():
        package = json.loads(path.read_text(encoding="utf-8"))
        yield path.stem, package, {e["key"]: e["value"] for e in package["extras"]}


def _decoded(extras: dict[str, str], key: str, default: Any) -> Any:
    return json.loads(extras[key]) if key in extras else default


pytestmark = pytest.mark.skipif(not _paths(), reason="no committed records")


def test_there_are_records_to_check() -> None:
    assert len(_paths()) > 100


class TestTheBytes:
    def test_every_record_is_written_as_dump_record_writes_it(self) -> None:
        """Byte-stable: two-space indent, sorted keys, UTF-8, one trailing
        newline. A record in any other form would show as a diff on the next
        run that changed nothing."""
        drifted = [path.name for path in _paths()
                   if path.read_text(encoding="utf-8") != dump_record(json.loads(path.read_text(encoding="utf-8")))]
        assert drifted == []

    def test_extras_tags_and_groups_are_sorted(self) -> None:
        unsorted = []
        for name, package, _ in _records():
            for field, key in (("extras", "key"), ("tags", "name"), ("groups", "name")):
                values = [item[key] for item in package[field]]
                if values != sorted(values):
                    unsorted.append((name, field))
        assert unsorted == []


class TestTheCkanPackage:
    def test_no_field_outside_ckans_package(self) -> None:
        """The record you glob is the record CKAN receives: no framework field,
        no field of the catalogue's own outside ``extras`` (ADR-0032)."""
        allowed = set(CkanPackage.model_fields)
        stray = {(name, key) for name, package, _ in _records() for key in package if key not in allowed}
        assert stray == set()

    def test_state_is_active_and_withdrawal_lives_in_the_extras(self) -> None:
        """CKAN's ``deleted`` is "hidden and purgeable", which ADR-0027 forbids:
        every retained record is ``active``, and ``lifecycle_state``,
        ``withdrawn`` and ``withdrawn_at`` say whether it is withdrawn."""
        wrong = []
        for name, package, extras in _records():
            withdrawn = extras.get("lifecycle_state") == "withdrawn"
            if (package["state"] != "active" or extras.get("withdrawn") != ("true" if withdrawn else "false")
                    or ("withdrawn_at" in extras) != withdrawn):
                wrong.append(name)
        assert wrong == []


class TestTheExtras:
    def test_every_key_is_one_the_materialiser_writes(self) -> None:
        unknown = {(name, key) for name, _, extras in _records() for key in extras if key not in EXTRA_KEYS}
        assert unknown == set()

    def test_every_key_the_materialiser_writes_has_a_declared_type(self) -> None:
        assert set(EXTRA_TYPES) == set(EXTRA_KEYS)

    def test_no_value_is_empty(self) -> None:
        """An empty value is omitted: "absent" and "empty" say different things."""
        empty = [(name, key) for name, _, extras in _records() for key, value in extras.items()
                 if value in ("", "[]", "{}", "null")]
        assert empty == []

    def test_json_is_compact_and_sorted(self) -> None:
        loose = []
        for name, _, extras in _records():
            for key in JSON_EXTRAS & set(extras):
                value = extras[key]
                canonical = json.dumps(json.loads(value), sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False)
                if value != canonical:
                    loose.append((name, key))
        assert loose == []

    @pytest.mark.parametrize("source", ["records", "rendering"])
    def test_every_value_is_its_declared_shape(self, source: str) -> None:
        """Claims, published_at, provenance and the rest decode to the shapes
        the site reads; booleans are ``"true"``/``"false"``; enumerations are
        their registers' values. The gallery's records are held to it too."""
        adapters = {key: TypeAdapter(kind) for key, kind in EXTRA_TYPES.items()}
        records = ([(name, package) for name, package, _ in _records()] if source == "records"
                   else _rendering_records())
        wrong = []
        for name, package in records:
            for extra in package["extras"]:
                key, value = extra["key"], extra["value"]
                try:
                    adapters[key].validate_python(json.loads(value) if key in JSON_EXTRAS else value)
                except (ValueError, KeyError) as error:
                    wrong.append((name, key, str(error).splitlines()[:3]))
        assert wrong == []

    def test_every_access_status_has_its_basis(self) -> None:
        """``access_basis`` is always written beside ``access_status``: the
        sentence that says which rung answered (#55)."""
        missing = [name for name, _, extras in _records()
                   if "access_status" not in extras or "access_basis" not in extras]
        assert missing == []

    def test_an_unmapped_licence_is_notspecified_never_guessed(self) -> None:
        wrong = []
        for name, package, extras in _records():
            if ("license_mapped" in extras) != ("license_raw" in extras):
                wrong.append((name, "license_mapped without license_raw, or the reverse"))
            if extras.get("license_mapped") == "false" and package["license_id"] != "notspecified":
                wrong.append((name, package["license_id"]))
        assert wrong == []

    def test_the_landing_page_leads_the_source_urls(self) -> None:
        wrong = [name for name, _, extras in _records()
                 if "source_url" in extras and _decoded(extras, "source_urls", [None])[0] != extras["source_url"]]
        assert wrong == []

    def test_a_record_never_lists_its_own_doi_as_a_version(self) -> None:
        wrong = [name for name, _, extras in _records()
                 if {extras["identity_key"], extras.get("doi")} & set(_decoded(extras, "alias_dois", []))]
        assert wrong == []

    def test_a_merged_away_record_is_suppressed_not_deleted(self) -> None:
        wrong = [name for name, _, extras in _records()
                 if "merged_into" in extras and extras.get("suppressed") != "true"]
        assert wrong == []


class TestProvenance:
    def test_a_union_names_its_systems_and_only_a_union_does(self) -> None:
        """A scalar's entry names the system whose value won; a set-valued
        field's names every system in the union, best first (#54)."""
        wrong = []
        for name, _, extras in _records():
            for field, entry in _decoded(extras, "provenance", {}).items():
                if "source_systems" in entry and field not in SET_VALUED_FIELDS:
                    wrong.append((name, field))
        assert wrong == []

    def test_a_listing_type_is_only_ever_resource_types(self) -> None:
        wrong = [(name, field) for name, _, extras in _records()
                 for field, entry in _decoded(extras, "provenance", {}).items()
                 if "listing" in entry and field != "resource_type"]
        assert wrong == []

    def test_every_owner_org_says_what_it_was_matched_from(self) -> None:
        """An inferred ``owner_org`` is ``pattern`` with its ``basis`` (#60);
        one a source or curator stated keeps the entry ``resolve()`` gave it."""
        wrong = []
        for name, package, extras in _records():
            entry = _decoded(extras, "provenance", {}).get("owner_org")
            if not package.get("owner_org") or entry is None:
                wrong.append((name, "no owner_org or no entry for it"))
                continue
            if ("basis" in entry) != (entry["extraction_method"] == "pattern"):
                wrong.append((name, entry))
        for name, _, extras in _records():
            for field, entry in _decoded(extras, "provenance", {}).items():
                if "basis" in entry and field != "owner_org":
                    wrong.append((name, field))
        assert wrong == []


#: The limbs in the order the inclusion rule tries them (ADR-0043).
LIMBS = ("direct", "cites", "cited-by")


class TestClaimsAndInclusion:
    def test_inclusion_basis_is_the_strongest_limb_a_claim_counts_towards(self) -> None:
        """…and ``inclusion_evidence`` is those claims' labels as one sentence."""
        wrong = []
        for name, _, extras in _records():
            claims = _decoded(extras, "claims", [])
            counted = {claim["basis"] for claim in claims}
            expected = next((limb for limb in LIMBS if limb in counted), "none")
            evidence = render_evidence(claims, expected) if expected != "none" else None
            if extras["inclusion_basis"] != expected:
                wrong.append((name, extras["inclusion_basis"], expected))
            elif evidence is not None and extras.get("inclusion_evidence") != evidence:
                wrong.append((name, "evidence"))
            elif expected == "none" and not extras.get("inclusion_evidence"):
                wrong.append((name, "an excluded record gives no reason"))
        assert wrong == []

    def test_claims_that_place_the_work_in_a_task_come_first_and_none_repeats(self) -> None:
        wrong = []
        for name, _, extras in _records():
            claims = _decoded(extras, "claims", [])
            has_task = [bool(claim.get("task")) for claim in claims]
            tokens = [(claim["label"], claim.get("task")) for claim in claims]
            if has_task != sorted(has_task, reverse=True) or len(set(tokens)) != len(tokens):
                wrong.append(name)
        assert wrong == []

    def test_every_claimed_task_is_a_known_group(self) -> None:
        groups = {group["name"] for group in config.load_groups()}
        unknown = {(name, claim["task"]) for name, _, extras in _records()
                   for claim in _decoded(extras, "claims", []) if claim.get("task") and claim["task"] not in groups}
        assert unknown == set()


class TestPublishedAt:
    def _hosts(self) -> dict[str, dict[str, Any]]:
        return {host["name"]: host for host in config.load_vocabulary()["hosts"]}

    def test_each_host_is_named_by_the_register_or_by_its_hostname(self) -> None:
        """A registered host carries the register's name and label; any other
        is its bare hostname, and a resolver is never a host (#61)."""
        hosts, wrong = self._hosts(), []
        registered = {hostname for host in hosts.values() for hostname in host["hostnames"]}
        for name, _, extras in _records():
            entries = _decoded(extras, "published_at", [])
            if len({entry["host"] for entry in entries}) != len(entries):
                wrong.append((name, "a host twice"))
            for entry in entries:
                hostname = (urlsplit(entry["url"]).hostname or "").lower()
                if hostname in RESOLVERS or entry["host"] in RESOLVERS:
                    wrong.append((name, entry))
                elif entry["host"] in hosts:
                    names = hosts[entry["host"]]
                    if entry["label"] != names["label"] or not any(
                        hostname == h or hostname.endswith("." + h) for h in names["hostnames"]
                    ):
                        wrong.append((name, entry))
                elif entry["host"] != hostname.removeprefix("www.") or any(
                    hostname == h or hostname.endswith("." + h) for h in registered
                ):
                    wrong.append((name, entry))
        assert wrong == []


@pytest.mark.skipif(not SITE.exists(), reason="site/ is not in this checkout")
class TestWhatTheSiteReads:
    def test_every_extra_the_site_reads_is_one_the_materialiser_writes(self) -> None:
        """``tests/test_site_registers_match.py`` holds the other direction:
        every extra written is read, or ``NOT_SHOWN`` says why not."""
        pattern = re.compile(
            r"\b(?:extra|extraValue|jsonExtra)(?:<[^()]*?>)?\(\s*[\w.]+\s*,\s*['\"]([a-z_]+)['\"]"
        )
        read = {
            key
            for path in SITE.rglob("*")
            if path.suffix in {".astro", ".ts", ".mjs"}
            for key in pattern.findall(path.read_text(encoding="utf-8"))
        }
        assert {"doi", "claims", "published_at", "access_basis"} <= read, "the accessor pattern no longer matches"
        assert read - set(EXTRA_KEYS) == set()

    def test_the_scheming_schema_documents_exactly_the_extras(self) -> None:
        """``tests/test_registers.py`` holds every extra to being documented;
        this holds every documented extra to being written."""
        schema = json.loads(config.scheming_path().read_text(encoding="utf-8"))
        documented = {field["field_name"] for field in schema["dataset_fields"] if field.get("extras")}
        assert documented == set(EXTRA_KEYS)

    def test_a_withdrawn_record_says_so_as_a_status(self) -> None:
        """The withdrawal banner is ``role="status"``; the page and its URL stay
        (ADR-0027). ``check-render.mjs`` B.5 holds that it offers no downloads."""
        banner = (SITE / "components" / "WithdrawnBanner.astro").read_text(encoding="utf-8")
        assert re.search(r'<Panel\b[^>]*\brole="status"', banner)

    def test_the_component_gallery_is_noindex(self) -> None:
        gallery = (SITE / "pages" / "dev" / "components.astro").read_text(encoding="utf-8")
        base = (SITE / "layouts" / "Base.astro").read_text(encoding="utf-8")
        assert re.search(r"<Base\b[^>]*\bnoindex\b", gallery, re.DOTALL)
        assert '<meta name="robots" content="noindex' in base
