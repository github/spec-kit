"""Tests for the ``specify init`` command adapter.

`command_init.py` interpolated the project name, `--integration`/`--script`
values and paths straight into Rich markup f-strings. A name containing a
tag-shaped bracket run was therefore consumed as markup:

* ``specify init "proj [v2]"`` succeeded and created the directory, but the
  Next Steps panel printed ``cd proj`` -- a command that fails when pasted.
* ``specify init "app[/red]x"`` created the directory and then died with
  ``MarkupError``, so the user saw a traceback for a project that had in fact
  been scaffolded.

Every sibling CLI module (extensions, presets, workflows, integrations) already
escapes user-controlled display values; init.py was the outlier.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from specify_cli import app
from specify_cli.command_init import _shell_quote_arg
from tests.conftest import requires_bash
from tests.specify_cli.integrations._helpers import _symlink_or_skip, _tree

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


@pytest.fixture(autouse=True)
def _isolate_home(monkeypatch, tmp_path_factory):
    """Keep init's home-scoped output (Hermes' ~/.hermes/skills) out of the real home."""
    # Outside tmp_path, which several tests initialize with --here.
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / ".cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local" / "share"))
    return home


def test_init_tests_use_a_temporary_home(_isolate_home):
    assert Path.home() == _isolate_home


def test_command_init_importable():
    mod = importlib.import_module("specify_cli.command_init")
    assert hasattr(mod, "register")
    assert callable(mod.register)


def test_transitional_commands_package_removed():
    import specify_cli

    package_root = Path(specify_cli.__file__).parent
    assert not (package_root / "commands" / "__init__.py").exists()
    assert not (package_root / "commands" / "init.py").exists()


def test_init_command_registered():
    callback_names = [
        cmd.callback.__name__ for cmd in app.registered_commands if cmd.callback
    ]
    assert callback_names == ["init", "check", "version", "mcp"]


def test_init_has_win32_guard():
    """init.py must assign _transient from platform check and pass it to Live."""
    import specify_cli

    init_src = Path(specify_cli.__file__).parent / "command_init.py"
    content = init_src.read_text(encoding="utf-8")
    guard = (
        r"_transient\s*=\s*sys\.platform\s*!=\s*['\"]win32['\"].*"
        r"Live\(.*transient\s*=\s*_transient"
    )
    assert re.search(guard, content, re.DOTALL)


def _strip(text: str) -> str:
    return _ANSI.sub("", text or "")


def _init(
    tmp_path: Path, name: str, script: str | None = None, extension: str | None = None
):
    """Run a fully offline, non-interactive `specify init <name>`."""
    previous = os.getcwd()
    os.chdir(tmp_path)
    try:
        args = [
            "init",
            name,
            "--integration",
            "generic",
            "--integration-options",
            "--commands-dir .agent/commands",
            "--ignore-agent-tools",
            "--offline",
        ]
        if script:
            args.extend(["--script", script])
        if extension:
            args.extend(["--extension", extension])
        return CliRunner().invoke(
            app,
            args,
            catch_exceptions=True,
        )
    finally:
        os.chdir(previous)


def test_powershell_deprecation_notice_for_powershell_scaffold(tmp_path: Path):
    ps_result = _init(tmp_path, "powershell-project", script="ps")
    assert ps_result.exit_code == 0, _strip(ps_result.output)
    ps_scripts = tmp_path / "powershell-project" / ".specify" / "scripts" / "powershell"
    assert (ps_scripts / "common.ps1").is_file()
    notice = " ".join(_strip(ps_result.stderr).replace("│", " ").replace("|", " ").split())
    assert "Windows PowerShell 5.1 remains supported but is deprecated" in notice
    assert (
        "Starting with the next minor release, PowerShell 7 or later will be "
        "required to run Spec Kit's PowerShell scripts"
        in notice
    )
    assert "https://github.github.io/spec-kit/installation.html" in notice
    assert ps_result.stderr.count("PowerShell Support Notice") == 1
    assert "PowerShell Support Notice" not in ps_result.stdout

    sh_result = _init(tmp_path, "shell-project", script="sh")
    assert sh_result.exit_code == 0, _strip(sh_result.output)
    assert sh_result.stderr.count("PowerShell Support Notice") == 1


def test_powershell_notice_for_shell_scaffold_with_git_extension(tmp_path: Path):
    result = _init(tmp_path, "shell-git-project", script="sh", extension="git")

    assert result.exit_code == 0, result.output
    ps_script = (
        tmp_path
        / "shell-git-project"
        / ".specify"
        / "extensions"
        / "git"
        / "scripts"
        / "powershell"
        / "initialize-repo.ps1"
    )
    assert ps_script.is_file()
    assert result.stderr.count("PowerShell Support Notice") == 1


def test_python_init_warns_when_powershell_fallback_is_installed(tmp_path, monkeypatch):
    from specify_cli import shared_infra

    original_variants = shared_infra.script_variant_dirs

    def windows_variants(script):
        return ("python", "powershell") if script == "py" else original_variants(script)

    monkeypatch.setattr(shared_infra, "script_variant_dirs", windows_variants)
    result = _init(tmp_path, "python-project", script="py")

    assert result.exit_code == 0, result.output
    assert (tmp_path / "python-project" / ".specify" / "scripts" / "powershell").is_dir()
    assert "PowerShell Support Notice" in result.output


@pytest.mark.parametrize("numbering", ["timestamp", "sequential", None])
def test_reinit_preserves_feature_numbering(tmp_path: Path, monkeypatch, numbering):
    result = _init(tmp_path, "proj")
    assert result.exit_code == 0, _strip(result.stdout)
    project = tmp_path / "proj"
    options_path = project / ".specify" / "init-options.json"
    options = json.loads(options_path.read_text(encoding="utf-8"))
    assert options["feature_numbering"] == "sequential"
    if numbering is None:
        options.pop("feature_numbering")
    else:
        options["feature_numbering"] = numbering
    options["custom_setting"] = "keep me"
    options_path.write_text(json.dumps(options), encoding="utf-8")

    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, [
        "init", "--here", "--force", "--integration", "generic",
        "--integration-options", "--commands-dir .agent/commands",
        "--script", "sh", "--non-interactive", "--ignore-agent-tools", "--offline",
    ])
    assert result.exit_code == 0, _strip(result.stdout)
    updated = json.loads(options_path.read_text(encoding="utf-8"))
    assert updated["feature_numbering"] == (numbering or "sequential")
    assert updated["custom_setting"] == "keep me"
    assert updated["here"] is True


@pytest.mark.parametrize("selected", ["claude", "codex", "gemini"])
def test_reinit_keeps_other_installed_integrations(tmp_path, monkeypatch, selected):
    """The upgrade-guide fallback must keep the other installed integrations."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    args = ["--script", "sh", "--ignore-agent-tools", "--non-interactive"]
    result = runner.invoke(app, ["init", "project", "--integration", "claude", *args])
    assert result.exit_code == 0, result.output
    project = tmp_path / "project"
    monkeypatch.chdir(project)
    result = runner.invoke(app, ["integration", "install", "codex", "--script", "ps"])
    assert result.exit_code == 0, result.output
    state_path = project / ".specify/integration.json"
    before_state = json.loads(state_path.read_text(encoding="utf-8"))
    retained = "claude" if selected == "codex" else "codex"
    manifest_path = project / f".specify/integrations/{retained}.manifest.json"
    before = {manifest_path: manifest_path.read_bytes()}
    for relative in json.loads(before[manifest_path])["files"]:
        path = project / relative
        before[path] = path.read_bytes()

    result = runner.invoke(app, ["init", "--here", "--force", "--integration", selected, *args])

    assert result.exit_code == 0, result.output
    state = json.loads(state_path.read_text(encoding="utf-8"))
    expected = ["claude", "codex"] + (["gemini"] if selected == "gemini" else [])
    assert state["installed_integrations"] == expected
    assert state["default_integration"] == selected
    assert state["integration_settings"][retained] == before_state["integration_settings"][retained]
    assert all(path.read_bytes() == content for path, content in before.items())
    result = runner.invoke(app, ["integration", "status", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["installed_integrations"] == expected
    result = runner.invoke(app, ["integration", "upgrade", retained])
    assert result.exit_code == 0, result.output


def test_reinit_stores_only_the_options_passed_to_it(tmp_path, monkeypatch):
    """Re-init replaces the selected integration's options and keeps the others'."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    args = ["--script", "sh", "--ignore-agent-tools", "--non-interactive"]
    result = runner.invoke(app, ["init", "fresh", "--integration", "claude", *args])
    assert result.exit_code == 0, result.output
    fresh = json.loads((tmp_path / "fresh/.specify/integration.json").read_text(encoding="utf-8"))
    result = runner.invoke(app, [
        "init", "project", "--integration", "claude",
        "--integration-options=--no-model-invocation", *args,
    ])
    assert result.exit_code == 0, result.output
    project = tmp_path / "project"
    monkeypatch.chdir(project)
    result = runner.invoke(app, [
        "integration", "install", "codex", "--script", "ps", "--integration-options=--skills",
    ])
    assert result.exit_code == 0, result.output
    state_path = project / ".specify/integration.json"
    before = json.loads(state_path.read_text(encoding="utf-8"))
    assert before["integration_settings"]["claude"]["parsed_options"] == {"no_model_invocation": True}

    result = runner.invoke(app, ["init", "--here", "--force", "--integration", "claude", *args])

    assert result.exit_code == 0, result.output
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["integration_settings"]["claude"] == fresh["integration_settings"]["claude"]
    assert state["integration_settings"]["codex"] == before["integration_settings"]["codex"]


@pytest.mark.parametrize("name", ["proj [v2]", "my[bold]app"])
def test_next_steps_cd_shows_the_real_project_name(tmp_path: Path, name: str):
    """The `cd` line must name the directory that was actually created."""
    result = _init(tmp_path, name)
    assert result.exit_code == 0, _strip(result.stdout)
    assert (tmp_path / name).is_dir()

    out = _strip(result.stdout)
    cd_lines = [line for line in out.splitlines() if "cd " in line]
    assert cd_lines, out
    assert f"cd {_shell_quote_arg(name)}" in " ".join(cd_lines), cd_lines


def test_closing_tag_in_project_name_does_not_crash(tmp_path: Path):
    """A name forming a closing tag raised MarkupError *after* the project had
    been created, so init reported failure for work it had completed."""
    name = "app[/red]x"
    result = _init(tmp_path, name)

    assert result.exception is None or not isinstance(
        result.exception, Exception
    ) or "MarkupError" not in type(result.exception).__name__, (
        f"unexpected {type(result.exception).__name__}: {result.exception}"
    )
    assert result.exit_code == 0, _strip(result.stdout)
    assert (tmp_path / name).is_dir()
    assert f"cd {_shell_quote_arg(name)}" in _strip(result.stdout)


def test_invalid_integration_value_is_rendered_literally(tmp_path: Path):
    """An invalid `--integration` value is echoed back; it must not be parsed as
    markup (nor raise) when it contains a bracket run."""
    previous = os.getcwd()
    os.chdir(tmp_path)
    try:
        result = CliRunner().invoke(
            app,
            ["init", "proj", "--integration", "nope[/red]", "--ignore-agent-tools"],
            catch_exceptions=True,
        )
    finally:
        os.chdir(previous)

    assert result.exit_code != 0
    assert "nope[/red]" in _strip(result.stdout)
    assert "PowerShell Support Notice" not in result.stderr


def _fail_shared_infra(monkeypatch, unowned: str | None = None, probe=None):
    """Make the shared-infrastructure step fail part-way, as a full disk would.

    ``_install_shared_infra_or_exit`` turns the ``OSError`` into
    ``typer.Exit(1)``, which is how init sees a real shared-infra failure.
    ``unowned`` names a project-root file written outside any journalled
    scope, standing in for a concurrent write the rollback must preserve.
    ``probe`` is called with the project path init passed to the installer.
    """
    import specify_cli

    def partial_install(project_path, *args, **kwargs):
        if probe is not None:
            probe(Path(project_path))
        scripts = Path(project_path) / ".specify" / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        (scripts / "partial.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
        if unowned:
            (Path(project_path) / unowned).write_text("unowned\n", encoding="utf-8")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(specify_cli, "_install_shared_infra", partial_install)


def test_shared_infra_failure_removes_new_project_dir(tmp_path: Path, monkeypatch):
    """A failed init into a new directory removes it, so a retry can succeed.

    The shared-infrastructure failure arrives as ``typer.Exit(1)``. It used to
    be re-raised before the cleanup ran, leaving a half-initialized project
    that made the retry fail with "Directory already exists".
    """
    # Scope only the failing installer, so the retry keeps the home and
    # environment isolation fixtures.
    with monkeypatch.context() as failing:
        _fail_shared_infra(failing)
        result = _init(tmp_path, "proj")

    assert result.exit_code == 1, _strip(result.stdout)
    assert "Failed to install shared infrastructure" in _strip(result.stdout)
    assert not (tmp_path / "proj").exists()

    retry = _init(tmp_path, "proj")
    assert retry.exit_code == 0, _strip(retry.stdout)
    assert (tmp_path / "proj" / ".specify").is_dir()


def test_shared_infra_failure_leaves_noncanonical_target_to_lifecycle(
    tmp_path: Path, monkeypatch
):
    """Lifecycle rollback, not init's cleanup, owns a noncanonical new target.

    The lifecycle records ``anchor/../proj`` as spelled while init works with
    the resolved path. The lookup must still match, so init leaves the
    directory to journal rollback, which preserves files it does not own
    instead of deleting the whole target.
    """
    from specify_cli.integrations import installer
    from specify_cli.integrations._lifecycle import initial_directory_state

    (tmp_path / "anchor").mkdir()
    monkeypatch.setattr(installer, "read_records", lambda root: {"generic": {}})
    monkeypatch.setattr(installer, "load_installed_integrations", lambda root: None)
    lookups: dict[str, object] = {}

    def probe(project_path: Path) -> None:
        # The deletion guard also checks lifecycle_owns_rollback(), so assert
        # the lookup itself: it must match the resolved target init uses and
        # still reject an unrelated directory.
        lookups["target"] = project_path
        lookups["resolved"] = initial_directory_state(project_path)
        lookups["unrelated"] = initial_directory_state(tmp_path / "anchor")

    _fail_shared_infra(monkeypatch, unowned="concurrent.txt", probe=probe)

    result = _init(tmp_path, str(Path("anchor") / ".." / "proj"))

    assert result.exit_code == 1, _strip(result.stdout)
    project = tmp_path / "proj"
    assert lookups["target"] == project.resolve()
    assert lookups["resolved"] == (False, [])
    assert lookups["unrelated"] is None
    assert (project / "concurrent.txt").read_text(encoding="utf-8") == "unowned\n"


def test_shared_infra_failure_keeps_existing_project_dir(tmp_path: Path, monkeypatch):
    """A failed init never deletes a directory that existed before it ran."""
    existing = tmp_path / "proj"
    existing.mkdir()
    keep = existing / "notes.txt"
    keep.write_text("user data\n", encoding="utf-8")
    _fail_shared_infra(monkeypatch)

    previous = os.getcwd()
    os.chdir(tmp_path)
    try:
        result = CliRunner().invoke(
            app,
            [
                "init", "proj", "--force",
                "--integration", "generic",
                "--integration-options", "--commands-dir .agent/commands",
                "--ignore-agent-tools", "--offline",
            ],
            catch_exceptions=True,
        )
    finally:
        os.chdir(previous)

    assert result.exit_code == 1, _strip(result.stdout)
    assert keep.read_text(encoding="utf-8") == "user data\n"


def _cd_argument(stdout: str) -> str:
    """Return the argument of the printed `cd` command, verbatim.

    The line is rendered inside a Rich panel, so the trailing box-drawing
    border and its padding are stripped before the argument is compared.
    """
    marker = "Go to the project folder: cd "
    for line in _strip(stdout).splitlines():
        if marker in line:
            return line.split(marker, 1)[1].rstrip().rstrip("│").rstrip()
    raise AssertionError(f"no cd line in output:\n{stdout}")


@pytest.mark.parametrize("name", ["proj v2", "my project"])
def test_cd_line_quotes_a_name_containing_whitespace(tmp_path: Path, name: str):
    """Rich-escaping alone left `cd proj v2`, which every shell reads as two
    arguments, so the copy-pasted command did not enter the directory."""
    result = _init(tmp_path, name)
    assert result.exit_code == 0, _strip(result.stdout)
    assert (tmp_path / name).is_dir()

    printed = _cd_argument(result.stdout)
    assert printed != name, "a whitespace-bearing name must be quoted"
    assert name in printed, printed
    assert printed == _shell_quote_arg(name)


def test_ordinary_name_is_not_quoted(tmp_path: Path):
    """The common case must stay byte-identical: no gratuitous quoting."""
    result = _init(tmp_path, "my-project")
    assert result.exit_code == 0, _strip(result.stdout)
    assert _cd_argument(result.stdout) == "my-project"


@requires_bash
@pytest.mark.parametrize("name", ["proj v2", "proj [v2]", "my-project"])
def test_printed_cd_command_actually_changes_directory(tmp_path: Path, name: str):
    """Execute the printed command rather than only inspecting it.

    This is the assertion the string comparisons cannot make: the rendered
    `cd <arg>` is fed to a real shell and must land in the created directory.
    """
    result = _init(tmp_path, name)
    assert result.exit_code == 0, _strip(result.stdout)
    target = tmp_path / name
    assert target.is_dir()

    printed = _cd_argument(result.stdout)
    proc = subprocess.run(
        ["bash", "-c", f"cd {printed} && pwd"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"cd {printed!r} failed: {proc.stderr}"
    assert Path(proc.stdout.strip()).name == name, proc.stdout


def test_shell_quote_arg_is_host_appropriate():
    """The helper follows `_version._render_argv`: list2cmdline on Windows,
    shlex.quote elsewhere. Names needing no quoting round-trip unchanged."""
    assert _shell_quote_arg("my-project") == "my-project"
    quoted = _shell_quote_arg("my project")
    assert quoted != "my project"
    if os.name == "nt":
        assert quoted == '"my project"'
    else:
        assert quoted == "'my project'"


@pytest.mark.parametrize("here", [False, True])
def test_output_free_init_recommends_switching_integrations(tmp_path, monkeypatch, here):
    from specify_cli.integrations.generic import GenericIntegration

    monkeypatch.setattr(GenericIntegration, "list_command_templates", lambda self: [])
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(
        app,
        [
            "init", *(["--here"] if here else ["proj"]),
            "--integration", "generic",
            "--integration-options", "--commands-dir .agent/commands",
            "--ignore-agent-tools",
        ],
    )
    assert result.exit_code == 0, result.output
    output = _strip(result.output)
    assert "Next Steps" in output
    if here:
        assert "You're already in the project directory!" in output
    else:
        assert "cd proj" in output
    assert "specify integration switch <key>" in output
    assert "Switch this project to it:" in output
    assert "Add it to this project:" not in output
    assert "specify integration list" in output
    assert "Start using" not in output
    assert "speckit." not in output
    assert "Enhancement Commands" not in output
    assert "Enhancement Skills" not in output
    project = tmp_path if here else tmp_path / "proj"
    assert not (project / ".agent" / "commands").exists()


def test_rendering_init_preserves_command_guidance(tmp_path):
    result = _init(tmp_path, "proj")
    assert result.exit_code == 0, result.output
    output = _strip(result.output)
    assert "Start using slash commands" in output
    for command in ("constitution", "specify", "plan", "tasks", "implement", "converge",
                    "clarify", "analyze", "checklist"):
        assert f"/speckit.{command}" in output
        assert (tmp_path / "proj" / ".agent" / "commands" / f"speckit.{command}.md").is_file()
    assert "Enhancement Commands" in output
    assert "specify integration switch <key>" not in output


def test_rendering_init_preserves_skill_guidance(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(
        app, ["init", "proj", "--integration", "copilot", "--ignore-agent-tools"],
    )
    assert result.exit_code == 0, result.output
    output = _strip(result.output)
    assert "Start using skills" in output
    assert "Enhancement Skills" in output
    assert "specify integration switch <key>" not in output
    for command in ("constitution", "specify", "plan", "tasks", "implement", "converge",
                    "clarify", "analyze", "checklist"):
        assert f"/speckit-{command}" in output
        assert (tmp_path / "proj" / ".github" / "skills" / f"speckit-{command}" / "SKILL.md").is_file()


def test_init_force_syncs_manifest_hash_for_preset_override(tmp_path, monkeypatch):
    """Re-init must record preset bytes and retain setup's other files (#5078)."""
    from specify_cli.integrations.manifest import IntegrationManifest

    monkeypatch.chdir(tmp_path)
    args = ["--integration", "codex", "--script", "sh", "--ignore-agent-tools", "--non-interactive"]
    result = CliRunner().invoke(app, ["init", "proj", *args])
    assert result.exit_code == 0, result.output
    project = tmp_path / "proj"
    preset = tmp_path / "tasks-preset"
    (preset / "commands").mkdir(parents=True)
    (preset / "commands/speckit.tasks.md").write_bytes(
        b"---\ndescription: Tasks override\n---\nPreset tasks body\n"
    )
    (preset / "preset.yml").write_bytes(b"""schema_version: '1.0'
preset: {id: tasks-preset, name: Tasks Preset, version: 1.0.0, description: x}
requires: {speckit_version: '>=0.1.0'}
provides:
  templates:
  - {type: command, name: speckit.tasks, file: commands/speckit.tasks.md}
""")
    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, ["preset", "add", "--dev", str(preset)])
    assert result.exit_code == 0, result.output
    plan_rel = ".agents/skills/speckit-plan/SKILL.md"
    original_plan = (project / plan_rel).read_bytes()
    (project / plan_rel).write_bytes(b"User-edited skill\n")

    result = CliRunner().invoke(app, ["init", "--here", "--force", *args])
    assert result.exit_code == 0, result.output

    manifest = IntegrationManifest.load("codex", project)
    rel = ".agents/skills/speckit-tasks/SKILL.md"
    content = (project / rel).read_bytes()
    assert b"Preset tasks body" in content
    assert manifest.files[rel] == hashlib.sha256(content).hexdigest(), (
        "manifest hash must match the preset-overridden skill (#5078)"
    )
    assert (project / plan_rel).read_bytes() == original_plan, "force re-init still replaces user edits"
    assert manifest.files[plan_rel] == hashlib.sha256(original_plan).hexdigest()
    result = CliRunner().invoke(app, ["integration", "status", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["modified_managed_files"] == 0
    result = CliRunner().invoke(app, ["integration", "upgrade", "codex", "--script", "sh"])
    assert result.exit_code == 0, result.output


def test_init_force_keeps_recovered_markers(tmp_path, monkeypatch):
    """Re-init resync must not re-record files registration left unchanged (#5078)."""
    from specify_cli.integrations import get_integration
    from specify_cli.integrations.manifest import IntegrationManifest

    monkeypatch.chdir(tmp_path)
    args = ["--integration", "codex", "--script", "sh", "--ignore-agent-tools", "--non-interactive"]
    result = CliRunner().invoke(app, ["init", "proj", *args])
    assert result.exit_code == 0, result.output
    project = tmp_path / "proj"
    integration_class = type(get_integration("codex"))
    original_setup = integration_class.setup
    rel = ".agents/skills/speckit-plan/SKILL.md"

    def setup_with_recovered_file(self, project_root, manifest, *args, **kwargs):
        created = original_setup(self, project_root, manifest, *args, **kwargs)
        manifest.record_existing(rel, recovered=True)
        return created

    monkeypatch.setattr(integration_class, "setup", setup_with_recovered_file)
    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, ["init", "--here", "--force", *args])

    assert result.exit_code == 0, result.output
    assert IntegrationManifest.load("codex", project).is_recovered(rel)


def test_init_force_registers_extensions_as_skills_in_skills_mode(tmp_path, monkeypatch):
    """Force re-init into a skills-mode agent must register extensions as skills (#5321).

    The force re-registration reads the saved ai / ai_skills init options to
    decide skill vs command rendering. Before the fix it ran before those
    options were saved, so a skills-mode re-init wrote command files for the
    extension instead of SKILL.md files.
    """
    from specify_cli.extensions import ExtensionManager

    result = _init(tmp_path, "proj")
    assert result.exit_code == 0, _strip(result.stdout)
    project = tmp_path / "proj"

    ext_dir = tmp_path / "test-ext"
    (ext_dir / "commands").mkdir(parents=True)
    (ext_dir / "extension.yml").write_text(
        "schema_version: '1.0'\n"
        "extension:\n"
        "  id: test-ext\n"
        "  name: Test Extension\n"
        "  version: 1.0.0\n"
        "  description: A test extension for skill registration\n"
        "requires:\n"
        "  speckit_version: '>=0.1.0'\n"
        "provides:\n"
        "  commands:\n"
        "    - name: speckit.test-ext.hello\n"
        "      file: commands/hello.md\n"
        "      description: Test hello command\n",
        encoding="utf-8",
    )
    (ext_dir / "commands" / "hello.md").write_text(
        "---\n"
        "description: \"Test hello command\"\n"
        "---\n"
        "\n"
        "# Hello Command\n"
        "\n"
        "Run this to say hello.\n"
        "$ARGUMENTS\n",
        encoding="utf-8",
    )
    ExtensionManager(project).install_from_directory(
        ext_dir, "0.1.0", register_commands=False
    )

    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, [
        "init", "--here", "--force", "--integration", "copilot",
        "--script", "sh", "--non-interactive", "--ignore-agent-tools", "--offline",
    ])
    assert result.exit_code == 0, _strip(result.stdout)

    assert (project / ".github" / "skills" / "speckit-test-ext-hello" / "SKILL.md").is_file()
    assert not (project / ".github" / "agents" / "speckit.test-ext.hello.agent.md").exists()


def _create_test_extension(tmp_path: Path) -> Path:
    """Create a minimal extension dir with one hello command."""
    ext_dir = tmp_path / "test-ext"
    (ext_dir / "commands").mkdir(parents=True)
    (ext_dir / "extension.yml").write_text(
        "schema_version: '1.0'\n"
        "extension:\n"
        "  id: test-ext\n"
        "  name: Test Extension\n"
        "  version: 1.0.0\n"
        "  description: A test extension for skill registration\n"
        "requires:\n"
        "  speckit_version: '>=0.1.0'\n"
        "provides:\n"
        "  commands:\n"
        "    - name: speckit.test-ext.hello\n"
        "      file: commands/hello.md\n"
        "      description: Test hello command\n",
        encoding="utf-8",
    )
    (ext_dir / "commands" / "hello.md").write_text(
        "---\n"
        "description: \"Test hello command\"\n"
        "---\n"
        "\n"
        "# Hello Command\n"
        "\n"
        "Run this to say hello.\n"
        "$ARGUMENTS\n",
        encoding="utf-8",
    )
    return ext_dir


def test_init_force_rejects_symlinked_extension_skill_destination(tmp_path, monkeypatch):
    """Force re-init must not write SKILL.md through a symlinked skill dir (#5323).

    With force=True the pre-existing-directory guards in
    ``_register_extension_skills`` are bypassed, so a skill directory that
    is a symlink to a location outside the project would receive the
    generated SKILL.md. The destination must be rejected before any write.
    """
    from specify_cli.extensions import ExtensionManager

    result = _init(tmp_path, "proj")
    assert result.exit_code == 0, _strip(result.stdout)
    project = tmp_path / "proj"

    ext_dir = tmp_path / "test-ext"
    (ext_dir / "commands").mkdir(parents=True)
    (ext_dir / "extension.yml").write_text(
        "schema_version: '1.0'\n"
        "extension:\n"
        "  id: test-ext\n"
        "  name: Test Extension\n"
        "  version: 1.0.0\n"
        "  description: A test extension for skill registration\n"
        "requires:\n"
        "  speckit_version: '>=0.1.0'\n"
        "provides:\n"
        "  commands:\n"
        "    - name: speckit.test-ext.hello\n"
        "      file: commands/hello.md\n"
        "      description: Test hello command\n",
        encoding="utf-8",
    )
    (ext_dir / "commands" / "hello.md").write_text(
        "---\n"
        "description: \"Test hello command\"\n"
        "---\n"
        "\n"
        "# Hello Command\n"
        "\n"
        "Run this to say hello.\n"
        "$ARGUMENTS\n",
        encoding="utf-8",
    )
    ExtensionManager(project).install_from_directory(
        ext_dir, "0.1.0", register_commands=False
    )

    # Plant a symlink where the extension skill would be written, pointing
    # outside the project.
    outside = tmp_path / "outside"
    outside.mkdir()
    skill_subdir = project / ".github" / "skills" / "speckit-test-ext-hello"
    skill_subdir.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(outside, skill_subdir, target_is_directory=True)
    except OSError:
        pytest.skip("Current platform/user cannot create directory symlinks")

    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, [
        "init", "--here", "--force", "--integration", "copilot",
        "--script", "sh", "--non-interactive", "--ignore-agent-tools", "--offline",
    ])
    assert result.exit_code == 0, _strip(result.stdout)

    assert not (outside / "SKILL.md").exists()
    assert skill_subdir.is_symlink()


