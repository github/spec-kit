"""Parity tests for the Python check-prerequisites PoC."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from specify_cli.integrations.base import IntegrationBase
from tests.conftest import requires_bash
from tests.parity_helpers import (
    clean_env,
    install_composition_stack,
    ps_legacy_stdout_cmd,
    run,
)
from tests.powershell_helpers import HAS_PWSH, PWSH

PROJECT_ROOT = Path(__file__).resolve().parent.parent
COMMON_SH = PROJECT_ROOT / "scripts" / "bash" / "common.sh"
CHECK_PREREQS_SH = PROJECT_ROOT / "scripts" / "bash" / "check-prerequisites.sh"
COMMON_PS = PROJECT_ROOT / "scripts" / "powershell" / "common.ps1"
CHECK_PREREQS_PS = PROJECT_ROOT / "scripts" / "powershell" / "check-prerequisites.ps1"
COMMON_PY = PROJECT_ROOT / "scripts" / "python" / "common.py"
CHECK_PREREQS_PY = PROJECT_ROOT / "scripts" / "python" / "check_prerequisites.py"


def _install_scripts(repo: Path) -> None:
    bash_dir = repo / ".specify" / "scripts" / "bash"
    bash_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(COMMON_SH, bash_dir / "common.sh")
    shutil.copy(CHECK_PREREQS_SH, bash_dir / "check-prerequisites.sh")

    ps_dir = repo / ".specify" / "scripts" / "powershell"
    ps_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(COMMON_PS, ps_dir / "common.ps1")
    shutil.copy(CHECK_PREREQS_PS, ps_dir / "check-prerequisites.ps1")

    py_dir = repo / ".specify" / "scripts" / "python"
    py_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(COMMON_PY, py_dir / "common.py")
    shutil.copy(CHECK_PREREQS_PY, py_dir / "check_prerequisites.py")


def _write_feature_json(
    repo: Path, feature_directory: str = "specs/001-my-feature"
) -> None:
    (repo / ".specify" / "feature.json").write_text(
        json.dumps({"feature_directory": feature_directory}, separators=(",", ":"))
        + "\n",
        encoding="utf-8",
    )


def _clean_env() -> dict[str, str]:
    # Delegate to the shared helper so the PATH fix that pins the suite's
    # own interpreter (see parity_helpers.clean_env) applies here too.
    return clean_env()


def _git_init(repo: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"], cwd=repo, check=True
    )
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    subprocess.run(
        ["git", "commit", "--allow-empty", "-m", "init", "-q"], cwd=repo, check=True
    )


@pytest.fixture
def prereq_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "proj"
    repo.mkdir()
    _git_init(repo)
    (repo / ".specify").mkdir()
    _install_scripts(repo)
    return repo


def _py_cmd(repo: Path, *args: str) -> list[str]:
    script = repo / ".specify" / "scripts" / "python" / "check_prerequisites.py"
    return [sys.executable, str(script), *args]


def _repo_copy_py_cmd(repo: Path, *args: str) -> list[str]:
    script = repo / "scripts" / "python" / "check_prerequisites.py"
    return [sys.executable, str(script), *args]


def _bash_cmd(repo: Path, *args: str) -> list[str]:
    script = repo / ".specify" / "scripts" / "bash" / "check-prerequisites.sh"
    return ["bash", str(script), *args]


def _ps_cmd(repo: Path, *args: str) -> list[str]:
    script = repo / ".specify" / "scripts" / "powershell" / "check-prerequisites.ps1"
    return [PWSH, "-NoProfile", "-File", str(script), *args]


def _run(
    cmd: list[str], repo: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        env=env or _clean_env(),
    )


def _json_stdout(result: subprocess.CompletedProcess[str]) -> object:
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    "variant",
    [
        pytest.param("sh", marks=requires_bash),
        pytest.param(
            "ps",
            marks=pytest.mark.skipif(not HAS_PWSH, reason="pwsh not available"),
        ),
        "py",
    ],
)
@pytest.mark.parametrize(
    ("files", "missing"),
    [
        pytest.param(("plan.md",), "spec.md", id="missing-spec"),
        pytest.param(("spec.md",), "plan.md", id="missing-plan"),
        pytest.param(("spec.md", "plan.md"), None, id="complete"),
    ],
)
def test_checklist_requires_spec_and_plan(
    prereq_repo: Path, variant: str, files: tuple[str, ...], missing: str | None
) -> None:
    _write_feature_json(prereq_repo)
    feature = prereq_repo / "specs" / "001-my-feature"
    feature.mkdir(parents=True)
    for filename in files:
        (feature / filename).write_text(f"# {filename}\n", encoding="utf-8")
    checklist_template = prereq_repo / ".specify" / "templates" / "checklist-template.md"
    checklist_template.parent.mkdir()
    checklist_template.write_bytes(b"# Checklist\n")

    template = PROJECT_ROOT / "templates" / "commands" / "checklist.md"
    rendered = IntegrationBase.process_template(
        template.read_text(encoding="utf-8"), "codex", variant
    )
    setup = next(
        line for line in rendered.splitlines() if line.startswith("1. **Setup**: Run ")
    )
    command = shlex.split(setup.split("`", 2)[1])
    json_flag = "-Json" if variant == "ps" else "--json"
    args = command[command.index(json_flag) :]
    command_for_variant = {"sh": _bash_cmd, "ps": _ps_cmd, "py": _py_cmd}[variant]
    result = _run(command_for_variant(prereq_repo, *args), prereq_repo)

    if missing is not None:
        assert result.returncode == 1, result.stdout
        assert f"{missing} not found" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert _json_stdout(result)["TEMPLATE_CONTENT"] == "# Checklist\n"


def test_python_json_preserves_non_ascii_feature_on_legacy_stdout(
    prereq_repo: Path,
) -> None:
    feature = prereq_repo / "specs/001-功能"
    feature.mkdir(parents=True)
    (feature / "plan.md").write_bytes(b"# Plan\r\n")
    _write_feature_json(prereq_repo, "specs/001-功能")
    env = _clean_env()
    env["PYTHONIOENCODING"] = "cp1252"

    result = run(_py_cmd(prereq_repo, "--json"), prereq_repo, env)

    assert result.returncode == 0, result.stderr
    payload = _json_stdout(result)
    assert Path(payload["FEATURE_DIR"]) == feature
    assert payload["AVAILABLE_DOCS"] == []


@pytest.mark.skipif(not HAS_PWSH, reason="pwsh not available")
def test_powershell_json_preserves_non_ascii_feature_on_legacy_stdout(
    prereq_repo: Path,
) -> None:
    feature = prereq_repo / "specs/001-功能"
    feature.mkdir(parents=True)
    (feature / "plan.md").write_bytes(b"# Plan\r\n")
    _write_feature_json(prereq_repo, "specs/001-功能")

    result = run(
        ps_legacy_stdout_cmd(prereq_repo, "check-prerequisites", "-Json"),
        prereq_repo,
        _clean_env(),
    )

    assert result.returncode == 0, result.stderr
    payload = _json_stdout(result)
    assert Path(payload["FEATURE_DIR"]) == feature
    assert payload["AVAILABLE_DOCS"] == []


def _normalize_status_text(text: str) -> str:
    return (
        text.replace("  ✓ ", "  [OK] ")
        .replace("  ✗ ", "  [FAIL] ")
        .replace("\r\n", "\n")
    )


def _normalize_help_text(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace(
        "check-prerequisites.sh", "check_prerequisites.py"
    )
    return "\n".join("" if not line.strip() else line for line in normalized.split("\n"))


@requires_bash
@pytest.mark.parametrize("missing", [False, True], ids=["composed", "missing"])
def test_all_variants_resolve_requested_template(
    prereq_repo: Path, missing: bool
) -> None:
    _write_feature_json(prereq_repo)
    feature = prereq_repo / "specs" / "001-my-feature"
    feature.mkdir(parents=True)
    (feature / "plan.md").write_text("# Plan\n", encoding="utf-8")
    template_name = "missing-template" if missing else "checklist-template"
    expected = install_composition_stack(
        prereq_repo, "checklist-template", "# Checklist\n"
    )

    results = [
        _run(
            _bash_cmd(prereq_repo, "--json", "--template", template_name),
            prereq_repo,
        ),
        _run(
            _py_cmd(prereq_repo, "--json", "--template", template_name),
            prereq_repo,
        ),
    ]
    if HAS_PWSH:
        results.append(
            _run(
                _ps_cmd(prereq_repo, "-Json", "-Template", template_name),
                prereq_repo,
            )
        )

    expected_status = 1 if missing else 0
    assert all(result.returncode == expected_status for result in results)
    if missing:
        assert all(result.stdout == "" for result in results)
    else:
        assert all(
            _json_stdout(result)["TEMPLATE_CONTENT"] == expected
            for result in results
        )


@requires_bash
@pytest.mark.parametrize("missing", [False, True], ids=["composed", "missing"])
def test_all_variants_validate_requested_template_in_text_mode(
    prereq_repo: Path, missing: bool
) -> None:
    _write_feature_json(prereq_repo)
    feature = prereq_repo / "specs" / "001-my-feature"
    feature.mkdir(parents=True)
    (feature / "plan.md").write_text("# Plan\n", encoding="utf-8")
    template_name = "missing-template" if missing else "checklist-template"
    install_composition_stack(
        prereq_repo, "checklist-template", "# Checklist\n"
    )

    results = [
        _run(
            _bash_cmd(prereq_repo, "--template", template_name),
            prereq_repo,
        ),
        _run(
            _py_cmd(prereq_repo, "--template", template_name),
            prereq_repo,
        ),
    ]
    if HAS_PWSH:
        results.append(
            _run(
                _ps_cmd(prereq_repo, "-Template", template_name),
                prereq_repo,
            )
        )

    expected_status = 1 if missing else 0
    assert all(result.returncode == expected_status for result in results)
    if missing:
        assert all(result.stdout == "" for result in results)


@requires_bash
@pytest.mark.parametrize(
    "args",
    [
        ("--json",),
        ("--json", "--include-tasks"),
        ("--json", "--require-tasks", "--include-tasks"),
        ("--json", "--paths-only"),
    ],
)
def test_python_json_output_matches_bash(prereq_repo: Path, args: tuple[str, ...]) -> None:
    feat = prereq_repo / "specs" / "001-my-feature"
    feat.mkdir(parents=True)
    (feat / "plan.md").write_text("# plan\n", encoding="utf-8")
    (feat / "tasks.md").write_text("# tasks\n", encoding="utf-8")
    (feat / "research.md").write_text("# research\n", encoding="utf-8")
    (feat / "data-model.md").write_text("# model\n", encoding="utf-8")
    (feat / "quickstart.md").write_text("# quickstart\n", encoding="utf-8")
    (feat / "contracts" / "v1").mkdir(parents=True)
    _write_feature_json(prereq_repo)

    bash = _run(_bash_cmd(prereq_repo, *args), prereq_repo)
    py = _run(_py_cmd(prereq_repo, *args), prereq_repo)

    assert py.returncode == bash.returncode == 0
    assert py.stderr == bash.stderr == ""
    assert _json_stdout(py) == _json_stdout(bash)


@requires_bash
def test_python_require_spec_matches_bash(prereq_repo: Path) -> None:
    feat = prereq_repo / "specs" / "001-my-feature"
    feat.mkdir(parents=True)
    (feat / "plan.md").write_text("# plan\n", encoding="utf-8")
    (feat / "tasks.md").write_text("# tasks\n", encoding="utf-8")
    _write_feature_json(prereq_repo)

    # spec.md is missing, and without the flag that stays the caller's problem
    bash_without = _run(_bash_cmd(prereq_repo, "--json", "--require-tasks"), prereq_repo)
    py_without = _run(_py_cmd(prereq_repo, "--json", "--require-tasks"), prereq_repo)
    assert py_without.returncode == bash_without.returncode == 0

    # with the flag both variants fail the same way and name the same command
    bash_missing = _run(
        _bash_cmd(prereq_repo, "--json", "--require-spec", "--require-tasks"), prereq_repo
    )
    py_missing = _run(
        _py_cmd(prereq_repo, "--json", "--require-spec", "--require-tasks"), prereq_repo
    )
    assert py_missing.returncode == bash_missing.returncode == 1
    assert py_missing.stderr == bash_missing.stderr
    assert "spec.md not found" in bash_missing.stderr

    # and once the spec exists the flag is satisfied
    (feat / "spec.md").write_text("# spec\n", encoding="utf-8")
    bash_present = _run(
        _bash_cmd(prereq_repo, "--json", "--require-spec", "--require-tasks"), prereq_repo
    )
    py_present = _run(
        _py_cmd(prereq_repo, "--json", "--require-spec", "--require-tasks"), prereq_repo
    )
    assert py_present.returncode == bash_present.returncode == 0
    assert _json_stdout(py_present) == _json_stdout(bash_present)


@pytest.mark.skipif(not HAS_PWSH, reason="pwsh not available")
def test_powershell_require_spec_matches_python(prereq_repo: Path) -> None:
    feat = prereq_repo / "specs" / "001-my-feature"
    feat.mkdir(parents=True)
    (feat / "plan.md").write_text("# plan\n", encoding="utf-8")
    (feat / "tasks.md").write_text("# tasks\n", encoding="utf-8")
    _write_feature_json(prereq_repo)

    # spec.md is missing, and without the flag that stays the caller's problem
    ps_without = _run(_ps_cmd(prereq_repo, "-Json", "-RequireTasks"), prereq_repo)
    py_without = _run(_py_cmd(prereq_repo, "--json", "--require-tasks"), prereq_repo)
    assert ps_without.returncode == py_without.returncode == 0

    # with the flag both variants fail the same way and name the same file
    ps_missing = _run(
        _ps_cmd(prereq_repo, "-Json", "-RequireSpec", "-RequireTasks"), prereq_repo
    )
    py_missing = _run(
        _py_cmd(prereq_repo, "--json", "--require-spec", "--require-tasks"), prereq_repo
    )
    assert ps_missing.returncode == py_missing.returncode == 1
    assert "spec.md not found" in ps_missing.stderr
    assert "spec.md not found" in py_missing.stderr

    # and once the spec exists the flag is satisfied and the payloads agree
    (feat / "spec.md").write_text("# spec\n", encoding="utf-8")
    ps_present = _run(
        _ps_cmd(prereq_repo, "-Json", "-RequireSpec", "-RequireTasks"), prereq_repo
    )
    py_present = _run(
        _py_cmd(prereq_repo, "--json", "--require-spec", "--require-tasks"), prereq_repo
    )
    assert ps_present.returncode == py_present.returncode == 0
    assert _json_stdout(ps_present) == _json_stdout(py_present)


@requires_bash
def test_python_text_output_matches_bash(prereq_repo: Path) -> None:
    feat = prereq_repo / "specs" / "001-my-feature"
    feat.mkdir(parents=True)
    (feat / "plan.md").write_text("# plan\n", encoding="utf-8")
    (feat / "contracts").mkdir()
    _write_feature_json(prereq_repo)

    bash = _run(_bash_cmd(prereq_repo, "--include-tasks"), prereq_repo)
    py = _run(_py_cmd(prereq_repo, "--include-tasks"), prereq_repo)

    assert py.returncode == bash.returncode == 0
    assert py.stderr == bash.stderr == ""
    assert _normalize_status_text(py.stdout) == _normalize_status_text(bash.stdout)


def test_python_text_output_survives_a_legacy_stdout_code_page(
    prereq_repo: Path,
) -> None:
    """Text mode must not crash when stdout cannot encode the status glyphs.

    On Windows sys.stdout falls back to the ANSI code page whenever it is not a
    console — which is every time an agent or a workflow step captures the
    output. U+2713 is unencodable in cp1252, so printing it raised
    UnicodeEncodeError and truncated the report right after "AVAILABLE_DOCS:".
    The ASCII fallback is the rendering these markers already have in-tree
    (Test-FileExists in scripts/powershell/common.ps1, and
    normalize_status_text here).
    """
    feat = prereq_repo / "specs" / "001-my-feature"
    feat.mkdir(parents=True)
    (feat / "plan.md").write_text("# plan\n", encoding="utf-8")
    # research.md is present and the rest are not, so BOTH status markers are
    # produced in the same cp1252 subprocess: U+2713 for the available document
    # and U+2717 for the missing ones. Asserting only one of them would let a
    # fallback that always returned "[FAIL]" pass.
    (feat / "research.md").write_text("# research\n", encoding="utf-8")
    (feat / "contracts").mkdir()  # present but empty -> reported missing
    _write_feature_json(prereq_repo)

    env = _clean_env()
    env["PYTHONIOENCODING"] = "cp1252"
    result = _run(_py_cmd(prereq_repo, "--include-tasks"), prereq_repo, env=env)

    assert result.returncode == 0, result.stderr
    assert "UnicodeEncodeError" not in result.stderr
    assert "AVAILABLE_DOCS:" in result.stdout
    # Every per-document line must still be there, not truncated away by the
    # encode error.
    for doc in (
        "research.md",
        "data-model.md",
        "contracts/",
        "quickstart.md",
        "tasks.md",
    ):
        assert doc in result.stdout, (doc, result.stdout)
    # Both fallback markers, so neither branch of _status_marker can regress.
    assert "[OK] research.md" in result.stdout, result.stdout
    assert "[FAIL] quickstart.md" in result.stdout, result.stdout


@requires_bash
def test_python_help_output_matches_bash(prereq_repo: Path) -> None:
    bash = _run(_bash_cmd(prereq_repo, "--help"), prereq_repo)
    py = _run(_py_cmd(prereq_repo, "--help"), prereq_repo)

    assert py.returncode == bash.returncode == 0
    assert py.stderr == bash.stderr == ""
    assert _normalize_help_text(py.stdout) == _normalize_help_text(bash.stdout)


@requires_bash
def test_python_unknown_option_matches_bash_error_shape(prereq_repo: Path) -> None:
    bash = _run(_bash_cmd(prereq_repo, "--bogus"), prereq_repo)
    py = _run(_py_cmd(prereq_repo, "--bogus"), prereq_repo)

    assert py.returncode == bash.returncode == 1
    assert py.stdout == bash.stdout == ""
    assert py.stderr == bash.stderr


@pytest.mark.skipif(not HAS_PWSH, reason="pwsh not available")
@pytest.mark.parametrize(
    ("py_args", "ps_args"),
    [
        (("--json",), ("-Json",)),
        (("--json", "--include-tasks"), ("-Json", "-IncludeTasks")),
        (
            ("--json", "--require-tasks", "--include-tasks"),
            ("-Json", "-RequireTasks", "-IncludeTasks"),
        ),
        (("--json", "--paths-only"), ("-Json", "-PathsOnly")),
    ],
    ids=[
        "json",
        "json_include_tasks",
        "json_require_tasks_include_tasks",
        "json_paths_only",
    ],
)
def test_python_json_output_matches_powershell(
    prereq_repo: Path, py_args: tuple[str, ...], ps_args: tuple[str, ...]
) -> None:
    feat = prereq_repo / "specs" / "001-my-feature"
    feat.mkdir(parents=True)
    (feat / "plan.md").write_text("# plan\n", encoding="utf-8")
    (feat / "tasks.md").write_text("# tasks\n", encoding="utf-8")
    (feat / "research.md").write_text("# research\n", encoding="utf-8")
    (feat / "data-model.md").write_text("# model\n", encoding="utf-8")
    (feat / "quickstart.md").write_text("# quickstart\n", encoding="utf-8")
    (feat / "contracts" / "v1").mkdir(parents=True)
    _write_feature_json(prereq_repo)

    ps = _run(_ps_cmd(prereq_repo, *ps_args), prereq_repo)
    py = _run(_py_cmd(prereq_repo, *py_args), prereq_repo)

    assert py.returncode == ps.returncode == 0
    assert py.stderr == ps.stderr == ""
    assert _json_stdout(py) == _json_stdout(ps)


@pytest.mark.skipif(not HAS_PWSH, reason="pwsh not available")
def test_powershell_handles_literal_bracketed_feature_directory(
    prereq_repo: Path,
) -> None:
    """JSON and text output must use the literal feature directory."""
    feature_name = "001-my-feature [v2]"
    feat = prereq_repo / "specs" / feature_name
    feat.mkdir(parents=True)
    (feat / "plan.md").write_text("# plan\n", encoding="utf-8")
    (feat / "spec.md").write_text("# spec\n", encoding="utf-8")
    (feat / "tasks.md").write_text("# tasks\n", encoding="utf-8")
    (feat / "research.md").write_text("# research\n", encoding="utf-8")
    (feat / "data-model.md").write_text("# model\n", encoding="utf-8")
    (feat / "quickstart.md").write_text("# quickstart\n", encoding="utf-8")
    (feat / "contracts" / "v1").mkdir(parents=True)
    _write_feature_json(prereq_repo, f"specs/{feature_name}")

    json_result = _run(
        _ps_cmd(
            prereq_repo,
            "-Json",
            "-RequireSpec",
            "-RequireTasks",
            "-IncludeTasks",
        ),
        prereq_repo,
    )
    text_result = _run(
        _ps_cmd(prereq_repo, "-IncludeTasks"),
        prereq_repo,
    )
    paths_only = _run(
        _ps_cmd(prereq_repo, "-Json", "-PathsOnly"),
        prereq_repo,
    )

    assert json_result.returncode == 0, json_result.stderr + json_result.stdout
    data = _json_stdout(json_result)
    assert Path(data["FEATURE_DIR"]) == feat
    assert data["AVAILABLE_DOCS"] == [
        "research.md",
        "data-model.md",
        "contracts/",
        "quickstart.md",
        "tasks.md",
    ]
    assert text_result.returncode == 0, text_result.stderr + text_result.stdout
    for document in (
        "research.md",
        "data-model.md",
        "contracts/",
        "quickstart.md",
        "tasks.md",
    ):
        assert f"[OK] {document}" in _normalize_status_text(text_result.stdout)
    assert paths_only.returncode == 0, paths_only.stderr
    assert Path(_json_stdout(paths_only)["FEATURE_DIR"]) == feat


@pytest.mark.skipif(not HAS_PWSH, reason="pwsh not available")
def test_powershell_does_not_match_wildcard_shaped_feature_neighbor(
    prereq_repo: Path,
) -> None:
    """A bracketed feature directory must not resolve to a matching neighbor."""
    feature_name = "001-my-feature [v2]"
    neighbor = prereq_repo / "specs" / "001-my-feature v"
    neighbor.mkdir(parents=True)
    (neighbor / "plan.md").write_text("# neighbor plan\n", encoding="utf-8")
    _write_feature_json(prereq_repo, f"specs/{feature_name}")

    result = _run(_ps_cmd(prereq_repo, "-Json"), prereq_repo)

    assert result.returncode != 0
    assert "Feature directory not found" in result.stderr


def test_python_repo_copy_script_file_fallback_finds_repo_root(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    outside = tmp_path / "outside"
    repo.mkdir()
    outside.mkdir()
    _git_init(repo)
    (repo / ".specify").mkdir()
    _write_feature_json(repo)
    (repo / "specs" / "001-my-feature").mkdir(parents=True)

    py_dir = repo / "scripts" / "python"
    py_dir.mkdir(parents=True)
    shutil.copy(COMMON_PY, py_dir / "common.py")
    shutil.copy(CHECK_PREREQS_PY, py_dir / "check_prerequisites.py")

    py = _run(_repo_copy_py_cmd(repo, "--json", "--paths-only"), outside)

    assert py.returncode == 0, py.stderr
    assert Path(_json_stdout(py)["REPO_ROOT"]) == repo


def test_python_paths_only_does_not_persist_feature_json(prereq_repo: Path) -> None:
    (prereq_repo / "specs" / "001-my-feature").mkdir(parents=True)
    (prereq_repo / "specs" / "002-other").mkdir(parents=True)
    _write_feature_json(prereq_repo, "specs/001-my-feature")
    feature_json = prereq_repo / ".specify" / "feature.json"
    before = feature_json.read_text(encoding="utf-8")
    env = _clean_env()
    env["SPECIFY_FEATURE_DIRECTORY"] = "specs/002-other"

    py = _run(_py_cmd(prereq_repo, "--json", "--paths-only"), prereq_repo, env=env)

    assert py.returncode == 0, py.stderr
    assert "002-other" in _json_stdout(py)["FEATURE_DIR"]
    assert feature_json.read_text(encoding="utf-8") == before


def test_python_normal_mode_persists_feature_json(prereq_repo: Path) -> None:
    (prereq_repo / "specs" / "001-my-feature").mkdir(parents=True)
    feat = prereq_repo / "specs" / "002-other"
    feat.mkdir(parents=True)
    (feat / "plan.md").write_text("# plan\n", encoding="utf-8")
    _write_feature_json(prereq_repo, "specs/001-my-feature")
    env = _clean_env()
    env["SPECIFY_FEATURE_DIRECTORY"] = "specs/002-other"

    py = _run(_py_cmd(prereq_repo, "--json"), prereq_repo, env=env)

    assert py.returncode == 0, py.stderr
    data = json.loads(
        (prereq_repo / ".specify" / "feature.json").read_text(encoding="utf-8")
    )
    assert data["feature_directory"] == "specs/002-other"


@pytest.mark.skipif(not HAS_PWSH, reason="pwsh not available")
@pytest.mark.parametrize(
    "style",
    [
        "mixed",
        "forward",
        "native",
        "boundary",
        "inside",
        "drive",
        "root",
        "root-slash",
        "root-repeated",
        "root-native",
        "root-mixed",
    ],
)
def test_powershell_persists_local_feature_relative_to_project(
    tmp_path: Path, style: str
) -> None:
    windows_only = ("boundary", "inside", "drive", "root-native", "root-mixed")
    if style in windows_only and sys.platform != "win32":
        pytest.skip("Windows separator handling")
    if style == "drive" and len(tmp_path.drive) != 2:
        pytest.skip("requires a Windows drive letter")

    repo = tmp_path / "original"
    _install_scripts(repo)
    relative = "." if style.startswith("root") else "specs/001-search"
    feature = repo / relative
    feature.mkdir(parents=True, exist_ok=True)
    (feature / "plan.md").write_text("# Plan\n", encoding="utf-8")
    env = _clean_env()
    env["SPECIFY_FEATURE_DIRECTORY"] = {
        "mixed": f"{repo}/{relative}",
        "forward": feature.as_posix() + "/",
        "native": str(feature),
        "boundary": rf"{repo}\\specs\001-search",
        "inside": rf"{tmp_path}\\original\specs\001-search",
        "drive": feature.as_posix().replace(":/", "://", 1),
        "root": str(repo),
        "root-slash": f"{repo}/",
        "root-repeated": f"{repo}//",
        "root-native": f"{repo}\\",
        "root-mixed": rf"{tmp_path}\\original/\/",
    }[style]

    first = _run(_ps_cmd(repo, "-Json"), repo, env)
    assert first.returncode == 0, first.stderr
    saved = json.loads((repo / ".specify/feature.json").read_text(encoding="utf-8"))
    if relative == ".":
        assert saved["feature_directory"] == "."
    else:
        assert Path(saved["feature_directory"]) == Path(relative)

    copy = shutil.copytree(repo, tmp_path / "copy")
    (copy / relative / "research.md").write_text("# Research\n", encoding="utf-8")
    second = _run(_ps_cmd(copy, "-Json"), copy)
    assert second.returncode == 0, second.stderr
    data = _json_stdout(second)
    assert Path(data["FEATURE_DIR"]) == copy / relative
    assert data["AVAILABLE_DOCS"] == ["research.md"]


@pytest.mark.skipif(not HAS_PWSH, reason="pwsh not available")
@pytest.mark.parametrize("separator", ["/", "//"])
def test_powershell_preserves_external_feature_path(
    tmp_path: Path, separator: str
) -> None:
    repo = tmp_path / "project"
    _install_scripts(repo)
    feature = tmp_path / "project-archive" / "specs" / "001-search"
    feature.mkdir(parents=True)
    (feature / "plan.md").write_text("# Plan\n", encoding="utf-8")
    env = _clean_env()
    override = f"{tmp_path.as_posix()}{separator}project-archive/specs/001-search"
    env["SPECIFY_FEATURE_DIRECTORY"] = override

    result = _run(_ps_cmd(repo, "-Json"), repo, env)
    assert result.returncode == 0, result.stderr
    saved = json.loads((repo / ".specify/feature.json").read_text(encoding="utf-8"))
    assert saved["feature_directory"] == override


@requires_bash
def test_persisted_feature_json_is_lexical_when_specs_is_symlink(
    prereq_repo: Path, tmp_path: Path
) -> None:
    """A symlinked specs/ dir must persist "specs/NNN" like Bash does with its
    lexical prefix strip — resolve() would escape the repo and store a
    machine-specific absolute path."""
    real_specs = tmp_path / "real-specs"
    feat = real_specs / "002-other"
    feat.mkdir(parents=True)
    (feat / "plan.md").write_text("# plan\n", encoding="utf-8")
    repo = prereq_repo.resolve()
    try:
        (repo / "specs").symlink_to(real_specs, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not supported on this platform")
    env = _clean_env()
    env["SPECIFY_FEATURE_DIRECTORY"] = str(repo / "specs" / "002-other")
    feature_json = repo / ".specify" / "feature.json"

    bash = _run(_bash_cmd(prereq_repo, "--json"), prereq_repo, env=env)
    assert bash.returncode == 0, bash.stderr
    bash_persisted = json.loads(feature_json.read_text(encoding="utf-8"))
    feature_json.unlink()

    py = _run(_py_cmd(prereq_repo, "--json"), prereq_repo, env=env)
    assert py.returncode == 0, py.stderr
    py_persisted = json.loads(feature_json.read_text(encoding="utf-8"))

    assert py_persisted == bash_persisted
    assert py_persisted["feature_directory"] == "specs/002-other"


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("--json",), "Feature directory not found"),
        (("--json",), "plan.md not found"),
        (("--json", "--require-tasks"), "tasks.md not found"),
    ],
    ids=["missing_feature_context", "missing_plan", "missing_tasks"],
)
def test_python_negative_errors_are_stderr_only(
    tmp_path: Path, args: tuple[str, ...], expected: str
) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    _git_init(repo)
    (repo / ".specify").mkdir()
    _install_scripts(repo)

    if expected in {"plan.md not found", "tasks.md not found"}:
        feat = repo / "specs" / "001-my-feature"
        feat.mkdir(parents=True)
        _write_feature_json(repo)
        if expected == "tasks.md not found":
            (feat / "plan.md").write_text("# plan\n", encoding="utf-8")

    py = _run(_py_cmd(repo, *args), repo)

    assert py.returncode != 0
    assert expected in py.stderr
    assert expected not in py.stdout
    assert py.stdout.strip() == ""


@pytest.mark.parametrize(
    "port",
    [
        pytest.param("bash", marks=requires_bash),
        pytest.param(
            "powershell",
            marks=pytest.mark.skipif(
                not HAS_PWSH, reason="pwsh not available"
            ),
        ),
        pytest.param("python"),
    ],
)
@pytest.mark.parametrize("json_mode", [True, False], ids=["json", "text"])
@pytest.mark.parametrize(
    "plan_state",
    [
        "missing",
        "empty",
        "nonempty",
        "unicode_nonempty",
        "whitespace",
        "crlf_whitespace",
        "unicode_nbsp_em_space",
        "unicode_ideographic_nnbsp",
    ],
)
def test_plan_prerequisite_diagnostics(
    tmp_path: Path, port: str, json_mode: bool, plan_state: str
) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    _git_init(repo)
    (repo / ".specify").mkdir()
    _install_scripts(repo)
    _write_feature_json(repo)
    feature = repo / "specs" / "001-my-feature"
    feature.mkdir(parents=True)
    plan = feature / "plan.md"
    bodies = {
        "empty": b"",
        "nonempty": b"# Plan\n",
        "unicode_nonempty": "\u8ba1\u5212\n".encode("utf-8"),
        "whitespace": b" \t\n",
        "crlf_whitespace": b"\r\n  \t \r\n",
        "unicode_nbsp_em_space": "\u00a0\u2003\n".encode("utf-8"),
        "unicode_ideographic_nnbsp": "\u3000\r\n\u202f\t".encode("utf-8"),
    }
    if plan_state != "missing":
        plan.write_bytes(bodies[plan_state])
        before = plan.stat().st_mtime_ns
    if port == "powershell":
        command = _ps_cmd(repo, *(("-Json",) if json_mode else ()))
    else:
        command_fn = _bash_cmd if port == "bash" else _py_cmd
        command = command_fn(repo, *(("--json",) if json_mode else ()))

    result = _run(command, repo)

    if plan_state not in {"nonempty", "unicode_nonempty"}:
        assert result.returncode == 1
        assert result.stdout == ""
        lines = result.stderr.replace("\\", "/").splitlines()
        diagnostic = "not found" if plan_state == "missing" else "is empty"
        assert lines[0].startswith(f"ERROR: plan.md {diagnostic} in ")
        assert lines[0].endswith("/specs/001-my-feature")
        guidance = (
            "Run /speckit.plan first to create the implementation plan."
            if plan_state == "missing"
            else "Populate it, or remove the empty file and rerun /speckit.plan "
            "with a valid plan template."
        )
        assert lines[1:] == [guidance]
    else:
        assert result.returncode == 0, result.stderr
        if json_mode:
            assert "FEATURE_DIR" in _json_stdout(result)
    if plan_state == "missing":
        assert not plan.exists()
    else:
        assert plan.read_bytes() == bodies[plan_state]
        assert plan.stat().st_mtime_ns == before


@requires_bash
def test_bash_rejects_unicode_whitespace_plan_without_python(
    prereq_repo: Path, tmp_path: Path
) -> None:
    _write_feature_json(prereq_repo)
    feature = prereq_repo / "specs" / "001-my-feature"
    feature.mkdir(parents=True)
    body = "\u00a0\u2003\u3000\r\n".encode("utf-8")
    plan = feature / "plan.md"
    plan.write_bytes(body)
    stub_dir = tmp_path / "stubbin"
    stub_dir.mkdir()
    for name in ("python3", "python", "py"):
        stub = stub_dir / name
        stub.write_text("#!/bin/sh\nexit 49\n", encoding="utf-8")
        stub.chmod(0o755)
    env = _clean_env()
    env["PATH"] = f"{stub_dir}{os.pathsep}{env.get('PATH', '')}"

    result = _run(_bash_cmd(prereq_repo, "--json"), prereq_repo, env=env)

    assert result.returncode == 1
    assert result.stdout == ""
    lines = result.stderr.replace("\\", "/").splitlines()
    assert lines[0].startswith("ERROR: plan.md is empty in ")
    assert lines[0].endswith("/specs/001-my-feature")
    assert plan.read_bytes() == body


@pytest.mark.parametrize(
    "port",
    [
        pytest.param("bash", marks=requires_bash),
        pytest.param(
            "powershell",
            marks=pytest.mark.skipif(
                not (HAS_PWSH or _WINDOWS_POWERSHELL), reason="no PowerShell available"
            ),
        ),
        pytest.param("python"),
    ],
)
@pytest.mark.parametrize("json_mode", [True, False], ids=["json", "text"])
def test_plan_prerequisite_read_error_fails_explicitly(
    tmp_path: Path, port: str, json_mode: bool
) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    _git_init(repo)
    (repo / ".specify").mkdir()
    _install_scripts(repo)
    _write_feature_json(repo)
    feature = repo / "specs" / "001-my-feature"
    feature.mkdir(parents=True)
    body = b"# Existing non-empty plan\n"
    plan = feature / "plan.md"
    plan.write_bytes(body)
    before = plan.stat().st_mtime_ns

    def _lock_windows_file(handle: object, mode_attr: str, length: int) -> None:
        msvcrt = __import__("msvcrt")
        msvcrt.locking(handle.fileno(), getattr(msvcrt, mode_attr), length)  # type: ignore[attr-defined]

    lock_handle = None
    unreadable_by_chmod = False
    try:
        if sys.platform == "win32":
            lock_handle = plan.open("r+b")
            _lock_windows_file(lock_handle, "LK_NBLCK", len(body))
        else:
            plan.chmod(0)
            unreadable_by_chmod = True
            try:
                plan.read_bytes()
            except PermissionError:
                pass
            else:
                plan.chmod(0o600)
                unreadable_by_chmod = False
                pytest.skip("chmod 0 does not restrict reads for current user")

        if port == "powershell":
            command = _ps_cmd(repo, *(("-Json",) if json_mode else ()))
        else:
            command_fn = _bash_cmd if port == "bash" else _py_cmd
            command = command_fn(repo, *(("--json",) if json_mode else ()))

        result = _run(command, repo)
    finally:
        if lock_handle is not None:
            try:
                lock_handle.seek(0)
                _lock_windows_file(lock_handle, "LK_UNLCK", len(body))
            finally:
                lock_handle.close()
        if unreadable_by_chmod:
            plan.chmod(0o600)

    if port == "bash":
        assert result.returncode > 1, result.stderr
    else:
        assert result.returncode == 1, result.stderr
    assert "ERROR: Failed to read " in result.stderr
    assert result.stdout == ""
    assert "plan.md is empty" not in result.stderr
    assert "plan.md not found" not in result.stderr
    assert plan.read_bytes() == body
    assert plan.stat().st_mtime_ns == before


@requires_bash
def test_bash_plan_prerequisite_propagates_grep_read_error(
    prereq_repo: Path, tmp_path: Path
) -> None:
    real_grep = shutil.which("grep")
    assert real_grep is not None
    _write_feature_json(prereq_repo)
    feature = prereq_repo / "specs" / "001-my-feature"
    feature.mkdir(parents=True)
    body = b"# Existing non-empty plan\n"
    plan = feature / "plan.md"
    plan.write_bytes(body)
    before = plan.stat().st_mtime_ns

    shim_dir = tmp_path / "bin"
    shim_dir.mkdir()
    grep_shim = shim_dir / "grep"
    grep_path = str(real_grep).replace("'", "'\\''")
    grep_shim.write_text(
        "#!/bin/sh\n"
        "for arg in \"$@\"; do\n"
        "  case \"$arg\" in\n"
        "    */specs/001-my-feature/plan.md)\n"
        "      echo \"grep: $arg: Input/output error\" >&2\n"
        "      exit 2\n"
        "      ;;\n"
        "  esac\n"
        "done\n"
        f"exec '{grep_path}' \"$@\"\n",
        encoding="utf-8",
        newline="\n",
    )
    grep_shim.chmod(0o755)
    env = _clean_env()
    env["PATH"] = f"{shim_dir}{os.pathsep}{env.get('PATH', '')}"

    result = _run(_bash_cmd(prereq_repo, "--json"), prereq_repo, env=env)

    assert result.returncode == 2
    assert result.stdout == ""
    assert "Input/output error" in result.stderr
    assert "ERROR: Failed to read " in result.stderr
    assert "plan.md is empty" not in result.stderr
    assert plan.read_bytes() == body
    assert plan.stat().st_mtime_ns == before


@requires_bash
@pytest.mark.parametrize("json_mode", [True, False], ids=["json", "text"])
def test_bash_plan_prerequisite_propagates_whitespace_pipeline_error(
    prereq_repo: Path, tmp_path: Path, json_mode: bool
) -> None:
    _write_feature_json(prereq_repo)
    feature = prereq_repo / "specs" / "001-my-feature"
    feature.mkdir(parents=True)
    # Non-ASCII text reaches the whitespace-stripping pipeline rather than
    # taking the printable-ASCII grep fast path.
    body = "\u8ba1\u5212\n".encode("utf-8")
    plan = feature / "plan.md"
    plan.write_bytes(body)
    before = plan.stat().st_mtime_ns

    shim_dir = tmp_path / "bin"
    shim_dir.mkdir()
    wc_shim = shim_dir / "wc"
    wc_shim.write_text(
        "#!/bin/sh\n"
        "cat >/dev/null\n"
        "echo 'wc: Input/output error' >&2\n"
        "exit 2\n",
        encoding="utf-8",
        newline="\n",
    )
    wc_shim.chmod(0o755)
    env = _clean_env()
    env["PATH"] = f"{shim_dir}{os.pathsep}{env.get('PATH', '')}"

    result = _run(
        _bash_cmd(prereq_repo, *(("--json",) if json_mode else ())),
        prereq_repo,
        env=env,
    )

    assert result.returncode == 2
    assert result.stdout == ""
    assert "wc: Input/output error" in result.stderr
    assert "ERROR: Failed to read " in result.stderr
    assert "plan.md is empty" not in result.stderr
    assert plan.read_bytes() == body
    assert plan.stat().st_mtime_ns == before


def test_python_branch_falls_back_to_feature_dir_basename(prereq_repo: Path) -> None:
    (prereq_repo / "specs" / "001-my-feature").mkdir(parents=True)
    _write_feature_json(prereq_repo)

    py = _run(_py_cmd(prereq_repo, "--json", "--paths-only"), prereq_repo)

    assert py.returncode == 0, py.stderr
    assert _json_stdout(py)["BRANCH"] == "001-my-feature"


class TestGetInvokeSeparatorTolerance:
    """`get_invoke_separator` must fall back to "." for an unusable
    `integration.json`, matching its bash and PowerShell twins.

    The bash twin tries jq -> python3 -> awk and keeps its `separator="."`
    default on any parse failure; the PowerShell twin likewise returns ".".
    The Python twin instead indexed the parsed value directly, so two shapes
    escaped its `except (OSError, json.JSONDecodeError)`:

      * a non-mapping top level (`[]`, `"forge"`, `42`, `null`) is valid JSON,
        so JSONDecodeError never fires and `.get()` raised AttributeError;
      * a non-UTF-8 file raises UnicodeDecodeError -- a ValueError, not an
        OSError. Realistic on Windows, where PowerShell 5.1's `Out-File`/`>`
        default to UTF-16.

    The sibling `read_feature_json_feature_directory` in the same module
    already guards both.
    """

    @staticmethod
    def _load_common():
        import importlib.util

        spec = importlib.util.spec_from_file_location("_speckit_common_py", COMMON_PY)
        module = importlib.util.module_from_spec(spec)
        # Register before exec: the module defines @dataclass types, and
        # dataclasses resolves cls.__module__ through sys.modules.
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:  # pragma: no cover - defensive cleanup
            sys.modules.pop(spec.name, None)
            raise
        return module

    def _repo(self, tmp_path: Path, body: str | bytes) -> Path:
        (tmp_path / ".specify").mkdir(parents=True, exist_ok=True)
        target = tmp_path / ".specify" / "integration.json"
        if isinstance(body, bytes):
            target.write_bytes(body)
        else:
            target.write_text(body, encoding="utf-8")
        return tmp_path

    @pytest.mark.parametrize(
        "body", ["[]", '[{"a": 1}]', '"forge"', "42", "true", "null"]
    )
    def test_non_mapping_integration_json_falls_back(self, tmp_path: Path, body: str):
        common = self._load_common()
        assert common.get_invoke_separator(self._repo(tmp_path, body)) == "."

    def test_non_utf8_integration_json_falls_back(self, tmp_path: Path):
        common = self._load_common()
        raw = '{"default_integration": "forge"}'.encode("utf-16")
        assert common.get_invoke_separator(self._repo(tmp_path, raw)) == "."

    def test_hyphen_separator_is_still_honoured(self, tmp_path: Path):
        """Regression guard: the real feature must keep working."""
        common = self._load_common()
        body = json.dumps({
            "default_integration": "droid",
            "integration_settings": {"droid": {"invoke_separator": "-"}},
        })
        assert common.get_invoke_separator(self._repo(tmp_path, body)) == "-"


@pytest.mark.skipif(
    not HAS_PWSH, reason="pwsh not available"
)
def test_powershell_text_output_lists_available_docs(prereq_repo: Path) -> None:
    """Text mode must print a status line per document, like the twins.

    `Test-FileExists` / `Test-DirHasFiles` report their line with `Write-Output`
    and ALSO `return $true/$false`, both on the Success stream. The callers piped
    the whole call to `| Out-Null` to discard the boolean, which discarded the
    report line too — so `AVAILABLE_DOCS:` was emitted with nothing under it
    while the bash and Python twins list every document.
    """
    feat = prereq_repo / "specs" / "001-my-feature"
    feat.mkdir(parents=True)
    (feat / "plan.md").write_text("# plan\n", encoding="utf-8")
    (feat / "research.md").write_text("# research\n", encoding="utf-8")
    _write_feature_json(prereq_repo)

    ps = _run(_ps_cmd(prereq_repo, "-IncludeTasks"), prereq_repo)

    assert ps.returncode == 0, ps.stderr
    assert "AVAILABLE_DOCS:" in ps.stdout
    for doc in (
        "research.md",
        "data-model.md",
        "contracts/",
        "quickstart.md",
        "tasks.md",
    ):
        assert doc in ps.stdout, (doc, ps.stdout)
    # The existing file reports [OK], the missing ones [FAIL].
    assert "[OK] research.md" in _normalize_status_text(ps.stdout), ps.stdout
    assert "[FAIL] quickstart.md" in _normalize_status_text(ps.stdout), ps.stdout
