"""A ``.specify/feature.json`` pointer to a missing directory is no feature context.

``check-prerequisites --json --paths-only`` used to exit 0 and print paths under a
directory that is gone; with no ``feature.json`` at all the same command exits 1.
Only that read-only resolution changes: ``setup-plan`` keeps recreating the
directory the saved pointer names, as it always has (#5566).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import requires_bash
from tests.parity_helpers import clean_env, run

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
TEMPLATES = Path(__file__).resolve().parent.parent / "templates"

HAS_PWSH = shutil.which("pwsh") is not None
# Windows PowerShell 5.1 specifically, never pwsh: a behavioural change to
# PowerShell functionality needs evidence from it (CONTRIBUTING.md).
_WINDOWS_POWERSHELL = (
    shutil.which("powershell.exe") or shutil.which("powershell")
) if os.name == "nt" else None
requires_pwsh = pytest.mark.skipif(not HAS_PWSH, reason="pwsh not available")
requires_windows_powershell = pytest.mark.skipif(
    _WINDOWS_POWERSHELL is None, reason="Windows PowerShell 5.1 not available"
)
# Each host runs the full set of cases.
PORTS = [
    pytest.param("bash", marks=requires_bash),
    pytest.param("pwsh", marks=requires_pwsh),
    pytest.param("windows-powershell", marks=requires_windows_powershell),
    pytest.param("python"),
]

# Printed by every port when there is no feature context at all (#5566).
MISSING_POINTER_ERROR = (
    "ERROR: Feature directory not found. Set SPECIFY_FEATURE_DIRECTORY "
    "or run the specify command to create .specify/feature.json."
)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A git repository with the check-prerequisites and setup-plan variants installed."""
    repo = tmp_path / "proj"
    (repo / ".specify").mkdir(parents=True)
    ident = ["-c", "user.name=Test User", "-c", "user.email=test@example.com"]
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", *ident, "commit", "--allow-empty", "-qm", "init"], cwd=repo, check=True)
    for folder, names in (
        ("bash", "common.sh check-prerequisites.sh setup-plan.sh"),
        ("powershell", "common.ps1 check-prerequisites.ps1 setup-plan.ps1"),
        ("python", "common.py check_prerequisites.py setup_plan.py"),
    ):
        target = repo / ".specify" / "scripts" / folder
        target.mkdir(parents=True)
        for name in names.split():
            shutil.copy(SCRIPTS / folder / name, target / name)
    templates = repo / ".specify" / "templates"
    templates.mkdir()
    shutil.copy(TEMPLATES / "plan-template.md", templates / "plan-template.md")
    return repo


def _point_at(repo: Path, feature_directory: str) -> None:
    body = json.dumps({"feature_directory": feature_directory}, separators=(",", ":"))
    (repo / ".specify" / "feature.json").write_text(body + "\n", encoding="utf-8")


def _path(value: str) -> Path:
    # Git for Windows Bash prints drives as /c/..., which Path() does not equate with C:\...
    if os.name == "nt" and re.match(r"^/[A-Za-z]/", value):
        value = f"{value[1].upper()}:{value[2:]}"
    return Path(value)


def _ps_exe(port: str) -> str | None:
    return {"pwsh": "pwsh", "windows-powershell": _WINDOWS_POWERSHELL}.get(port)


def _check_prereqs(repo: Path, port: str, env: dict[str, str], paths_only: bool):
    scripts = repo / ".specify" / "scripts"
    flag = ("--json", "--paths-only") if paths_only else ("--json",)
    if port == "bash":
        cmd = ["bash", str(scripts / "bash" / "check-prerequisites.sh"), *flag]
    elif exe := _ps_exe(port):
        ps_flag = ("-Json", "-PathsOnly") if paths_only else ("-Json",)
        cmd = [exe, "-NoProfile", "-File", str(scripts / "powershell" / "check-prerequisites.ps1"), *ps_flag]
    else:
        cmd = [sys.executable, str(scripts / "python" / "check_prerequisites.py"), *flag]
    return run(cmd, repo, env)


def _paths_only(repo: Path, port: str, env: dict[str, str] | None = None):
    return _check_prereqs(repo, port, env or clean_env(), paths_only=True)


