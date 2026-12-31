"""Bash entry points must pass feature paths as data, not shell source (#6024)."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.conftest import requires_bash

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "bash"
ENTRY_POINTS = [
    ("setup-plan.sh", []),
    ("setup-tasks.sh", []),
    ("check-prerequisites.sh", []),
    ("check-prerequisites.sh", ["--paths-only"]),
]


def _run(project, script, extra_args, **settings):
    dest = project / ".specify" / "scripts" / "bash"
    dest.mkdir(parents=True)
    for name in ("common.sh", script):
        shutil.copy(SCRIPTS / name, dest / name)
    env = {k: v for k, v in os.environ.items() if not k.startswith("SPECIFY_")}
    # Source the shipped entry point with the code-evaluation builtin disabled.
    return subprocess.run(
        [
            "bash", "-c", 'enable -n eval; source "$@"', "bash",
            f".specify/scripts/bash/{script}", "--json", *extra_args,
        ],
        cwd=project, env={**env, **settings}, capture_output=True, text=True,
    )


@requires_bash
@pytest.mark.parametrize(("script", "extra_args"), ENTRY_POINTS)
def test_feature_paths_do_not_require_eval(tmp_path, script, extra_args):
    relative_dir = "specs/001-team's [draft]"
    feature = tmp_path / relative_dir
    feature.mkdir(parents=True)
    (feature / "spec.md").write_text("# Spec\n", encoding="utf-8")
    (feature / "plan.md").write_text("# Plan\n", encoding="utf-8")
    templates = tmp_path / ".specify" / "templates"
    templates.mkdir(parents=True)
    (templates / "tasks-template.md").write_text("# Tasks\n", encoding="utf-8")

    result = _run(tmp_path, script, extra_args, SPECIFY_FEATURE_DIRECTORY=relative_dir)
    assert result.returncode == 0, result.stderr
    shell_root = subprocess.check_output(["bash", "-c", "pwd"], cwd=tmp_path, text=True).rstrip("\n")
    assert json.loads(result.stdout)["FEATURE_DIR"] == f"{shell_root}/{relative_dir}"
    assert (tmp_path / ".specify" / "feature.json").exists() == ("--paths-only" not in extra_args)


@requires_bash
@pytest.mark.parametrize(("script", "extra_args"), ENTRY_POINTS)
def test_missing_feature_context_still_stops_entry_point(tmp_path, script, extra_args):
    result = _run(tmp_path, script, extra_args)
    assert result.returncode == 1
    assert "Failed to resolve feature paths" in result.stderr
    assert not result.stdout
    assert not (tmp_path / ".specify" / "feature.json").exists()


@requires_bash
def test_legacy_getter_prints_without_assigning_to_callers_variables(tmp_path):
    (tmp_path / ".specify").mkdir()
    shutil.copy(SCRIPTS / "common.sh", tmp_path / "common.sh")
    result = subprocess.run(
        ["bash", "-c", """source ./common.sh
readonly REPO_ROOT=keep
SPECIFY_FEATURE_DIRECTORY="specs/001-team draft"
get_feature_paths --no-persist"""],
        cwd=tmp_path, env={k: v for k, v in os.environ.items() if not k.startswith("SPECIFY_")},
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "CURRENT_BRANCH=001-team\\ draft" in result.stdout.splitlines()
    assert len(result.stdout.splitlines()) == 10
    assert not (tmp_path / ".specify" / "feature.json").exists()