def test_shared_directory_validator_rejects_windows_junction(tmp_path, monkeypatch):
    """A junction inside the trusted root is still a redirect (#5323).

    Path.is_symlink() is False for a Windows directory junction and
    resolve() follows it, so a junction pointing elsewhere inside the
    project passed the containment check while redirecting SKILL.md
    writes. The validator must reject reparse points, not just symlinks.
    """
    from specify_cli.shared_infra import (
        SymlinkedSharedPathError,
        _validate_safe_shared_directory,
    )

    skills = tmp_path / ".github" / "skills"
    junction = skills / "speckit-test-ext-hello"
    junction.mkdir(parents=True)

    # Simulate the junction: isjunction reports it, is_symlink does not.
    monkeypatch.setattr(
        os.path, "isjunction", lambda p: Path(p) == junction, raising=False
    )
    assert not junction.is_symlink()

    with pytest.raises(SymlinkedSharedPathError):
        _validate_safe_shared_directory(tmp_path, junction)


def test_relative_project_root_still_registers_extension_skills(tmp_path, monkeypatch):
    """Extension skills must register when the project root is relative (#5323).

    With ExtensionManager(Path(".")), the skills directory is relative
    while _extension_skill_trusted_root() returns an absolute root, so
    the trusted-root validation rejected every normal destination and
    the handler silently skipped the skill. Relative roots must be
    normalized before validation.
    """
    from specify_cli.extensions import ExtensionManager

    result = _init(tmp_path, "proj")
    assert result.exit_code == 0, _strip(result.stdout)
    project = tmp_path / "proj"

    ext_dir = _create_test_extension(tmp_path)

    # Switch the saved options to copilot (skills mode) first, mirroring
    # the #5321 force re-init path; no extension is installed yet.
    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, [
        "init", "--here", "--force", "--integration", "copilot",
        "--script", "sh", "--non-interactive", "--ignore-agent-tools", "--offline",
    ])
    assert result.exit_code == 0, _strip(result.stdout)

    manager = ExtensionManager(Path("."))
    manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

    assert (project / ".github" / "skills" / "speckit-test-ext-hello" / "SKILL.md").is_file()


