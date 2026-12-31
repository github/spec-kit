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


def test_null_byte_pointer_is_reported_as_access(project: Path) -> None:
    """A saved feature_directory holding a JSON "\\u0000" cannot name a path:
    the python port's stat() probe raises ValueError (embedded null byte)
    before any syscall, which used to escape as a traceback (#5667)."""
    _point_at(project, "specs/\u0000gone")

    result = _paths_only(project, "python")

    assert result.returncode == 1, result.stderr + result.stdout
    stderr = result.stderr
    assert ACCESS_ERROR_PREFIX in stderr, stderr
    # The reason is str(exc): CPython's stat guard words it
    # "embedded null character in path" (os.stat) where other syscalls say
    # "embedded null byte", so only pin the "null" part.
    assert "null" in stderr, stderr
    assert "not found" not in stderr, stderr
    assert "Traceback" not in stderr, stderr
    assert "FEATURE_DIR" not in result.stdout, result.stdout


# The shell twins must classify the same filesystem states the same way the
# python port does (#5667). The bash port hardcodes the POSIX strerror-style
# reason; the pwsh reason comes from the CLR/OS (e.g. "Access to the path ...
# is denied", a PathTooLong-style message on Windows), so only the prefix and
# the path are asserted for it. Windows PowerShell 5.1 joins so the Windows CI
# runner exercises the PowerShell access classification (PathTooLong arrives
# as IOException); the chmod-only case cannot run there, so its
# windows-powershell parameter still skips by design.
_SHELL_PORTS = [
    pytest.param("bash", marks=requires_bash),
    pytest.param("pwsh", marks=requires_pwsh),
    pytest.param("windows-powershell", marks=requires_windows_powershell),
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
    above; that also skips the windows-powershell parameter everywhere, and
    the pwsh variant additionally needs a pwsh host, so on Windows CI it is
    skipped by design and the python case carries the semantics.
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


# Buckets a --paths-only result into the states the ports classify, so the
# bash port can be compared with its python twin on a platform-dependent
# fixture instead of asserting a hard-coded class.
def _paths_only_outcome(result) -> str:
    if result.returncode == 1 and ACCESS_ERROR_PREFIX in result.stderr:
        return "access"
    if result.returncode == 1 and MISSING_POINTER_ERROR in result.stderr:
        return "missing"
    return f"unexpected exit {result.returncode}: {result.stderr!r}"


# The multibyte cases below rely on POSIX NAME_MAX (255 *bytes*); on Windows
# python and MSYS bash classify long multibyte names differently.
requires_posix = pytest.mark.skipif(os.name != "posix", reason="POSIX NAME_MAX semantics")


@requires_posix
@requires_bash  # the body launches the bash port next to the python twin
def test_multibyte_overlong_leaf_matches_python(project: Path) -> None:
    """A saved leaf of 150 'e-acute' is 300 UTF-8 bytes: over NAME_MAX on
    byte-limited filesystems (ext4, ...), yet only 150 *characters* - exactly
    the blind spot of a character-count NAME_MAX heuristic (#5667). APFS
    accepts the 300-byte name, so the expected class is platform-dependent;
    either way the bash port must classify the input the same way the python
    twin does."""
    specs = project / "specs"
    specs.mkdir()  # exists, so path resolution reaches the multibyte leaf
    leaf = chr(0xE9) * 150  # 300 UTF-8 bytes, 150 characters
    _point_at(project, f"specs/{leaf}")

    bash = _paths_only(project, "bash")
    python = _paths_only(project, "python")

    assert _paths_only_outcome(python) in ("access", "missing"), python.stderr + python.stdout
    assert _paths_only_outcome(bash) == _paths_only_outcome(python), (
        f"bash stderr: {bash.stderr!r}\npython stderr: {python.stderr!r}"
    )
    assert "FEATURE_DIR" not in bash.stdout, bash.stdout


@requires_posix
@pytest.mark.parametrize("port", [
    pytest.param("bash", marks=requires_bash),
    pytest.param("python"),
])
def test_multibyte_overlong_leaf_is_reported_as_access(
    project: Path,
    port: str,
) -> None:
    """300 'e-acute' = 600 UTF-8 bytes: past NAME_MAX (255 bytes) on every
    POSIX filesystem, so stat() fails with ENAMETOOLONG on all of them and
    the saved pointer must be reported as inaccessible, not missing (#5667).
    150 'e-acute' (300 bytes) would not do here: APFS accepts that name."""
    specs = project / "specs"
    specs.mkdir()  # exists, so path resolution reaches the overlong leaf
    leaf = chr(0xE9) * 300  # 600 UTF-8 bytes, 300 characters
    feature = specs / leaf
    _point_at(project, f"specs/{leaf}")

    result = _paths_only(project, port)

    assert result.returncode == 1, result.stderr + result.stdout
    stderr = result.stderr
    assert ACCESS_ERROR_PREFIX in stderr, stderr
    assert str(feature) in stderr, stderr
    assert "File name too long" in stderr, stderr
    assert "not found" not in stderr, stderr
    assert "Traceback" not in stderr, stderr
    assert "FEATURE_DIR" not in result.stdout, result.stdout


@requires_bash  # the body launches the bash port for every param, twin aside
@requires_chmod_inaccessibility
@pytest.mark.parametrize("port", [
    pytest.param("bash", marks=requires_bash),
    pytest.param("python"),
])
def test_symlink_target_behind_unsearchable_dir_matches_python(
    project: Path,
    port: str,
) -> None:
    """A saved leaf that is a symlink into a directory without search
    permission: bash used to call the leaf missing because [[ -d ]] and
    [[ -e ]] both fail on the link itself, while stat() follows the target
    and sees its real errno (#5667). The class is platform-dependent - Linux
    reports EACCES through the link ("access") while macOS reports ENOENT
    ("missing") - so assert the bash port agrees with the python twin on the
    same input either way."""
    specs = project / "specs"
    specs.mkdir()
    restricted = project / "restricted"
    real = restricted / "real-feature"
    real.mkdir(parents=True)
    link = specs / "001-linked"
    try:
        link.symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this platform cannot create a symlink here")
    _point_at(project, "specs/001-linked")
    os.chmod(restricted, 0o000)
    try:
        bash = _paths_only(project, "bash")
        python = _paths_only(project, "python")
    finally:
        os.chmod(restricted, 0o755)

    python_outcome = _paths_only_outcome(python)
    assert python_outcome in ("access", "missing"), python.stderr + python.stdout
    assert _paths_only_outcome(bash) == python_outcome, (
        f"bash stderr: {bash.stderr!r}\npython stderr: {python.stderr!r}"
    )
    if python_outcome == "access":
        assert "Permission denied" in python.stderr, python.stderr
        assert "Permission denied" in bash.stderr, bash.stderr
    assert "FEATURE_DIR" not in bash.stdout, bash.stdout


@requires_chmod_inaccessibility
@pytest.mark.parametrize("port", [
    pytest.param("bash", marks=requires_bash),
    pytest.param("pwsh", marks=requires_pwsh),
    pytest.param("python"),
])
def test_traverse_only_feature_dir_still_prints_paths(
    project: Path,
    port: str,
) -> None:
    """A feature directory with mode 0111 (traverse but no listing) exists
    and must still resolve: the PowerShell port used to enumerate every
    directory to prove it, which turned the missing read bit into a spurious
    UnauthorizedAccessException, so --paths-only failed there while bash and
    python printed paths (#5667). The listing is now reserved for reparse
    points; an ordinary directory is proven by Get-Item alone."""
    feature = project / "specs" / "001-locked"
    feature.mkdir(parents=True)
    (feature / "plan.md").write_text("# plan\n", encoding="utf-8")
    _point_at(project, "specs/001-locked")
    os.chmod(feature, 0o111)
    try:
        result = _paths_only(project, port)
    finally:
        os.chmod(feature, 0o755)

    assert result.returncode == 0, result.stderr + result.stdout
    payload = json.loads(result.stdout)
    assert _path(payload["FEATURE_DIR"]) == feature
    assert ACCESS_ERROR_PREFIX not in result.stderr, result.stderr


@requires_chmod_inaccessibility
@pytest.mark.parametrize("port", [
    pytest.param("bash", marks=requires_bash),
    pytest.param("pwsh", marks=requires_pwsh),
    pytest.param("python"),
])
def test_symlink_to_traverse_only_target_still_prints_paths(
    project: Path,
    port: str,
) -> None:
    """A symlink whose target is a mode 0111 (traverse but no listing)
    directory still resolves: the PowerShell port used to prove reparse
    targets by enumerating them, which needs the missing read bit on the
    target and turned the valid link into a spurious
    UnauthorizedAccessException while bash and python printed paths (#5667).
    The PowerShell probe now reads the stored target and metadata-probes it,
    which needs no listing permission. The pwsh parameter runs on the
    ubuntu/macos CI runners that ship pwsh and self-skips where pwsh is not
    installed; windows-powershell is not in the matrix because chmod cannot
    deny directory listing on Windows (same reason as the ordinary
    traverse-only case above)."""
    restricted = project / "restricted"
    target = restricted / "0111-target"
    target.mkdir(parents=True)
    (target / "plan.md").write_text("# plan\n", encoding="utf-8")
    specs = project / "specs"
    specs.mkdir()  # exists, so the link's parent is there when we point at it
    link = specs / "001-locked-link"
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this platform cannot create a symlink here")
    _point_at(project, "specs/001-locked-link")
    os.chmod(target, 0o111)
    try:
        result = _paths_only(project, port)
    finally:
        os.chmod(target, 0o755)

    assert result.returncode == 0, result.stderr + result.stdout
    payload = json.loads(result.stdout)
    assert _path(payload["FEATURE_DIR"]) == link
    assert ACCESS_ERROR_PREFIX not in result.stderr, result.stderr


@requires_posix
@pytest.mark.parametrize("port", [
    pytest.param("bash", marks=requires_bash),
    pytest.param("pwsh", marks=requires_pwsh),
    pytest.param("python"),
])
def test_relative_target_through_intervening_symlink_still_prints_paths(
    project: Path,
    port: str,
) -> None:
    """A relative stored target whose ".." must be applied *through* an
    intervening symlink still resolves (#5667).

    The saved link targets "via/../001-real" and "specs/via" points at
    "../other/deep", so the kernel's component-by-component resolution lands
    on "other/001-real": ".." applies to where the symlink *went*, not to
    where it *is written*. The PowerShell port used to lexically normalize
    "via/../001-real" against the link's own directory before probing
    ([IO.Path]::GetFullPath), collapsing it to "specs/001-real" - beside the
    intervening symlink instead of through it - and rejected an existing
    feature. bash (stat -L) and python (stat()) always resolved it; the pwsh
    port now probes the original link path with Test-Path -PathType Container,
    whose kernel-resolved existence machinery follows the whole chain with
    nothing normalized lexically.
    POSIX only: this pins POSIX kernel path-resolution semantics for ".."
    after a symlink; Windows parts of its path layer normalize dot-dot
    segments lexically instead, which is a pre-existing platform difference
    outside this change (windows-powershell is likewise not in the matrix)."""
    other = project / "other"
    deep = other / "deep"
    deep.mkdir(parents=True)
    real = other / "001-real"
    real.mkdir()
    specs = project / "specs"
    specs.mkdir()
    try:
        (specs / "via").symlink_to("../other/deep", target_is_directory=True)
        link = specs / "001-via-link"
        link.symlink_to("via/../001-real", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this platform cannot create a symlink here")
    _point_at(project, "specs/001-via-link")

    result = _paths_only(project, port)

    assert result.returncode == 0, result.stderr + result.stdout
    payload = json.loads(result.stdout)
    assert _path(payload["FEATURE_DIR"]) == link
    assert ACCESS_ERROR_PREFIX not in result.stderr, result.stderr


@requires_posix
@pytest.mark.parametrize("port", [
    pytest.param("bash", marks=requires_bash),
    pytest.param("pwsh", marks=requires_pwsh),
    pytest.param("python"),
])
def test_saved_dotdot_after_intervening_symlink_resolves_through_link(
    project: Path,
    port: str,
) -> None:
    """A saved pointer that itself holds ".." after an intervening symlink
    still resolves through the link (#5667).

    feature_directory = "specs/via/../001-live" with specs/via ->
    "../archive/batch" lands on "archive/001-live" when the kernel walks the
    saved path component by component, so --paths-only must print the paths.
    PowerShell's Get-Item builds a FileSystemInfo whose path collapses ".."
    lexically against the link's own directory, probing the nonexistent
    "specs/001-live" beside the link instead - it exited 1 while bash
    (stat -L) and python (stat()) exited 0. The POSIX port now answers
    present/missing from the kernel probe of the saved path (Test-Path) and
    fetches Get-Item only when the kernel already said no container.
    POSIX only: Windows parts of the path layer normalize ".." lexically
    themselves, so there the collapse is the OS semantic, not a divergence
    (windows-powershell is likewise not in the matrix)."""
    (project / "archive" / "batch").mkdir(parents=True)
    (project / "archive" / "001-live").mkdir()
    specs = project / "specs"
    specs.mkdir()
    try:
        (specs / "via").symlink_to("../archive/batch", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this platform cannot create a symlink here")
    _point_at(project, "specs/via/../001-live")

    result = _paths_only(project, port)

    assert result.returncode == 0, result.stderr + result.stdout
    payload = json.loads(result.stdout)
    expected = project / "specs" / "via" / ".." / "001-live"
    assert _path(payload["FEATURE_DIR"]) == expected
    assert ACCESS_ERROR_PREFIX not in result.stderr, result.stderr


@requires_posix
@pytest.mark.parametrize("port", [
    pytest.param("bash", marks=requires_bash),
    pytest.param("pwsh", marks=requires_pwsh),
    pytest.param("python"),
])
def test_saved_dotdot_after_intervening_symlink_is_missing_when_only_lexical_dir_exists(
    project: Path,
    port: str,
) -> None:
    """A saved pointer with ".." after an intervening symlink must not be
    answered by its lexically collapsed form (#5667).

    With only "specs/001-live" on disk the kernel cannot resolve
    "specs/via/../001-live" (specs/via -> ../archive/batch walks to
    "archive/...", which holds no 001-live), so --paths-only must exit 1
    like bash and python. Get-Item's lexical collapse finds the existing
    "specs/001-live" beside the link and used to print paths under a
    directory the saved pointer does not name (exit 0)."""
    (project / "archive" / "batch").mkdir(parents=True)
    specs = project / "specs"
    specs.mkdir()
    (specs / "001-live").mkdir()
    try:
        (specs / "via").symlink_to("../archive/batch", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this platform cannot create a symlink here")
    _point_at(project, "specs/via/../001-live")

    result = _paths_only(project, port)

    assert result.returncode == 1, result.stderr + result.stdout
    assert MISSING_POINTER_ERROR in result.stderr, result.stderr
    # The symptom: a FEATURE_DIR printed under the lexically collapsed dir.
    assert "FEATURE_DIR" not in result.stdout, result.stdout


@pytest.mark.parametrize("port", PORTS)
def test_two_hop_dangling_chain_is_missing(project: Path, port: str) -> None:
    """A two-hop dangling chain "outer -> inner -> missing-directory" is no
    context (#5667).

    The Windows PowerShell probe used to stop after the first hop: outer's
    stored target "inner" is itself a readable link whose metadata probes
    fine, so the chain stayed "present" and --paths-only printed a
    nonexistent directory. The probe now follows the complete chain - hop by
    hop through the stored targets on Windows, through the kernel's stat on
    POSIX - and reports missing like bash and python do."""
    specs = project / "specs"
    specs.mkdir()
    try:
        inner = specs / "001-chain-inner"
        inner.symlink_to("missing-directory", target_is_directory=True)
        outer = specs / "001-chain-outer"
        outer.symlink_to("001-chain-inner", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this platform cannot create a symlink here")
    _point_at(project, "specs/001-chain-outer")

    result = _paths_only(project, port)

    assert result.returncode == 1, result.stderr + result.stdout
    assert MISSING_POINTER_ERROR in result.stderr, result.stderr
    # The symptom: a FEATURE_DIR printed under the nonexistent chain target.
    assert "FEATURE_DIR" not in result.stdout, result.stdout


@pytest.mark.parametrize("port", PORTS)
def test_symlink_cycle_is_reported_as_access(project: Path, port: str) -> None:
    """A target cycle "a -> b -> a" resolves to no directory anywhere, so
    --paths-only must report it as inaccessible, not present (#5667).

    The PowerShell walk used to keep the historical present verdict when it
    met a cycle (and at its 40-hop cap) on Windows, so --paths-only printed
    FEATURE_DIR under a path that never resolves. Both stop conditions now
    report access on both platforms, like bash's ELOOP and the python
    twin's OSError. Hosts that cannot create symlinks (Windows needs an
    elevated or developer-mode shell) self-skip: creating the cycle is the
    only privileged step, so the skip is about link creation, not the
    classification."""
    specs = project / "specs"
    specs.mkdir()
    cycle_a = specs / "001-cycle-a"
    cycle_b = specs / "001-cycle-b"
    try:
        cycle_a.symlink_to(cycle_b, target_is_directory=True)
        cycle_b.symlink_to(cycle_a, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this platform cannot create a symlink here")
    _point_at(project, "specs/001-cycle-a")

    result = _paths_only(project, port)

    assert result.returncode == 1, result.stderr + result.stdout
    stderr = result.stderr
    assert ACCESS_ERROR_PREFIX in stderr, stderr
    assert _stderr_has_feature_path(stderr, cycle_a), stderr
    if port == "bash":
        assert "Too many levels of symbolic links" in stderr, stderr
    assert "not found" not in stderr, stderr
    assert "Traceback" not in stderr, stderr
    assert "FEATURE_DIR" not in result.stdout, result.stdout


@requires_pwsh
def test_case_differing_dangling_chain_is_missing_in_pwsh(project: Path) -> None:
    """A non-cyclic dangling chain "001-A -> 001-a -> missing-directory" is
    missing, not access (#5667).

    The PowerShell walk used to record visited hops in a case-insensitive
    set on every platform, so on a case-sensitive filesystem the second hop
    ("001-a") collided with the first ("001-A") in the visited set and the
    chain was misread as a cycle (access) - bash and the python twin walk
    the kernel's case-sensitive names and report missing. On Windows the
    case-insensitive set stays correct: names that differ only in case are
    the same file there, so "a -> A -> a" is a real cycle. A
    case-insensitive filesystem cannot hold both hops as distinct entries
    at all, so such hosts self-skip, as do hosts that cannot create
    symlinks."""
    specs = project / "specs"
    specs.mkdir()
    probe = specs / "001-case-probe"
    probe.mkdir()
    if (specs / "001-CASE-PROBE").is_dir():
        pytest.skip(
            "filesystem is case-insensitive: the two hops cannot be distinct entries"
        )
    try:
        inner = specs / "001-a"
        inner.symlink_to("missing-directory", target_is_directory=True)
        outer = specs / "001-A"
        outer.symlink_to("001-a", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this platform cannot create a symlink here")
    _point_at(project, "specs/001-A")

    result = _paths_only(project, "pwsh")

    assert result.returncode == 1, result.stderr + result.stdout
    stderr = result.stderr
    assert MISSING_POINTER_ERROR in stderr, stderr
    assert ACCESS_ERROR_PREFIX not in stderr, stderr
    assert "cyclic" not in stderr, stderr
    assert "Traceback" not in stderr, stderr
    assert "FEATURE_DIR" not in result.stdout, result.stdout