def _setup_plan(repo: Path, port: str):
    """Run setup-plan --json with no SPECIFY_* override in the environment."""
    scripts = repo / ".specify" / "scripts"
    if port == "bash":
        cmd = ["bash", str(scripts / "bash" / "setup-plan.sh"), "--json"]
    elif exe := _ps_exe(port):
        cmd = [exe, "-NoProfile", "-File", str(scripts / "powershell" / "setup-plan.ps1"), "-Json"]
    else:
        cmd = [sys.executable, str(scripts / "python" / "setup_plan.py"), "--json"]
    return run(cmd, repo, clean_env())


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
    assert _path(payload["FEATURE_DIR"]) == feature
    assert _path(payload["IMPL_PLAN"]) == feature / "plan.md"


@pytest.mark.parametrize("port", PORTS)
def test_symlink_to_existing_directory_still_resolves(project: Path, port: str) -> None:
    """A saved pointer may name a symlink; only a *dangling* one is no context."""
    real = project / "specs" / "001-real"
    real.mkdir(parents=True)
    link = project / "specs" / "001-present"
    try:
        link.symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this platform cannot create a symlink here")
    _point_at(project, "specs/001-present")

    result = _paths_only(project, port)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert _path(payload["FEATURE_DIR"]) == link
    assert _path(payload["IMPL_PLAN"]) == link / "plan.md"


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
    assert _path(payload["FEATURE_DIR"]) == project / "specs" / "999-not-created-yet"


@pytest.mark.parametrize("port", PORTS)
def test_full_check_keeps_its_own_validation_error(project: Path, port: str) -> None:
    """Without --paths-only the check still fails in its usual validation step,
    with its usual message; only the read-only resolution changed (#5566)."""
    (project / "specs" / "001-gone").parent.mkdir(parents=True)
    _point_at(project, "specs/001-gone")

    result = _check_prereqs(project, port, clean_env(), paths_only=False)

    assert result.returncode == 1, result.stderr + result.stdout
    assert "ERROR: Feature directory not found: " in result.stderr, result.stderr
    assert MISSING_POINTER_ERROR not in result.stderr, result.stderr


@pytest.mark.parametrize("port", PORTS)
def test_setup_plan_rebuilds_from_a_pointer_to_a_deleted_dir(
    project: Path, port: str
) -> None:
    """Cross-session: the saved pointer names a directory deleted since.

    setup-plan, run without SPECIFY_FEATURE_DIRECTORY, keeps its historical
    behavior and creates plan.md in a fresh directory (#5566).
    """
    later = project / "specs" / "002-later"
    later.mkdir(parents=True)
    _point_at(project, "specs/002-later")
    shutil.rmtree(later)
    assert not later.exists()

    result = _setup_plan(project, port)

    assert result.returncode == 0, result.stderr + result.stdout
    assert (later / "plan.md").is_file()


# Printed by the python port when probing the saved path fails outright (#5667).
ACCESS_ERROR_PREFIX = "ERROR: Cannot access feature directory "

# stat() on the saved path only fails with EACCES when an *ancestor* denies
# search permission (mode 000 on the leaf itself still lets stat() succeed).
# Root ignores permission bits, and POSIX chmod does not translate to Windows.
_CAN_CHMOD_INACCESSIBLE = os.name == "posix" and os.geteuid() != 0
requires_chmod_inaccessibility = pytest.mark.skipif(
    not _CAN_CHMOD_INACCESSIBLE,
    reason="chmod-based inaccessibility needs a non-root POSIX user",
)


@requires_chmod_inaccessibility
def test_inaccessible_feature_dir_is_not_reported_as_missing(project: Path) -> None:
    """The python port reports a saved directory it cannot probe instead of
    crashing with a traceback or calling it missing (#5667)."""
    specs = project / "specs"
    feature = specs / "001-secret"
    feature.mkdir(parents=True)
    _point_at(project, "specs/001-secret")
    os.chmod(specs, 0o000)
    try:
        result = _paths_only(project, "python")
    finally:
        os.chmod(specs, 0o755)

    assert result.returncode == 1, result.stderr + result.stdout
    stderr = result.stderr
    assert ACCESS_ERROR_PREFIX in stderr, stderr
    assert str(feature) in stderr, stderr
    assert "Permission denied" in stderr, stderr
    assert "not found" not in stderr, stderr
    assert "Traceback" not in stderr, stderr
    assert "FEATURE_DIR" not in result.stdout, result.stdout