def test_init_force_does_not_modify_hard_linked_skill_file(tmp_path, monkeypatch):
    """Force re-init must not write SKILL.md in place through a hard link (#5323).

    A hard-linked SKILL.md shares its inode with other paths, so writing
    it in place would change every linked copy. Forced registration must
    replace the file without modifying the shared data.
    """
    from specify_cli.extensions import ExtensionManager

    result = _init(tmp_path, "proj")
    assert result.exit_code == 0, _strip(result.stdout)
    project = tmp_path / "proj"

    ext_dir = _create_test_extension(tmp_path)

    # Switch the saved options to copilot (skills mode) first, mirroring
    # the #5321 force re-init path, so installation registers the skill
    # under .github/skills.
    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, [
        "init", "--here", "--force", "--integration", "copilot",
        "--script", "sh", "--non-interactive", "--ignore-agent-tools", "--offline",
    ])
    assert result.exit_code == 0, _strip(result.stdout)

    ExtensionManager(project).install_from_directory(
        ext_dir, "0.1.0", register_commands=False
    )

    # Pre-create the skill file with known content and hard-link it
    # outside the project.
    skill_file = project / ".github" / "skills" / "speckit-test-ext-hello" / "SKILL.md"
    assert skill_file.is_file()
    old_content = "---\nold: content\n---\n\n# Old Skill\n"
    skill_file.write_text(old_content, encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_link = outside / "SKILL.md"
    try:
        os.link(skill_file, outside_link)
    except OSError:
        pytest.skip("Current platform/user cannot create hard links")

    result = CliRunner().invoke(app, [
        "init", "--here", "--force", "--integration", "copilot",
        "--script", "sh", "--non-interactive", "--ignore-agent-tools", "--offline",
    ])
    assert result.exit_code == 0, _strip(result.stdout)

    # The linked copy outside the project must be untouched...
    assert outside_link.read_text(encoding="utf-8") == old_content
    # ...while the project's skill was regenerated.
    assert skill_file.read_text(encoding="utf-8") != old_content
    assert skill_file.is_file() and not skill_file.is_symlink()


def test_init_force_skips_hard_linked_skill_when_detach_fails(tmp_path, monkeypatch):
    """Force re-init must skip a hard-linked SKILL.md it cannot detach (#5323).

    If dropping the hard link raises OSError (for example, the file lives
    in a non-writable directory), writing in place would modify every
    linked copy, so the skill must be skipped instead of written. The
    init itself still succeeds.
    """
    from specify_cli.extensions import ExtensionManager

    result = _init(tmp_path, "proj")
    assert result.exit_code == 0, _strip(result.stdout)
    project = tmp_path / "proj"

    ext_dir = _create_test_extension(tmp_path)

    # Switch the saved options to copilot (skills mode) first, mirroring
    # the #5321 force re-init path, so installation registers the skill
    # under .github/skills.
    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, [
        "init", "--here", "--force", "--integration", "copilot",
        "--script", "sh", "--non-interactive", "--ignore-agent-tools", "--offline",
    ])
    assert result.exit_code == 0, _strip(result.stdout)

    ExtensionManager(project).install_from_directory(
        ext_dir, "0.1.0", register_commands=False
    )

    # Pre-create the skill file with known content and hard-link it
    # outside the project.
    skill_file = project / ".github" / "skills" / "speckit-test-ext-hello" / "SKILL.md"
    assert skill_file.is_file()
    old_content = "---\nold: content\n---\n\n# Old Skill\n"
    skill_file.write_text(old_content, encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_link = outside / "SKILL.md"
    try:
        os.link(skill_file, outside_link)
    except OSError:
        pytest.skip("Current platform/user cannot create hard links")

    # Make only this skill's detach fail, mirroring an unlink denied by
    # the directory permissions; every other unlink still works.
    import specify_cli.integrations._file_changes as file_changes

    real_unlink = file_changes.unlink

    def _fail_skill_detach(path, *, missing_ok=False):
        if os.fspath(path) == os.fspath(skill_file):
            raise OSError("cannot unlink hard-linked skill file")
        return real_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(file_changes, "unlink", _fail_skill_detach)

    result = CliRunner().invoke(app, [
        "init", "--here", "--force", "--integration", "copilot",
        "--script", "sh", "--non-interactive", "--ignore-agent-tools", "--offline",
    ])
    assert result.exit_code == 0, _strip(result.stdout)

    # The linked copy outside the project must be untouched...
    assert outside_link.read_text(encoding="utf-8") == old_content
    # ...and the project's skill must be left as it was, not overwritten
    # in place through the surviving hard link.
    assert skill_file.read_text(encoding="utf-8") == old_content
    assert skill_file.stat().st_nlink > 1
def _init_args(key: str) -> list[str]:
    args = ["--integration", key, "--script", "sh", "--ignore-agent-tools", "--non-interactive"]
    if key == "generic":
        args += ["--integration-options", "--commands-dir .myagent/commands/"]
    return args


def _fail_init_at(monkeypatch, failure: str, key: str) -> None:
    """Make ``init`` raise after setup(), at its manifest save, or at its state write."""
    from specify_cli.integrations import _commands, get_integration
    from specify_cli.integrations.manifest import IntegrationManifest

    def fail(*args, **kwargs):
        raise OSError("disk full")

    if failure == "setup":
        integration_class = type(get_integration(key))
        real_setup = integration_class.setup

        def setup(self, *args, **kwargs):
            real_setup(self, *args, **kwargs)
            fail()

        monkeypatch.setattr(integration_class, "setup", setup)
    elif failure == "manifest":
        real_save = IntegrationManifest.save

        def save(self, *args, **kwargs):
            if self.key == key:
                fail()
            return real_save(self, *args, **kwargs)

        monkeypatch.setattr(IntegrationManifest, "save", save)
    elif failure == "manifest-write":
        from specify_cli.integrations import manifest as manifest_module

        real_mkstemp = manifest_module.tempfile.mkstemp

        def mkstemp(*args, **kwargs):
            prefix = kwargs.get("prefix", args[1] if len(args) > 1 else "")
            if f".{key}.manifest.json." in str(prefix):
                fail()
            return real_mkstemp(*args, **kwargs)

        monkeypatch.setattr(manifest_module.tempfile, "mkstemp", mkstemp)
    else:
        monkeypatch.setattr(_commands, "_write_integration_json", fail)


def _existing_target(tmp_path: Path, monkeypatch, existing: str, key: str) -> Path:
    project = tmp_path / "proj"
    project.mkdir()
    (project / "README.md").write_text("user file\n", encoding="utf-8")
    # A user settings file some integrations merge into (Copilot).
    (project / ".vscode").mkdir()
    (project / ".vscode" / "settings.json").write_text('{"editor.tabSize": 2}\n', encoding="utf-8")
    if existing == "project":
        monkeypatch.chdir(project)
        result = CliRunner().invoke(app, ["init", "--here", "--force", *_init_args(key)])
        assert result.exit_code == 0, result.output
    return project


@pytest.mark.parametrize("existing", ["project", "plain"])
@pytest.mark.parametrize("failure", ["setup", "manifest", "manifest-write", "state"])
def test_init_here_rolls_back_when_it_fails_before_committing(tmp_path, monkeypatch, existing, failure):
    """``init --here`` that fails before its manifest and state commit restores the directory."""
    project = _existing_target(tmp_path, monkeypatch, existing, "claude")
    if existing == "project":
        skills = project / ".claude" / "skills"
        (skills / "speckit-plan" / "SKILL.md").write_text("# user customization\n", encoding="utf-8")
        (skills / "speckit-tasks" / "SKILL.md").unlink()
        (skills / "speckit-tasks").rmdir()
    before = _tree(project)
    _fail_init_at(monkeypatch, failure, "claude")

    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, ["init", "--here", "--force", *_init_args("claude")])

    assert result.exit_code != 0
    assert "disk full" in result.output
    assert _tree(project) == before


