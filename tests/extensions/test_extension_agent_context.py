"""Tests for the bundled ``agent-context`` extension and related plumbing."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from specify_cli import (
    save_init_options,
)
from specify_cli.agents import CommandRegistrar
from tests.conftest import requires_bash
from tests.powershell_helpers import PWSH
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
EXT_DIR = PROJECT_ROOT / "extensions" / "agent-context"
BASH = shutil.which("bash")


def _write_ext_config(project_root: Path, **overrides: object) -> None:
    """Write a minimal agent-context extension config directly.

    The CLI no longer owns the extension config — the bundled extension does —
    so tests write it themselves rather than going through any CLI helper.
    """
    cfg: dict = {
        "context_file": overrides.get("context_file", ""),
        "context_files": overrides.get("context_files", []),
        "context_markers": overrides.get(
            "context_markers",
            {
                "start": "<!-- SPECKIT START -->",
                "end": "<!-- SPECKIT END -->",
            },
        ),
    }
    path = (
        project_root
        / ".specify"
        / "extensions"
        / "agent-context"
        / "agent-context-config.yml"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(cfg, default_flow_style=False, sort_keys=False),
        encoding="utf-8",
    )


# ── Bundled extension layout ─────────────────────────────────────────────────


class TestExtensionLayout:
    """The bundled agent-context extension ships a complete package."""

    def test_extension_yml_exists(self):
        assert (EXT_DIR / "extension.yml").is_file()

    def test_extension_yml_has_required_fields(self):
        manifest = yaml.safe_load((EXT_DIR / "extension.yml").read_text())
        assert manifest["extension"]["id"] == "agent-context"
        assert manifest["extension"]["name"] == "Coding Agent Context"
        assert manifest["extension"]["author"] == "spec-kit-core"
        # Provides at least the manual update command
        commands = {c["name"] for c in manifest["provides"]["commands"]}
        assert "speckit.agent-context.update" in commands

    def test_readme_exists(self):
        readme = EXT_DIR / "README.md"
        assert readme.is_file()
        text = readme.read_text(encoding="utf-8")
        assert "Coding Agent Context Extension" in text

    def test_config_template_exists(self):
        cfg = EXT_DIR / "agent-context-config.yml"
        assert cfg.is_file()
        parsed = yaml.safe_load(cfg.read_text(encoding="utf-8"))
        assert "context_file" in parsed
        assert "context_markers" in parsed

    def test_command_file_exists(self):
        cmd = EXT_DIR / "commands" / "speckit.agent-context.update.md"
        assert cmd.is_file()
        assert "agent-context-config.yml" in cmd.read_text(encoding="utf-8")

    def test_command_file_documents_context_file_constraints(self):
        text = (
            EXT_DIR / "commands" / "speckit.agent-context.update.md"
        ).read_text(encoding="utf-8")
        assert "context file(s)" in text
        assert "Windows drive paths" in text
        assert "backslash separators" in text

    def test_bundled_scripts_exist(self):
        assert (EXT_DIR / "scripts" / "bash" / "update-agent-context.sh").is_file()
        assert (EXT_DIR / "scripts" / "powershell" / "update-agent-context.ps1").is_file()

    def test_bash_script_reads_extension_config(self):
        text = (EXT_DIR / "scripts" / "bash" / "update-agent-context.sh").read_text(
            encoding="utf-8"
        )
        # The script must consult the extension config, not init-options.json
        assert "agent-context-config.yml" in text
        assert "context_file" in text
        assert "context_markers" in text


# ── Catalog registration ─────────────────────────────────────────────────────


class TestCatalogEntry:
    def test_catalog_lists_agent_context_as_bundled(self):
        catalog = json.loads(
            (PROJECT_ROOT / "extensions" / "catalog.json").read_text(encoding="utf-8")
        )
        entry = catalog["extensions"]["agent-context"]
        assert entry["bundled"] is True
        assert entry["id"] == "agent-context"
        assert entry["author"] == "spec-kit-core"




def _install_agent_context_config(project_root: Path, **overrides: object) -> None:
    _write_ext_config(project_root, **overrides)
    # Mirror the real install layout: the extension ships its own
    # agent->context-file defaults map alongside the config. Self-seeding
    # tests depend on it, so require it to exist and always copy it rather
    # than silently skipping when it is missing.
    defaults_src = EXT_DIR / "agent-context-defaults.json"
    assert defaults_src.is_file(), (
        f"bundled agent-context defaults map missing: {defaults_src}"
    )
    defaults_dst = (
        project_root
        / ".specify"
        / "extensions"
        / "agent-context"
        / "agent-context-defaults.json"
    )
    defaults_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(defaults_src, defaults_dst)


def _bash_posix_path(path: Path) -> str:
    """Convert a Windows path to the POSIX form used by the available bash."""
    resolved = str(path.resolve())
    if os.name != "nt":
        return resolved

    if BASH:
        converted = subprocess.run(
            [
                BASH,
                "-lc",
                "command -v cygpath >/dev/null 2>&1 && cygpath -u \"$1\"",
                "bash",
                resolved,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if converted.returncode == 0 and converted.stdout.strip():
            return converted.stdout.strip()

    drive = path.drive.rstrip(":").lower()
    posix = path.as_posix()
    return f"/mnt/{drive}{posix[2:]}" if drive else posix


def _ensure_test_python_on_path(project_root: Path) -> Path:
    """Create python/python3 shims that run the current pytest interpreter."""
    shim_dir = project_root / ".test-python-bin"
    shim_dir.mkdir(exist_ok=True)
    python_exe = Path(sys.executable).resolve()
    shell_python = _bash_posix_path(python_exe)

    for name in ("python", "python3"):
        shell_shim = shim_dir / name
        shell_shim.write_text(
            f"#!/usr/bin/env sh\nexec {shlex_quote(shell_python)} \"$@\"\n",
            encoding="utf-8",
            newline="\n",
        )
        shell_shim.chmod(0o755)

        if os.name == "nt":
            cmd_shim = shim_dir / f"{name}.cmd"
            cmd_shim.write_text(
                f'@echo off\r\n"{python_exe}" %*\r\n',
                encoding="utf-8",
            )

    return shim_dir


def _current_pythonpath() -> str:
    """Return sys.path entries needed by child script interpreters."""
    entries = [
        entry
        for entry in sys.path
        if isinstance(entry, str) and entry
    ]
    existing = os.environ.get("PYTHONPATH")
    if existing:
        entries.extend(entry for entry in existing.split(os.pathsep) if entry)
    return os.pathsep.join(dict.fromkeys(entries))


def _bundled_script_env(
    project_root: Path,
    *,
    for_bash: bool = False,
    speckit_python: str | None = None,
) -> dict[str, str]:
    env = os.environ.copy()
    shim_dir = _ensure_test_python_on_path(project_root)
    env["PATH"] = str(shim_dir) + os.pathsep + env.get("PATH", "")
    env["SPECKIT_PYTHON"] = (
        speckit_python
        if speckit_python is not None
        else (_bash_posix_path(Path(sys.executable)) if for_bash else sys.executable)
    )
    pythonpath = _current_pythonpath()
    if pythonpath:
        env["PYTHONPATH"] = pythonpath
    return env


def _run_bash_agent_context_script(
    project_root: Path,
    *,
    speckit_python: str | None = None,
) -> subprocess.CompletedProcess:
    script = EXT_DIR / "scripts" / "bash" / "update-agent-context.sh"
    env = _bundled_script_env(
        project_root,
        for_bash=True,
        speckit_python=speckit_python,
    )
    if os.name == "nt":
        root = _bash_posix_path(project_root)
        script_path = _bash_posix_path(script)
        shim_dir = _bash_posix_path(_ensure_test_python_on_path(project_root))
        command = (
            f"export PATH={shlex_quote(shim_dir)}:\"$PATH\"; "
            f"cd {shlex_quote(root)} && {shlex_quote(script_path)}"
        )
        return subprocess.run(
            [BASH, "-lc", command],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
    return subprocess.run(
        [BASH, str(script)],
        cwd=project_root,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def shlex_quote(value: str) -> str:
    return "'" + value.replace("'", "'\"'\"'") + "'"


def _run_powershell_agent_context_script(
    project_root: Path,
) -> subprocess.CompletedProcess:
    script = EXT_DIR / "scripts" / "powershell" / "update-agent-context.ps1"
    env = _bundled_script_env(project_root)
    return subprocess.run(
        [
            PWSH,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
        ],
        cwd=project_root,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _run_powershell_agent_context_script_with_env(
    project_root: Path,
    *,
    speckit_python: str,
) -> subprocess.CompletedProcess:
    script = EXT_DIR / "scripts" / "powershell" / "update-agent-context.ps1"
    env = _bundled_script_env(project_root, speckit_python=speckit_python)
    return subprocess.run(
        [
            PWSH,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
        ],
        cwd=project_root,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


class TestBundledUpdaterPathValidation:
    def test_bundled_script_env_makes_yaml_importable(self, tmp_path):
        env = _bundled_script_env(tmp_path)

        result = subprocess.run(
            [env["SPECKIT_PYTHON"], "-c", "import yaml"],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 0, result.stderr + result.stdout

    @requires_bash
    def test_bash_script_trims_context_file_fallback(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(
            project,
            context_file="  AGENTS.md  ",
            context_files=[],
        )

        result = _run_bash_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        assert "agent-context: updated AGENTS.md" in (result.stderr + result.stdout)
        assert (project / "AGENTS.md").exists()
        assert not (project / "  AGENTS.md  ").exists()

    @requires_bash
    def test_bash_script_rejects_symlink_escape(self, tmp_path):
        project = tmp_path / "project"
        outside = tmp_path / "outside"
        project.mkdir()
        outside.mkdir()
        _install_agent_context_config(
            project,
            context_file="AGENTS.md",
            context_files=["link/out.md"],
        )

        if os.name == "nt":
            root = _bash_posix_path(tmp_path)
            create_link = subprocess.run(
                [
                    BASH,
                    "-lc",
                    f"ln -s {shlex_quote(root + '/outside')} "
                    f"{shlex_quote(root + '/project/link')}",
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if create_link.returncode != 0:
                pytest.skip(f"symlink unavailable: {create_link.stderr}")
        else:
            try:
                (project / "link").symlink_to(outside, target_is_directory=True)
            except OSError as exc:
                pytest.skip(f"symlink unavailable: {exc}")

        result = _run_bash_agent_context_script(project)

        assert result.returncode == 1
        assert "resolves outside the project root" in result.stderr
        assert not (outside / "out.md").exists()

    @requires_bash
    def test_bash_script_deduplicates_context_files_in_order(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        duplicate = "agents.md" if os.name == "nt" else "AGENTS.md"
        _install_agent_context_config(
            project,
            context_file="AGENTS.md",
            context_files=["AGENTS.md", "CLAUDE.md", duplicate],
        )

        result = _run_bash_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        output = result.stderr + result.stdout
        assert output.count("agent-context: updated AGENTS.md") == 1
        assert output.count("agent-context: updated CLAUDE.md") == 1
        assert "agent-context: updated agents.md" not in output

    @requires_bash
    def test_bash_script_discovers_nested_plan(self, tmp_path):
        """Plan discovery recurses into scoped layouts (#3024)."""
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(
            project,
            context_file="AGENTS.md",
            context_files=[],
        )
        plan = project / "specs" / "scope" / "001-feature" / "plan.md"
        plan.parent.mkdir(parents=True)
        plan.write_text("# Plan\n", encoding="utf-8")

        result = _run_bash_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        text = (project / "AGENTS.md").read_text(encoding="utf-8")
        # The old one-level glob (specs/*/plan.md) would find nothing here, so no
        # "at" line would be emitted. Normalize separators before matching: on
        # MSYS bash the emitted path may be absolute with backslashes.
        assert "specs/scope/001-feature/plan.md" in text.replace("\\", "/")

    @requires_bash
    def test_bash_script_falls_back_from_invalid_speckit_python(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(
            project,
            context_file="AGENTS.md",
            context_files=["AGENTS.md"],
        )

        result = _run_bash_agent_context_script(
            project,
            speckit_python="/definitely/missing/python",
        )

        assert result.returncode == 0, result.stderr + result.stdout
        assert "agent-context: updated AGENTS.md" in (result.stderr + result.stdout)
        assert (project / "AGENTS.md").exists()

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    def test_powershell_script_rejects_backslash_context_files(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(
            project,
            context_file="AGENTS.md",
            context_files=["nested\\AGENTS.md"],
        )

        result = _run_powershell_agent_context_script(project)

        assert result.returncode == 1
        assert "must not contain backslash separators" in (
            result.stderr + result.stdout
        )
        assert not (project / "nested" / "AGENTS.md").exists()

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    def test_powershell_script_rejects_drive_qualified_context_files(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(
            project,
            context_file="AGENTS.md",
            context_files=["C:tmp/outside.md"],
        )

        result = _run_powershell_agent_context_script(project)

        assert result.returncode == 1
        assert "must be project-relative paths" in (result.stderr + result.stdout)
        assert not (project / "tmp" / "outside.md").exists()

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    def test_powershell_script_deduplicates_context_files_in_order(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        duplicate = "agents.md" if os.name == "nt" else "AGENTS.md"
        _install_agent_context_config(
            project,
            context_file="AGENTS.md",
            context_files=["AGENTS.md", "CLAUDE.md", duplicate],
        )

        result = _run_powershell_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        output = result.stderr + result.stdout
        assert output.count("agent-context: updated AGENTS.md") == 1
        assert output.count("agent-context: updated CLAUDE.md") == 1
        assert "agent-context: updated agents.md" not in output

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    def test_powershell_script_discovers_nested_plan(self, tmp_path):
        """Plan discovery recurses into scoped layouts and emits relative paths (#3024)."""
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(
            project,
            context_file="AGENTS.md",
            context_files=[],
        )
        plan = project / "specs" / "scope" / "001-feature" / "plan.md"
        plan.parent.mkdir(parents=True)
        plan.write_text("# Plan\n", encoding="utf-8")

        result = _run_powershell_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        text = (project / "AGENTS.md").read_text(encoding="utf-8")
        assert "at specs/scope/001-feature/plan.md" in text

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    def test_powershell_script_falls_back_from_invalid_speckit_python(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(
            project,
            context_file="AGENTS.md",
            context_files=["AGENTS.md"],
        )

        result = _run_powershell_agent_context_script_with_env(
            project,
            speckit_python=str(project / "missing-python"),
        )

        assert result.returncode == 0, result.stderr + result.stdout
        assert "agent-context: updated AGENTS.md" in (result.stderr + result.stdout)
        assert (project / "AGENTS.md").exists()

    @pytest.mark.skipif(
        PWSH is None or os.name != "nt",
        reason="Windows PowerShell junction test requires Windows",
    )
    def test_powershell_script_rejects_junction_escape(self, tmp_path):
        project = tmp_path / "project"
        outside = tmp_path / "outside"
        project.mkdir()
        outside.mkdir()
        _install_agent_context_config(
            project,
            context_file="AGENTS.md",
            context_files=["link/out.md"],
        )

        create_link = subprocess.run(
            [
                PWSH,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                (
                    "New-Item -ItemType Junction "
                    f"-Path {str(project / 'link')!r} "
                    f"-Target {str(outside)!r} | Out-Null"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if create_link.returncode != 0:
            pytest.skip(f"junction unavailable: {create_link.stderr}")

        result = _run_powershell_agent_context_script(project)

        assert result.returncode == 1
        assert "resolves outside the project root" in (result.stderr + result.stdout)
        assert not (outside / "out.md").exists()


# ── CLI does not resolve agent context placeholders ──────────────────────────


class TestSkillPlaceholderContextResolution:
    """The CLI no longer resolves any ``__CONTEXT_FILE__`` placeholder.

    Agent context files are owned entirely by the opt-in agent-context
    extension, so the CLI neither reads integration metadata nor the
    extension config when rendering commands/skills.
    """

    def test_cli_does_not_resolve_context_placeholder(self, tmp_path):
        content = CommandRegistrar.resolve_skill_placeholders(
            "codex",
            {},
            "Read __CONTEXT_FILE__",
            tmp_path,
        )
        assert content == "Read __CONTEXT_FILE__"

    def test_extension_config_does_not_influence_resolution(self, tmp_path):
        # Even a populated extension config must not influence resolution.
        _write_ext_config(
            tmp_path,
            context_file="FROM_CONFIG.md",
            context_files=["ALSO_CONFIG.md"],
        )

        content = CommandRegistrar.resolve_skill_placeholders(
            "claude",
            {},
            "Read __CONTEXT_FILE__",
            tmp_path,
        )
        assert "FROM_CONFIG.md" not in content
        assert "ALSO_CONFIG.md" not in content
        assert content == "Read __CONTEXT_FILE__"


# ── CLI no longer owns the agent-context extension config ────────────────────


class TestCliDoesNotManageExtensionConfig:
    """The Python codebase must not read or write the extension config."""

    def test_config_helpers_are_removed(self):
        import specify_cli

        for name in (
            "_load_agent_context_config",
            "_save_agent_context_config",
            "_update_agent_context_config_file",
            "_AGENT_CTX_EXT_CONFIG",
        ):
            assert not hasattr(specify_cli, name), name

    def test_no_agent_context_config_symbols_in_source(self):
        src = PROJECT_ROOT / "src" / "specify_cli"
        offenders = []
        for path in src.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if "agent-context-config" in text or "agent_context_config" in text:
                offenders.append(str(path.relative_to(PROJECT_ROOT)))
        assert not offenders, offenders

    def test_update_init_options_does_not_create_ext_config(self, tmp_path):
        from specify_cli.integrations import INTEGRATION_REGISTRY
        from specify_cli.integrations._helpers import (
            _update_init_options_for_integration,
        )

        _update_init_options_for_integration(
            tmp_path, INTEGRATION_REGISTRY["claude"], script_type="sh"
        )

        cfg = (
            tmp_path
            / ".specify"
            / "extensions"
            / "agent-context"
            / "agent-context-config.yml"
        )
        assert not cfg.exists()

    def test_clear_init_options_does_not_create_ext_config(self, tmp_path):
        from specify_cli.integrations._helpers import (
            _clear_init_options_for_integration,
        )

        save_init_options(tmp_path, {"integration": "claude", "ai": "claude"})
        _clear_init_options_for_integration(tmp_path, "claude")

        cfg = (
            tmp_path
            / ".specify"
            / "extensions"
            / "agent-context"
            / "agent-context-config.yml"
        )
        assert not cfg.exists()


# ── Extension self-seeds its target from the active integration ──────────────


class TestExtensionSelfSeed:
    """When its own config declares no target, the bundled extension derives
    the context file from the active integration using its OWN bundled
    agent->context-file defaults map (no Specify CLI dependency)."""

    @requires_bash
    def test_bash_script_self_seeds_from_active_integration(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        # Config present but empty — no context_file / context_files.
        _install_agent_context_config(project, context_file="", context_files=[])
        # Active integration recorded in init-options.json (codex -> AGENTS.md).
        save_init_options(project, {"integration": "codex", "ai": "codex"})

        result = _run_bash_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        assert "agent-context: updated AGENTS.md" in (result.stderr + result.stdout)
        assert (project / "AGENTS.md").exists()
        assert "<!-- SPECKIT START -->" in (
            project / "AGENTS.md"
        ).read_text(encoding="utf-8")

    @requires_bash
    def test_bash_script_nothing_to_do_without_integration(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(project, context_file="", context_files=[])

        result = _run_bash_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        assert "nothing to do" in (result.stderr + result.stdout)


_MDC_CONTEXT_FILE = ".cursor/rules/specify-rules.mdc"

_MDC_INDENTED_TRUE_ONLY = (
    "---\ndescription: |\n  Cursor reads this key:\n    alwaysApply: true\n---\n\nUser notes\n"
)
_MDC_INDENTED_TRUE_ONLY_REPAIRED = (
    "---\ndescription: |\n  Cursor reads this key:\n    alwaysApply: true\n"
    "alwaysApply: true\n---\n"
)
_MDC_INDENTED_AND_TOP_LEVEL_FALSE = (
    "---\ndescription: |\n  Disabled example:\n    alwaysApply: false\n"
    "alwaysApply: false\n---\n\nUser notes\n"
)
_MDC_INDENTED_AND_TOP_LEVEL_FALSE_REPAIRED = (
    "---\ndescription: |\n  Disabled example:\n    alwaysApply: false\n"
    "alwaysApply: true\n---\n"
)
_MDC_NESTED_ALIASES = "l0: &l0 [x, x]\n" + "".join(
    f"l{i}: &l{i} [*l{i - 1}, *l{i - 1}]\n" for i in range(1, 40)
)

_MDC_NESTED_MERGES = "m0: &m0 {x: 1}\n" + "".join(
    f"m{i}: &m{i} {{<<: [*m{i - 1}, *m{i - 1}]}}\n" for i in range(1, 40)
)

_MDC_ROOT_KEY_CASES = [
    pytest.param(
        _MDC_INDENTED_TRUE_ONLY,
        _MDC_INDENTED_TRUE_ONLY_REPAIRED,
        id="indented-true-only",
    ),
    pytest.param(
        _MDC_INDENTED_AND_TOP_LEVEL_FALSE,
        _MDC_INDENTED_AND_TOP_LEVEL_FALSE_REPAIRED,
        id="indented-and-top-level-false",
    ),
    pytest.param(
        "---\n  description: Rules\n  alwaysApply: true\n---\n\nUser notes\n",
        "---\n  description: Rules\n  alwaysApply: true\n---\n",
        id="indented-root-true",
    ),
    pytest.param(
        "---\n  description: Rules\n  alwaysApply: false\n---\n\nUser notes\n",
        "---\n  description: Rules\n  alwaysApply: true\n---\n",
        id="indented-root-false",
    ),
    pytest.param(
        "---\n  description: Rules\n---\n\nUser notes\n",
        "---\n  description: Rules\n  alwaysApply: true\n---\n",
        id="indented-root-missing",
    ),
    pytest.param(
        "---\n  description: |\n    Cursor reads this key:\n      alwaysApply: true\n"
        "---\n\nUser notes\n",
        "---\n  description: |\n    Cursor reads this key:\n      alwaysApply: true\n"
        "  alwaysApply: true\n---\n",
        id="indented-root-and-block-scalar",
    ),
    pytest.param(
        "---\n&rules\n  description: Rules\n  alwaysApply: false\n---\n\nUser notes\n",
        "---\n&rules\n  description: Rules\n  alwaysApply: true\n---\n",
        id="anchored-root-false",
    ),
    pytest.param(
        "---\n!!map\n  description: Rules\n  alwaysApply: true\n---\n\nUser notes\n",
        "---\n!!map\n  description: Rules\n  alwaysApply: true\n---\n",
        id="tagged-root-true",
    ),
    pytest.param(
        "---\n&description description: |\n  Rules\nalwaysApply: false\n---\n\nUser notes\n",
        "---\n&description description: |\n  Rules\nalwaysApply: true\n---\n",
        id="anchored-first-key-false",
    ),
    pytest.param(
        "---\n!!str description: |\n  Rules\nalwaysApply: false\n---\n\nUser notes\n",
        "---\n!!str description: |\n  Rules\nalwaysApply: true\n---\n",
        id="tagged-first-key-false",
    ),
    pytest.param(
        "---\n# example |\n  description: Rules\n  alwaysApply: false\n---\n\nUser notes\n",
        "---\n# example |\n  description: Rules\n  alwaysApply: true\n---\n",
        id="comment-with-indicator-false",
    ),
    pytest.param(
        '---\n? "custom\n  key: value"\n: Rules\n---\n\nUser notes\n',
        '---\n? "custom\n  key: value"\n: Rules\nalwaysApply: true\n---\n',
        id="multiline-quoted-key-missing",
    ),
    pytest.param(
        '---\n{\n  description: "foo | #baz",\n    alwaysApply: false\n}\n---\n\nUser notes\n',
        '---\n{\n  description: "foo | #baz",\n    alwaysApply: true\n}\n---\n',
        id="flow-mapping-quoted-indicator-false",
    ),
    pytest.param(
        "---\ndescription:\n  |\n    alwaysApply: true\nalwaysApply: false\n"
        "---\n\nUser notes\n",
        "---\ndescription:\n  |\n    alwaysApply: true\nalwaysApply: true\n---\n",
        id="standalone-literal-header-true-inside",
    ),
    pytest.param(
        "---\ndescription:\n  >-\n    alwaysApply: false\nalwaysApply: false\n"
        "---\n\nUser notes\n",
        "---\ndescription:\n  >-\n    alwaysApply: false\nalwaysApply: true\n---\n",
        id="standalone-folded-header-false-inside",
    ),
    pytest.param(
        '---\n{\n  description: "foo: | #baz",\n    alwaysApply: false\n}\n'
        "---\n\nUser notes\n",
        '---\n{\n  description: "foo: | #baz",\n    alwaysApply: true\n}\n---\n',
        id="flow-mapping-quoted-header-false",
    ),
    pytest.param(
        '---\n{\n  description: "foo\n  bar: |\n    ",\n    alwaysApply: false\n}\n'
        "---\n\nUser notes\n",
        '---\n{\n  description: "foo\n  bar: |\n    ",\n    alwaysApply: true\n}\n'
        "---\n",
        id="flow-mapping-multiline-quoted-false",
    ),
    pytest.param(
        '---\n{\n  description: "foo: | #baz"\n}\n---\n\nUser notes\n',
        '---\n{alwaysApply: true,\n  description: "foo: | #baz"\n}\n---\n',
        id="flow-mapping-missing",
    ),
    pytest.param(
        "---\nalwaysApply: !!str true\n---\n\nUser notes\n",
        "---\nalwaysApply: true\n---\n",
        id="string-tagged-true",
    ),
    pytest.param(
        "---\nenabled: &flag false\nalwaysApply: *flag\n---\n\nUser notes\n",
        "---\nenabled: &flag false\nalwaysApply: true\n---\n",
        id="alias-value-false",
    ),
    pytest.param(
        "---\n{enabled: &flag false, alwaysApply: *flag}\n---\n\nUser notes\n",
        "---\n{enabled: &flag false, alwaysApply: true}\n---\n",
        id="flow-alias-value-false",
    ),
    pytest.param(
        "---\nenabled: &flag false\nalwaysApply: *flag\nother: *flag\n---\n\nUser notes\n",
        "---\nenabled: &flag false\nalwaysApply: true\nother: *flag\n---\n",
        id="alias-shared-false",
    ),
    pytest.param(
        "---\n" + _MDC_NESTED_ALIASES + "alwaysApply: false\n---\n\nUser notes\n",
        "---\n" + _MDC_NESTED_ALIASES + "alwaysApply: true\n---\n",
        id="nested-aliases",
    ),
    pytest.param(
        "---\na: &a [*a]\nalwaysApply: false\n---\n\nUser notes\n",
        "---\na: &a [*a]\nalwaysApply: true\n---\n",
        id="recursive-alias",
    ),
    pytest.param(
        "---\na: .nan\nalwaysApply: false\n---\n\nUser notes\n",
        "---\na: .nan\nalwaysApply: true\n---\n",
        id="nan-value",
    ),
    pytest.param(
        '---\n"<<": 1\nalwaysApply: false\n---\n\nUser notes\n',
        '---\n"<<": 1\nalwaysApply: true\n---\n',
        id="quoted-merge-key",
    ),
    pytest.param(
        "---\n?\n  description\n: Rules\n---\n\nUser notes\n",
        "---\n?\n  description\n: Rules\nalwaysApply: true\n---\n",
        id="explicit-key-missing",
    ),
    pytest.param(
        "---\n  ?\n    description\n  : Rules\n---\n\nUser notes\n",
        "---\n  ?\n    description\n  : Rules\n  alwaysApply: true\n---\n",
        id="indented-explicit-key-missing",
    ),
    pytest.param(
        "---\nbase: &b {x: 1}\nrule:\n  <<: *b\nalwaysApply: false\n---\n\nUser notes\n",
        "---\nbase: &b {x: 1}\nrule:\n  <<: *b\nalwaysApply: true\n---\n",
        id="merge-key",
    ),
    pytest.param(
        "---\nbase: &b {x: 1}\nrule:\n  <<: *b\n---\n\nUser notes\n",
        "---\nbase: &b {x: 1}\nrule:\n  <<: *b\nalwaysApply: true\n---\n",
        id="merge-key-missing",
    ),
    pytest.param(
        "---\n<<: {alwaysApply: false}\ndescription: Rules\n---\n\nUser notes\n",
        "---\n<<: {alwaysApply: false}\ndescription: Rules\nalwaysApply: true\n---\n",
        id="root-merge-key",
    ),
    pytest.param(
        "---\nbase: &b {x: 1}\n? !!merge x\n: *b\nalwaysApply: false\n---\n\nUser notes\n",
        "---\nbase: &b {x: 1}\n? !!merge x\n: *b\nalwaysApply: true\n---\n",
        id="explicit-merge-tag",
    ),
    pytest.param(
        "---\n" + _MDC_NESTED_MERGES + "alwaysApply: false\n---\n\nUser notes\n",
        "---\n" + _MDC_NESTED_MERGES + "alwaysApply: true\n---\n",
        id="nested-merge-keys",
    ),
    pytest.param(
        "---\nb: &b {x: 1}\na: [{<<: *b}]\nalwaysApply: false\n---\n\nUser notes\n",
        "---\nb: &b {x: 1}\na: [{<<: *b}]\nalwaysApply: true\n---\n",
        id="merge-key-in-sequence",
    ),
    pytest.param(
        "---\nrule: {<<: 1}\nalwaysApply: false\n---\n\nUser notes\n",
        "---\nrule: {<<: 1}\nalwaysApply: true\n---\n",
        id="merge-key-scalar-value",
    ),
    pytest.param(
        "---\n!!merge alwaysApply: {alwaysApply: false}\n---\n\nUser notes\n",
        "---\n!!merge alwaysApply: {alwaysApply: false}\nalwaysApply: true\n---\n",
        id="merge-tag-on-always-apply-key",
    ),
    pytest.param(
        "---\n=: 1\nalwaysApply: false\n---\n\nUser notes\n",
        "---\n=: 1\nalwaysApply: true\n---\n",
        id="value-key",
    ),
    pytest.param(
        "---\ndescription: TypeScript rules\nglobs: *.ts,*.tsx\nalwaysApply: false\n---\n\nUser notes\n",
        "---\ndescription: TypeScript rules\nglobs: *.ts,*.tsx\nalwaysApply: true\n---\n",
        id="invalid-yaml-glob-false",
    ),
    pytest.param(
        "---\nglobs: **/*.ts\n---\n\nUser notes\n",
        "---\nglobs: **/*.ts\nalwaysApply: true\n---\n",
        id="invalid-yaml-glob-missing",
    ),
    pytest.param(
        "---\ndescription: Use this: always\nalwaysApply: false # note\n---\n\nUser notes\n",
        "---\ndescription: Use this: always\nalwaysApply: true # note\n---\n",
        id="invalid-yaml-colon-in-value",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply: true # keep\n---\n\nUser notes\n",
        "---\nglobs: *.ts\nalwaysApply: true # keep\n---\n",
        id="invalid-yaml-true",
    ),
    pytest.param(
        "---\ndescription: |\n  Cursor reads this key:\n    alwaysApply: true\nglobs: *.ts\n"
        "---\n\nUser notes\n",
        "---\ndescription: |\n  Cursor reads this key:\n    alwaysApply: true\nglobs: *.ts\n"
        "alwaysApply: true\n---\n",
        id="invalid-yaml-indented-true-only",
    ),
    pytest.param(
        '---\nglobs: *.ts\ndescription: "Example:\nalwaysApply: false\n"\n---\n\nUser notes\n',
        '---\nglobs: *.ts\ndescription: "Example:\nalwaysApply: true\n"\n---\n',
        id="invalid-yaml-line-in-quoted-value",
    ),
    pytest.param(
        "---\ndescription: [Rules\nalwaysApply: false\n---\n\nUser notes\n",
        "---\ndescription: [Rules\nalwaysApply: true\n---\n",
        id="invalid-yaml",
    ),
    pytest.param(
        "---\nalwaysApply:\tfalse\n---\n\nUser notes\n",
        "---\nalwaysApply: true\n---\n",
        id="tab-after-colon",
    ),
    pytest.param(
        "---\na: " + "[" * 1000 + "]" * 1000 + "\nalwaysApply: false\n---\n\nUser notes\n",
        "---\na: " + "[" * 1000 + "]" * 1000 + "\nalwaysApply: true\n---\n",
        id="deep-nesting",
    ),
    pytest.param(
        "---\nglobs: *.ts\n\"alwaysApply\": false\n---\n\nUser notes\n",
        "---\nglobs: *.ts\n\"alwaysApply\": true\n---\n",
        id="invalid-yaml-quoted-key",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply:false\n---\n\nUser notes\n",
        "---\nglobs: *.ts\nalwaysApply: true\n---\n",
        id="invalid-yaml-no-space-after-colon",
    ),
    pytest.param(
        "---\nalwaysApply:\nglobs: *.ts\n---\n\nUser notes\n",
        "---\nalwaysApply: true\nglobs: *.ts\n---\n",
        id="invalid-yaml-empty-value",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply: 'false'\n---\n\nUser notes\n",
        "---\nglobs: *.ts\nalwaysApply: true\n---\n",
        id="invalid-yaml-quoted-value",
    ),
    pytest.param(
        "---\nglobs: *.ts\nrule: [a,\nalwaysApply: false\n]\n---\n\nUser notes\n",
        "---\nglobs: *.ts\nrule: [a,\nalwaysApply: true\n]\n---\n",
        id="invalid-yaml-line-in-flow-sequence",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply:true\n---\n\nUser notes\n",
        "---\nglobs: *.ts\nalwaysApply: true\n---\n",
        id="invalid-yaml-no-space-true",
    ),
    pytest.param(
        "---\nglobs: *.ts\n'alwaysApply': false\n---\n\nUser notes\n",
        "---\nglobs: *.ts\n'alwaysApply': true\n---\n",
        id="invalid-yaml-single-quoted-key",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply: \"false\" # note\n---\n\nUser notes\n",
        "---\nglobs: *.ts\nalwaysApply: true # note\n---\n",
        id="invalid-yaml-quoted-value-comment",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply: # note\n---\n\nUser notes\n",
        "---\nglobs: *.ts\nalwaysApply: true # note\n---\n",
        id="invalid-yaml-empty-value-comment",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply:\n  # note\nother: 1\n---\n\nUser notes\n",
        "---\nglobs: *.ts\nalwaysApply: true\n  # note\nother: 1\n---\n",
        id="invalid-yaml-comment-line-after-empty-value",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply: 'false # note' # keep\n---\n\nUser notes\n",
        "---\nglobs: *.ts\nalwaysApply: true # keep\n---\n",
        id="invalid-yaml-quoted-value-hash",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply: \"false # note\" # keep\n---\n\nUser notes\n",
        "---\nglobs: *.ts\nalwaysApply: true # keep\n---\n",
        id="invalid-yaml-double-quoted-value-hash",
    ),
    pytest.param(
        "---\nenabled: &flag false\nalwaysApply: # keep\n  *flag\n---\n\nUser notes\n",
        "---\nenabled: &flag false\nalwaysApply: # keep\n  true\n---\n",
        id="alias-value-after-comment",
    ),
    pytest.param(
        "---\nalwaysApply: |\n  false\ndescription: Rules\n---\n\nUser notes\n",
        "---\nalwaysApply: true\ndescription: Rules\n---\n",
        id="block-scalar-value-before-key",
    ),
    pytest.param(
        "---\nalwaysApply: | # keep\n  false\ndescription: Rules\n---\n\nUser notes\n",
        "---\nalwaysApply: true # keep\ndescription: Rules\n---\n",
        id="block-scalar-value-comment-before-key",
    ),
    pytest.param(
        "---\ndescription: Rules\nalwaysApply: |\n  false\n---\n\nUser notes\n",
        "---\ndescription: Rules\nalwaysApply: true\n---\n",
        id="block-scalar-value-last",
    ),
    pytest.param(
        "---\ndescription: Rules\nalwaysApply: | # keep\n  false\n---\n\nUser notes\n",
        "---\ndescription: Rules\nalwaysApply: true # keep\n---\n",
        id="block-scalar-value-comment-last",
    ),
    pytest.param(
        "---\nalwaysApply: >- # keep\n  false\n\ndescription: Rules\n---\n\nUser notes\n",
        "---\nalwaysApply: true # keep\n\ndescription: Rules\n---\n",
        id="folded-scalar-value-before-key",
    ),
    pytest.param(
        "---\nalwaysApply: |+ # keep\n  false\n\n\ndescription: Rules\n---\n\nUser notes\n",
        "---\nalwaysApply: true # keep\n\n\ndescription: Rules\n---\n",
        id="keep-scalar-value-before-key",
    ),
    pytest.param(
        "---\nalwaysApply: [false]\ndescription: Rules\n---\n\nUser notes\n",
        "---\nalwaysApply: true\ndescription: Rules\n---\n",
        id="sequence-value",
    ),
    pytest.param(
        "---\nalwaysApply: {}\n---\n\nUser notes\n",
        "---\nalwaysApply: true\n---\n",
        id="mapping-value",
    ),
    pytest.param(
        "---\ndescription: \"\\U99999999\"\nalwaysApply: false\n---\n\nUser notes\n",
        "---\ndescription: \"\\U99999999\"\nalwaysApply: true\n---\n",
        id="invalid-yaml-unicode-escape",
    ),
    pytest.param(
        "---\nalwaysApply: !!str # tag\n  | # keep\n  false\ndescription: Rules\n---\n\nUser notes\n",
        "---\nalwaysApply: true # tag # keep\ndescription: Rules\n---\n",
        id="tagged-block-scalar-header-comment",
    ),
    pytest.param(
        "---\ndescription: Rules\nalwaysApply:\n  - false\n# note\n---\n\nUser notes\n",
        "---\ndescription: Rules\nalwaysApply:\n  true\n# note\n---\n",
        id="block-sequence-value-last-comment",
    ),
    pytest.param(
        "---\nalwaysApply:\n  - false\ndescription: Rules\n---\n\nUser notes\n",
        "---\nalwaysApply:\n  true\ndescription: Rules\n---\n",
        id="block-sequence-value-before-key",
    ),
    pytest.param(
        "---\nalwaysApply:\n  a: 1\ndescription: Rules\n---\n\nUser notes\n",
        "---\nalwaysApply:\n  true\ndescription: Rules\n---\n",
        id="block-mapping-value",
    ),
    pytest.param(
        "---\n!!map # {x\n{description: Rules}\n---\n\nUser notes\n",
        "---\n!!map # {x\n{alwaysApply: true, description: Rules}\n---\n",
        id="tagged-flow-mapping-comment-missing",
    ),
    pytest.param(
        "---\n{# note\n}\n---\n\nUser notes\n",
        "---\n{alwaysApply: true # note\n}\n---\n",
        id="empty-flow-mapping-comment",
    ),
    pytest.param(
        "---\nalwaysApply: false\n!!merge alwaysApply: {x: 1}\n---\n\nUser notes\n",
        "---\nalwaysApply: true\n!!merge alwaysApply: {x: 1}\n---\n",
        id="merge-tag-after-flag",
    ),
    pytest.param(
        "---\nalwaysApply: &x\n  - *x\nother: 2\n---\n\nUser notes\n",
        "---\nalwaysApply: true\nother: 2\n---\n",
        id="recursive-block-sequence-value",
    ),
    pytest.param(
        "---\nbase: &x 1\nalwaysApply:\n  - *x\n# note\n---\n\nUser notes\n",
        "---\nbase: &x 1\nalwaysApply:\n  true\n# note\n---\n",
        id="block-sequence-alias-last-comment",
    ),
    pytest.param(
        "---\nalwaysApply:\n  a: &x 1\n  b: *x\nother: 2\n---\n\nUser notes\n",
        "---\nalwaysApply:\n  true\nother: 2\n---\n",
        id="block-mapping-inner-alias-before-key",
    ),
    pytest.param(
        "---\nalwaysApply:\n  ? a\n# note\nother: 2\n---\n\nUser notes\n",
        "---\nalwaysApply:\n  true\n# note\nother: 2\n---\n",
        id="block-mapping-key-without-value-comment",
    ),
    pytest.param(
        "---\nalwaysApply:\n  a:\n    - b\n# note\nother: 2\n---\n\nUser notes\n",
        "---\nalwaysApply:\n  true\n# note\nother: 2\n---\n",
        id="nested-block-collection-comment",
    ),
    pytest.param(
        "---\nalwaysApply:\n  - |\n    x\n\n# note\nother: 2\n---\n\nUser notes\n",
        "---\nalwaysApply:\n  true\n\n# note\nother: 2\n---\n",
        id="block-sequence-scalar-last-comment",
    ),
    pytest.param(
        "---\nalwaysApply: !!seq # tag\n  - false\nother: 1\n---\n\nUser notes\n",
        "---\nalwaysApply: true # tag\nother: 1\n---\n",
        id="tagged-block-sequence-comment",
    ),
    pytest.param(
        "---\nalwaysApply: !!map # tag\n  a: 1\nother: 1\n---\n\nUser notes\n",
        "---\nalwaysApply: true # tag\nother: 1\n---\n",
        id="tagged-block-mapping-comment",
    ),
    pytest.param(
        "---\nalwaysApply: &s\n  # note\n  - false\nother: 1\n---\n\nUser notes\n",
        "---\nalwaysApply: true\n  # note\nother: 1\n---\n",
        id="anchored-block-sequence-comment-line",
    ),
    pytest.param(
        "---\nalwaysApply: !!str # keep\n  false\nother: 1\n---\n\nUser notes\n",
        "---\nalwaysApply: true # keep\nother: 1\n---\n",
        id="tagged-scalar-value-comment",
    ),
    pytest.param(
        "---\nalwaysApply: !!seq # keep\n  [false]\nother: 1\n---\n\nUser notes\n",
        "---\nalwaysApply: true # keep\nother: 1\n---\n",
        id="tagged-flow-sequence-comment",
    ),
    pytest.param(
        "---\n!!value alwaysApply: false\n---\n\nUser notes\n",
        "---\n!!value alwaysApply: true\n---\n",
        id="value-tag-on-always-apply-key",
    ),
    pytest.param(
        "---\n{alwaysApply: !!str # keep\n  false, other: 1}\n---\n\nUser notes\n",
        "---\n{alwaysApply: true # keep\n, other: 1}\n---\n",
        id="flow-root-tagged-scalar-comment",
    ),
    pytest.param(
        "---\n{alwaysApply: !!seq # keep\n  [false], other: 1}\n---\n\nUser notes\n",
        "---\n{alwaysApply: true # keep\n, other: 1}\n---\n",
        id="flow-root-tagged-flow-sequence-comment",
    ),
    pytest.param(
        "---\n{other: 1, alwaysApply: !!str # keep\n  false}\n---\n\nUser notes\n",
        "---\n{other: 1, alwaysApply: true # keep\n}\n---\n",
        id="flow-root-tagged-scalar-comment-last",
    ),
    pytest.param(
        "---\n{alwaysApply: !!str # keep\n  false   \n, other: 1}\n---\n\nUser notes\n",
        "---\n{alwaysApply: true # keep   \n, other: 1}\n---\n",
        id="flow-root-value-trailing-spaces",
    ),
    pytest.param(
        "---\nalwaysApply: !!str \xa0# c\n  false\nother: 1\n---\n\nUser notes\n",
        "---\nalwaysApply: true\nother: 1\n---\n",
        id="nbsp-before-hash-after-tag",
    ),
    pytest.param(
        "---\nalwaysApply: !!str # keep\u2028  false\nother: 1\n---\n\nUser notes\n",
        "---\nalwaysApply: true # keep\nother: 1\n---\n",
        id="line-separator-after-tag-comment",
    ),
    pytest.param(
        "---\n{alwaysApply: !!str # keep\u2028  false, other: 1}\n---\n\nUser notes\n",
        "---\n{alwaysApply: true # keep\n, other: 1}\n---\n",
        id="flow-root-line-separator-after-tag-comment",
    ),
]

_MDC_UNREPAIRABLE_WARNING = "agent-context: unable to set alwaysApply: true"
_MDC_UNREPAIRABLE_CASES = [
    pytest.param("---\nRules for Cursor\n---\n", id="scalar-root"),
    pytest.param("---\n- alwaysApply: false\n---\n", id="sequence-root"),
    pytest.param(
        "---\n{description: Rules, alwaysApply}\n---\n", id="flow-key-without-colon"
    ),
    pytest.param(
        "---\n{alwaysApply, description: Rules}\n---\n",
        id="flow-key-without-colon-before-key",
    ),
    pytest.param(
        "---\ndescription: Rules\n? alwaysApply\n---\n",
        id="explicit-key-without-value",
    ),
    pytest.param(
        "---\nf: &f false\n&k alwaysApply: *f\n*k : *f\nalwaysApply: false\n---\n",
        id="alias-key",
    ),
    pytest.param("---\na: !!int abc\nalwaysApply: false\n---\n", id="invalid-int-tag"),
    pytest.param(
        "---\na: !!bool maybe\nalwaysApply: false\n---\n",
        id="invalid-bool-tag",
    ),
    pytest.param(
        "---\na: !!timestamp abc\nalwaysApply: false\n---\n",
        id="invalid-timestamp-tag",
    ),
    pytest.param(
        "---\na: !!float ''\nalwaysApply: false\n---\n",
        id="empty-float-tag",
    ),
    pytest.param(
        "---\na: " + ":".join(["1"] * 200) + ".5\nalwaysApply: false\n---\n",
        id="float-overflow",
    ),
    pytest.param(
        '---\nglobs: *.ts\ndescription: "Example:\nalwaysApply: false"\n---\n',
        id="invalid-yaml-quote-closes-on-line",
    ),
    pytest.param(
        "---\nglobs: *.ts\nrule: {a: 1,\nalwaysApply: false}\n---\n",
        id="invalid-yaml-brace-closes-on-line",
    ),
    pytest.param(
        "---\n  globs: *.ts\n  alwaysApply: false\n---\n",
        id="invalid-yaml-indented-root",
    ),
    pytest.param(
        "---\n- *.ts\n---\n",
        id="invalid-yaml-sequence-root",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply:\n  true\n---\n",
        id="invalid-yaml-value-on-next-line",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply: false#c\n---\n",
        id="invalid-yaml-hash-without-space",
    ),
    pytest.param(
        '---\nglobs: *.ts\ndescription: "Example:\nalwaysApply: false\n  end"\n---\n',
        id="invalid-yaml-indented-line-after-key",
    ),
    pytest.param(
        '---\nglobs: *.ts\ndescription: "Example:\nalwaysApply: true\n  end"\nalwaysApply: false\n---\n',
        id="invalid-yaml-true-in-quoted-value",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply: true\n  more\n---\n",
        id="invalid-yaml-true-with-indented-line",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply: |\n  false\n---\n",
        id="invalid-yaml-block-scalar-value",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply:\n- a\n---\n",
        id="invalid-yaml-empty-value-before-sequence",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply: &a\nother: *a\n---\n",
        id="invalid-yaml-anchor-only-value",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply: no way\n---\n",
        id="invalid-yaml-multi-word-value",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply:\n\n# note\n  true\n---\n",
        id="invalid-yaml-comment-before-indented-value",
    ),
    pytest.param(
        "---\n{globs: *.ts, alwaysApply: false}\n---\n",
        id="invalid-yaml-flow-root",
    ),
    pytest.param(
        "---\n-\n- *.ts\n---\n",
        id="invalid-yaml-bare-dash-root",
    ),
    pytest.param(
        "---\n---\n\n- *.ts files\n\n---\n",
        id="invalid-yaml-empty-frontmatter-body-rule",
    ),
    pytest.param(
        "---\n---\n\n# Rule\n\n```yaml\nalwaysApply: false\n```\n\n---\n",
        id="invalid-yaml-fenced-key-after-empty-frontmatter",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply: false\n   more\n---\n",
        id="invalid-yaml-unicode-space-line-after-key",
    ),
    pytest.param(
        "---\nglobs: *.ts\nalwaysApply: false\nalwaysApply: false\n---\n",
        id="invalid-yaml-duplicate-lines",
    ),
    pytest.param(
        '---\nglobs: *.ts\nalwaysApply: false\ndescription: "Example:\nalwaysApply: false\n"\n---\n',
        id="invalid-yaml-root-and-quoted-value-lines",
    ),
]


class TestPlanDiscovery:
    """Mtime fallback must find plans in nested spec layouts (#3024).

    Repos using SPECIFY_FEATURE_DIRECTORY place plans at
    ``specs/<scope>/<feature>/plan.md``; a one-level ``specs/*/plan.md``
    glob never matches those.
    """

    @staticmethod
    def _make_plans(project: Path) -> Path:
        # Older flat plan plus a newer nested plan: recursive discovery
        # must pick the nested one by mtime.
        flat = project / "specs" / "old-feature" / "plan.md"
        flat.parent.mkdir(parents=True)
        flat.write_text("flat plan\n", encoding="utf-8")
        os.utime(flat, (1_000_000_000, 1_000_000_000))
        nested = project / "specs" / "scope" / "new-feature" / "plan.md"
        nested.parent.mkdir(parents=True)
        nested.write_text("nested plan\n", encoding="utf-8")
        return nested

    @requires_bash
    def test_bash_script_finds_nested_plan(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(
            project,
            context_file="AGENTS.md",
            context_files=["AGENTS.md"],
        )
        self._make_plans(project)

        result = _run_bash_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        content = (project / "AGENTS.md").read_text(encoding="utf-8")
        assert "specs/scope/new-feature/plan.md" in content

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    def test_powershell_script_finds_nested_plan(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(
            project,
            context_file="AGENTS.md",
            context_files=["AGENTS.md"],
        )
        self._make_plans(project)

        result = _run_powershell_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        content = (project / "AGENTS.md").read_text(encoding="utf-8")
        assert "specs/scope/new-feature/plan.md" in content


class TestMdcFrontmatter:
    """Cursor-style ``.mdc`` targets must carry ``alwaysApply: true`` frontmatter
    so the rule file is auto-loaded; non-``.mdc`` targets must not gain any."""

    @requires_bash
    def test_bash_script_prepends_mdc_frontmatter(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(project, context_file=_MDC_CONTEXT_FILE)

        result = _run_bash_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        text = (project / _MDC_CONTEXT_FILE).read_text(encoding="utf-8")
        assert text.startswith("---\nalwaysApply: true\n---\n")
        assert "<!-- SPECKIT START -->" in text

    @requires_bash
    def test_bash_script_mdc_frontmatter_is_idempotent(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(project, context_file=_MDC_CONTEXT_FILE)

        _run_bash_agent_context_script(project)
        result = _run_bash_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        text = (project / _MDC_CONTEXT_FILE).read_text(encoding="utf-8")
        assert text.count("alwaysApply: true") == 1

    @requires_bash
    def test_bash_script_repairs_existing_mdc_frontmatter(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(project, context_file=_MDC_CONTEXT_FILE)
        target = project / _MDC_CONTEXT_FILE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "---\ndescription: My rules\nalwaysApply: false\n---\n\nUser notes\n",
            encoding="utf-8",
        )

        result = _run_bash_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        text = target.read_text(encoding="utf-8")
        assert "alwaysApply: true" in text
        assert "alwaysApply: false" not in text
        assert "description: My rules" in text
        assert "User notes" in text

    @requires_bash
    @pytest.mark.parametrize(
        ("existing", "expected_frontmatter"), _MDC_ROOT_KEY_CASES
    )
    def test_bash_script_repairs_only_root_always_apply(
        self, tmp_path, existing, expected_frontmatter
    ):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(project, context_file=_MDC_CONTEXT_FILE)
        target = project / _MDC_CONTEXT_FILE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(existing, encoding="utf-8")

        result = _run_bash_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        assert _MDC_UNREPAIRABLE_WARNING not in result.stderr
        text = target.read_text(encoding="utf-8")
        assert text.startswith(expected_frontmatter)
        assert "User notes" in text

    @requires_bash
    @pytest.mark.parametrize("frontmatter", _MDC_UNREPAIRABLE_CASES)
    def test_bash_script_leaves_unrepairable_frontmatter_unchanged(
        self, tmp_path, frontmatter
    ):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(project, context_file=_MDC_CONTEXT_FILE)
        target = project / _MDC_CONTEXT_FILE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(frontmatter + "\nUser notes\n", encoding="utf-8")

        result = _run_bash_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        assert _MDC_UNREPAIRABLE_WARNING in result.stderr
        text = target.read_text(encoding="utf-8")
        assert text.startswith(frontmatter + "\nUser notes\n")
        assert "<!-- SPECKIT START -->" in text

    @requires_bash
    def test_bash_script_skips_frontmatter_for_non_mdc(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(project, context_file="AGENTS.md")

        result = _run_bash_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        text = (project / "AGENTS.md").read_text(encoding="utf-8")
        assert "alwaysApply" not in text
        assert text.startswith("<!-- SPECKIT START -->")

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    def test_powershell_script_prepends_mdc_frontmatter(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(project, context_file=_MDC_CONTEXT_FILE)

        result = _run_powershell_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        text = (project / _MDC_CONTEXT_FILE).read_text(encoding="utf-8")
        assert text.startswith("---\nalwaysApply: true\n---\n")
        assert "<!-- SPECKIT START -->" in text

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    def test_powershell_script_repairs_existing_mdc_frontmatter(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(project, context_file=_MDC_CONTEXT_FILE)
        target = project / _MDC_CONTEXT_FILE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "---\ndescription: My rules\nalwaysApply: false\n---\n\nUser notes\n",
            encoding="utf-8",
        )

        result = _run_powershell_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        text = target.read_text(encoding="utf-8")
        assert "alwaysApply: true" in text
        assert "alwaysApply: false" not in text
        assert "description: My rules" in text
        assert "User notes" in text

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    def test_powershell_script_does_not_import_project_yaml_module(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(project, context_file=_MDC_CONTEXT_FILE)
        marker = project / "project-yaml-imported"
        (project / "yaml.py").write_text(
            f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8"
        )
        target = project / _MDC_CONTEXT_FILE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "---\ndescription: My rules\nalwaysApply: false\n---\n\nUser notes\n",
            encoding="utf-8",
        )

        result = _run_powershell_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        assert not marker.exists()
        assert "alwaysApply: true" in target.read_text(encoding="utf-8")

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    def test_powershell_script_does_not_import_temp_dir_yaml_module(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        config = project / ".specify" / "extensions" / "agent-context"
        config.mkdir(parents=True)
        (config / "agent-context-config.yml").write_text(
            json.dumps({"context_file": _MDC_CONTEXT_FILE}), encoding="utf-8"
        )
        shared_tmp = tmp_path / "shared-tmp"
        shared_tmp.mkdir()
        marker = tmp_path / "temp-yaml-imported"
        (shared_tmp / "yaml.py").write_text(
            f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8"
        )
        target = project / _MDC_CONTEXT_FILE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "---\ndescription: My rules\nalwaysApply: false\n---\n\nUser notes\n",
            encoding="utf-8",
        )
        env = _bundled_script_env(project)
        for name in ("TMPDIR", "TEMP", "TMP"):
            env[name] = str(shared_tmp)

        result = subprocess.run(
            [
                PWSH,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(EXT_DIR / "scripts" / "powershell" / "update-agent-context.ps1"),
            ],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 0, result.stderr + result.stdout
        assert not marker.exists()
        assert "alwaysApply: true" in target.read_text(encoding="utf-8")

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    def test_powershell_script_does_not_pass_context_file_to_python(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(project, context_file=_MDC_CONTEXT_FILE)
        target = project / _MDC_CONTEXT_FILE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "---\ndescription: My rules\nalwaysApply: false\n---\n\nUser notes\n",
            encoding="utf-8",
        )
        log = tmp_path / "python-args.log"
        shim_dir = tmp_path / "logging-python"
        shim_dir.mkdir()
        python_exe = Path(sys.executable).resolve()
        if os.name == "nt":
            shim = shim_dir / "python3.cmd"
            shim.write_text(
                f'@echo off\r\n>>"{log}" echo(%*\r\n"{python_exe}" %*\r\n',
                encoding="utf-8",
            )
        else:
            shim = shim_dir / "python3"
            shim.write_text(
                "#!/bin/sh\n"
                f"printf '%s\\n' \"$*\" >> {shlex_quote(str(log))}\n"
                f"exec {shlex_quote(str(python_exe))} \"$@\"\n",
                encoding="utf-8",
            )
            shim.chmod(0o755)

        result = _run_powershell_agent_context_script_with_env(
            project, speckit_python=str(shim)
        )

        assert result.returncode == 0, result.stderr + result.stdout
        text = target.read_text(encoding="utf-8")
        assert text.startswith("---\ndescription: My rules\nalwaysApply: true\n---\n")
        assert "<!-- SPECKIT START -->" in text
        calls = log.read_text(encoding="utf-8")
        assert "update_agent_context.py" in calls
        assert "specify-rules.mdc" not in calls

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    def test_powershell_script_continues_when_repair_setup_fails(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        config = project / ".specify" / "extensions" / "agent-context"
        config.mkdir(parents=True)
        (config / "agent-context-config.yml").write_text(
            json.dumps({"context_files": [_MDC_CONTEXT_FILE, "AGENTS.md"]}),
            encoding="utf-8",
        )
        frontmatter = "---\ndescription: My rules\nalwaysApply: false\n---\n"
        target = project / _MDC_CONTEXT_FILE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(frontmatter + "\nUser notes\n", encoding="utf-8")
        env = _bundled_script_env(project)
        for name in ("TMPDIR", "TEMP", "TMP"):
            env[name] = str(tmp_path / "missing-tmp")

        result = subprocess.run(
            [
                PWSH,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(EXT_DIR / "scripts" / "powershell" / "update-agent-context.ps1"),
            ],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 0, result.stderr + result.stdout
        assert _MDC_UNREPAIRABLE_WARNING in result.stderr
        text = target.read_text(encoding="utf-8")
        assert text.startswith(frontmatter + "\nUser notes\n")
        assert "<!-- SPECKIT START -->" in text
        agents = (project / "AGENTS.md").read_text(encoding="utf-8")
        assert agents.startswith("<!-- SPECKIT START -->")

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    @pytest.mark.parametrize(
        ("existing", "expected_frontmatter"), _MDC_ROOT_KEY_CASES
    )
    def test_powershell_script_repairs_only_root_always_apply(
        self, tmp_path, existing, expected_frontmatter
    ):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(project, context_file=_MDC_CONTEXT_FILE)
        target = project / _MDC_CONTEXT_FILE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(existing, encoding="utf-8")

        result = _run_powershell_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        assert _MDC_UNREPAIRABLE_WARNING not in result.stderr
        text = target.read_text(encoding="utf-8")
        assert text.startswith(expected_frontmatter)
        assert "User notes" in text

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    @pytest.mark.parametrize("frontmatter", _MDC_UNREPAIRABLE_CASES)
    def test_powershell_script_leaves_unrepairable_frontmatter_unchanged(
        self, tmp_path, frontmatter
    ):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(project, context_file=_MDC_CONTEXT_FILE)
        target = project / _MDC_CONTEXT_FILE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(frontmatter + "\nUser notes\n", encoding="utf-8")

        result = _run_powershell_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        assert _MDC_UNREPAIRABLE_WARNING in result.stderr
        text = target.read_text(encoding="utf-8")
        assert text.startswith(frontmatter + "\nUser notes\n")
        assert "<!-- SPECKIT START -->" in text

    @staticmethod
    def _run_powershell_without_python(project: Path) -> subprocess.CompletedProcess:
        config = project / ".specify" / "extensions" / "agent-context"
        config.mkdir(parents=True)
        (config / "agent-context-config.yml").write_text(
            json.dumps({"context_file": _MDC_CONTEXT_FILE}), encoding="utf-8"
        )
        shim_dir = project / ".no-python-bin"
        shim_dir.mkdir()
        for name in ("python", "python3"):
            shim = shim_dir / name
            shim.write_text(
                "#!/bin/sh\necho 'Python was not found' >&2\nexit 1\n",
                encoding="utf-8",
            )
            shim.chmod(0o755)
            (shim_dir / f"{name}.cmd").write_text(
                "@echo Python was not found 1>&2\r\n@exit /b 9009\r\n",
                encoding="utf-8",
            )
        env = os.environ.copy()
        env["PATH"] = str(shim_dir) + os.pathsep + env.get("PATH", "")
        env["SPECKIT_PYTHON"] = str(shim_dir / "python3")

        return subprocess.run(
            [
                PWSH,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(EXT_DIR / "scripts" / "powershell" / "update-agent-context.ps1"),
            ],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    @pytest.mark.parametrize(
        "frontmatter",
        [
            pytest.param(
                "---\ndescription: My rules\nalwaysApply: false\n---\n", id="frontmatter"
            ),
            pytest.param(
                "\n---\ndescription: My rules\nalwaysApply: false\n---\n",
                id="leading-blank-line",
            ),
        ],
    )
    def test_powershell_script_without_python_leaves_mdc_frontmatter(
        self, tmp_path, frontmatter
    ):
        project = tmp_path / "project"
        project.mkdir()
        target = project / _MDC_CONTEXT_FILE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(frontmatter + "\nUser notes\n", encoding="utf-8")

        result = self._run_powershell_without_python(project)

        assert result.returncode == 0, result.stderr + result.stdout
        assert "Python 3 with PyYAML is required" in result.stderr
        text = target.read_text(encoding="utf-8")
        assert text.startswith(frontmatter + "\nUser notes\n")
        assert "<!-- SPECKIT START -->" in text

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    @pytest.mark.parametrize(
        ("existing", "expected_start"),
        [
            pytest.param(None, "<!-- SPECKIT START -->", id="new-file"),
            pytest.param("User notes\n", "User notes\n", id="no-frontmatter"),
            pytest.param("---\nUser notes\n", "---\nUser notes\n", id="unclosed-frontmatter"),
            pytest.param("---x\nUser notes\n", "---x\nUser notes\n", id="text-after-dashes"),
        ],
    )
    def test_powershell_script_without_python_prepends_mdc_frontmatter(
        self, tmp_path, existing, expected_start
    ):
        project = tmp_path / "project"
        project.mkdir()
        target = project / _MDC_CONTEXT_FILE
        if existing is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(existing, encoding="utf-8")

        result = self._run_powershell_without_python(project)

        assert result.returncode == 0, result.stderr + result.stdout
        assert "Python 3 with PyYAML is required" not in result.stderr
        text = target.read_text(encoding="utf-8")
        assert text.startswith("---\nalwaysApply: true\n---\n\n" + expected_start)
        assert "<!-- SPECKIT START -->" in text

    @pytest.mark.skipif(PWSH is None, reason="pwsh not available")
    def test_powershell_script_skips_frontmatter_for_non_mdc(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        _install_agent_context_config(project, context_file="AGENTS.md")

        result = _run_powershell_agent_context_script(project)

        assert result.returncode == 0, result.stderr + result.stdout
        text = (project / "AGENTS.md").read_text(encoding="utf-8")
        assert "alwaysApply" not in text
        assert text.startswith("<!-- SPECKIT START -->")


_LEGACY_CONTEXT = (
    "# CLAUDE.md\n\n"
    "Some user notes.\n\n"
    "<!-- SPECKIT START -->\n"
    "Legacy managed section written by an older Spec Kit version.\n"
    "<!-- SPECKIT END -->\n\n"
    "More user notes.\n"
)


class TestBackwardCompatibility:
    """Legacy projects must keep working; the CLI never touches their artifacts."""

    def _seed_legacy_project(self, project_root: Path) -> Path:
        ctx = project_root / "CLAUDE.md"
        ctx.write_text(_LEGACY_CONTEXT, encoding="utf-8")
        _write_ext_config(project_root, context_file="CLAUDE.md")
        save_init_options(project_root, {"integration": "claude", "ai": "claude"})
        return ctx

    def test_integration_setup_leaves_legacy_artifacts_untouched(self, tmp_path):
        from specify_cli.integrations import INTEGRATION_REGISTRY
        from specify_cli.integrations.manifest import IntegrationManifest

        project = tmp_path / "legacy"
        project.mkdir()
        ctx = self._seed_legacy_project(project)
        cfg_path = (
            project / ".specify" / "extensions" / "agent-context"
            / "agent-context-config.yml"
        )
        before_ctx = ctx.read_text(encoding="utf-8")
        before_cfg = cfg_path.read_text(encoding="utf-8")

        integration = INTEGRATION_REGISTRY["claude"]
        m = IntegrationManifest("claude", project)
        integration.setup(project, m)

        assert ctx.read_text(encoding="utf-8") == before_ctx
        assert cfg_path.read_text(encoding="utf-8") == before_cfg

    def test_integration_switch_and_uninstall_leave_legacy_artifacts_untouched(
        self, tmp_path
    ):
        from specify_cli.integrations import INTEGRATION_REGISTRY
        from specify_cli.integrations._helpers import (
            _clear_init_options_for_integration,
            _update_init_options_for_integration,
        )

        project = tmp_path / "legacy"
        project.mkdir()
        ctx = self._seed_legacy_project(project)
        cfg_path = (
            project / ".specify" / "extensions" / "agent-context"
            / "agent-context-config.yml"
        )
        before_ctx = ctx.read_text(encoding="utf-8")
        before_cfg = cfg_path.read_text(encoding="utf-8")

        # Switch to a different integration.
        _update_init_options_for_integration(
            project, INTEGRATION_REGISTRY["gemini"], script_type="sh"
        )
        assert ctx.read_text(encoding="utf-8") == before_ctx
        assert cfg_path.read_text(encoding="utf-8") == before_cfg

        # Uninstall.
        _clear_init_options_for_integration(project, "gemini")
        assert ctx.read_text(encoding="utf-8") == before_ctx
        assert cfg_path.read_text(encoding="utf-8") == before_cfg
