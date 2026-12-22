"""Tests for ``specify extension remove``.

Mirrors ``specify_cli.extensions.command_remove``.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml
from typer.testing import CliRunner

from specify_cli import app
from specify_cli.extensions import (
    ExtensionManager,
    ExtensionRegistry,
)
from tests.specify_cli.integrations._helpers import _init_project, _run_in_project


class TestExtensionRemoveCLI:
    """CLI tests for `specify extension remove` confirmation prompt wording."""

    def _install_ext(self, project_dir, ext_dir):
        """Install extension and return the manager."""
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)
        return manager

    def test_remove_confirmation_singular_command(self, tmp_path, extension_dir):
        """Confirmation prompt should say '1 command' (singular) when one command registered."""

        project_dir = tmp_path / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        manager = self._install_ext(project_dir, extension_dir)
        # Inject registered_commands with 1 entry so cmd_count == 1
        manager.registry.update("test-ext", {"registered_commands": {"claude": ["speckit.test-ext.hello"]}})

        runner = CliRunner()
        with patch.object(Path, "cwd", return_value=project_dir):
            result = runner.invoke(
                app, ["extension", "remove", "test-ext"], input="n\n", catch_exceptions=False
            )

        assert "1 command" in result.output
        assert "1 commands" not in result.output

    def test_remove_confirmation_plural_commands(self, tmp_path, extension_dir):
        """Confirmation prompt should say '2 commands' (plural) when two commands registered."""

        project_dir = tmp_path / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        manager = self._install_ext(project_dir, extension_dir)
        # Inject registered_commands with 2 entries so cmd_count == 2
        manager.registry.update("test-ext", {"registered_commands": {"claude": ["speckit.test-ext.hello", "speckit.test-ext.run"]}})

        runner = CliRunner()
        with patch.object(Path, "cwd", return_value=project_dir):
            result = runner.invoke(
                app, ["extension", "remove", "test-ext"], input="n\n", catch_exceptions=False
            )

        assert "2 commands" in result.output

    def test_keep_config_confirmation_describes_config_preservation(self, tmp_path, extension_dir):
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()
        self._install_ext(project_dir, extension_dir)

        runner = CliRunner()
        with patch.object(Path, "cwd", return_value=project_dir):
            result = runner.invoke(
                app,
                ["extension", "remove", "test-ext", "--keep-config"],
                input="n\n",
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        assert "Config files will stay in .specify/extensions/test-ext/" in result.output
        assert "Extension directory: .specify/extensions/test-ext/" not in result.output

    def test_remove_output_escapes_extension_id_markup(self, tmp_path):
        """Removal paths and reinstall hints must not parse extension IDs as markup."""
        from typer.testing import CliRunner

        project_dir = tmp_path / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        extension_id = "[red]bad[/red]"
        installed = [
            {
                "id": extension_id,
                "name": "Bad Extension",
                "version": "1.0.0",
                "description": "Test extension",
                "enabled": True,
            }
        ]

        runner = CliRunner()
        with patch.object(Path, "cwd", return_value=project_dir), \
             patch.object(ExtensionManager, "list_installed", return_value=installed), \
             patch.object(ExtensionManager, "get_extension", return_value=SimpleNamespace(commands=[])), \
             patch.object(ExtensionRegistry, "get", return_value={"registered_commands": {}, "registered_skills": []}), \
             patch.object(ExtensionManager, "remove", return_value=True):
            result = runner.invoke(
                app,
                ["extension", "remove", extension_id, "--force"],
                catch_exceptions=True,
            )

        assert result.exit_code == 0, result.output
        assert ".specify/extensions/.backup/[red]bad[/red]/" in result.output
        assert "specify extension add [red]bad[/red]" in result.output


def _write_team_preset(tmp_path):
    """Write a preset that replaces the git extension's commit command."""
    preset = tmp_path / "team"
    (preset / "commands").mkdir(parents=True)
    (preset / "commands" / "speckit.git.commit.md").write_text(
        "---\ndescription: Team commit rules\n---\n\nteam-preset-commit\n", encoding="utf-8"
    )
    (preset / "preset.yml").write_text(yaml.safe_dump({
        "schema_version": "1.0",
        "preset": {"id": "team", "name": "Team", "version": "1.0.0", "description": "Test"},
        "requires": {"speckit_version": ">=0.1.0"},
        "provides": {"templates": [{
            "type": "command",
            "name": "speckit.git.commit",
            "file": "commands/speckit.git.commit.md",
            "replaces": "speckit.git.commit",
        }]},
    }), encoding="utf-8")
    return preset