def _builtin_keys() -> list[str]:
    from specify_cli.integrations._lifecycle import BUILTIN_INTEGRATION_KEYS

    return sorted(BUILTIN_INTEGRATION_KEYS)


@pytest.mark.parametrize("existing", ["project", "plain"])
@pytest.mark.parametrize("key", _builtin_keys())
def test_init_here_rolls_back_a_failed_setup_for_every_builtin(
    tmp_path, monkeypatch, key, existing, _isolate_home,
):
    """No built-in integration writes outside what the init journal can restore."""
    import json as _json

    project = _existing_target(tmp_path, monkeypatch, existing, key)
    manifest = project / ".specify" / "integrations" / f"{key}.manifest.json"
    if manifest.exists():
        # A user edit to a generated file shows whether setup() rewrote it.
        for relative in sorted(_json.loads(manifest.read_text(encoding="utf-8"))["files"]):
            (project / relative).write_text("user edit\n", encoding="utf-8")
            break
    home_skills = _isolate_home / ".hermes" / "skills"
    if key == "hermes" and existing == "project":
        # Hermes writes its skills under the home directory, not the project.
        customized = sorted(home_skills.rglob("SKILL.md"))[0]
        customized.write_text("# user customization\n", encoding="utf-8")
    before = _tree(project)
    before_home = _tree(_isolate_home)
    _fail_init_at(monkeypatch, "setup", key)

    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, ["init", "--here", "--force", *_init_args(key)])

    assert result.exit_code != 0
    assert "disk full" in result.output
    assert _tree(project) == before
    assert _tree(_isolate_home) == before_home
    if key == "hermes" and existing == "project":
        assert customized.read_text(encoding="utf-8") == "# user customization\n"


