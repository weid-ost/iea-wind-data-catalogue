"""The state files the harvest writes are the shape the site reads.

``data/state/last-run.json`` and ``data/state/link-check.json`` cross from
Python to TypeScript, and nothing in either language checks the other. The
models in :mod:`harvest.report_schema` are the interface: the harvest's output
must validate against them (the committed files, and a report composed here
from every stage), :meth:`RunReport.as_dict` must write exactly their fields,
and every field ``site/src/lib/state.ts`` declares must be one of them, of a
compatible type.
"""

from __future__ import annotations

import json
import re
import typing
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, TypeAdapter

from harvest import config
from harvest.report_schema import (
    LEGACY_FIELDS,
    DeadLink,
    LastRun,
    LinkCheck,
    SourceReport,
)
from harvest.runreport import RunReport

ROOT = config.repo_root()
STATE_TS = ROOT / "site" / "src" / "lib" / "state.ts"
UI_FIXTURES = ROOT / "data" / "fixtures" / "rendering" / "ui"


# ---------------------------------------------------------------------------
# What the harvest writes
# ---------------------------------------------------------------------------


class TestTheCommittedStateFiles:
    def test_last_run_is_the_shape(self) -> None:
        LastRun.model_validate_json((config.state_dir() / "last-run.json").read_text(encoding="utf-8"))

    def test_link_check_is_the_shape(self) -> None:
        path = config.state_dir() / "link-check.json"
        if not path.exists():
            pytest.skip("no link check has been committed")
        LinkCheck.model_validate_json(path.read_text(encoding="utf-8"))


def _composed(tmp_path: Path) -> dict[str, Any]:
    """A run report as :func:`harvest.runreport.compose` builds one from the
    stages' reports, with every part the record stage then adds."""
    from harvest.describe import TurnReport
    from harvest.pipeline import WorkDir
    from harvest.runreport import compose
    from harvest.stages import FetchOutcome
    from harvest.tasktables import reconcile

    (tmp_path / "data" / "state").mkdir(parents=True)
    work = WorkDir(tmp_path / "work")
    work.write_report("fetch", {
        "max_records": 50,
        "sources": {
            "zenodo": FetchOutcome("zenodo", seen=12, fetched=3, unchanged=9, stopped="max_records",
                                   carried={"pending": 2, "recorded": 1, "superseded": 0,
                                            "stale": 0, "corrupt": 0}).as_dict(),
            "wdh": FetchOutcome("wdh", reachable=False, errors=["listing needs a token"]).as_dict(),
            "ieawind": FetchOutcome("ieawind", seen=4, unread=["a Task page failed"]).as_dict(),
        },
        "notices": [{"type": "source_read_in_part", "source": "ieawind", "detail": "x"}],
        "hosts": {"zenodo.org": {"requests": 3, "refused": 1, "retried": 1, "gave_up": 0,
                                 "skipped": 2, "min_request_interval_seconds": 1.0}},
    })
    work.write_report("describe", {
        "authorities": {"datacite": TurnReport(asked=4, described=3, not_found=1).as_dict()},
        "notices": [], "hosts": {},
    })
    work.write_report("infer", {
        "sources": {"zenodo": {"deferred": [{"source_id": "1", "reason": "awaiting a description"}]},
                    "datacite": {}},
        "notices": [], "dropped_dois": [{"doi": "10.5281/zenodo.9", "reason": "did-not-resolve",
                                         "context": "zenodo:1"}],
        "cache_hits": 3, "cache_misses": 1,
    })
    report = compose(work, {}, previous={"last_read": {"wdh": "2026-11-01T00:00:00Z"}},
                     root=tmp_path)
    report.records_total, report.records_written = 2, 1
    report.unmapped_licenses = [{"identity_key": "10.1/x", "name": "doi-10-1-x",
                                 "license_raw": "ask the author"}]
    report.inclusion = {"direct": 1, "none": 1}
    record = {"name": "doi-10-1-x", "title": "A dataset", "extras": [
        {"key": "identity_key", "value": "10.1/x"}, {"key": "inclusion_basis", "value": "direct"}]}
    report.add_task_tables(reconcile(
        [{"url": "https://iea-wind.org/task43/t43-publications/", "iea_task": ["task-43"],
          "rows": [{"title": "A dataset", "doi": "10.1/x"}, {"title": "Gone", "doi": "10.1/gone"},
                   {"title": "A webinar"}, {"title": "A dataset, second edition", "doi": "10.1/v2"}]}],
        [record],
    ))
    return report.as_dict()