@pytest.mark.parametrize(
    ("first", "output"),
    [
        ("gemini", ".gemini/commands/speckit.git.commit.toml"),
        ("claude", ".claude/skills/speckit-git-commit/SKILL.md"),
    ],
    ids=["command-file", "skill"],
)
def test_remove_restores_preset_command_for_inactive_integration(tmp_path, first, output):
    """A preset's replacement survives in an installed integration that isn't the default."""
    project = _init_project(tmp_path, first)
    assert _run_in_project(project, ["integration", "install", "opencode", "--script", "sh"]).exit_code == 0
    assert _run_in_project(project, ["extension", "add", "git"]).exit_code == 0
    preset = _write_team_preset(tmp_path)
    assert _run_in_project(project, ["preset", "add", "--dev", str(preset)]).exit_code == 0
    result = _run_in_project(project, ["integration", "use", "opencode"])
    assert result.exit_code == 0, result.output
    inactive = project / output
    active = project / ".opencode" / "commands" / "speckit.git.commit.md"
    assert "team-preset-commit" in inactive.read_text(encoding="utf-8")

    result = _run_in_project(project, ["extension", "remove", "git", "--force"])

    assert result.exit_code == 0, result.output
    assert "team-preset-commit" in inactive.read_text(encoding="utf-8")
    assert "team-preset-commit" in active.read_text(encoding="utf-8")
    agent_dir = inactive.relative_to(project).parts[:2]
    outputs = sorted(path.name for path in project.joinpath(*agent_dir).iterdir() if "git" in path.name and "commit" in path.name)
    assert outputs == [inactive.relative_to(project.joinpath(*agent_dir)).parts[0]]


def test_remove_keeps_user_legacy_skill_for_inactive_integration(tmp_path):
    """Restoring into an inactive integration leaves a user's dotted skill alone."""
    project = _init_project(tmp_path, "copilot", "--skills")
    install = ["integration", "install", "opencode", "--script", "sh", "--force"]
    assert _run_in_project(project, install).exit_code == 0
    assert _run_in_project(project, ["extension", "add", "git"]).exit_code == 0
    preset = _write_team_preset(tmp_path)
    assert _run_in_project(project, ["preset", "add", "--dev", str(preset)]).exit_code == 0
    assert _run_in_project(project, ["integration", "use", "opencode"]).exit_code == 0
    skills = project / ".github" / "skills"
    legacy = skills / "speckit.git.commit" / "SKILL.md"
    legacy.parent.mkdir()
    user_skill = "---\nname: speckit.git.commit\ndescription: Mine\n---\n\nuser-written\n"
    legacy.write_text(user_skill, encoding="utf-8")

    result = _run_in_project(project, ["extension", "remove", "git", "--force"])

    assert result.exit_code == 0, result.output
    assert "team-preset-commit" in (skills / "speckit-git-commit" / "SKILL.md").read_text(encoding="utf-8")
    assert legacy.read_text(encoding="utf-8") == user_skill


@pytest.mark.parametrize(
    ("integration", "primary", "alias"),
    [
        ("gemini", ".gemini/commands/speckit.myext.run.toml", ".gemini/commands/speckit.myext.go.toml"),
        ("claude", ".claude/skills/speckit-myext-run/SKILL.md", ".claude/skills/speckit-myext-go/SKILL.md"),
    ],
    ids=["command-file", "skill"],
)
def test_remove_restores_preset_alias_of_extension_command(tmp_path, integration, primary, alias):
    """A preset replacement that keeps the extension's alias keeps both outputs."""
    project = _init_project(tmp_path, integration)
    _add_aliased_extension_and_preset(tmp_path, project)
    installed = {path: (project / path).read_bytes() for path in (primary, alias)}
    assert all(b"team-run-body" in content for content in installed.values())

    result = _run_in_project(project, ["extension", "remove", "myext", "--force"])

    assert result.exit_code == 0, result.output
    assert {path: (project / path).read_bytes() for path in (primary, alias)} == installed


