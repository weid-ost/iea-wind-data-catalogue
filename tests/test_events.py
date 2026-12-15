"""The event log and ADR-0038 resolution — fixtures x-01..x-04, x-09, zen-12.

These are the tests most likely to catch a real bug, because they encode the
one rule the whole catalogue turns on: **source metadata is never edited, only
annotated.**
"""

from __future__ import annotations

from pathlib import Path

import pytest

from harvest.events import (
    annotate,
    append_event,
    event_path,
    has_changed,
    iter_identity_keys,
    last_source_key,
    log_problems,
    raise_notice,
    read_events,
    record_scrape,
    replay,
    reset_log_problems,
    resolve,
    withdraw,
)
from harvest.identity import disambiguated_slug, slug_for_identity
from harvest.models import SET_VALUED_FIELDS, Event, FieldProvenance, SourceNamespace

KEY = "10.5281/zenodo.1234"


def scrape(events_dir: Path, *, source_key: str, system: str = "zenodo", at: str, **source):  # noqa: ANN003
    return record_scrape(
        identity_key=KEY,
        source_system=system,
        source_id="1234",
        source_key=source_key,
        source=source,
        events_dir=events_dir,
        observed_at=at,
    )


class TestFileLayout:
    def test_event_file_is_named_by_the_slug(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="T")
        assert event_path(KEY, events_dir).name == "doi-10-5281-zenodo-1234.jsonl"

    def test_every_line_carries_the_full_identity_key(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="T")
        line = event_path(KEY, events_dir).read_text().strip()
        assert '"identity_key":"10.5281/zenodo.1234"' in line

    def test_append_only(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="One")
        scrape(events_dir, source_key="r2", at="2026-02-01T00:00:00Z", title="Two")
        assert len(read_events(KEY, events_dir)) == 2

    def test_events_are_returned_in_observation_order(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="r2", at="2026-02-01T00:00:00Z", title="Two")
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="One")
        assert [e.source_key for e in read_events(KEY, events_dir)] == ["r1", "r2"]

    def test_iter_identity_keys(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="One")
        record_scrape("osti|99", "osti", "99", "k", {"title": "Two"}, events_dir=events_dir)
        assert sorted(iter_identity_keys(events_dir)) == ["10.5281/zenodo.1234", "osti|99"]

    def test_mismatched_identity_key_is_refused(self, events_dir: Path) -> None:
        event = Event(event_type="scraped", identity_key="other")
        with pytest.raises(ValueError):
            append_event(KEY, event, events_dir)

class TestACorruptLogIsSurvivable:
    """CONTRACT rule 5: nothing fails the run. Not even a shredded event file.

    A truncated line is the ordinary residue of a killed append — the process
    died between ``write`` and the newline. Raising on it used to abort the
    whole pipeline before ``data/state/last-run.json`` could be written, which
    silently freezes the heartbeat the cron keepalive and the site's freshness
    banner both depend on (eventlog-02, ADR-0029/0031).
    """

    def test_a_malformed_line_is_skipped_not_raised(self, events_dir: Path) -> None:
        reset_log_problems()
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="One")
        with event_path(KEY, events_dir).open("a") as handle:
            handle.write("{not json\n")
        scrape(events_dir, source_key="r2", at="2026-02-01T00:00:00Z", title="Two")

        events = read_events(KEY, events_dir)

        assert [e.source_key for e in events] == ["r1", "r2"]
        assert resolve(KEY, events_dir=events_dir).effective["title"] == "Two"

    def test_the_skipped_line_is_reported_never_swallowed(self, events_dir: Path) -> None:
        reset_log_problems()
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="One")
        with event_path(KEY, events_dir).open("a") as handle:
            handle.write("{not json\n")

        read_events(KEY, events_dir)

        problems = log_problems()
        assert [p["reason"] for p in problems] == ["malformed event line"]
        assert problems[0]["line"] == 2
        assert problems[0]["path"] == "doi-10-5281-zenodo-1234.jsonl"

    def test_a_truncated_line_does_not_stop_the_other_identities(
        self, events_dir: Path
    ) -> None:
        reset_log_problems()
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="One")
        record_scrape("osti|99", "osti", "99", "k", {"title": "Two"}, events_dir=events_dir)
        (events_dir / "doi-10-5281-zenodo-1234.jsonl").write_text('{"event_ty\n')

        assert sorted(iter_identity_keys(events_dir)) == ["osti|99"]
        assert resolve("osti|99", events_dir=events_dir).effective["title"] == "Two"

    def test_a_strangers_events_are_not_folded_into_this_record(
        self, events_dir: Path
    ) -> None:
        """eventlog-03: the slug-collision defence must fire on READ as well.

        ``append_event`` guards the write path, but the log is a plain text
        file a runbook invites people to inspect. A line naming another
        identity used to be replayed straight into this record — the exact
        cross-contamination the write guard exists to prevent.
        """
        reset_log_problems()
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="Mine")
        stranger = Event(
            event_type="scraped",
            identity_key="10.5281/zenodo.9999",
            observed_at="2026-06-01T00:00:00Z",
            source={"title": "Not mine", "license_id": "cc-by"},
        )
        with event_path(KEY, events_dir).open("a") as handle:
            handle.write(stranger.to_jsonl() + "\n")

        resolved = resolve(KEY, events_dir=events_dir)

        assert resolved.effective["title"] == "Mine"
        assert "license_id" not in resolved.effective
        assert any(
            p["reason"] == "event belongs to another identity" for p in log_problems()
        )


