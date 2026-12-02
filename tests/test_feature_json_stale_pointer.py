"""A ``.specify/feature.json`` pointer to a missing directory is no feature context.

``check-prerequisites --json --paths-only`` used to exit 0 and print paths under a
directory that is gone; with no ``feature.json`` at all the same command exits 1.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import requires_bash
from tests.parity_helpers import clean_env, run

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"

HAS_PWSH = shutil.which("pwsh") is not None
_WINDOWS_POWERSHELL = (
    shutil.which("powershell.exe") or shutil.which("powershell")
) if os.name == "nt" else None
requires_pwsh = pytest.mark.skipif(
    not (HAS_PWSH or _WINDOWS_POWERSHELL), reason="no PowerShell available"
)
PORTS = [
    pytest.param("bash", marks=requires_bash),
    pytest.param("powershell", marks=requires_pwsh),
    pytest.param("python"),
]

# Printed by every port when there is no feature context at all (#5566).
MISSING_POINTER_ERROR = (
    "ERROR: Feature directory not found. Set SPECIFY_FEATURE_DIRECTORY "
    "or run the specify command to create .specify/feature.json."
)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A git repository with the three check-prerequisites variants installed."""
    repo = tmp_path / "proj"
    (repo / ".specify").mkdir(parents=True)
    ident = ["-c", "user.name=Test User", "-c", "user.email=test@example.com"]
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", *ident, "commit", "--allow-empty", "-qm", "init"], cwd=repo, check=True)
    for folder, names in (
        ("bash", "common.sh check-prerequisites.sh"),
        ("powershell", "common.ps1 check-prerequisites.ps1"),
        ("python", "common.py check_prerequisites.py"),
    ):
        target = repo / ".specify" / "scripts" / folder
        target.mkdir(parents=True)
        for name in names.split():
            shutil.copy(SCRIPTS / folder / name, target / name)
    return repo


def _point_at(repo: Path, feature_directory: str) -> None:
    body = json.dumps({"feature_directory": feature_directory}, separators=(",", ":"))
    (repo / ".specify" / "feature.json").write_text(body + "\n", encoding="utf-8")


def _paths_only(repo: Path, port: str, env: dict[str, str] | None = None):
    scripts = repo / ".specify" / "scripts"
    exe = "pwsh" if HAS_PWSH else _WINDOWS_POWERSHELL
    if port == "bash":
        cmd = ["bash", str(scripts / "bash" / "check-prerequisites.sh"), "--json", "--paths-only"]
    elif port == "powershell":
        cmd = [exe, "-NoProfile", "-File", str(scripts / "powershell" / "check-prerequisites.ps1"), "-Json", "-PathsOnly"]
    else:
        cmd = [sys.executable, str(scripts / "python" / "check_prerequisites.py"), "--json", "--paths-only"]
    return run(cmd, repo, env or clean_env())


@pytest.mark.parametrize("port", PORTS)
@pytest.mark.parametrize("kind", ["missing_dir", "regular_file", "dangling_symlink"])
def test_stale_pointer_fails_like_no_pointer(project: Path, port: str, kind: str) -> None:
    target = project / "specs" / "001-gone"
    target.parent.mkdir(parents=True)
    if kind == "regular_file":
        target.write_text("not a directory\n", encoding="utf-8")
    elif kind == "dangling_symlink":
        try:
            target.symlink_to(target.with_name("001-never-created"), target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("this platform cannot create a symlink here")
    _point_at(project, "specs/001-gone")

    result = _paths_only(project, port)

    assert result.returncode == 1, result.stderr + result.stdout
    assert MISSING_POINTER_ERROR in result.stderr, result.stderr
    # The symptom: a FEATURE_DIR printed under the missing path.
    assert "FEATURE_DIR" not in result.stdout, result.stdout


@pytest.mark.parametrize("port", PORTS)
def test_valid_pointer_still_resolves(project: Path, port: str) -> None:
    feature = project / "specs" / "001-present"
    feature.mkdir(parents=True)
    (feature / "plan.md").write_text("# plan\n", encoding="utf-8")
    _point_at(project, "specs/001-present")

    result = _paths_only(project, port)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert Path(payload["FEATURE_DIR"]) == feature
    assert Path(payload["IMPL_PLAN"]) == feature / "plan.md"


@pytest.mark.parametrize("port", PORTS)
def test_missing_feature_json_still_fails(project: Path, port: str) -> None:
    result = _paths_only(project, port)

    assert result.returncode == 1, result.stderr + result.stdout
    assert MISSING_POINTER_ERROR in result.stderr, result.stderr


@pytest.mark.parametrize("port", PORTS)
def test_env_var_pointing_at_missing_dir_is_kept(project: Path, port: str) -> None:
    """The explicit override may name a directory that is created later."""
    env = clean_env()
    env["SPECIFY_FEATURE_DIRECTORY"] = "specs/999-not-created-yet"

    result = _paths_only(project, port, env)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert Path(payload["FEATURE_DIR"]) == project / "specs" / "999-not-created-yet"