def test_remove_restores_preset_alias_without_overwriting_user_sibling(tmp_path):
    """Restoring one preset alias leaves the user's other alias skill alone."""
    project = _init_project(tmp_path, "claude")
    _add_aliased_extension_and_preset(
        tmp_path, project, ["speckit.myext.go", "speckit.myext.start"]
    )
    skills = project / ".claude" / "skills"
    alias = (skills / "speckit-myext-go" / "SKILL.md").read_bytes()
    sibling = skills / "speckit-myext-start" / "SKILL.md"
    user_skill = "---\nname: speckit-myext-start\ndescription: Mine\n---\n\nuser-written\n"
    sibling.write_text(user_skill, encoding="utf-8")

    result = _run_in_project(project, ["extension", "remove", "myext", "--force"])

    assert result.exit_code == 0, result.output
    assert (skills / "speckit-myext-go" / "SKILL.md").read_bytes() == alias
    assert sibling.read_text(encoding="utf-8") == user_skill


@pytest.mark.parametrize("integration", ["claude", "gemini"])
@pytest.mark.parametrize(
    ("primary", "alias", "top"),
    [
        ("speckit.myext.run", "speckit.myext.go", {"strategy": "append"}),
        ("speckit.myext.run", "speckit.myext.go", {"strategy": "append", "aliases": ["speckit.myext.go"]}),
        ("speckit.myext.run", "speckit.myext.go", {}),
        ("speckit.team.run", "speckit.myext.run", None),
    ],
    ids=["under-append", "both-declare", "under-replace", "renamed-primary"],
)
def test_remove_keeps_preset_alias_as_installed(tmp_path, integration, primary, alias, top):
    """A preset's alias of an extension command reads the same after removal."""
    project = _init_project(tmp_path, integration)
    _add_aliased_extension_and_preset(tmp_path, project, [alias], primary)
    if top is not None:
        top_preset = _write_top_preset(tmp_path, **top)
        assert _run_in_project(project, ["preset", "add", "--dev", str(top_preset), "--priority", "5"]).exit_code == 0
    if integration == "claude":
        output = project / ".claude" / "skills" / alias.replace(".", "-") / "SKILL.md"
    else:
        output = project / ".gemini" / "commands" / f"{alias}.toml"
    installed = output.read_bytes()

    result = _run_in_project(project, ["extension", "remove", "myext", "--force"])

    assert result.exit_code == 0, result.output
    assert output.read_bytes() == installed


def test_remove_restores_alias_from_its_highest_priority_owner(tmp_path):
    """A higher preset's alias isn't replaced by a lower preset's same alias."""
    project = _init_project(tmp_path, "gemini")
    _add_aliased_extension_and_preset(tmp_path, project)
    top = _write_top_preset(tmp_path, aliases=["speckit.myext.go"], name="speckit.top.start")
    assert _run_in_project(project, ["preset", "add", "--dev", str(top), "--priority", "5"]).exit_code == 0
    alias = project / ".gemini" / "commands" / "speckit.myext.go.toml"
    installed = alias.read_bytes()
    assert b"top-run-body" in installed

    result = _run_in_project(project, ["extension", "remove", "myext", "--force"])

    assert result.exit_code == 0, result.output
    assert alias.read_bytes() == installed


def test_remove_does_not_restore_aliases_through_a_rejected_skills_dir(tmp_path):
    """A symlinked skills directory the safety check rejects gets no alias."""
    project = _init_project(tmp_path, "claude")
    _add_aliased_extension_and_preset(tmp_path, project)
    skills = project / ".claude" / "skills"
    outside = tmp_path / "outside"
    skills.rename(outside)
    skills.symlink_to(outside, target_is_directory=True)
    for name in ("speckit-myext-run", "speckit-myext-go"):
        (outside / name / "SKILL.md").unlink()

    result = _run_in_project(project, ["extension", "remove", "myext", "--force"])

    assert result.exit_code == 0, result.output
    assert not any(outside.glob("speckit-myext-*/SKILL.md"))