# Bob's and Copilot's default layouts never call list_command_templates().
@pytest.mark.parametrize("key", [key for key in _builtin_keys() if key not in {"bob", "copilot"}])
def test_init_here_rollback_removes_a_commands_dir_created_before_the_first_write(
    tmp_path, monkeypatch, key, _isolate_home,
):
    """A setup() that fails after creating its commands directory leaves none of it behind."""
    from specify_cli.integrations import get_integration

    project = _existing_target(tmp_path, monkeypatch, "plain", key)
    before = _tree(project)
    before_home = _tree(_isolate_home)
    # Reading the first template fails after setup() has created the directory.
    missing = tmp_path / "templates" / "plan.md"
    monkeypatch.setattr(type(get_integration(key)), "list_command_templates", lambda self: [missing])

    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, ["init", "--here", "--force", *_init_args(key)])

    assert result.exit_code != 0
    assert _tree(project) == before
    # Hermes creates its skills directory, and its parents, under the home directory.
    assert _tree(_isolate_home) == before_home


@pytest.mark.parametrize("key", ["generic", "gemini", "forge", "rovodev"])
def test_init_here_rollback_keeps_an_empty_directory_it_did_not_create(tmp_path, monkeypatch, key):
    """Rollback removes only the directories its own operation created, not every new empty one."""
    from specify_cli.integrations import get_integration

    project = _existing_target(tmp_path, monkeypatch, "plain", key)
    before_files, before_directories = _tree(project)
    folder = ".myagent/commands" if key == "generic" else get_integration(key).config["folder"]
    unrelated = project / folder / "user-notes"
    missing = tmp_path / "templates" / "plan.md"

    def templates(self):
        # Another process creates an empty directory under a journal scope
        # after the census, then setup() fails before its first write.
        unrelated.mkdir(parents=True, exist_ok=True)
        return [missing]

    monkeypatch.setattr(type(get_integration(key)), "list_command_templates", templates)

    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, ["init", "--here", "--force", *_init_args(key)])

    assert result.exit_code != 0
    assert unrelated.is_dir()
    kept = {
        path.relative_to(project).as_posix()
        for path in (unrelated, *unrelated.parents) if project in path.parents
    }
    assert _tree(project) == (before_files, before_directories | kept)