class TestAFreshlyComposedReport:
    def test_it_is_the_shape(self, tmp_path: Path) -> None:
        payload = _composed(tmp_path)
        LastRun.model_validate(payload)
        # The parts that were exercised, so the validation above is not vacuous.
        assert {"zenodo", "wdh", "ieawind", "datacite"} <= set(payload["sources"])
        assert payload["sources"]["zenodo"]["deferred_reasons"]
        assert payload["sources"]["datacite"]["describe"]["asked"] == 4
        assert payload["task_tables"][0]["missing"] and payload["task_tables"][0]["unmatched"]
        assert payload["max_records"] == 50

    def test_a_bare_report_is_the_shape(self) -> None:
        LastRun.model_validate(RunReport().as_dict())

    def test_the_model_names_exactly_what_the_report_writes(self) -> None:
        """A field added to ``as_dict`` must be added to the model, where the
        site-interface test below then asks whether ``state.ts`` knows it."""
        written = set(RunReport().as_dict())
        assert written == set(LastRun.model_fields) - LEGACY_FIELDS

    def test_a_field_the_model_does_not_name_is_refused(self) -> None:
        payload = RunReport().as_dict()
        with pytest.raises(ValueError):
            LastRun.model_validate({**payload, "surprise": 1})
        with pytest.raises(ValueError):
            LastRun.model_validate({**payload, "sources": {"zenodo": {"surprise": 1}}})

    def test_a_time_that_is_not_utc_is_refused(self) -> None:
        with pytest.raises(ValueError):
            LastRun.model_validate({**RunReport().as_dict(), "finished_at": "16/12/2026"})

    def test_a_link_check_is_the_shape(self) -> None:
        from harvest.linkcheck import LinkCheckReport, LinkStatus

        report = LinkCheckReport(started_at="2026-12-16T00:00:00Z")
        for status in (
            LinkStatus("https://example.org/a", status_code=404, checked_at="2026-12-16T00:00:01Z"),
            LinkStatus("https://example.org/b", error="timed out", checked_at="2026-12-16T00:00:02Z"),
            LinkStatus("https://example.org/c", status_code=200, ok=True),
        ):
            report.checked[status.url] = status
        report.records["doi-10-1-x"] = sorted(report.checked)
        payload = LinkCheck.model_validate(report.as_dict())
        assert [link.status_code for link in payload.dead] == [404, None]
        assert payload.dead_by_record == {"doi-10-1-x": ["https://example.org/a",
                                                         "https://example.org/b"]}


# ---------------------------------------------------------------------------
# What the site reads
# ---------------------------------------------------------------------------


def _interface(source: str, name: str) -> str:
    match = re.search(rf"export interface {name} \{{\n(.*?)\n\}}", source, re.DOTALL)
    assert match, f"state.ts no longer declares interface {name}"
    return match.group(1)


def _members(body: str) -> dict[str, str]:
    """``{field: type}`` for one TypeScript object type's body."""
    body = re.sub(r"/\*.*?\*/", "", body, flags=re.DOTALL)
    body = re.sub(r"//[^\n]*", "", body)
    members, depth, current = [], 0, ""
    for char in body:
        depth += char in "{<("
        depth -= char in "}>)"
        if char in ";\n" and depth == 0:
            members.append(current)
            current = ""
        else:
            current += char
    members.append(current)
    fields = {}
    for member in (m.strip() for m in members):
        if not member or member.startswith("["):
            continue  # an index signature: the site tolerates fields it does not name
        name, _, kind = member.partition(":")
        fields[name.strip().rstrip("?")] = kind.strip()
    return fields


#: Type aliases ``state.ts`` declares for strings.
_TS_STRINGS = {"ReadState"}


def _ts_kind(kind: str) -> Any:
    kind = " ".join(part for part in kind.split("|") if part.strip() not in ("null", "undefined"))
    kind = kind.strip()
    if kind.endswith("[]"):
        return ("list", _ts_kind(kind[:-2]))
    if kind.startswith("Record<string,"):
        return ("dict", _ts_kind(kind[len("Record<string,"):-1]))
    if kind.startswith("{"):
        return "object"
    return {"string": "str", "number": "num", "boolean": "bool", "unknown": "any"}.get(
        kind, "str" if kind in _TS_STRINGS else "object"
    )