class TestASlugCollisionDisambiguates:
    """site-07: the slug is lossy, so two identities can want one file.

    Losing the second record entirely (and failing the run on the resulting
    validation violation) is the worst of the available outcomes: it is a hard
    stop triggered by an upstream data change nobody controls.
    """

    A = "10.2314/KXP:1790028361"
    B = "10.2314/KXP.1790028361"

    def test_the_two_keys_really_do_collide(self) -> None:
        assert slug_for_identity(self.A) == slug_for_identity(self.B)

    def test_the_first_writer_keeps_the_plain_slug(self, events_dir: Path) -> None:
        record_scrape(self.A, "crossref", "a", "k1", {"title": "A"}, events_dir=events_dir)
        record_scrape(self.B, "crossref", "b", "k2", {"title": "B"}, events_dir=events_dir)

        assert event_path(self.A, events_dir).stem == "doi-10-2314-kxp-1790028361"

    def test_the_second_gets_its_own_log_rather_than_being_refused(
        self, events_dir: Path
    ) -> None:
        record_scrape(self.A, "crossref", "a", "k1", {"title": "A"}, events_dir=events_dir)
        record_scrape(self.B, "crossref", "b", "k2", {"title": "B"}, events_dir=events_dir)

        assert event_path(self.B, events_dir).stem == disambiguated_slug(self.B)
        assert sorted(iter_identity_keys(events_dir)) == sorted([self.A, self.B])
        assert resolve(self.A, events_dir=events_dir).effective["title"] == "A"
        assert resolve(self.B, events_dir=events_dir).effective["title"] == "B"

    def test_the_resolved_slug_follows_the_log_not_the_key(self, events_dir: Path) -> None:
        """Record file, CKAN name and site URL must all be the log's name."""
        record_scrape(self.A, "crossref", "a", "k1", {"title": "A"}, events_dir=events_dir)
        record_scrape(self.B, "crossref", "b", "k2", {"title": "B"}, events_dir=events_dir)

        assert resolve(self.B, events_dir=events_dir).slug == disambiguated_slug(self.B)

    def test_the_allocation_is_stable_across_a_replay(self, events_dir: Path) -> None:
        record_scrape(self.A, "crossref", "a", "k1", {"title": "A"}, events_dir=events_dir)
        record_scrape(self.B, "crossref", "b", "k2", {"title": "B"}, events_dir=events_dir)
        first = resolve(self.B, events_dir=events_dir).slug

        record_scrape(self.B, "crossref", "b", "k3", {"title": "B2"}, events_dir=events_dir)

        assert resolve(self.B, events_dir=events_dir).slug == first


class TestWithdrawalIsAPositiveAssertion:
    """eventlog-01: nothing un-withdraws a record without observing it back.

    ``SourceNamespace.withdrawn`` defaulted to ``False`` and was always
    serialised, so every ordinary scrape from every source carried an
    un-withdrawal assertion no adapter had made. ADR-0027 keeps a withdrawn
    record forever; it must not be resurrected by a system that never saw the
    tombstone.
    """

    def test_a_plain_scrape_asserts_nothing_about_withdrawal(self) -> None:
        namespace = SourceNamespace(title="T", url="https://example.org/x")
        assert "withdrawn" not in namespace.model_dump(exclude_none=True)

    def test_an_unrelated_scrape_does_not_resurrect_a_withdrawn_record(
        self, events_dir: Path
    ) -> None:
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="One")
        withdraw(
            KEY,
            source_system="zenodo",
            note="tombstoned upstream",
            events_dir=events_dir,
            observed_at="2026-02-01T00:00:00Z",
        )

        record_scrape(
            KEY,
            "datacite",
            "1234",
            "dc-1",
            SourceNamespace(title="One", url="https://example.org/x").model_dump(exclude_none=True),
            events_dir=events_dir,
            observed_at="2026-03-01T00:00:00Z",
        )

        resolved = resolve(KEY, events_dir=events_dir)
        assert resolved.withdrawn is True
        assert resolved.withdrawn_at == "2026-02-01T00:00:00Z"

    def test_the_system_that_withdrew_it_can_take_it_back(self, events_dir: Path) -> None:
        """An explicit `withdrawn: False` from the same system IS an observation."""
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="One")
        withdraw(
            KEY,
            source_system="zenodo",
            note="tombstoned upstream",
            events_dir=events_dir,
            observed_at="2026-02-01T00:00:00Z",
        )

        record_scrape(
            KEY,
            "zenodo",
            "1234",
            "r2",
            SourceNamespace(
                title="One", url="https://example.org/x", withdrawn=False
            ).model_dump(exclude_none=True),
            events_dir=events_dir,
            observed_at="2026-03-01T00:00:00Z",
        )

        assert resolve(KEY, events_dir=events_dir).withdrawn is False

    def test_a_manual_withdrawal_is_not_cleared_by_any_scrape(
        self, events_dir: Path
    ) -> None:
        """`withdraw()` with no source system is a human's observation.

        No scrape observed what the human observed, so no scrape may reverse it.
        """
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="One")
        withdraw(KEY, note="gone", events_dir=events_dir, observed_at="2026-02-01T00:00:00Z")

        record_scrape(
            KEY,
            "zenodo",
            "1234",
            "r2",
            SourceNamespace(
                title="One", url="https://example.org/x", withdrawn=False
            ).model_dump(exclude_none=True),
            events_dir=events_dir,
            observed_at="2026-03-01T00:00:00Z",
        )

        assert resolve(KEY, events_dir=events_dir).withdrawn is True