def _write_top_preset(tmp_path, strategy=None, aliases=None, name="speckit.myext.run"):
    """Write a higher-priority preset for the extension's run command."""
    top = tmp_path / "top"
    (top / "commands").mkdir(parents=True)
    frontmatter = "description: Top run\n" + (f"strategy: {strategy}\n" if strategy else "")
    (top / "commands" / "run.md").write_text(f"---\n{frontmatter}---\n\ntop-run-body\n", encoding="utf-8")
    template = {"type": "command", "name": name, "file": "commands/run.md"}
    if strategy:
        template["strategy"] = strategy
    if aliases:
        template["aliases"] = aliases
    (top / "preset.yml").write_text(yaml.safe_dump({
        "schema_version": "1.0",
        "preset": {"id": "top", "name": "Top", "version": "1.0.0", "description": "Test"},
        "requires": {"speckit_version": ">=0.1.0"},
        "provides": {"templates": [template]},
    }), encoding="utf-8")
    return top


def _add_aliased_extension_and_preset(
    tmp_path, project, preset_aliases=("speckit.myext.go",), preset_name="speckit.myext.run"
):
    """Install an extension command with an alias, then a preset replacing both."""
    ext = tmp_path / "myext"
    (ext / "commands").mkdir(parents=True)
    (ext / "commands" / "run.md").write_text("---\ndescription: Ext run\n---\n\next-run-body\n", encoding="utf-8")
    (ext / "extension.yml").write_text(yaml.safe_dump({
        "schema_version": "1.0",
        "extension": {
            "id": "myext", "name": "My Ext", "version": "1.0.0", "description": "Test",
            "author": "Test", "repository": "https://example.com/myext", "license": "MIT",
        },
        "requires": {"speckit_version": ">=0.1.0"},
        "provides": {"commands": [{
            "name": "speckit.myext.run", "file": "commands/run.md", "aliases": ["speckit.myext.go"],
        }]},
    }), encoding="utf-8")
    preset = tmp_path / "team"
    (preset / "commands").mkdir(parents=True)
    (preset / "commands" / "run.md").write_text("---\ndescription: Team run\n---\n\nteam-run-body\n", encoding="utf-8")
    (preset / "preset.yml").write_text(yaml.safe_dump({
        "schema_version": "1.0",
        "preset": {"id": "team", "name": "Team", "version": "1.0.0", "description": "Test"},
        "requires": {"speckit_version": ">=0.1.0"},
        "provides": {"templates": [{
            "type": "command", "name": preset_name, "file": "commands/run.md",
            "aliases": list(preset_aliases),
        }]},
    }), encoding="utf-8")
    assert _run_in_project(project, ["extension", "add", "--dev", str(ext)]).exit_code == 0
    assert _run_in_project(project, ["preset", "add", "--dev", str(preset)]).exit_code == 0


def test_remove_keeps_user_skill_written_over_a_preset_skill(tmp_path):
    """Removal leaves alone a skill the user wrote in place of the preset's."""
    project = _init_project(tmp_path, "copilot", "--skills")
    assert _run_in_project(project, ["extension", "add", "git"]).exit_code == 0
    preset = _write_team_preset(tmp_path)
    assert _run_in_project(project, ["preset", "add", "--dev", str(preset)]).exit_code == 0
    skill = project / ".github" / "skills" / "speckit-git-commit" / "SKILL.md"
    assert "team-preset-commit" in skill.read_text(encoding="utf-8")
    user_skill = "---\nname: speckit-git-commit\ndescription: Mine\n---\n\nuser-written\n"
    skill.write_text(user_skill, encoding="utf-8")

    result = _run_in_project(project, ["extension", "remove", "git", "--force"])

    assert result.exit_code == 0, result.output
    assert skill.read_text(encoding="utf-8") == user_skill