def test_overlong_feature_dir_component_is_not_reported_as_missing(
    project: Path,
) -> None:
    """A saved component longer than NAME_MAX (~300 chars) cannot exist anywhere,
    and stat() fails with ENAMETOOLONG: report it as inaccessible, not missing
    and not as a traceback (#5667)."""
    specs = project / "specs"
    specs.mkdir()  # exists, so path resolution reaches the overlong leaf
    long_component = "x" * 300
    _point_at(project, f"specs/{long_component}")

    result = _paths_only(project, "python")

    assert result.returncode == 1, result.stderr + result.stdout
    stderr = result.stderr
    assert ACCESS_ERROR_PREFIX in stderr, stderr
    assert str(specs / long_component) in stderr, stderr
    if os.name == "posix":
        assert "File name too long" in stderr, stderr
    assert "not found" not in stderr, stderr
    assert "Traceback" not in stderr, stderr
    assert "FEATURE_DIR" not in result.stdout, result.stdout


# The shell twins must classify the same filesystem states the same way the
# python port does (#5667). The bash port hardcodes the POSIX strerror-style
# reason; the pwsh reason comes from the CLR/OS (e.g. "Access to the path ...
# is denied", a PathTooLong-style message on Windows), so only the prefix and
# the path are asserted for it.
_SHELL_PORTS = [
    pytest.param("bash", marks=requires_bash),
    pytest.param("pwsh", marks=requires_pwsh),
]


def _stderr_has_feature_path(stderr: str, feature: Path) -> bool:
    # Git for Windows bash resolves REPO_ROOT to C:/... (forward slashes),
    # while Path.str() gives backslashes; accept either spelling, like the
    # _path() helper does for JSON output.
    return str(feature) in stderr or feature.as_posix() in stderr


@requires_chmod_inaccessibility
@pytest.mark.parametrize("port", _SHELL_PORTS)
def test_shell_ports_report_inaccessible_feature_dir(project: Path, port: str) -> None:
    """A saved directory whose parent denies search permission is reported as
    inaccessible, not missing (#5667).

    The chmod marker keeps this off Windows (chmod cannot deny directory
    search there without admin ACL work) and off root, like the python case
    above; the pwsh variant additionally needs a pwsh host, so on Windows CI
    it is skipped by design and the python case carries the semantics.
    """
    specs = project / "specs"
    feature = specs / "001-secret"
    feature.mkdir(parents=True)
    _point_at(project, "specs/001-secret")
    os.chmod(specs, 0o000)
    try:
        result = _paths_only(project, port)
    finally:
        os.chmod(specs, 0o755)

    assert result.returncode == 1, result.stderr + result.stdout
    stderr = result.stderr
    assert ACCESS_ERROR_PREFIX in stderr, stderr
    assert _stderr_has_feature_path(stderr, feature), stderr
    assert "denied" in stderr, stderr
    if port == "bash":
        assert "Permission denied" in stderr, stderr
    assert "not found" not in stderr, stderr
    assert "Traceback" not in stderr, stderr
    assert "FEATURE_DIR" not in result.stdout, result.stdout


@pytest.mark.parametrize("port", _SHELL_PORTS)
def test_shell_ports_report_overlong_feature_dir_component(
    project: Path,
    port: str,
) -> None:
    """A saved component longer than NAME_MAX (~300 chars) cannot exist
    anywhere, so probing it fails with a name-too-long error: report it as
    inaccessible, not missing and not as a traceback (#5667)."""
    specs = project / "specs"
    specs.mkdir()  # exists, so path resolution reaches the overlong leaf
    long_component = "x" * 300
    feature = specs / long_component
    _point_at(project, f"specs/{long_component}")

    result = _paths_only(project, port)

    assert result.returncode == 1, result.stderr + result.stdout
    stderr = result.stderr
    assert ACCESS_ERROR_PREFIX in stderr, stderr
    assert _stderr_has_feature_path(stderr, feature), stderr
    if port == "bash":
        assert "File name too long" in stderr, stderr
    assert "not found" not in stderr, stderr
    assert "Traceback" not in stderr, stderr
    assert "FEATURE_DIR" not in result.stdout, result.stdout
