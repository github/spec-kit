"""Tests for the ``IntegrationBase.preflight_setup()`` hook and its CLI wiring."""

from __future__ import annotations

import hashlib
import os

import pytest

from specify_cli.integrations.base import IntegrationBase
from specify_cli.integrations.claude import ClaudeIntegration
from specify_cli.integrations.codex import CodexIntegration
from specify_cli.shared_infra import script_variant_dirs
from tests.conftest import strip_ansi
from tests.specify_cli.integrations._helpers import _init_project, _run_in_project


def _snapshot(project):
    """Map every file under *project* to its SHA-256, plus the directory set."""
    files = {}
    dirs = set()
    for root, dirnames, filenames in os.walk(project):
        for name in dirnames:
            dirs.add(os.path.relpath(os.path.join(root, name), project))
        for name in filenames:
            path = os.path.join(root, name)
            with open(path, "rb") as fh:
                files[os.path.relpath(path, project)] = hashlib.sha256(fh.read()).hexdigest()
    return files, dirs


def _refuse(exc):
    def preflight_setup(self, project_root, parsed_options=None, *, script_type=None):
        raise exc

    return preflight_setup


# (command args, integration class whose hook runs, project's initial integration)
_COMMANDS = {
    "install": (["integration", "install", "codex", "--script", "sh", "--force"], CodexIntegration, "claude"),
    "switch": (["integration", "switch", "codex", "--script", "sh"], CodexIntegration, "claude"),
    "upgrade": (["integration", "upgrade", "claude", "--script", "sh", "--force"], ClaudeIntegration, "claude"),
}


def test_default_preflight_accepts(tmp_path):
    assert CodexIntegration().preflight_setup(tmp_path, {}, script_type="sh") is None
    assert IntegrationBase.preflight_setup is CodexIntegration.preflight_setup


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("exc", [ValueError("bad config"), PermissionError("locked")])
def test_refusal_exits_before_any_write(tmp_path, monkeypatch, command, exc):
    args, cls, initial = _COMMANDS[command]
    project = _init_project(tmp_path, initial)
    # Make the shared infrastructure stale so a run past the hook would rewrite it.
    template = next((project / ".specify" / "templates").glob("*.md"))
    template.write_text("stale\n", encoding="utf-8")
    before = _snapshot(project)

    monkeypatch.setattr(cls, "preflight_setup", _refuse(exc))
    result = _run_in_project(project, args)

    assert result.exit_code == 1, result.output
    output = " ".join(strip_ansi(result.output).split())
    assert str(exc) in output
    assert "No files were changed." in output
    assert _snapshot(project) == before


@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_hook_receives_options_and_script_type(tmp_path, monkeypatch, command):
    args, cls, initial = _COMMANDS[command]
    project = _init_project(tmp_path, initial)
    calls = []

    def preflight_setup(self, project_root, parsed_options=None, *, script_type=None):
        calls.append((self.key, project_root, parsed_options, script_type))

    monkeypatch.setattr(cls, "preflight_setup", preflight_setup)
    result = _run_in_project(project, [*args, "--integration-options=--events false"])

    assert result.exit_code == 0, result.output
    assert len(calls) == 1
    key, root, parsed, script_type = calls[0]
    assert key == cls.key
    assert root.resolve() == project.resolve()
    assert parsed == {"events": "false"}
    assert script_type == "sh"


@pytest.mark.parametrize(
    ("script_type", "expected"),
    [
        ("sh", ("bash",)),
        ("ps", ("powershell",)),
        ("py", ("python", "powershell" if os.name == "nt" else "bash")),
    ],
)
def test_script_variant_dirs(script_type, expected):
    assert script_variant_dirs(script_type) == expected