def test_init_here_runs_unjournalled_when_an_existing_generic_output_is_a_symlink(tmp_path, monkeypatch):
    """An untracked commands directory holding a symlinked output initializes as before."""
    project = _existing_target(tmp_path, monkeypatch, "plain", "generic")
    commands = project / ".myagent" / "commands"
    commands.mkdir(parents=True)
    target = project / "shared-plan.md"
    target.write_text("user plan\n", encoding="utf-8")
    _symlink_or_skip(commands / "speckit.plan.md", target)

    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, ["init", "--here", "--force", *_init_args("generic")])

    assert result.exit_code == 0, result.output
    assert (commands / "speckit.plan.md").is_symlink()


def test_init_here_runs_unjournalled_when_a_scope_is_a_symlink(tmp_path, monkeypatch):
    """A layout the journal cannot cover keeps initializing as it did before."""
    project = _existing_target(tmp_path, monkeypatch, "project", "claude")
    shared = tmp_path / "shared-extensions"
    shared.mkdir()
    extensions = project / ".specify" / "extensions"
    if extensions.exists():
        shutil.rmtree(extensions)
    _symlink_or_skip(extensions, shared, directory=True)
    from specify_cli.integrations import _lifecycle

    entered = []
    real_journalled = _lifecycle._journalled

    def journalled(*args, **kwargs):
        entered.append(args[0])
        return real_journalled(*args, **kwargs)

    monkeypatch.setattr(_lifecycle, "_journalled", journalled)

    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, ["init", "--here", "--force", *_init_args("claude")])

    assert result.exit_code == 0, result.output
    assert extensions.is_symlink()
    assert entered == []