def _model_of(annotation: Any) -> type[BaseModel] | None:
    """The model an annotation holds, through ``| None`` and ``list[...]``."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    for argument in typing.get_args(annotation):
        found = _model_of(argument)
        if found:
            return found
    return None


def _py_kind(annotation: Any) -> Any:
    origin, arguments = typing.get_origin(annotation), typing.get_args(annotation)
    if origin in (typing.Union, getattr(__import__("types"), "UnionType")):
        rest = [a for a in arguments if a is not type(None)]
        return _py_kind(rest[0]) if len(rest) == 1 else "any"
    if origin is typing.Literal:
        return {str: "str", int: "num", bool: "bool"}[type(arguments[0])]
    if origin is list:
        return ("list", _py_kind(arguments[0]))
    if origin is dict:
        return ("dict", _py_kind(arguments[1]))
    if annotation is typing.Any:
        return "any"
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return "object"
    return {str: "str", int: "num", float: "num", bool: "bool"}[annotation]


def _compatible(ts: Any, py: Any) -> bool:
    if ts == py or "any" in (ts, py):
        return True
    loose = {("dict", "any"), "object"}
    if ts in loose and py in loose:
        return True  # `Record<string, unknown>` is how TypeScript says "an object"
    if isinstance(ts, tuple) and isinstance(py, tuple) and ts[0] == py[0]:
        return _compatible(ts[1], py[1])
    return False


#: Where the site's interface and the harvest's output disagree today. Each is
#: a strict xfail: fixing the drift makes the test pass, which fails the run
#: until the entry is removed here.
KNOWN_DRIFT = {
    ("LastRun", "dropped_dois"): "state.ts declares string[]; the harvest writes "
                                 "{doi, reason, context} objects (nothing in the site reads it yet)",
    ("DeadLink", "reason"): "state.ts and LinkRotNote.astro read `reason`; harvest.linkcheck "
                            "writes `error`, so a dead link with no status always reads 'no response'",
}

_INTERFACES = {"LastRun": LastRun, "SourceReport": SourceReport, "LinkCheck": LinkCheck,
               "DeadLink": DeadLink}


def _site_fields() -> list[Any]:
    if not STATE_TS.exists():
        return []
    source = STATE_TS.read_text(encoding="utf-8")
    params = []
    for interface, model in _INTERFACES.items():
        for name, kind in _members(_interface(source, interface)).items():
            marks = ([pytest.mark.xfail(strict=True, reason=KNOWN_DRIFT[(interface, name)])]
                     if (interface, name) in KNOWN_DRIFT else [])
            params.append(pytest.param(interface, model, name, kind, id=f"{interface}.{name}",
                                       marks=marks))
    return params


@pytest.mark.skipif(not STATE_TS.exists(), reason="site/ is not in this checkout")
class TestTheSiteReadsWhatTheHarvestWrites:
    @pytest.mark.parametrize(("interface", "model", "name", "kind"), _site_fields())
    def test_every_field_the_site_declares_is_written_with_its_type(
        self, interface: str, model: type[BaseModel], name: str, kind: str
    ) -> None:
        assert name in model.model_fields and name not in LEGACY_FIELDS, (
            f"state.ts {interface}.{name} is a field the harvest never writes"
        )
        annotation = model.model_fields[name].annotation
        assert _compatible(_ts_kind(kind), _py_kind(annotation)), (
            f"state.ts {interface}.{name}: {kind} is not what the harvest writes ({annotation})"
        )
        if "{" in kind:  # an inline object type: its fields too
            inner = _members(kind[kind.index("{") + 1:kind.rindex("}")])
            submodel = _model_of(annotation)
            assert submodel is not None
            unknown = set(inner) - set(submodel.model_fields)
            assert not unknown, f"state.ts {interface}.{name} names fields never written: {unknown}"

    def test_the_parser_finds_the_interfaces(self) -> None:
        names = {param.values[2] for param in _site_fields()}
        assert {"finished_at", "pending_extraction", "sources", "last_read", "run_url",
                "read", "unread", "dead_by_record", "status_code"} <= names

    def test_the_banner_turns_to_a_warning_at_45_days(self) -> None:
        source = STATE_TS.read_text(encoding="utf-8")
        assert re.search(r"export const STALE_AFTER_DAYS = 45;", source)
        fixture = json.loads((UI_FIXTURES / "r-08-stale-banner.json").read_text(encoding="utf-8"))
        assert fixture["threshold_days"] == 45

    def test_merge_proposals_are_never_rendered(self) -> None:
        """``data/state/merge-proposals.json`` is the curator's review queue,
        not public: no page reads it."""
        site = ROOT / "site" / "src"
        readers = [path for path in site.rglob("*") if path.is_file()
                   and "merge-proposals" in path.read_text(encoding="utf-8", errors="ignore")]
        assert readers == []


def _ui_fixtures() -> list[Any]:
    params = []
    for path in sorted(UI_FIXTURES.glob("*.json")):
        fixture = json.loads(path.read_text(encoding="utf-8"))
        for key, model in (("last_run", LastRun), ("link_check", LinkCheck)):
            if key not in fixture:
                continue
            marks = []
            if fixture["fixture_id"] == "r-08-stale-banner":
                marks = [pytest.mark.xfail(strict=True, reason=(
                    "r-08's last_run carries `limit`, a field no RunReport writes"))]
            if fixture["fixture_id"] == "r-09-dead-link":
                marks = [pytest.mark.xfail(strict=True, reason=(
                    "r-09's dead links carry `reason`, which harvest.linkcheck writes as `error`"))]
            params.append(pytest.param(fixture[key], model, id=fixture["fixture_id"], marks=marks))
    return params


@pytest.mark.parametrize(("payload", "model"), _ui_fixtures())
def test_the_gallerys_state_fixtures_are_what_the_harvest_writes(
    payload: dict[str, Any], model: type[BaseModel]
) -> None:
    """The gallery's run reports may be partial, but every field they carry is
    one the harvest writes, in the shape it writes it."""
    for name, value in payload.items():
        assert name in model.model_fields, f"{name} is not a field the harvest writes"
        TypeAdapter(model.model_fields[name].annotation).validate_python(value)