class TestChangeDetection:
    """ADR-0026: an unchanged source key writes NO event."""

    def test_first_sighting_has_changed(self, events_dir: Path) -> None:
        assert has_changed(KEY, "zenodo", "rev-1", events_dir) is True

    def test_same_key_has_not_changed(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z", title="T")
        assert has_changed(KEY, "zenodo", "rev-1", events_dir) is False

    def test_different_key_has_changed(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z", title="T")
        assert has_changed(KEY, "zenodo", "rev-2", events_dir) is True

    def test_change_detection_is_per_source_system(self, events_dir: Path) -> None:
        """Four sources on one identity must not mask each other's changes."""
        scrape(events_dir, source_key="rev-1", system="zenodo", at="2026-01-01T00:00:00Z")
        assert has_changed(KEY, "datacite", "rev-1", events_dir) is True
        assert last_source_key(KEY, "zenodo", events_dir) == "rev-1"
        assert last_source_key(KEY, "datacite", events_dir) is None


class TestX02AnnotationSurvives:
    """Local annotation survives a wholesale source replacement."""

    def test_annotation_survives_a_source_key_change(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z",
               title="Lidar campaign", notes="First description")
        annotate(
            KEY,
            {
                "iea_task": ["task-43"],
                "curator_notes": [{"note": "Also relevant to floating wind."}],
            },
            events_dir=events_dir,
            observed_at="2026-01-15T00:00:00Z",
        )
        scrape(events_dir, source_key="rev-2", at="2026-02-01T00:00:00Z",
               title="Lidar campaign (revised)", notes="Second description")

        resolved = resolve(KEY, events_dir=events_dir)
        # source.* replaced wholesale
        assert resolved.source["title"] == "Lidar campaign (revised)"
        assert resolved.source["notes"] == "Second description"
        # local.* untouched
        assert resolved.local["iea_task"] == ["task-43"]
        assert resolved.local["curator_notes"][0]["note"].startswith("Also relevant")
        assert resolved.effective["iea_task"] == ["task-43"]

    def test_source_replacement_drops_a_field_the_source_no_longer_sends(
        self, events_dir: Path
    ) -> None:
        """Wholesale means wholesale: no field-level merge of successive scrapes."""
        scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z",
               title="T", version="1.0")
        scrape(events_dir, source_key="rev-2", at="2026-02-01T00:00:00Z", title="T")
        assert "version" not in resolve(KEY, events_dir=events_dir).source


class TestX03ScalarDisplacement:
    """A source that starts providing a field displaces the local scalar."""

    def test_source_displaces_local_scalar_and_raises_a_notice(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z", title="T")
        annotate(KEY, {"resource_kind": "dataset"}, events_dir=events_dir,
                 observed_at="2026-01-15T00:00:00Z")
        scrape(events_dir, source_key="rev-2", at="2026-02-01T00:00:00Z",
               title="T", resource_kind="software")

        resolved = resolve(KEY, events_dir=events_dir)
        assert resolved.effective["resource_kind"] == "software"      # source wins
        assert resolved.local["resource_kind"] == "dataset"           # retained in the log
        displacements = [n for n in resolved.notices if n["type"] == "displacement"]
        assert len(displacements) == 1
        assert displacements[0]["field"] == "resource_kind"
        assert displacements[0]["displaced_local_value"] == "dataset"
        assert displacements[0]["source_value"] == "software"

    def test_no_notice_when_the_values_agree(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z", title="T")
        annotate(KEY, {"resource_kind": "dataset"}, events_dir=events_dir,
                 observed_at="2026-01-15T00:00:00Z")
        scrape(events_dir, source_key="rev-2", at="2026-02-01T00:00:00Z",
               title="T", resource_kind="dataset")
        assert [n for n in resolve(KEY, events_dir=events_dir).notices
                if n["type"] == "displacement"] == []

    def test_local_fills_a_gap_the_source_leaves(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z", title="T")
        annotate(KEY, {"resource_kind": "dataset"}, events_dir=events_dir,
                 observed_at="2026-01-15T00:00:00Z")
        assert resolve(KEY, events_dir=events_dir).effective["resource_kind"] == "dataset"

    def test_an_explicit_displacement_notice_event_is_carried_through(
        self, events_dir: Path
    ) -> None:
        scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z", title="T")
        raise_notice(KEY, "displacement_notice",
                     {"field": "license_id", "displaced_local_value": "cc-by"},
                     events_dir=events_dir, observed_at="2026-02-01T00:00:00Z")
        notices = resolve(KEY, events_dir=events_dir).notices
        assert notices[0]["type"] == "displacement_notice"
        assert notices[0]["field"] == "license_id"


class TestX04SetUnion:
    """Set-valued enrichments union. A hand-added task is never erased."""

    def test_zenodo_community_does_not_erase_a_hand_attributed_task(
        self, events_dir: Path
    ) -> None:
        scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z", title="T")
        annotate(KEY, {"iea_task": ["task-49"]}, events_dir=events_dir,
                 observed_at="2026-01-15T00:00:00Z")
        scrape(events_dir, source_key="rev-2", at="2026-02-01T00:00:00Z",
               title="T", iea_task=["task-43"])

        resolved = resolve(KEY, events_dir=events_dir)
        assert sorted(resolved.effective["iea_task"]) == ["task-43", "task-49"]
        assert [n for n in resolved.notices if n["type"] == "displacement"] == []

    def test_repeated_annotations_union_rather_than_replace(self, events_dir: Path) -> None:
        annotate(KEY, {"iea_task": ["task-43"]}, events_dir=events_dir,
                 observed_at="2026-01-01T00:00:00Z", allow_new=True)
        annotate(KEY, {"iea_task": ["task-49"]}, events_dir=events_dir,
                 observed_at="2026-01-02T00:00:00Z")
        annotate(KEY, {"iea_task": ["task-43"]}, events_dir=events_dir,
                 observed_at="2026-01-03T00:00:00Z")
        assert resolve(KEY, events_dir=events_dir).local["iea_task"] == ["task-43", "task-49"]

    def test_scalar_annotations_are_latest_wins(self, events_dir: Path) -> None:
        annotate(KEY, {"resource_kind": "dataset"}, events_dir=events_dir,
                 observed_at="2026-01-01T00:00:00Z", allow_new=True)
        annotate(KEY, {"resource_kind": "software"}, events_dir=events_dir,
                 observed_at="2026-01-02T00:00:00Z")
        assert resolve(KEY, events_dir=events_dir).local["resource_kind"] == "software"


class TestAliasDoisAccumulate:
    """#52: a record's version DOIs come from every scrape, not the latest one.

    Zenodo names the latest version each time it is read; the version before it
    is still a version of this record, and a citation of it still finds it.
    """

    def test_every_version_any_scrape_named_is_kept(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z", title="T",
               alias_dois=["10.5281/zenodo.1235"])
        scrape(events_dir, source_key="rev-2", at="2026-02-01T00:00:00Z", title="T",
               alias_dois=["10.5281/ZENODO.1240"])
        scrape(events_dir, source_key="k", system="datacite", at="2026-02-02T00:00:00Z",
               title="T", alias_dois=["10.5281/zenodo.1235", "10.5281/zenodo.1236"])
        scrape(events_dir, source_key="rev-3", at="2026-03-01T00:00:00Z", title="T")

        resolved = resolve(KEY, events_dir=events_dir)
        assert resolved.source["alias_dois"] == [
            "10.5281/zenodo.1235", "10.5281/zenodo.1240", "10.5281/zenodo.1236",
        ]

    def test_a_migrated_alias_unions_with_the_observed_ones(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z", title="T",
               alias_dois=["10.5281/zenodo.1235"])
        annotate(KEY, {"alias_dois": ["10.5281/zenodo.1236", "10.5281/zenodo.1235"]},
                 actor="migration", events_dir=events_dir, observed_at="2026-01-02T00:00:00Z")
        resolved = resolve(KEY, events_dir=events_dir)
        assert resolved.effective["alias_dois"] == ["10.5281/zenodo.1235", "10.5281/zenodo.1236"]

    def test_a_scrape_that_names_no_version_stores_nothing_about_versions(
        self, events_dir: Path
    ) -> None:
        event = scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z", title="T")
        assert "alias_dois" not in event.source
        assert "alias_dois" not in SourceNamespace(title="T").model_dump(exclude_none=True)
        assert "alias_dois" not in resolve(KEY, events_dir=events_dir).source


class TestAnnotatePhantomGuard:
    """annotate() must not silently mint a record for an unharvested identity."""

    def test_annotate_unharvested_identity_is_refused(self, events_dir: Path) -> None:
        import pytest

        with pytest.raises(ValueError, match="no harvested record"):
            annotate(KEY, {"iea_task": ["task-43"]}, events_dir=events_dir,
                     observed_at="2026-01-01T00:00:00Z")
        assert list(events_dir.glob("*.jsonl")) == []

    def test_allow_new_creates_a_deliberate_local_only_record(self, events_dir: Path) -> None:
        annotate(KEY, {"iea_task": ["task-43"]}, events_dir=events_dir,
                 observed_at="2026-01-01T00:00:00Z", allow_new=True)
        assert resolve(KEY, events_dir=events_dir).local["iea_task"] == ["task-43"]

    def test_annotate_is_allowed_once_a_scrape_exists(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z", title="T")
        annotate(KEY, {"iea_task": ["task-49"]}, events_dir=events_dir,
                 observed_at="2026-01-15T00:00:00Z")
        assert resolve(KEY, events_dir=events_dir).local["iea_task"] == ["task-49"]


class TestX01FourWayMerge:
    """One artifact seen by four sources is one record with four source URLs."""

    def test_four_sources_compose_by_precedence_and_union_source_urls(
        self, events_dir: Path
    ) -> None:
        for system, key, url, title in [
            ("ieawind", "hash-a", "https://iea-wind.org/task43/", "Cited on the task page"),
            ("github", "sha-b", "https://github.com/IEA-Task-43/x", "x"),
            ("zenodo", "rev-c", "https://zenodo.org/records/1234", "Zenodo title"),
            ("datacite", "2026-01-01", "https://doi.org/10.5281/zenodo.1234", "DataCite title"),
        ]:
            record_scrape(KEY, system, "1234", key,
                          {"title": title, "url": url, "source_urls": [url]},
                          events_dir=events_dir, observed_at="2026-01-01T00:00:00Z")

        resolved = resolve(KEY, events_dir=events_dir)
        assert resolved.source_systems == ["datacite", "github", "ieawind", "zenodo"]
        assert len(resolved.effective["source_urls"]) == 4
        # DataCite has the lowest precedence number, so it states the title.
        assert resolved.effective["title"] == "DataCite title"

    def test_one_source_changing_does_not_wipe_the_others(self, events_dir: Path) -> None:
        record_scrape(KEY, "github", "1234", "sha-a",
                      {"source_urls": ["https://github.com/a/b"]}, events_dir=events_dir,
                      observed_at="2026-01-01T00:00:00Z")
        record_scrape(KEY, "zenodo", "1234", "rev-1",
                      {"source_urls": ["https://zenodo.org/records/1"]}, events_dir=events_dir,
                      observed_at="2026-01-02T00:00:00Z")
        record_scrape(KEY, "zenodo", "1234", "rev-2",
                      {"source_urls": ["https://zenodo.org/records/1"]}, events_dir=events_dir,
                      observed_at="2026-02-01T00:00:00Z")
        urls = resolve(KEY, events_dir=events_dir).effective["source_urls"]
        assert "https://github.com/a/b" in urls


class TestWithdrawal:
    """ADR-0027 / fixture zen-12: kept, never deleted."""

    def test_withdrawn_record_is_retained_with_its_metadata(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z",
               title="A tombstoned dataset")
        withdraw(KEY, "zenodo", note="404 at source", events_dir=events_dir,
                 observed_at="2026-03-01T00:00:00Z")
        resolved = resolve(KEY, events_dir=events_dir)
        assert resolved.withdrawn is True
        assert resolved.withdrawn_at == "2026-03-01T00:00:00Z"
        assert resolved.effective["title"] == "A tombstoned dataset"
        assert event_path(KEY, events_dir).exists()

    def test_a_withdrawn_record_still_materialises(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z", title="Gone")
        withdraw(KEY, "zenodo", events_dir=events_dir, observed_at="2026-03-01T00:00:00Z")
        package = replay(KEY, events_dir=events_dir)
        extras = {extra["key"]: extra["value"] for extra in package["extras"]}
        assert extras["lifecycle_state"] == "withdrawn"
        assert extras["withdrawn"] == "true"
        assert package["state"] == "active", "CKAN 'deleted' would hide and permit purging"

    def test_annotations_on_a_withdrawn_record_still_apply(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="rev-1", at="2026-01-01T00:00:00Z", title="Gone")
        withdraw(KEY, "zenodo", events_dir=events_dir, observed_at="2026-03-01T00:00:00Z")
        annotate(KEY, {"curator_notes": [{"note": "Superseded by 10.5281/zenodo.9"}]},
                 events_dir=events_dir, observed_at="2026-03-02T00:00:00Z")
        resolved = resolve(KEY, events_dir=events_dir)
        assert resolved.withdrawn and resolved.local["curator_notes"]


class TestProvenance:
    def test_provenance_is_carried_and_replaced_per_source(self, events_dir: Path) -> None:
        record_scrape(
            KEY, "ieawind", "1234", "hash-1", {"resource_kind": "dataset"},
            provenance={"resource_kind": FieldProvenance(
                extraction_method="llm", model="openai/gpt-4o-mini",
                prompt_version="v1", confidence=0.72)},
            events_dir=events_dir, observed_at="2026-01-01T00:00:00Z",
        )
        resolved = resolve(KEY, events_dir=events_dir)
        assert resolved.provenance["resource_kind"].extraction_method == "llm"
        assert resolved.provenance["resource_kind"].source_system == "ieawind"

    def test_llm_provenance_must_declare_model_and_prompt_version(self) -> None:
        with pytest.raises(ValueError):
            FieldProvenance(extraction_method="llm")
        FieldProvenance(extraction_method="api")  # no extra requirements


#: Three systems, best ranked first, each recording a method no other records,
#: so an entry says by itself which system's it is.
PRECEDENCE = {"datacite": 10, "zenodo": 30, "ieawind": 90}
METHOD = {
    "datacite": FieldProvenance(extraction_method="api"),
    "zenodo": FieldProvenance(extraction_method="pattern"),
    "ieawind": FieldProvenance(
        extraction_method="llm", model="claude-haiku-5-5", prompt_version="v3", confidence=0.6
    ),
}
#: Every field the source namespace has, composed. A field added to the model
#: is covered without touching this test.
FIELDS = sorted(SourceNamespace.model_fields)
SCALARS = [f for f in FIELDS if f not in SET_VALUED_FIELDS and f != "extra"]
UNIONS = [f for f in FIELDS if f in SET_VALUED_FIELDS or f == "extra"]


def value_for(field: str, system: str) -> object:
    """A value for ``field`` that only ``system`` states."""
    if field == "withdrawn":
        return system == "zenodo"  # bools are values, False included
    if field == "authors":
        return [{"name": f"{system}, A."}]
    if field in ("resources", "related_identifiers", "links"):
        return [{"url": f"https://example.org/{system}", "identifier": f"10.5072/{system}"}]
    if field == "url":
        return f"https://example.org/{system}/landing"
    if field == "source_urls":
        return [f"https://example.org/{system}"]
    if field == "iea_task":
        return [f"task-{PRECEDENCE[system]}"]
    if field == "extra":
        return {f"{system}_key": system}
    if field == "alias_dois":
        return [f"10.5072/{system}-version"]  # the field keeps only DOIs (#52)
    if field in UNIONS:
        return [f"{system}-{field}"]
    return f"{system}-{field}"


#: Who states what. DataCite states half the fields, Zenodo some of the rest,
#: and iea-wind.org all of them, so each scalar has a different winner and
#: every union a different set of contributors. DataCite always states the
#: title, so it describes the record whatever fields the namespace gains.
STATES = {
    "datacite": set(FIELDS[0::2]) | {"title"},
    "zenodo": set(FIELDS[0::3]) | set(FIELDS[1::4]),
    "ieawind": set(FIELDS),
}


def scrape_all(events_dir: Path, order: tuple[str, ...]) -> None:
    for minute, system in enumerate(order):
        record_scrape(
            KEY, system, f"{system}-id", f"{system}-key",
            {field: value_for(field, system) for field in STATES[system]},
            provenance={field: METHOD[system] for field in STATES[system]},
            events_dir=events_dir, observed_at=f"2026-01-01T00:0{minute}:00Z",
        )


class TestProvenanceFollowsTheValue:
    """#54: each field's provenance comes from the system whose value it shows.

    ``resolve()`` composed the values by ``sources.yaml`` precedence but kept
    each field's provenance from the last system to scrape, so the record behind
    10.5281/zenodo.13225353 showed DataCite's title and said iea-wind.org had
    supplied it. Unless a test says otherwise, iea-wind.org, the lowest ranked,
    scrapes last.
    """

    def test_every_composed_field_names_the_system_whose_value_it_shows(
        self, events_dir: Path
    ) -> None:
        scrape_all(events_dir, ("datacite", "zenodo", "ieawind"))
        resolved = resolve(KEY, events_dir=events_dir, precedence=PRECEDENCE)
        ranked = ["datacite", "zenodo", "ieawind"]

        licence = ("license_id", "license_raw")
        for field in SCALARS:
            if field in licence:
                # One statement, from the best-placed system that states either.
                [winner] = [s for s in ranked if STATES[s] & set(licence)][:1]
                if field not in STATES[winner]:
                    assert field not in resolved.effective and field not in resolved.provenance, field
                    continue
            else:
                [winner] = [s for s in ranked if field in STATES[s]][:1]
            assert resolved.effective[field] == value_for(field, winner), field
            assert resolved.provenance[field] == METHOD[winner].model_copy(
                update={"source_system": winner}
            ), field

        for field in UNIONS:
            contributors = [s for s in ranked if field in STATES[s]]
            entry = resolved.provenance[field]
            assert entry.source_systems == contributors, field
            assert entry.source_system is None, f"{field}: a union has no one source"
            # iea-wind.org states every field, and its entries are the model's.
            assert entry.extraction_method == "llm", field
            assert entry.model == "claude-haiku-5-5" and entry.confidence == 0.6

        assert set(resolved.provenance) >= set(FIELDS) - {"license_id", "license_raw"}

    @pytest.mark.parametrize(
        "order",
        [
            ("datacite", "zenodo", "ieawind"),
            ("ieawind", "zenodo", "datacite"),
            ("zenodo", "ieawind", "datacite"),
            ("ieawind", "datacite", "zenodo"),
        ],
    )
    def test_the_order_systems_scrape_in_changes_nothing(
        self, events_dir: Path, order: tuple[str, ...]
    ) -> None:
        scrape_all(events_dir, order)
        resolved = resolve(KEY, events_dir=events_dir, precedence=PRECEDENCE)

        reference = Path(str(events_dir) + "-reference")
        reference.mkdir()
        scrape_all(reference, ("datacite", "zenodo", "ieawind"))
        expected = resolve(KEY, events_dir=reference, precedence=PRECEDENCE)

        assert resolved.provenance == expected.provenance
        assert resolved.effective == expected.effective
        assert (resolved.source_system, resolved.source_id, resolved.source_key) == (
            "datacite", "datacite-id", "datacite-key"
        )

    def test_a_winner_that_recorded_nothing_stated_its_value(
        self, events_dir: Path
    ) -> None:
        """Zenodo's publication date beats iea-wind.org's; only iea-wind.org said how.

        Twenty records Zenodo and iea-wind.org both describe were in this state
        on 15 December 2026. iea-wind.org's entry describes iea-wind.org's
        date, which the record does not show; Zenodo stated the date it shows,
        so the origin is Zenodo's API (#60).
        """
        record_scrape(KEY, "zenodo", "1234", "r1", {"title": "T", "published_date": "2024-08-06"},
                      provenance={"title": FieldProvenance(extraction_method="api")},
                      events_dir=events_dir, observed_at="2026-01-01T00:00:00Z")
        record_scrape(KEY, "ieawind", KEY, "h1", {"title": "Page", "published_date": "2024"},
                      provenance={"title": FieldProvenance(extraction_method="api"),
                                  "published_date": FieldProvenance(extraction_method="api")},
                      events_dir=events_dir, observed_at="2026-02-01T00:00:00Z")

        resolved = resolve(KEY, events_dir=events_dir, precedence=PRECEDENCE)
        assert resolved.effective["published_date"] == "2024-08-06"
        assert resolved.provenance["published_date"] == FieldProvenance(
            extraction_method="api", source_system="zenodo"
        )
        assert resolved.provenance["title"].source_system == "zenodo"

    def test_a_field_no_system_states_has_no_provenance(self, events_dir: Path) -> None:
        record_scrape(KEY, "zenodo", "1234", "r1", {"title": "T", "notes": ""},
                      provenance={"title": FieldProvenance(extraction_method="api"),
                                  "notes": FieldProvenance(extraction_method="api")},
                      events_dir=events_dir, observed_at="2026-01-01T00:00:00Z")
        assert "notes" not in resolve(KEY, events_dir=events_dir).provenance

    def test_a_displaced_local_value_lends_the_field_no_provenance(
        self, events_dir: Path
    ) -> None:
        """The curator's kind is not shown once a source states one, so neither is its entry."""
        record_scrape(KEY, "zenodo", "1234", "r1", {"title": "T"},
                      events_dir=events_dir, observed_at="2026-01-01T00:00:00Z")
        annotate(KEY, {"resource_kind": "model"},
                 provenance={"resource_kind": FieldProvenance(extraction_method="curator")},
                 events_dir=events_dir, observed_at="2026-01-02T00:00:00Z")
        assert resolve(KEY, events_dir=events_dir).provenance["resource_kind"].extraction_method == "curator"

        record_scrape(KEY, "zenodo", "1234", "r2", {"title": "T", "resource_kind": "software"},
                      events_dir=events_dir, observed_at="2026-01-03T00:00:00Z")
        resolved = resolve(KEY, events_dir=events_dir)
        assert resolved.effective["resource_kind"] == "software"
        assert resolved.provenance["resource_kind"] == FieldProvenance(
            extraction_method="api", source_system="zenodo"
        )

    def test_a_union_names_every_contributor_and_its_weakest_method(
        self, events_dir: Path
    ) -> None:
        """One Task a model inferred keeps the machine-inferred badge (ADR-0028)."""
        record_scrape(KEY, "zenodo", "1234", "r1", {"title": "T", "iea_task": ["task-43"]},
                      provenance={"iea_task": FieldProvenance(extraction_method="pattern")},
                      events_dir=events_dir, observed_at="2026-01-01T00:00:00Z")
        record_scrape(KEY, "ieawind", KEY, "h1", {"title": "T", "iea_task": ["task-49"]},
                      provenance={"iea_task": METHOD["ieawind"]},
                      events_dir=events_dir, observed_at="2026-01-02T00:00:00Z")
        record_scrape(KEY, "datacite", KEY, "d1", {"title": "T", "iea_task": []},
                      provenance={"iea_task": FieldProvenance(extraction_method="api")},
                      events_dir=events_dir, observed_at="2026-01-03T00:00:00Z")

        entry = resolve(KEY, events_dir=events_dir, precedence=PRECEDENCE).provenance["iea_task"]
        assert entry.source_systems == ["zenodo", "ieawind"], "DataCite stated no Task"
        assert entry.extraction_method == "llm" and entry.model == "claude-haiku-5-5"

    @pytest.mark.parametrize("datacite_first", [True, False])
    def test_version_dois_from_every_scrape_compose_like_any_other_union(
        self, events_dir: Path, datacite_first: bool
    ) -> None:
        """#52 keeps every version DOI any scrape named; #54 names who named them.

        DataCite listed a version once, then the concept alone; Zenodo named
        its latest version twice, a newer one each time. The record keeps all
        three, the same whichever system scraped first, and the field names
        DataCite, although DataCite's latest scrape named none of them.
        """
        datacite = [("d1", ["10.5072/zenodo.2"]), ("d2", None)]
        zenodo = [("z1", ["10.5072/zenodo.3"]), ("z2", ["10.5072/zenodo.4"])]
        scrapes = [("datacite", *s) for s in datacite] + [("zenodo", *s) for s in zenodo]
        if not datacite_first:
            scrapes = scrapes[2:] + scrapes[:2]

        def write(directory: Path, ordered: list) -> None:
            for minute, (system, key, aliases) in enumerate(ordered):
                record_scrape(
                    KEY, system, f"{system}-id", key,
                    {"title": system, **({"alias_dois": aliases} if aliases else {})},
                    provenance={"alias_dois": METHOD[system]} if aliases else {},
                    events_dir=directory, observed_at=f"2026-01-01T00:0{minute}:00Z",
                )

        write(events_dir, scrapes)
        resolved = resolve(KEY, events_dir=events_dir, precedence=PRECEDENCE)
        reference = Path(str(events_dir) + "-reference")
        reference.mkdir()
        write(reference, [("datacite", *s) for s in datacite] + [("zenodo", *s) for s in zenodo])
        expected = resolve(KEY, events_dir=reference, precedence=PRECEDENCE)

        assert set(resolved.effective["alias_dois"]) == {
            "10.5072/zenodo.2", "10.5072/zenodo.3", "10.5072/zenodo.4"
        }
        assert resolved.effective["alias_dois"] == expected.effective["alias_dois"]
        entry = resolved.provenance["alias_dois"]
        assert entry.source_systems == ["datacite", "zenodo"]
        # Only Zenodo's latest scrape recorded an entry, so the method is its.
        assert entry.extraction_method == METHOD["zenodo"].extraction_method

    def test_the_record_is_described_by_the_system_whose_title_it_shows(
        self, events_dir: Path
    ) -> None:
        record_scrape(KEY, "ieawind", KEY, "page-1", {"title": "From the page"},
                      events_dir=events_dir, observed_at="2026-01-01T00:00:00Z")
        record_scrape(KEY, "datacite", "dc-id", "2024-08-26", {"title": "From DataCite"},
                      events_dir=events_dir, observed_at="2026-01-02T00:00:00Z")
        record_scrape(KEY, "ieawind", KEY, "page-2", {"title": "From the page"},
                      events_dir=events_dir, observed_at="2026-01-03T00:00:00Z")

        resolved = resolve(KEY, events_dir=events_dir, precedence=PRECEDENCE)
        assert (resolved.source_system, resolved.source_id, resolved.source_key) == (
            "datacite", "dc-id", "2024-08-26"
        )
        extras = {e["key"]: e["value"] for e in replay(KEY, events_dir=events_dir,
                                                       precedence=PRECEDENCE)["extras"]}
        assert (extras["source_system"], extras["source_id"], extras["source_key"]) == (
            "datacite", "dc-id", "2024-08-26"
        )

    def test_every_extraction_method_has_a_place_in_the_weakest_first_order(self) -> None:
        """A method added to the model without a strength would crash every union."""
        from typing import get_args

        from harvest.events import METHOD_STRENGTH
        from harvest.models import ExtractionMethod

        assert sorted(METHOD_STRENGTH) == sorted(get_args(ExtractionMethod))

    def test_with_no_title_anywhere_the_best_ranked_system_describes_it(
        self, events_dir: Path
    ) -> None:
        record_scrape(KEY, "ieawind", KEY, "page-1", {"doi": KEY},
                      events_dir=events_dir, observed_at="2026-01-02T00:00:00Z")
        record_scrape(KEY, "zenodo", "1234", "r1", {"doi": KEY},
                      events_dir=events_dir, observed_at="2026-01-01T00:00:00Z")
        assert resolve(KEY, events_dir=events_dir, precedence=PRECEDENCE).source_system == "zenodo"


class TestReplayIsPure:
    def test_resolve_accepts_events_without_touching_disk(self) -> None:
        events = [
            Event(observed_at="2026-01-01T00:00:00Z", event_type="scraped", identity_key=KEY,
                  source_system="zenodo", source_id="1", source_key="rev-1",
                  source={"title": "In memory"}),
            Event(observed_at="2026-01-02T00:00:00Z", event_type="annotated", identity_key=KEY,
                  local={"iea_task": ["task-43"]}),
        ]
        resolved = resolve(KEY, events=events, precedence={"zenodo": 30})
        assert resolved.effective["title"] == "In memory"
        assert resolved.effective["iea_task"] == ["task-43"]
        assert resolved.event_count == 2

    def test_no_events_yields_an_empty_resolution(self, events_dir: Path) -> None:
        resolved = resolve("10.5281/zenodo.nothing", events_dir=events_dir)
        assert resolved.event_count == 0 and resolved.effective == {}


class TestOneSpellingPerSourceSystem:
    """eventlog-08: `Zenodo` and `zenodo` are one system, not two.

    ``source_system`` keys the per-system block in :func:`resolve` and lands
    verbatim in ``extras.source_systems``, so two spellings composed as two
    systems — a duplicate source badge on the record page and a split source
    facet. ``identity_key()`` already lowercased it when building a key; the
    write path did not, and that asymmetry was the bug.
    """

    def test_two_spellings_compose_as_one_system(self, events_dir: Path) -> None:
        record_scrape(KEY, "zenodo", "1234", "r1", {"title": "One"},
                      events_dir=events_dir, observed_at="2026-01-01T00:00:00Z")
        record_scrape(KEY, "Zenodo", "1234", "r2", {"title": "Two"},
                      events_dir=events_dir, observed_at="2026-02-01T00:00:00Z")

        assert resolve(KEY, events_dir=events_dir).source_systems == ["zenodo"]

    def test_change_detection_is_not_split_by_the_spelling(self, events_dir: Path) -> None:
        record_scrape(KEY, "zenodo", "1234", "rev-1", {"title": "One"},
                      events_dir=events_dir, observed_at="2026-01-01T00:00:00Z")
        assert has_changed(KEY, "ZENODO", "rev-1", events_dir) is False


class TestSeenMeansSeenUpstream:
    """`last_seen` is a claim about the source, so only the source may move it.

    An annotation, a displacement notice or a merge proposal is the catalogue
    talking to itself. Letting one advance ``last_seen`` puts a freshness date
    on the record page that nobody upstream vouched for — the reconciler noting
    a probable duplicate would read as "we checked upstream today".
    """

    def test_a_scrape_moves_it(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="One")
        scrape(events_dir, source_key="r2", at="2026-02-01T00:00:00Z", title="Two")
        assert resolve(KEY, events_dir=events_dir).last_seen == "2026-02-01T00:00:00Z"

    def test_an_annotation_does_not(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="One")
        annotate(KEY, {"iea_task": ["task-43"]}, events_dir=events_dir,
                 observed_at="2026-06-01T00:00:00Z")
        assert resolve(KEY, events_dir=events_dir).last_seen == "2026-01-01T00:00:00Z"

    def test_a_reconciler_notice_does_not(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="One")
        raise_notice(KEY, "merge_proposal", {"other": "osti|1", "action": "review"},
                     events_dir=events_dir, observed_at="2026-06-01T00:00:00Z")
        assert resolve(KEY, events_dir=events_dir).last_seen == "2026-01-01T00:00:00Z"

    def test_a_withdrawal_does(self, events_dir: Path) -> None:
        """A tombstone IS an observation of the artifact — of its absence."""
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="One")
        withdraw(KEY, source_system="zenodo", events_dir=events_dir,
                 observed_at="2026-06-01T00:00:00Z")
        assert resolve(KEY, events_dir=events_dir).last_seen == "2026-06-01T00:00:00Z"

    def test_the_proposal_still_reaches_the_record(self, events_dir: Path) -> None:
        """compliance-10: not moving `last_seen` must not mean it is invisible."""
        scrape(events_dir, source_key="r1", at="2026-01-01T00:00:00Z", title="One")
        raise_notice(KEY, "merge_proposal", {"other": "osti|1", "action": "review"},
                     events_dir=events_dir, observed_at="2026-06-01T00:00:00Z")

        notices = resolve(KEY, events_dir=events_dir).notices
        assert [n["type"] for n in notices] == ["merge_proposal"]


class TestALicenceIsComposedAsAPair:
    """A system that states no licence never hides another system's licence.

    doi-10-11578-dc-20260708-1: DataCite, ranked above OSTI, stated
    ``license_id: notspecified`` with no ``license_raw``; OSTI stated
    ``bsd-3-clause`` and its raw text. The record showed "notspecified" with
    OSTI's raw text beside it, and the site said "License not specified" for
    BSD-licensed software. ``license_id`` and ``license_raw`` come from one system.
    """

    PRECEDENCE = {"datacite": 10, "osti": 30, "ieawind": 90}

    def test_a_licence_stated_lower_down_shows_through_an_unstated_one(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="o1", system="osti", at="2026-01-01T00:00:00Z",
               license_id="bsd-3-clause", license_raw="BSD 3-clause License")
        scrape(events_dir, source_key="d1", system="datacite", at="2026-01-02T00:00:00Z",
               license_id="notspecified", title="FAD-Toolset")
        resolved = resolve(KEY, events_dir=events_dir, precedence=self.PRECEDENCE)
        assert resolved.effective["license_id"] == "bsd-3-clause"
        assert resolved.effective["license_raw"] == "BSD 3-clause License"
        assert resolved.provenance["license_id"].source_system == "osti"
        assert resolved.provenance["license_raw"].source_system == "osti"

    def test_the_best_placed_stated_licence_brings_its_own_raw_text(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="o1", system="osti", at="2026-01-01T00:00:00Z",
               license_id="bsd-3-clause", license_raw="BSD 3-clause License")
        scrape(events_dir, source_key="d1", system="datacite", at="2026-01-02T00:00:00Z",
               license_id="cc-by")
        resolved = resolve(KEY, events_dir=events_dir, precedence=self.PRECEDENCE)
        assert resolved.effective["license_id"] == "cc-by"
        assert not resolved.effective.get("license_raw"), "OSTI's text describes a licence not shown"
        assert "license_raw" not in resolved.provenance

    def test_an_unrecognised_licence_is_a_stated_one(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="o1", system="osti", at="2026-01-01T00:00:00Z",
               license_id="bsd-3-clause", license_raw="BSD 3-clause License")
        scrape(events_dir, source_key="d1", system="datacite", at="2026-01-02T00:00:00Z",
               license_id="notspecified", license_raw="Free for academic use")
        resolved = resolve(KEY, events_dir=events_dir, precedence=self.PRECEDENCE)
        assert (resolved.effective["license_id"], resolved.effective["license_raw"]) == (
            "notspecified", "Free for academic use"
        )

    def test_nobody_stating_one_is_notspecified(self, events_dir: Path) -> None:
        scrape(events_dir, source_key="d1", system="datacite", at="2026-01-02T00:00:00Z",
               license_id="notspecified")
        resolved = resolve(KEY, events_dir=events_dir, precedence=self.PRECEDENCE)
        assert resolved.effective["license_id"] == "notspecified"
