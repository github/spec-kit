"""resolve-template reports the resolved project root (#5929).

``/speckit-specify`` creates ``specs/<feature>/`` and ``.specify/feature.json``
itself, so it needs the project root from the shared resolver instead of
assuming the agent's cwd is that root. In a monorepo the cwd is often the git
toplevel while ``.specify/`` lives in a member project, selected either by
``SPECIFY_INIT_DIR`` or by being the nearest ancestor containing ``.specify/``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from tests.conftest import requires_bash
from tests.parity_helpers import (
    bash_cmd,
    clean_env,
    install_scripts,
    json_stdout,
    ps_cmd,
    py_cmd,
    run,
)
from tests.powershell_helpers import HAS_PWSH

SCRIPT = "resolve-template"
TEMPLATE = "spec-template"

ROUTES = [
    pytest.param("python", id="python"),
    pytest.param("bash", marks=requires_bash, id="bash"),
    pytest.param(
        "powershell",
        marks=pytest.mark.skipif(not HAS_PWSH, reason="pwsh not available"),
        id="powershell",
    ),
]


def _make_monorepo(tmp_path: Path) -> tuple[Path, Path]:
    """Git-root-like directory with one member project that owns ``.specify/``."""
    mono = tmp_path / "mono"
    member = mono / "apps" / "api"
    (member / ".specify" / "templates").mkdir(parents=True)
    # newline="\n": write_text() would otherwise emit CRLF on Windows and the
    # resolvers preserve template bytes.
    (member / ".specify" / "templates" / f"{TEMPLATE}.md").write_text(
        "# Spec\n", encoding="utf-8", newline="\n"
    )
    install_scripts(member, SCRIPT)
    return mono, member


def _command(route: str, member: Path) -> list[str]:
    if route == "bash":
        return bash_cmd(member, SCRIPT, TEMPLATE, "--json")
    if route == "powershell":
        return ps_cmd(member, SCRIPT, TEMPLATE, "-Json")
    return py_cmd(member, SCRIPT, TEMPLATE, "--json")


def _env(route: str, **extra: str) -> dict[str, str]:
    env = clean_env()
    env["SPECKIT_PYTHON_EXECUTABLE"] = sys.executable
    env.update(extra)
    return env


@pytest.mark.parametrize("route", ROUTES)
def test_project_root_honors_specify_init_dir_from_git_root(tmp_path, route):
    mono, member = _make_monorepo(tmp_path)

    result = run(
        _command(route, member),
        mono,
        _env(route, SPECIFY_INIT_DIR=os.path.join("apps", "api")),
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    payload = json_stdout(result)
    assert os.path.samefile(payload["PROJECT_ROOT"], member)
    assert os.path.isabs(payload["PROJECT_ROOT"])
    assert payload["TEMPLATE_CONTENT"] == "# Spec\n"


@pytest.mark.parametrize("route", ROUTES)
def test_project_root_is_nearest_specify_dir_from_nested_cwd(tmp_path, route):
    _, member = _make_monorepo(tmp_path)
    nested = member / "src" / "deep"
    nested.mkdir(parents=True)

    result = run(_command(route, member), nested, _env(route), timeout=30)

    assert result.returncode == 0, result.stderr
    assert os.path.samefile(json_stdout(result)["PROJECT_ROOT"], member)


@pytest.mark.parametrize("route", ROUTES)
def test_invalid_specify_init_dir_errors_without_project_root(tmp_path, route):
    """A bad override must fail loudly, never fall back to the cwd or git root."""
    mono, member = _make_monorepo(tmp_path)

    result = run(
        _command(route, member),
        mono,
        _env(route, SPECIFY_INIT_DIR=os.path.join("apps", "missing")),
        timeout=30,
    )

    assert result.returncode != 0
    assert result.stdout == ""
    assert "SPECIFY_INIT_DIR" in result.stderr


def _fake_cygpath(tmp_path: Path, body: str) -> dict[str, str]:
    """Env with a stand-in ``cygpath`` first on PATH, to exercise the Git Bash branch."""
    shim_dir = tmp_path / "shim"
    shim_dir.mkdir()
    shim = shim_dir / "cygpath"
    shim.write_text("#!/bin/sh\n" + body, encoding="utf-8", newline="\n")
    shim.chmod(0o755)
    env = _env("bash")
    env["PATH"] = f"{shim_dir}{os.pathsep}{env['PATH']}"
    return env


@requires_bash
@pytest.mark.skipif(sys.platform == "win32", reason="uses a POSIX shell shim for cygpath")
def test_bash_reports_native_project_root_when_cygpath_is_available(tmp_path):
    """Git for Windows emits shell-local roots (/tmp/...); native file tools need C:/..."""
    mono, member = _make_monorepo(tmp_path)
    env = _fake_cygpath(tmp_path, 'printf "C:/native%s\\n" "$(eval echo \\${$#})"\n')

    result = run(_command("bash", member), mono, dict(env, SPECIFY_INIT_DIR="apps/api"), timeout=30)

    assert result.returncode == 0, result.stderr
    root = json_stdout(result)["PROJECT_ROOT"]
    assert root.startswith("C:/native/")
    assert root.endswith("/apps/api")


@requires_bash
@pytest.mark.skipif(sys.platform == "win32", reason="uses a POSIX shell shim for cygpath")
def test_bash_keeps_raw_project_root_when_cygpath_fails(tmp_path):
    mono, member = _make_monorepo(tmp_path)
    env = _fake_cygpath(tmp_path, "exit 1\n")

    result = run(_command("bash", member), mono, dict(env, SPECIFY_INIT_DIR="apps/api"), timeout=30)

    assert result.returncode == 0, result.stderr
    assert os.path.samefile(json_stdout(result)["PROJECT_ROOT"], member)