@pytest.mark.parametrize("failure", ["setup", "state"])
def test_init_into_a_new_directory_removes_it_when_it_fails(tmp_path, monkeypatch, failure):
    """A fresh ``init <name>`` keeps cleaning up the directory it created."""
    _fail_init_at(monkeypatch, failure, "claude")
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(app, ["init", "proj", *_init_args("claude")])

    assert result.exit_code != 0
    assert "disk full" in result.output
    assert not (tmp_path / "proj").exists()


def test_init_force_registers_extensions_in_the_new_generic_commands_dir(tmp_path, monkeypatch):
    """Re-registration after ``init --force`` follows the new ``--commands-dir``."""
    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.chdir(project)
    base = ["--integration", "generic", "--script", "sh", "--ignore-agent-tools", "--non-interactive"]
    result = CliRunner().invoke(
        app, ["init", "--here", "--force", *base, "--integration-options", "--commands-dir .old/commands/"]
    )
    assert result.exit_code == 0, result.output
    result = CliRunner().invoke(app, ["extension", "add", "git"])
    assert result.exit_code == 0, result.output
    old_artifacts = sorted((project / ".old" / "commands").glob("speckit.git.*"))
    assert old_artifacts, "precondition: the extension registered into the first commands dir"
    for artifact in old_artifacts:
        artifact.unlink()

    result = CliRunner().invoke(
        app, ["init", "--here", "--force", *base, "--integration-options", "--commands-dir .new/commands/"]
    )

    assert result.exit_code == 0, result.output
    assert sorted(path.name for path in (project / ".new" / "commands").glob("speckit.git.*")) == [
        path.name for path in old_artifacts
    ]
    assert not list((project / ".old" / "commands").glob("speckit.git.*"))


