"""The adapter contract — the change cap (x-26), change detection, degradation (wdh-07)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Iterable

import pytest

from harvest import DEFAULT_MAX_RECORDS
from harvest.adapters.base import (
    ADAPTERS,
    Adapter,
    SourceConfig,
    SourceUnreachable,
    code_fingerprint,
    fetch_state_scope,
    get_adapter,
    load_adapters,
    payload_hash,
    run_adapter,
)
from harvest.events import read_events
from harvest.http import FetchResult
from harvest.models import (
    FieldProvenance,
    MappedObservation,
    RawObservation,
    SourceNamespace,
)

from conftest import stub_sources


class FakeAdapter(Adapter):
    """A minimal, complete adapter."""

    source_name = "fake"
    tier = 1
    source_key_semantics = "record revision"

    def __init__(self, records=None, fail=None, **kwargs):  # noqa: ANN003
        super().__init__(**kwargs)
        self.records = records or []
        self.fail = fail
        self.closed = False

    def harvest(self) -> Iterable[RawObservation]:
        if self.fail:
            raise self.fail
        for record in self.records:
            yield RawObservation(
                source_system="fake",
                source_id=record["id"],
                source_key=record["rev"],
                url=f"https://example.org/{record['id']}",
                payload=record,
            )

    def map(self, raw: RawObservation) -> MappedObservation:
        return MappedObservation(
            identity_key=raw.payload["doi"],
            source_system=raw.source_system,
            source_id=raw.source_id,
            source_key=raw.source_key,
            source=SourceNamespace(
                title=raw.payload["title"],
                doi=raw.payload["doi"],
                url=raw.url,
                source_urls=[raw.url or ""],
            ),
            provenance={"title": FieldProvenance(extraction_method="api")},
        )

    def close(self) -> None:
        self.closed = True


def records(count: int) -> list[dict]:
    return [
        {"id": str(n), "rev": f"rev-{n}", "doi": f"10.5281/zenodo.{n}", "title": f"Record {n}"}
        for n in range(count)
    ]


class TestRegistry:
    def test_all_seven_sources_have_an_adapter(self) -> None:
        registered = load_adapters()
        assert set(registered) >= {
            "zenodo", "datacite", "crossref", "github", "osti", "ieawind", "wdh"
        }

    def test_source_name_matches_the_module_name(self) -> None:
        for name, adapter_class in load_adapters().items():
            assert adapter_class.__module__ == f"harvest.adapters.{name}"

    def test_get_adapter_by_name(self) -> None:
        assert get_adapter("zenodo").source_name == "zenodo"

    def test_unknown_source_gives_a_useful_error(self) -> None:
        with pytest.raises(Exception, match="no adapter registered"):
            get_adapter("not-a-source")

    def test_every_stub_raises_not_implemented_naming_its_owner(self) -> None:
        """Every *remaining* stub, that is.

        A source nobody has built yet must still fail informatively. A track
        that ships its adapter drops the stub markers, and this test steps over
        it: calling ``harvest()`` on an implemented adapter would try to reach
        its live API, which no test in this suite does. See
        ``conftest.stub_sources``; the implemented adapters have their own
        ``tests/test_<name>.py``.
        """
        for name in stub_sources():
            adapter = get_adapter(name)(config=SourceConfig(name=name))
            with pytest.raises(NotImplementedError, match="owner: Track"):
                list(adapter.harvest())

    def test_registry_is_keyed_by_source_name(self) -> None:
        for name, adapter_class in ADAPTERS.items():
            assert adapter_class.source_name == name


class TestTheRecordCap:
    """ADR-0044: ``max_records`` stops a source's fetch at that many changed observations.

    It caps reading, not writing (x-26 capped writes, and read every source in
    full every run, which a slow host turned into a time budget, and the time
    budget into the 16 December damage, #78). Unchanged observations never
    count, so what one run reads the next skips, and a backlog drains run by
    run. ``deferred`` is 1 when the cap stopped the fetch: at least one more
    changed observation was waiting.
    """

    def test_default_max_records_is_fifty(self) -> None:
        assert DEFAULT_MAX_RECORDS == 50

    def test_the_fetch_stops_at_the_cap(self, events_dir: Path) -> None:
        result = run_adapter(FakeAdapter(records(20)), max_records=5, events_dir=events_dir)
        assert (result.seen, result.changed, result.deferred) == (5, 5, 1)
        assert len(read_events("10.5281/zenodo.4", events_dir)) == 1
        assert read_events("10.5281/zenodo.5", events_dir) == []

    def test_unchanged_records_do_not_count_against_the_cap(self, events_dir: Path) -> None:
        run_adapter(FakeAdapter(records(3)), max_records=5, events_dir=events_dir)
        result = run_adapter(FakeAdapter(records(10)), max_records=5, events_dir=events_dir)
        assert (result.seen, result.skipped_unchanged, result.changed, result.deferred) == (
            8, 3, 5, 1
        )

    def test_what_one_run_does_not_reach_the_next_run_writes(self, events_dir: Path) -> None:
        tallies = [
            run_adapter(FakeAdapter(records(12)), max_records=5, events_dir=events_dir)
            for _ in range(4)
        ]
        assert [(r.skipped_unchanged, r.changed, r.deferred) for r in tallies] == [
            (0, 5, 1), (5, 5, 1), (10, 2, 0), (12, 0, 0)
        ]
        assert all(len(read_events(f"10.5281/zenodo.{n}", events_dir)) == 1 for n in range(12))

    def test_a_cap_of_zero_reads_nothing(self, events_dir: Path) -> None:
        adapter = FakeAdapter(records(4))
        result = run_adapter(adapter, max_records=0, events_dir=events_dir)
        assert (result.seen, result.changed, result.deferred) == (0, 0, 1)
        assert read_events("10.5281/zenodo.0", events_dir) == []

    def test_a_dry_run_honours_the_cap_too(self, events_dir: Path) -> None:
        result = run_adapter(FakeAdapter(records(8)), max_records=5, events_dir=events_dir,
                             dry_run=True)
        assert (result.changed, result.deferred) == (5, 1)
        assert read_events("10.5281/zenodo.0", events_dir) == []

    def test_the_run_report_carries_the_deferred_count(self, events_dir: Path) -> None:
        result = run_adapter(FakeAdapter(records(7)), max_records=5, events_dir=events_dir)
        assert result.as_dict()["deferred"] == 1

    def test_sources_yaml_does_not_carry_a_cap(self) -> None:
        """One knob, ``pipeline.max_records`` (``--max-records`` for one run). Nothing per-source."""
        from harvest import config

        for name, mapping in config.load_sources().items():
            for knob in ("max_records", "max_changes"):
                assert knob not in mapping, name
                assert knob not in SourceConfig.from_mapping(name, mapping).options


class TestChangeDetection:
    def test_first_run_writes_one_event_per_record(self, events_dir: Path) -> None:
        result = run_adapter(FakeAdapter(records(3)), max_records=5, events_dir=events_dir)
        assert (result.seen, result.changed, result.skipped_unchanged) == (3, 3, 0)
        assert len(read_events("10.5281/zenodo.0", events_dir)) == 1

    def test_second_run_with_the_same_source_key_writes_nothing(
        self, events_dir: Path
    ) -> None:
        """ADR-0026: unchanged means NO event, not an empty one."""
        run_adapter(FakeAdapter(records(3)), max_records=5, events_dir=events_dir)
        result = run_adapter(FakeAdapter(records(3)), max_records=5, events_dir=events_dir)
        assert (result.seen, result.changed, result.skipped_unchanged) == (3, 0, 3)
        assert len(read_events("10.5281/zenodo.0", events_dir)) == 1

    def test_a_changed_source_key_appends(self, events_dir: Path) -> None:
        run_adapter(FakeAdapter(records(1)), max_records=5, events_dir=events_dir)
        moved = records(1)
        moved[0]["rev"] = "rev-99"
        run_adapter(FakeAdapter(moved), max_records=5, events_dir=events_dir)
        assert len(read_events("10.5281/zenodo.0", events_dir)) == 2

    def test_dry_run_writes_no_events(self, events_dir: Path) -> None:
        result = run_adapter(FakeAdapter(records(3)), max_records=5, events_dir=events_dir,
                             dry_run=True)
        assert result.changed == 3
        assert read_events("10.5281/zenodo.0", events_dir) == []


class Routed(FakeAdapter):
    """Reports each record as found through the routes in its ``via``."""

    def harvest(self) -> Iterable[RawObservation]:
        for raw, record in zip(super().harvest(), self.records):
            raw.discovered_via = list(record.get("via", []))
            yield raw


def routed(*via: str) -> list[dict]:
    return [{**records(1)[0], "via": list(via)}]


class TestANewRouteIsAChange:
    """x-30: why a record was found is part of what the log records (ADR-0043).

    The source key says whether the source's metadata changed, and not
    whether the record was found a new way. A record first found through a
    route that was later retired would otherwise never have its new route
    written, and would lose its grounds for inclusion with the old one.
    """

    def test_an_unchanged_record_found_through_a_new_route_writes_an_event(
        self, events_dir: Path
    ) -> None:
        run_adapter(Routed(routed("query:old")), max_records=5, events_dir=events_dir)
        result = run_adapter(Routed(routed("query:new")), max_records=5, events_dir=events_dir)

        assert (result.changed, result.skipped_unchanged) == (1, 0)
        events = read_events("10.5281/zenodo.0", events_dir)
        assert [e.discovered_via for e in events] == [["query:old"], ["query:new"]]
        assert events[0].source_key == events[1].source_key

    def test_routes_already_recorded_write_nothing_however_they_are_ordered(
        self, events_dir: Path
    ) -> None:
        run_adapter(Routed(routed("query:a", "query:b")), max_records=5, events_dir=events_dir)
        again = run_adapter(Routed(routed("query:b")), max_records=5, events_dir=events_dir)
        assert (again.changed, again.skipped_unchanged) == (0, 1)

    def test_no_route_at_all_is_never_a_new_one(self, events_dir: Path) -> None:
        run_adapter(Routed(routed("query:a")), max_records=5, events_dir=events_dir)
        again = run_adapter(Routed(routed()), max_records=5, events_dir=events_dir)
        assert again.changed == 0

    def test_another_source_s_routes_do_not_count(self, events_dir: Path) -> None:
        """Routes are recorded per source: DataCite and OSTI both ran
        "IEA Wind Task", as different searches."""
        class Other(Routed):
            source_name = "other"

            def harvest(self) -> Iterable[RawObservation]:
                for raw in super().harvest():
                    yield raw.model_copy(update={"source_system": "other"})

            def map(self, raw: RawObservation) -> MappedObservation:
                return super().map(raw).model_copy(update={"source_system": "other"})

        run_adapter(Routed(routed("query:shared")), max_records=5, events_dir=events_dir)
        result = run_adapter(Other(routed("query:shared")), max_records=5, events_dir=events_dir)
        assert result.changed == 1


class Paged(FakeAdapter):
    """Reads each record from a page of its own, which sends an ETag, and keeps it."""

    def __init__(self, records=None, not_modified: int = 0, **kwargs):  # noqa: ANN001, ANN003
        super().__init__(records, **kwargs)
        self.asked_with: dict | None = None
        self.served = not_modified

    def harvest(self) -> Iterable[RawObservation]:
        self.asked_with = dict(self.fetch_state.previous)
        self.fetch_state.not_modified += self.served  # records served from 304s
        for raw in super().harvest():
            yield raw
            page = FetchResult(url=raw.url or "", status_code=200, changed=True,
                               headers={"ETag": f'"{raw.source_key}"'})
            self.fetch_state.keep(page, {"id": raw.source_id})


class TestTheFetchStateIsKeptWithItsEvents:
    """x-34 (#29): a source's validators are kept only if the run wrote every change it found.

    A validator the next run sends gets a 304 for a page that has not changed
    since this run read it. That is only safe if everything the page yielded
    this run is in the log, so a run that deferred a change (x-26), lost one to
    an error, or wrote nothing at all leaves the last committed state, and the
    next run reads those pages in full.
    """

    def _committed(self, adapter: Adapter, urls: dict | None = None) -> dict:
        return {adapter.source_name: {**fetch_state_scope(adapter),
                                      "urls": urls or {"https://example.org/old": {"etag": '"old"'}}}}

    def test_a_run_that_wrote_everything_keeps_what_it_read(self, events_dir: Path) -> None:
        states: dict = {}
        run_adapter(Paged(records(2)), max_records=5, events_dir=events_dir, fetch_states=states)
        assert states["fake"]["urls"] == {
            "https://example.org/0": {"etag": '"rev-0"', "memo": {"id": "0"}},
            "https://example.org/1": {"etag": '"rev-1"', "memo": {"id": "1"}},
        }

    def test_a_run_that_deferred_a_change_leaves_the_last_committed_state(
        self, events_dir: Path
    ) -> None:
        adapter = Paged(records(3))
        states = self._committed(adapter)
        before = copy.deepcopy(states)
        result = run_adapter(adapter, max_records=1, events_dir=events_dir, fetch_states=states)
        assert result.deferred == 1
        assert states == before

    def test_a_run_that_lost_a_record_to_an_error_leaves_it(self, events_dir: Path) -> None:
        class HalfBroken(Paged):
            def map(self, raw: RawObservation) -> MappedObservation:
                if raw.source_id == "1":
                    raise ValueError("unexpected payload shape")
                return super().map(raw)

        adapter = HalfBroken(records(3))
        states = self._committed(adapter)
        before = copy.deepcopy(states)
        run_adapter(adapter, max_records=5, events_dir=events_dir, fetch_states=states)
        assert states == before

    def test_an_unreachable_source_leaves_it(self, events_dir: Path) -> None:
        adapter = Paged([], fail=SourceUnreachable("down"))
        states = self._committed(adapter)
        before = copy.deepcopy(states)
        run_adapter(adapter, max_records=5, events_dir=events_dir, fetch_states=states)
        assert states == before

    def test_a_dry_run_leaves_it(self, events_dir: Path) -> None:
        adapter = Paged(records(2))
        states = self._committed(adapter)
        before = copy.deepcopy(states)
        run_adapter(adapter, max_records=5, events_dir=events_dir, dry_run=True, fetch_states=states)
        assert states == before

    def test_a_run_asks_with_what_the_last_committed_run_kept(self, events_dir: Path) -> None:
        adapter = Paged(records(1))
        states = self._committed(adapter)
        run_adapter(adapter, max_records=5, events_dir=events_dir, fetch_states=states)
        assert adapter.asked_with == {"https://example.org/old": {"etag": '"old"'}}

    def test_a_change_to_the_harvester_s_code_reads_every_page_in_full(
        self, events_dir: Path
    ) -> None:
        """A page that answers 304 yields nothing, so a new MAPPING_VERSION
        (ADR-0041), a renamed route or a respelled DOI would reach only the
        pages that moved."""
        adapter = Paged(records(1))
        states = self._committed(adapter)
        states["fake"]["code"] = "the code before"
        run_adapter(adapter, max_records=5, events_dir=events_dir, fetch_states=states)
        assert adapter.asked_with == {}
        assert states["fake"]["code"] == fetch_state_scope(adapter)["code"]

    def test_an_edited_sources_yaml_entry_reads_every_page_in_full(
        self, events_dir: Path
    ) -> None:
        states = self._committed(Paged())
        adapter = Paged(records(1), config=SourceConfig(name="fake", options={"queries": ["new"]}))
        run_adapter(adapter, max_records=5, events_dir=events_dir, fetch_states=states)
        assert adapter.asked_with == {}

    def test_records_served_from_304s_count_as_seen_and_unchanged(
        self, events_dir: Path
    ) -> None:
        result = run_adapter(Paged(records(1), not_modified=4), max_records=5,
                             events_dir=events_dir, fetch_states={})
        assert (result.seen, result.changed, result.skipped_unchanged, result.not_modified) == (
            5, 1, 4, 4
        )
        assert result.as_dict()["not_modified"] == 4

    def test_another_source_s_state_is_left_alone(self, events_dir: Path) -> None:
        states = {"other": {"urls": {"https://example.org/x": {"etag": '"x"'}}}}
        run_adapter(Paged(records(1)), max_records=5, events_dir=events_dir, fetch_states=states)
        assert states["other"] == {"urls": {"https://example.org/x": {"etag": '"x"'}}}


class TestTheCodeFingerprint:
    def _package(self, directory: Path, **files: str) -> Path:
        for name, text in files.items():
            path = directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return directory

    def test_the_same_code_has_the_same_fingerprint(self, tmp_path: Path) -> None:
        one = self._package(tmp_path / "one", **{"a.py": "x = 1\n", "adapters/b.py": "y = 2\n"})
        two = self._package(tmp_path / "two", **{"adapters/b.py": "y = 2\n", "a.py": "x = 1\n"})
        assert code_fingerprint(one) == code_fingerprint(two)

    def test_a_change_to_any_module_changes_it(self, tmp_path: Path) -> None:
        one = self._package(tmp_path / "one", **{"a.py": "x = 1\n", "adapters/b.py": "y = 2\n"})
        two = self._package(tmp_path / "two", **{"a.py": "x = 1\n", "adapters/b.py": "y = 3\n"})
        assert code_fingerprint(one) != code_fingerprint(two)

    def test_only_code_counts(self, tmp_path: Path) -> None:
        one = self._package(tmp_path / "one", **{"a.py": "x = 1\n"})
        two = self._package(tmp_path / "two", **{"a.py": "x = 1\n", "NOTES.md": "words\n"})
        assert code_fingerprint(one) == code_fingerprint(two)

    #: An adapter that imports a helper, a helper's own import, and a module
    #: neither imports (follow-up to #67: one adapter's fetch state is kept by
    #: the code that shapes it, not by every file in harvest/).
    SCOPED = {
        "__init__.py": "",
        "adapters/__init__.py": "",
        "adapters/one.py": "from harvest import helper\nimport harvest.adapters.base\n",
        "adapters/base.py": "def f():\n    from harvest.deep import x\n",
        "adapters/two.py": "from harvest import unrelated\n",
        "helper.py": "y = 1\n",
        "deep.py": "x = 1\n",
        "unrelated.py": "z = 1\n",
    }

    def scoped(self, directory: Path, **changes: str) -> str:
        package = self._package(directory / "harvest", **{**self.SCOPED, **changes})
        return code_fingerprint(package, package / "adapters" / "one.py")

    def test_a_change_to_a_module_the_adapter_does_not_import_keeps_its_fetch_state(
        self, tmp_path: Path
    ) -> None:
        assert self.scoped(tmp_path / "a") == self.scoped(tmp_path / "b", **{"unrelated.py": "z = 2\n"})
        assert self.scoped(tmp_path / "a") == self.scoped(tmp_path / "c", **{"adapters/two.py": "\n"})

    @pytest.mark.parametrize("module", ["adapters/one.py", "helper.py", "deep.py", "__init__.py",
                                        "adapters/__init__.py"])
    def test_a_change_to_its_own_module_or_what_it_imports_discards_it(
        self, tmp_path: Path, module: str
    ) -> None:
        """Transitively, and a lazy import inside a function counts too."""
        assert self.scoped(tmp_path / "a") != self.scoped(tmp_path / "b", **{module: "# changed\n"})

    def test_each_real_adapter_is_scoped_to_its_own_imports(self) -> None:
        from harvest.adapters import load_adapters
        from harvest.adapters.base import HARVEST_PACKAGE, available_adapters, imported_modules

        load_adapters()
        for name, adapter in available_adapters().items():
            modules = imported_modules(HARVEST_PACKAGE, HARVEST_PACKAGE / "adapters" / f"{name}.py")
            assert HARVEST_PACKAGE / "adapters" / f"{name}.py" in modules, name
            assert HARVEST_PACKAGE / "claims.py" not in modules, f"{name} does not read claims"


class TestDegradation:
    """wdh-07: an adapter that cannot reach its source disables itself cleanly."""

    def test_source_unreachable_is_reported_not_raised(self, events_dir: Path) -> None:
        adapter = FakeAdapter([], fail=SourceUnreachable("listing endpoint needs a token"))
        result = run_adapter(adapter, max_records=5, events_dir=events_dir)
        assert result.reachable is False
        assert "token" in result.errors[0]

    def test_an_unexpected_exception_is_also_contained(self, events_dir: Path) -> None:
        adapter = FakeAdapter([], fail=RuntimeError("upstream changed its schema"))
        result = run_adapter(adapter, max_records=5, events_dir=events_dir)
        assert result.reachable is False
        assert "RuntimeError" in result.errors[0]

    def test_a_stub_is_reported_as_not_implemented(self, events_dir: Path) -> None:
        adapter = FakeAdapter([], fail=NotImplementedError("owner: Track Z"))
        result = run_adapter(adapter, max_records=5, events_dir=events_dir)
        assert result.implemented is False and result.reachable is True

    def test_one_bad_record_does_not_stop_the_others(self, events_dir: Path) -> None:
        class HalfBroken(FakeAdapter):
            def map(self, raw: RawObservation) -> MappedObservation:
                if raw.source_id == "1":
                    raise ValueError("unexpected payload shape")
                return super().map(raw)

        result = run_adapter(HalfBroken(records(3)), max_records=5, events_dir=events_dir)
        assert result.seen == 3 and result.changed == 2 and len(result.errors) == 1
        assert result.reachable is True

    def test_a_disabled_source_is_skipped_entirely(self, events_dir: Path) -> None:
        adapter = FakeAdapter(records(3), config=SourceConfig(name="fake", enabled=False))
        result = run_adapter(adapter, max_records=5, events_dir=events_dir)
        assert (result.enabled, result.seen, result.changed) == (False, 0, 0)

    def test_a_slug_collision_costs_no_record_at_all(self, events_dir: Path) -> None:
        """site-07: a lossy slug must not be able to delete a record.

        Two identity keys can render to one slug — ``10.2314/KXP:1790028361``
        and ``10.2314/KXP.1790028361`` do, and registries mint both shapes. The
        log used to refuse the late arrival, so an upstream data change nobody
        controls silently cost the catalogue a whole record. It now hands the
        newcomer a disambiguated log and keeps both, with the incumbent's URL
        untouched.
        """
        from harvest.events import record_scrape, resolve

        incumbent, newcomer = "10.2314/KXP:1790028361", "10.2314/KXP.1790028361"
        record_scrape(incumbent, "crossref", "0", "rev-1", {"title": "incumbent"},
                      events_dir=events_dir, observed_at="2026-01-01T00:00:00Z")
        colliding = [{"id": "0", "rev": "r", "doi": newcomer, "title": "x"},
                     {"id": "1", "rev": "r", "doi": "10.5281/zenodo.1", "title": "y"}]

        result = run_adapter(FakeAdapter(colliding), max_records=5, events_dir=events_dir)

        assert result.reachable is True
        assert result.changed == 2
        assert result.errors == []
        assert resolve(incumbent, events_dir=events_dir).effective["title"] == "incumbent"
        assert resolve(newcomer, events_dir=events_dir).effective["title"] == "x"

    def test_close_is_always_called(self, events_dir: Path) -> None:
        adapter = FakeAdapter([], fail=RuntimeError("boom"))
        run_adapter(adapter, max_records=5, events_dir=events_dir)
        assert adapter.closed is True


class TestReadInPart:
    """#40: a source the run reached but could not read all of says so.

    A failed later page used to be a log line, and the run report said the
    source was fine. The site names a source read in part, so the report has to
    know: what ``harvest()`` lists in ``unread``, and every request a host's
    spent time budget stopped while the source was read.
    """

    class PartlyRead(FakeAdapter):
        def harvest(self) -> Iterable[RawObservation]:
            yield from super().harvest()
            self.unread.append("query:x page 2: HTTP 503")

    def test_what_harvest_could_not_read_reaches_the_result(self, events_dir: Path) -> None:
        result = run_adapter(self.PartlyRead(records(2)), max_records=5, events_dir=events_dir)
        assert result.reachable is True and result.changed == 2
        assert result.unread == ["query:x page 2: HTTP 503"]
        assert result.as_dict()["unread"] == ["query:x page 2: HTTP 503"]

    def test_a_source_read_in_full_has_nothing_unread(self, events_dir: Path) -> None:
        result = run_adapter(FakeAdapter(records(2)), max_records=5, events_dir=events_dir)
        assert result.unread == []

    def test_each_run_starts_with_nothing_unread(self, events_dir: Path) -> None:
        adapter = self.PartlyRead(records(1))
        run_adapter(adapter, max_records=5, events_dir=events_dir)
        adapter.records = []
        assert run_adapter(adapter, max_records=5, events_dir=events_dir).unread == [
            "query:x page 2: HTTP 503"
        ], "one line from this run, not two"

    def test_requests_a_passed_deadline_stopped_make_it_read_in_part(
        self, events_dir: Path
    ) -> None:
        import httpx

        from harvest import http
        from harvest.pipeline import Deadline, WorkDir
        from harvest.stages import fetch_source

        http.PACER.configure({"example.org": {}})
        http.PACER.hosts["example.org"].skipped = 4  # an earlier source's, not this one's

        class Stopped(FakeAdapter):
            def harvest(self) -> Iterable[RawObservation]:
                for page in (2, 3):
                    try:
                        http.PACER.send(httpx.Request("GET", f"https://example.org/?page={page}"),
                                        transport=None)
                    except http.DeadlinePassed:
                        continue
                yield from super().harvest()

        outcome = fetch_source(Stopped(records(1)), WorkDir(events_dir.parent / "work"),
                               Deadline(-1), 5, events_dir)
        assert outcome.reachable is True
        assert outcome.stopped == "deadline"
        assert outcome.unread == [
            "example.org: 2 request(s) not sent, because the deadline passed"
        ]

    def test_an_unreachable_source_keeps_what_it_could_not_read(self, events_dir: Path) -> None:
        class Dead(FakeAdapter):
            def harvest(self) -> Iterable[RawObservation]:
                self.unread.append("query:x page 1: HTTP 503")
                raise SourceUnreachable("; ".join(self.unread))

        result = run_adapter(Dead([]), max_records=5, events_dir=events_dir)
        assert result.reachable is False
        assert result.unread == ["query:x page 1: HTTP 503"]


class TestSourceConfig:
    def test_reads_a_sources_yaml_entry(self) -> None:
        from harvest import config

        cfg = SourceConfig.from_mapping("zenodo", config.load_sources()["zenodo"])
        assert cfg.name == "zenodo"
        assert cfg.enabled and cfg.tier == 1
        assert cfg.precedence == 30
        assert cfg.get("communities")[0]["slug"] == "iea_wind_task_43"

    def test_unknown_keys_land_in_options(self) -> None:
        cfg = SourceConfig.from_mapping("x", {"enabled": True, "banana": 3})
        assert cfg.options == {"banana": 3}
        assert cfg.get("banana") == 3
        assert cfg.get("missing", "default") == "default"


class TestPayloadHash:
    def test_is_deterministic_and_key_order_independent(self) -> None:
        assert payload_hash({"a": 1, "b": [2, 3]}) == payload_hash({"b": [2, 3], "a": 1})

    def test_changes_with_content(self) -> None:
        assert payload_hash({"a": 1}) != payload_hash({"a": 2})

    def test_is_short_and_hex(self) -> None:
        digest = payload_hash({"a": 1})
        assert len(digest) == 16 and int(digest, 16) >= 0
