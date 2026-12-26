"""Tests for ``specify extension disable``.

Mirrors ``specify_cli.extensions.command_disable``.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from specify_cli import app
from specify_cli.extensions import (
    ExtensionManager,
    ExtensionRegistry,
    HookExecutor,
)
from specify_cli.integration_state import write_integration_json
from tests.conftest import strip_ansi
from tests.specify_cli.extensions._helpers import write_listing_project_options


class TestExtensionDisableCLI:
    """CLI tests for ``specify extension disable``."""

    def test_disable_does_not_promise_to_block_execution(self, project_dir, extension_dir, monkeypatch):
        write_listing_project_options(project_dir, {"ai": "claude", "ai_skills": True})
        ExtensionManager(project_dir).install_from_directory(extension_dir, "1.0.0")
        skill = project_dir / ".claude/skills/speckit-test-ext-hello/SKILL.md"
        assert skill.is_file()

        # An unreadable manifest prevents the native event refresh after disable.
        write_integration_json(project_dir, version="1.0.0", integration_key="claude")
        manifest = project_dir / ".specify/integrations/claude.manifest.json"
        manifest.parent.mkdir(exist_ok=True)
        manifest.write_text("{", encoding="utf-8")
        with monkeypatch.context() as project:
            project.chdir(project_dir)
            result = CliRunner().invoke(app, ["extension", "disable", "test-ext"])

        output = " ".join(strip_ansi(result.output).split())
        assert result.exit_code == 0, output
        assert ExtensionManager(project_dir).registry.get("test-ext")["enabled"] is False
        hooks = HookExecutor(project_dir).get_project_config()["hooks"]
        assert hooks["after_tasks"][0]["enabled"] is False
        assert skill.is_file()
        assert "a stale native hook may still be active" in output
        assert "Commands will no longer be available" not in output
        assert "Hooks will not execute" not in output
        assert "declarative hooks are disabled" in output
        assert "Command or skill files left on disk may still be usable" in output

    def test_disable_reenable_hint_escapes_extension_id_markup(self, tmp_path):
        """Disable success hints should not parse extension IDs as markup."""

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
             patch.object(ExtensionRegistry, "get", return_value={"enabled": True}), \
             patch.object(ExtensionRegistry, "update", return_value=None), \
             patch.object(HookExecutor, "get_project_config", return_value={}):
            result = runner.invoke(
                app,
                ["extension", "disable", extension_id],
                catch_exceptions=True,
            )

        assert result.exit_code == 0, result.output
        assert "specify extension enable [red]bad[/red]" in result.output
