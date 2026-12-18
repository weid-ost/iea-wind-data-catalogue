"""Repository rules: the dependencies (ADR-0033, ADR-0034, ADR-0035), the
commands a maintainer runs, and what the workflow passes to the stages.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

from harvest import config
from harvest.cli import build_parser

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
LOCK = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8")
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "catalogue.yml"
WORKFLOW = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))

#: ADR-0033: four direct runtime dependencies, and these four.
RUNTIME = {"httpx", "trafilatura", "pydantic", "pyyaml"}
#: ADR-0035: inference is one httpx POST. No vendor SDK, not even transitively.
LLM_SDKS = {"anthropic", "openai", "google-generativeai", "google-genai", "mistralai",
            "cohere", "litellm", "langchain", "langchain-core", "langchain-openai", "ollama"}
EXACT = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)==(?P<version>\d[^\s,;<>=!~*]*)$")


def name_of(requirement: str) -> str:
    match = EXACT.match(requirement)
    assert match, f"{requirement!r} is not pinned exactly (name==version)"
    return match["name"].lower()


def harvest_lock_entry() -> dict:
    [entry] = [p for p in LOCK["package"] if p["name"] == PYPROJECT["project"]["name"]]
    return entry


# ---------------------------------------------------------------------------
# Dependency discipline
# ---------------------------------------------------------------------------


class TestDependencies:
    def test_four_direct_runtime_dependencies_each_pinned_exactly(self) -> None:
        dependencies = PYPROJECT["project"]["dependencies"]
        assert {name_of(r) for r in dependencies} == RUNTIME
        assert len(dependencies) == 4, "a fifth dependency is an ADR, not a commit"

    def test_the_dev_group_is_pytest_alone_pinned_exactly(self) -> None:
        dev = PYPROJECT["dependency-groups"]["dev"]
        assert [name_of(r) for r in dev] == ["pytest"]

    def test_no_llm_sdk_is_locked_even_transitively(self) -> None:
        locked = {package["name"].lower() for package in LOCK["package"]}
        assert locked & LLM_SDKS == set()

    def test_the_lockfile_is_the_one_pyproject_describes(self) -> None:
        """What ``uv sync --locked`` checks, held here too, so a stale lock fails the suite and not only the install."""
        metadata = harvest_lock_entry()["metadata"]
        locked = {f'{d["name"]}{d["specifier"]}' for d in metadata["requires-dist"]}
        assert locked == set(PYPROJECT["project"]["dependencies"])
        locked_dev = {f'{d["name"]}{d["specifier"]}' for d in metadata["requires-dev"]["dev"]}
        assert locked_dev == set(PYPROJECT["dependency-groups"]["dev"])
        assert LOCK["requires-python"] == PYPROJECT["project"]["requires-python"]

    def test_the_interpreter_is_pinned_to_a_patch_release_pyproject_allows(self) -> None:
        pinned = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
        assert re.fullmatch(r"3\.12\.\d+", pinned), pinned
        assert PYPROJECT["project"]["requires-python"] == "==3.12.*"

    def test_every_environment_install_checks_the_lockfile(self) -> None:
        """``--locked``, never ``--frozen``: ``--frozen`` installs a stale lock unchecked."""
        workflows = [path.read_text(encoding="utf-8") for path in (ROOT / ".github" / "workflows").glob("*.yml")]
        installs = [line for text in (MAKEFILE, *workflows)
                    for line in text.splitlines() if re.search(r"\buv sync\b", line)
                    and not line.lstrip().startswith("#")]
        assert installs, "the Makefile and the workflow install with uv sync"
        assert all("--locked" in line and "--frozen" not in line for line in installs), installs


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

#: ``python -m harvest <verb>``: the four stages, ``run``, and the curator's verbs.
VERBS = ("fetch", "describe", "infer", "record", "run", "materialize", "validate",
         "annotations", "dedupe", "linkcheck", "extract", "report", "sources")

#: ``make <target>`` and the verb it runs, where it runs one.
MAKE_TARGETS = {"sync": None, "harvest": "run", "materialize": "materialize",
                "validate": "validate", "annotations": "annotations", "dedupe": "dedupe",
                "linkcheck": "linkcheck", "test": None, "extract": "extract",
                "build-tokens": None, "site": None, "gates": None}


class TestCommands:
    @pytest.mark.parametrize("verb", VERBS)
    def test_every_verb_parses_and_has_help(self, verb: str,
                                           capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit) as stopped:
            build_parser().parse_args([verb, "--help"])
        assert stopped.value.code == 0
        assert verb in capsys.readouterr().out

    def test_there_are_no_other_verbs(self) -> None:
        [sub] = [a for a in build_parser()._actions if a.dest == "command"]
        assert set(sub.choices) == set(VERBS)

    @pytest.mark.parametrize("argv", [
        ["run", "--source", "zenodo"],
        ["run", "--max-records", "500"],
        ["fetch", "--source", "zenodo", "--max-records", "5", "--deadline-minutes", "1"],
        ["infer", "--source", "ieawind", "--max-records", "5"],
        ["record", "--dry-run", "--no-materialize", "--linkcheck"],
        ["dedupe", "--apply"],
    ])
    def test_the_documented_options_parse(self, argv: list[str]) -> None:
        assert build_parser().parse_args(argv).command == argv[0]

    def test_the_package_runs_as_a_module(self) -> None:
        done = subprocess.run([sys.executable, "-m", "harvest", "--help"], cwd=ROOT,
                              capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        assert "fetch" in done.stdout

    @pytest.mark.parametrize(("target", "verb"), MAKE_TARGETS.items())
    def test_every_make_target_exists_and_runs_its_verb(self, target: str, verb: str | None) -> None:
        recipe = re.search(rf"^{re.escape(target)}:[^\n]*\n((?:\t[^\n]*\n?)*)", MAKEFILE, re.M)
        assert recipe, f"make {target}"
        assert re.search(rf"^\.PHONY:.*\b{re.escape(target)}\b", MAKEFILE.replace("\\\n", " "),
                         re.M), f"{target} is .PHONY"
        if verb is not None:
            assert f"python -m harvest {verb}" in recipe[1], target

    def test_make_harvest_passes_max_records_through(self) -> None:
        recipe = re.search(r"^harvest:[^\n]*\n\t([^\n]*)", MAKEFILE, re.M)
        assert recipe and "--max-records $(MAX_RECORDS)" in recipe[1]

    def test_harvest_root_overrides_the_repository_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HARVEST_ROOT", str(tmp_path))
        assert config.repo_root() == tmp_path.resolve()
        assert config.events_dir() == tmp_path.resolve() / "data" / "events"


# ---------------------------------------------------------------------------
# The workflow hands the stages what the CLI takes
# ---------------------------------------------------------------------------


def steps() -> dict[str, dict]:
    return {step.get("id") or step.get("name"): step for step in WORKFLOW["jobs"]["harvest"]["steps"]}


class TestTheWorkflow:
    def test_a_dispatch_can_set_max_records(self) -> None:
        on = WORKFLOW.get("on") or WORKFLOW.get(True)  # YAML 1.1 reads a bare `on` as true
        assert "max_records" in on["workflow_dispatch"]["inputs"]

    @pytest.mark.parametrize("stage", ["fetch", "infer"])
    def test_max_records_and_the_source_reach_the_stage(self, stage: str) -> None:
        step = steps()[stage]
        assert step["env"]["MAX_RECORDS"] == "${{ steps.inputs.outputs.max_records }}"
        assert step["env"]["SOURCE"] == "${{ steps.inputs.outputs.source }}"
        assert '--max-records "${MAX_RECORDS}"' in step["run"]
        assert '--source "${SOURCE}"' in step["run"]
        assert f"args=({stage})" in step["run"]

    def test_the_describe_stage_runs_its_verb(self) -> None:
        assert steps()["describe"]["run"].strip() == "uv run python -m harvest describe"

    def test_the_record_stage_runs_its_verb_and_turns_an_alarm_into_an_output(self) -> None:
        """#89: exit 3 is a sound run with an alarm, committed and deployed;
        any other non-zero exit still fails the step."""
        run = steps()["record"]["run"]
        assert "uv run python -m harvest record || status=$?" in run
        assert '3) echo "alarm=true" >> "$GITHUB_OUTPUT" ;;' in run
        assert '*) exit "$status" ;;' in run

    def test_the_work_directory_is_uploaded_whatever_happened(self) -> None:
        [upload] = [s for s in steps().values()
                    if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
        assert upload["if"] == "always()"
        assert upload["with"]["path"] == ".harvest"
        assert upload["with"]["include-hidden-files"] is True

    def test_the_fetch_state_goes_back_with_events_the_record_step_did_not_keep(self) -> None:
        """Its validators stand for the events beside them (#29, #48)."""
        commit = steps()["Commit the heartbeat"]
        failed = commit["run"].split('if [ "${HARVEST_OUTCOME}" != "success" ]; then', 1)[1]
        failed = re.split(r"^\s*fi\s*$", failed, maxsplit=1, flags=re.M)[0]
        assert "git checkout HEAD -- data/events data/records" in failed
        assert "data/state/fetch-state.json" in failed


# ---------------------------------------------------------------------------
# sources.yaml holds nothing the code ignores
# ---------------------------------------------------------------------------


class TestTheSourceRegister:
    """A key in ``sources.yaml`` that no code reads looks like configuration and
    changes nothing: the ``defaults:`` block held a second User-Agent and a
    request spacing that nothing read (#86)."""

    #: Each top-level key, and the code that reads it.
    READ = {
        "pipeline": ("harvest/pipeline.py", 'doc.get("pipeline")'),
        "hosts": ("harvest/config.py", 'doc.get("hosts")'),
        "sources": ("harvest/config.py", 'doc.get("sources"'),
    }

    def test_every_top_level_key_is_one_the_code_reads(self) -> None:
        document = yaml.safe_load((ROOT / "sources.yaml").read_text(encoding="utf-8"))
        assert set(document) - set(self.READ) == set()

    @pytest.mark.parametrize("key", sorted(READ))
    def test_the_code_reads_it_where_this_says(self, key: str) -> None:
        path, reader = self.READ[key]
        assert reader in (ROOT / path).read_text(encoding="utf-8"), f"{path} no longer reads {key!r}"