@pytest.mark.parametrize("action", ["install", "switch", "upgrade"])
def test_event_config_symlink_refused_before_any_write(tmp_path, action):
    from tests.specify_cli.integrations._helpers import _symlink_or_skip, _tree

    key = "claude" if action == "upgrade" else "codex"
    project = _init_project(tmp_path, "claude")
    override = project / ".specify/integration-events.yml"
    override.write_text(
        f"integrations:\n  {key}:\n    events:\n      session_start:\n        command: speckit.test\n",
        encoding="utf-8",
    )
    config = project / (".claude/settings.json" if key == "claude" else ".codex/config.toml")
    config.parent.mkdir(parents=True, exist_ok=True)
    config.unlink(missing_ok=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "config"
    target.write_text("original\n", encoding="utf-8")
    _symlink_or_skip(config, target)
    before, before_outside = _tree(project), _tree(outside)
    args = ["integration", action, key, "--script", "sh"]
    if action in ("install", "upgrade"):
        args.append("--force")
    result = _run_in_project(project, args)
    output = " ".join(strip_ansi(result.output).split())
    assert result.exit_code == 1, output
    assert config.name in output
    assert "No files were changed." in output
    assert _tree(project) == before
    assert _tree(outside) == before_outside


@pytest.mark.parametrize("disabled", ["flag", "override"])
@pytest.mark.parametrize("present", [False, True])
def test_disabled_codex_symlinked_parent_cleanup(tmp_path, disabled, present):
    from tests.specify_cli.integrations._helpers import _symlink_or_skip, _tree

    project = _init_project(tmp_path, "claude")
    outside = tmp_path / "outside"
    outside.mkdir()
    if present:
        (outside / "config.toml").write_text("user = true\n", encoding="utf-8")
    _symlink_or_skip(project / ".codex", outside, directory=True)
    args = ["integration", "switch", "codex", "--script", "sh"]
    if disabled == "flag":
        args.append("--integration-options=--events false")
    else:
        (project / ".specify/integration-events.yml").write_text(
            "integrations:\n  codex:\n    events: {}\n", encoding="utf-8"
        )
    before, before_outside = _tree(project), _tree(outside)
    result = _run_in_project(project, args)
    if present:
        output = " ".join(strip_ansi(result.output).split())
        assert result.exit_code == 1, output
        assert ".codex/config.toml" in output
        assert "No files were changed." in output
        assert _tree(project) == before
    else:
        assert result.exit_code == 0, result.output
    assert _tree(outside) == before_outside


@pytest.mark.parametrize("disable", [False, True])
def test_dispatcher_symlink_upgrade_refused(tmp_path, disable):
    from tests.specify_cli.integrations._helpers import _symlink_or_skip, _tree

    project = _init_project(tmp_path, "claude")
    override = project / ".specify/integration-events.yml"
    override.write_text(
        "integrations:\n  claude:\n    events:\n      session_start:\n        command: speckit.test\n",
        encoding="utf-8",
    )
    if disable:
        result = _run_in_project(project, ["integration", "upgrade", "claude", "--force"])
        assert result.exit_code == 0, result.output
    dispatcher = project / ".specify/events.py"
    dispatcher.unlink(missing_ok=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "events.py"
    target.write_text("original\n", encoding="utf-8")
    _symlink_or_skip(dispatcher, target)
    before, before_outside = _tree(project), _tree(outside)
    args = ["integration", "upgrade", "claude", "--force"]
    if disable:
        args.append("--integration-options=--events false")
    result = _run_in_project(project, args)
    output = " ".join(strip_ansi(result.output).split())
    assert result.exit_code == 1, output
    assert ".specify/events.py" in output
    assert "No files were changed." in output
    assert _tree(project) == before
    assert _tree(outside) == before_outside


@pytest.mark.parametrize("destination", ["opencode.json", ".opencode/plugin/speckit-events.ts"])
@pytest.mark.parametrize("configure", [False, True])
def test_opencode_event_destinations_preflight(tmp_path, destination, configure):
    from tests.specify_cli.integrations._helpers import _symlink_or_skip, _tree

    project = _init_project(tmp_path, "claude")
    (project / ".specify/integration-events.yml").write_text(
        "integrations:\n  opencode:\n    events:\n      session_start:\n        command: speckit.test\n",
        encoding="utf-8",
    )
    path = project / destination
    path.parent.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "file"
    target.write_text("original\n", encoding="utf-8")
    _symlink_or_skip(path, target)
    before, before_outside = _tree(project), _tree(outside)
    args = ["integration", "switch", "opencode", "--script", "sh"]
    if configure:
        args.append("--integration-options=--configure-ignore-file")
    result = _run_in_project(project, args)
    output = " ".join(strip_ansi(result.output).split())
    assert result.exit_code == 1, output
    assert destination in output
    assert "No files were changed." in output
    assert _tree(project) == before
    assert _tree(outside) == before_outside


def test_override_without_super_cannot_bypass_event_preflight(tmp_path, monkeypatch):
    from tests.specify_cli.integrations._helpers import _symlink_or_skip, _tree

    project = _init_project(tmp_path, "claude")
    (project / ".specify/integration-events.yml").write_text(
        "integrations:\n  codex:\n    events:\n      session_start:\n        command: speckit.test\n",
        encoding="utf-8",
    )
    config = project / ".codex/config.toml"
    config.parent.mkdir()
    target = tmp_path / "outside"
    target.write_text("original", encoding="utf-8")
    _symlink_or_skip(config, target)
    calls = []
    monkeypatch.setattr(CodexIntegration, "preflight_setup", lambda *a, **k: calls.append(True))
    before = _tree(project)
    result = _run_in_project(project, ["integration", "switch", "codex"])
    output = " ".join(strip_ansi(result.output).split())
    assert calls == [True]
    assert result.exit_code == 1, output
    assert ".codex/config.toml" in output
    assert "No files were changed." in output
    assert _tree(project) == before
    assert target.read_text(encoding="utf-8") == "original"


def test_upgrade_resolves_events_once(tmp_path, caplog):
    project = _init_project(tmp_path, "claude")
    (project / ".specify/integration-events.yml").write_text("[invalid", encoding="utf-8")
    caplog.clear()
    result = _run_in_project(project, ["integration", "upgrade", "claude", "--force"])
    assert result.exit_code == 0, result.output
    warnings = [r for r in caplog.records if "Could not read or parse" in r.message]
    assert len(warnings) == 1


def test_init_existing_project_preflight_refuses_before_any_write(tmp_path):
    from tests.specify_cli.integrations._helpers import _symlink_or_skip, _tree

    project = _init_project(tmp_path, "claude")
    (project / ".specify/integration-events.yml").write_text(
        "integrations:\n  claude:\n    events:\n      session_start:\n        command: speckit.test\n",
        encoding="utf-8",
    )
    config = project / ".claude/settings.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.unlink(missing_ok=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "settings.json"
    target.write_text('{"user": true}\n', encoding="utf-8")
    _symlink_or_skip(config, target)
    before, before_outside = _tree(project), _tree(outside)

    result = _run_in_project(
        project,
        ["init", "--here", "--integration", "claude", "--script", "sh", "--ignore-agent-tools", "--force", "--offline"],
    )

    output = " ".join(strip_ansi(result.output).split())
    assert result.exit_code == 1, output
    assert "Cannot initialize integration 'claude'" in output
    assert ".claude/settings.json" in output
    assert "No files were changed." in output
    assert _tree(project) == before
    assert _tree(outside) == before_outside


def test_init_new_directory_preflight_refusal_removes_created_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(ClaudeIntegration, "preflight_setup", _refuse(ValueError("bad init config")))
    result = _run_in_project(
        tmp_path,
        ["init", "new-proj", "--integration", "claude", "--script", "sh", "--ignore-agent-tools", "--offline"],
    )

    output = " ".join(strip_ansi(result.output).split())
    assert result.exit_code == 1, output
    assert "Cannot initialize integration 'claude': bad init config" in output
    assert "No files were changed." in output
    assert not (tmp_path / "new-proj").exists()


@pytest.mark.parametrize("present", [False, True])
def test_init_disabled_codex_symlinked_parent_cleanup(tmp_path, present):
    from tests.specify_cli.integrations._helpers import _symlink_or_skip, _tree

    project = tmp_path / "proj"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    if present:
        (outside / "config.toml").write_text("user = true\n", encoding="utf-8")
    _symlink_or_skip(project / ".codex", outside, directory=True)
    before, before_outside = _tree(project), _tree(outside)

    result = _run_in_project(
        project,
        [
            "init",
            "--here",
            "--integration",
            "codex",
            "--script",
            "sh",
            "--ignore-agent-tools",
            "--force",
            "--offline",
            "--integration-options=--events false",
        ],
    )

    if present:
        output = " ".join(strip_ansi(result.output).split())
        assert result.exit_code == 1, output
        assert ".codex/config.toml" in output
        assert "No files were changed." in output
        assert _tree(project) == before
    else:
        assert result.exit_code == 0, result.output
    assert _tree(outside) == before_outside


@pytest.mark.parametrize(
    ("args", "action"),
    [
        (["integration", "switch", "codex", "--script", "sh"], "switch from"),
        (["integration", "uninstall", "claude"], "uninstall"),
    ],
)
def test_switch_and_uninstall_refuse_symlinked_dispatcher_before_teardown(tmp_path, args, action):
    from tests.specify_cli.integrations._helpers import _symlink_or_skip, _tree

    project = _init_project(tmp_path, "claude")
    (project / ".specify/integration-events.yml").write_text(
        "integrations:\n  claude:\n    events:\n      session_start:\n        command: speckit.test\n",
        encoding="utf-8",
    )
    upgrade_result = _run_in_project(project, ["integration", "upgrade", "claude", "--force"])
    assert upgrade_result.exit_code == 0, upgrade_result.output

    dispatcher = project / ".specify/events.py"
    assert dispatcher.is_file()
    dispatcher.unlink()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "events.py"
    target.write_text("# external\n", encoding="utf-8")
    _symlink_or_skip(dispatcher, target)
    before, before_outside = _tree(project), _tree(outside)

    result = _run_in_project(project, args)

    output = " ".join(strip_ansi(result.output).split())
    assert result.exit_code == 1, output
    assert f"Cannot {action} integration 'claude'" in output
    assert ".specify/events.py" in output
    assert "No files were changed." in output
    assert "Uninstalling current integration:" not in output
    assert _tree(project) == before
    assert _tree(outside) == before_outside