def test_reparse_point_fallback_without_isjunction(tmp_path, monkeypatch):
    """Python 3.11 has no os.path.isjunction; the file attribute decides.

    Covers the Windows fallback in _is_reparse_point: a reparse-point
    attribute is rejected, an ordinary directory is accepted, and an
    lstat() failure is treated as not-a-reparse-point instead of raising.
    """
    from types import SimpleNamespace

    from specify_cli import shared_infra
    from specify_cli.shared_infra import (
        SymlinkedSharedPathError,
        _is_reparse_point,
        _validate_safe_shared_directory,
    )

    skills = tmp_path / ".github" / "skills"
    junction = skills / "speckit-test-ext-hello"
    junction.mkdir(parents=True)

    # Simulate Windows on Python 3.11: no isjunction, os.name is "nt".
    monkeypatch.delattr(os.path, "isjunction", raising=False)
    monkeypatch.setattr(shared_infra.os, "name", "nt")

    real_lstat = os.lstat

    def fake_lstat(attributes):
        def _lstat(path, *args, **kwargs):
            result = real_lstat(path, *args, **kwargs)
            # Compare as strings: os.name is patched to "nt" above, so
            # Path(path) would build a WindowsPath that never equals the
            # PosixPath junction on a POSIX test runner.
            is_junction = os.fspath(path) == os.fspath(junction)
            return SimpleNamespace(
                st_mode=result.st_mode,
                st_file_attributes=attributes if is_junction else 0,
            )

        return _lstat

    # Reparse-point attribute (0x400) set: rejected, even though
    # isjunction is absent and is_symlink() is False for a junction.
    monkeypatch.setattr(shared_infra.os, "lstat", fake_lstat(0x400))
    assert _is_reparse_point(junction) is True
    with pytest.raises(SymlinkedSharedPathError):
        _validate_safe_shared_directory(tmp_path, junction)

    # Ordinary directory attribute (FILE_ATTRIBUTE_DIRECTORY, 0x10):
    # accepted by both the helper and the validator.
    monkeypatch.setattr(shared_infra.os, "lstat", fake_lstat(0x10))
    assert _is_reparse_point(junction) is False
    _validate_safe_shared_directory(tmp_path, junction)

    # isjunction present but reporting False must not mask the attribute.
    monkeypatch.setattr(os.path, "isjunction", lambda p: False, raising=False)
    monkeypatch.setattr(shared_infra.os, "lstat", fake_lstat(0x400))
    assert _is_reparse_point(junction) is True

    # lstat() failure: not a reparse point, and no exception escapes.
    def failing_lstat(path, *args, **kwargs):
        raise OSError("cannot stat")

    monkeypatch.setattr(shared_infra.os, "lstat", failing_lstat)
    assert _is_reparse_point(junction) is False
