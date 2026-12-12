"""Tests for CopilotIntegration."""

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
import typer
import yaml

from specify_cli.integrations import get_integration
from specify_cli.integrations._capture import CapturedProcess
from specify_cli.integrations.base import (
    DispatchSettingsError,
    SkillsIntegration,
    check_dispatch_settings,
    effective_dispatch_settings,
)
from specify_cli.integrations.copilot import (
    CONTEXT_TIERS,
    REASONING_EFFORT_LEVELS,
    CopilotIntegration,
)
from specify_cli.integrations.manifest import IntegrationManifest
from specify_cli.workflows.base import RunStatus, StepContext, StepStatus
from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine
from specify_cli.workflows.step.command import CommandStep
from specify_cli.workflows.step.prompt import PromptStep
from tests.conftest import strip_ansi
from tests.specify_cli.integrations._helpers import (
    _init_project,
    _run_in_project,
    _symlink_or_skip,
    _tree,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _reset_copilot_model_invocation():
    """``setup()`` stores ``--no-model-invocation`` on the process-wide Copilot
    singleton; keep it from leaking between tests."""
    copilot = get_integration("copilot")
    copilot._disable_model_invocation = False
    yield
    copilot._disable_model_invocation = False


def _skill_frontmatter(skill_file: Path) -> dict:
    content = skill_file.read_text(encoding="utf-8")
    return yaml.safe_load(content.split("---", 2)[1])


class TestCopilotCommandsMode:
    def test_copilot_key_and_config(self):
        copilot = get_integration("copilot")
        assert copilot is not None
        assert copilot.key == "copilot"
        assert copilot.config["folder"] == ".github/"
        assert copilot.config["commands_subdir"] == "agents"
        assert copilot.registrar_config["extension"] == ".agent.md"

    def test_command_filename_agent_md(self):
        copilot = get_integration("copilot")
        assert copilot.command_filename("plan") == "speckit.plan.agent.md"

    def test_setup_creates_agent_md_files(self, tmp_path):
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        m = IntegrationManifest("copilot", tmp_path)
        created = copilot.setup(tmp_path, m, parsed_options={"commands": True})
        assert len(created) > 0
        agent_files = [f for f in created if ".agent." in f.name]
        assert len(agent_files) > 0
        for f in agent_files:
            assert f.parent == tmp_path / ".github" / "agents"
            assert f.name.endswith(".agent.md")

    def test_setup_creates_companion_prompts(self, tmp_path):
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        m = IntegrationManifest("copilot", tmp_path)
        created = copilot.setup(tmp_path, m, parsed_options={"commands": True})
        prompt_files = [f for f in created if f.parent.name == "prompts"]
        assert len(prompt_files) > 0
        for f in prompt_files:
            assert f.name.endswith(".prompt.md")
            content = f.read_text(encoding="utf-8")
            assert content.startswith("---\nagent: speckit.")

    def test_agent_and_prompt_counts_match(self, tmp_path):
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        m = IntegrationManifest("copilot", tmp_path)
        created = copilot.setup(tmp_path, m, parsed_options={"commands": True})
        agents = [f for f in created if ".agent.md" in f.name]
        prompts = [f for f in created if ".prompt.md" in f.name]
        assert len(agents) == len(prompts)

    def test_setup_creates_vscode_settings_new(self, tmp_path):
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        assert copilot._vscode_settings_path() is not None
        m = IntegrationManifest("copilot", tmp_path)
        created = copilot.setup(tmp_path, m, parsed_options={"commands": True})
        settings = tmp_path / ".vscode" / "settings.json"
        assert settings.exists()
        assert settings in created
        assert any("settings.json" in k for k in m.files)

    def test_setup_merges_existing_vscode_settings(self, tmp_path):
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        vscode_dir = tmp_path / ".vscode"
        vscode_dir.mkdir(parents=True)
        existing = {"editor.fontSize": 14, "custom.setting": True}
        (vscode_dir / "settings.json").write_text(json.dumps(existing, indent=4), encoding="utf-8")
        m = IntegrationManifest("copilot", tmp_path)
        created = copilot.setup(tmp_path, m, parsed_options={"commands": True})
        settings = tmp_path / ".vscode" / "settings.json"
        data = json.loads(settings.read_text(encoding="utf-8"))
        assert data["editor.fontSize"] == 14
        assert data["custom.setting"] is True
        assert settings not in created
        assert not any("settings.json" in k for k in m.files)

    def test_setup_merge_keeps_non_ascii_vscode_settings_readable(self, tmp_path):
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        vscode_dir = tmp_path / ".vscode"
        vscode_dir.mkdir(parents=True)
        existing = {"cSpell.words": ["naïve", "Привіт", "日本語"]}
        settings = vscode_dir / "settings.json"
        settings.write_text(json.dumps(existing, indent=4, ensure_ascii=False), encoding="utf-8")
        m = IntegrationManifest("copilot", tmp_path)

        copilot.setup(tmp_path, m, parsed_options={"commands": True})

        text = settings.read_text(encoding="utf-8")
        assert '"naïve"' in text and '"Привіт"' in text and '"日本語"' in text
        assert json.loads(text)["cSpell.words"] == existing["cSpell.words"]

    def test_setup_merge_keeps_escaped_lone_surrogate_in_vscode_settings(self, tmp_path):
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        vscode_dir = tmp_path / ".vscode"
        vscode_dir.mkdir(parents=True)
        settings = vscode_dir / "settings.json"
        settings.write_text('{"custom.setting": "\\ud800"}', encoding="utf-8")
        m = IntegrationManifest("copilot", tmp_path)

        copilot.setup(tmp_path, m, parsed_options={"commands": True})

        data = json.loads(settings.read_text(encoding="utf-8"))
        assert data["custom.setting"] == "\ud800"
        assert "chat.promptFilesRecommendations" in data

    def test_setup_preserves_non_utf8_vscode_settings(self, tmp_path, caplog):
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        vscode_dir = tmp_path / ".vscode"
        vscode_dir.mkdir(parents=True)
        settings = vscode_dir / "settings.json"
        original = b'{"editor.fontSize": 14}\xff'
        settings.write_bytes(original)
        m = IntegrationManifest("copilot", tmp_path)

        copilot.setup(tmp_path, m, parsed_options={"commands": True})

        assert settings.read_bytes() == original
        assert "Could not parse" in caplog.text

    def test_all_created_files_tracked_in_manifest(self, tmp_path):
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        m = IntegrationManifest("copilot", tmp_path)
        created = copilot.setup(tmp_path, m, parsed_options={"commands": True})
        for f in created:
            rel = f.resolve().relative_to(tmp_path.resolve()).as_posix()
            assert rel in m.files, f"Created file {rel} not tracked in manifest"

    def test_install_uninstall_roundtrip(self, tmp_path):
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        m = IntegrationManifest("copilot", tmp_path)
        created = copilot.install(
            tmp_path, m, parsed_options={"commands": True}
        )
        assert len(created) > 0
        m.save()
        for f in created:
            assert f.exists()
        removed, skipped = copilot.uninstall(tmp_path, m)
        assert len(removed) == len(created)
        assert skipped == []

    def test_modified_file_survives_uninstall(self, tmp_path):
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        m = IntegrationManifest("copilot", tmp_path)
        created = copilot.install(
            tmp_path, m, parsed_options={"commands": True}
        )
        m.save()
        modified_file = created[0]
        modified_file.write_text("user modified this", encoding="utf-8")
        removed, skipped = copilot.uninstall(tmp_path, m)
        assert modified_file.exists()
        assert modified_file in skipped

    def test_directory_structure(self, tmp_path):
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        m = IntegrationManifest("copilot", tmp_path)
        copilot.setup(tmp_path, m, parsed_options={"commands": True})
        agents_dir = tmp_path / ".github" / "agents"
        assert agents_dir.is_dir()
        agent_files = sorted(agents_dir.glob("speckit.*.agent.md"))
        assert len(agent_files) == 9
        expected_commands = {
            "analyze", "clarify", "constitution", "converge", "implement",
            "plan", "checklist", "specify", "tasks",
        }
        actual_commands = {f.name.removeprefix("speckit.").removesuffix(".agent.md") for f in agent_files}
        assert actual_commands == expected_commands

    def test_templates_are_processed(self, tmp_path):
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        m = IntegrationManifest("copilot", tmp_path)
        copilot.setup(tmp_path, m, parsed_options={"commands": True})
        agents_dir = tmp_path / ".github" / "agents"
        for agent_file in agents_dir.glob("speckit.*.agent.md"):
            content = agent_file.read_text(encoding="utf-8")
            assert "{SCRIPT}" not in content, f"{agent_file.name} has unprocessed {{SCRIPT}}"
            assert "__AGENT__" not in content, f"{agent_file.name} has unprocessed __AGENT__"
            assert "{ARGS}" not in content, f"{agent_file.name} has unprocessed {{ARGS}}"
            assert "__SPECKIT_COMMAND_" not in content, f"{agent_file.name} has unprocessed __SPECKIT_COMMAND_*__"
            assert "\nscripts:\n" not in content

    def test_specify_agent_resolves_active_spec_template(self, tmp_path):
        """Generated specify agent must not hardcode the core spec template."""
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        m = IntegrationManifest("copilot", tmp_path)
        copilot.setup(tmp_path, m, parsed_options={"commands": True})

        specify_file = tmp_path / ".github" / "agents" / "speckit.specify.agent.md"
        content = specify_file.read_text(encoding="utf-8")

        assert "resolve-template" in content
        assert "{SCRIPT}" not in content
        assert "parse `TEMPLATE_CONTENT` as the active `spec-template`" in content
        assert "Write `TEMPLATE_CONTENT` to `SPECIFY_FEATURE_DIRECTORY/spec.md`" in content
        assert "Copy the resolved `spec-template` file" not in content
        assert "Copy `.specify/templates/spec-template.md`" not in content
        assert "Load `.specify/templates/spec-template.md`" not in content

    def test_setup_falls_back_to_bundled_command_template_without_preset_override(self, tmp_path):
        """Copilot should keep using the bundled specify command template when no preset override exists."""
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        m = IntegrationManifest("copilot", tmp_path)

        copilot.setup(tmp_path, m, parsed_options={"commands": True})

        specify_file = tmp_path / ".github" / "agents" / "speckit.specify.agent.md"
        content = specify_file.read_text(encoding="utf-8")
        assert "Create or update the feature specification" in content
        assert "preset override content" not in content

    def test_setup_uses_preset_command_override_when_present(self, tmp_path):
        """Copilot should prefer a preset-provided command template over the bundled one."""
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        m = IntegrationManifest("copilot", tmp_path)

        preset_dir = tmp_path / ".specify" / "presets" / "demo"
        (preset_dir / "commands").mkdir(parents=True, exist_ok=True)
        (preset_dir / "commands" / "speckit.specify.md").write_text(
            "preset override content\n",
            encoding="utf-8",
        )
        (tmp_path / ".specify" / "presets" / ".registry").write_text(
            '{"schema_version": "1.0", "presets": {"demo": {"version": "1.0.0", "source": "local", "enabled": true, "priority": 10}}}',
            encoding="utf-8",
        )

        copilot.setup(tmp_path, m, parsed_options={"commands": True})

        specify_file = tmp_path / ".github" / "agents" / "speckit.specify.agent.md"
        content = specify_file.read_text(encoding="utf-8")
        assert "preset override content" in content
        assert "Create or update the feature specification" not in content

    def test_plan_command_has_no_context_placeholder(self, tmp_path):
        """The core plan command must not carry a context-file placeholder —
        agent context files are owned by the opt-in agent-context extension."""
        from specify_cli.integrations.copilot import CopilotIntegration
        copilot = CopilotIntegration()
        m = IntegrationManifest("copilot", tmp_path)
        copilot.setup(tmp_path, m, parsed_options={"commands": True})
        plan_file = tmp_path / ".github" / "agents" / "speckit.plan.agent.md"
        assert plan_file.exists()
        content = plan_file.read_text(encoding="utf-8")
        assert "__CONTEXT_FILE__" not in content

    def test_complete_file_inventory_sh(self, tmp_path):
        """Every file produced by Copilot commands mode with shell scripts."""
        from typer.testing import CliRunner
        from specify_cli import app
        project = tmp_path / "inventory-sh"
        project.mkdir()
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = CliRunner().invoke(app, [
                "init", "--here", "--integration", "copilot",
                "--integration-options", "--commands", "--script", "sh",
            ], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0
        actual = sorted(p.relative_to(project).as_posix() for p in project.rglob("*") if p.is_file() and ".git" not in p.parts)
        expected = sorted([
            ".github/agents/speckit.analyze.agent.md",
            ".github/agents/speckit.checklist.agent.md",
            ".github/agents/speckit.clarify.agent.md",
            ".github/agents/speckit.constitution.agent.md",
            ".github/agents/speckit.converge.agent.md",
            ".github/agents/speckit.implement.agent.md",
            ".github/agents/speckit.plan.agent.md",
            ".github/agents/speckit.specify.agent.md",
            ".github/agents/speckit.tasks.agent.md",
            ".github/hooks/speckit.json",
            ".github/prompts/speckit.analyze.prompt.md",
            ".github/prompts/speckit.checklist.prompt.md",
            ".github/prompts/speckit.clarify.prompt.md",
            ".github/prompts/speckit.constitution.prompt.md",
            ".github/prompts/speckit.converge.prompt.md",
            ".github/prompts/speckit.implement.prompt.md",
            ".github/prompts/speckit.plan.prompt.md",
            ".github/prompts/speckit.specify.prompt.md",
            ".github/prompts/speckit.tasks.prompt.md",
            ".vscode/settings.json",
            ".specify/events.py",
            ".specify/integration.json",
            ".specify/init-options.json",
            ".specify/integrations/copilot.manifest.json",
            ".specify/integrations/speckit.manifest.json",
            ".specify/.gitignore",
            ".specify/scripts/bash/check-prerequisites.sh",
            ".specify/scripts/bash/common.sh",
            ".specify/scripts/bash/create-new-feature.sh",
            ".specify/scripts/bash/markdown_sections.py",
            ".specify/scripts/bash/resolve-template.sh",
            ".specify/scripts/bash/setup-plan.sh",
            ".specify/scripts/bash/setup-tasks.sh",
            ".specify/templates/checklist-template.md",
            ".specify/templates/constitution-template.md",
            ".specify/templates/plan-template.md",
            ".specify/templates/spec-template.md",
            ".specify/templates/tasks-template.md",
            ".specify/memory/.constitution-template.json",
            ".specify/memory/constitution.md",
            ".specify/workflows/speckit/workflow.yml",
            ".specify/workflows/workflow-registry.json",
        ])
        assert actual == expected, (
            f"Missing: {sorted(set(expected) - set(actual))}\n"
            f"Extra: {sorted(set(actual) - set(expected))}"
        )

    def test_complete_file_inventory_ps(self, tmp_path):
        """Every file produced by Copilot commands mode with PowerShell scripts."""
        from typer.testing import CliRunner
        from specify_cli import app
        project = tmp_path / "inventory-ps"
        project.mkdir()
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = CliRunner().invoke(app, [
                "init", "--here", "--integration", "copilot",
                "--integration-options", "--commands", "--script", "ps",
            ], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0
        actual = sorted(p.relative_to(project).as_posix() for p in project.rglob("*") if p.is_file() and ".git" not in p.parts)
        expected = sorted([
            ".github/agents/speckit.analyze.agent.md",
            ".github/agents/speckit.checklist.agent.md",
            ".github/agents/speckit.clarify.agent.md",
            ".github/agents/speckit.constitution.agent.md",
            ".github/agents/speckit.converge.agent.md",
            ".github/agents/speckit.implement.agent.md",
            ".github/agents/speckit.plan.agent.md",
            ".github/agents/speckit.specify.agent.md",
            ".github/agents/speckit.tasks.agent.md",
            ".github/hooks/speckit.json",
            ".github/prompts/speckit.analyze.prompt.md",
            ".github/prompts/speckit.checklist.prompt.md",
            ".github/prompts/speckit.clarify.prompt.md",
            ".github/prompts/speckit.constitution.prompt.md",
            ".github/prompts/speckit.converge.prompt.md",
            ".github/prompts/speckit.implement.prompt.md",
            ".github/prompts/speckit.plan.prompt.md",
            ".github/prompts/speckit.specify.prompt.md",
            ".github/prompts/speckit.tasks.prompt.md",
            ".vscode/settings.json",
            ".specify/events.py",
            ".specify/integration.json",
            ".specify/init-options.json",
            ".specify/integrations/copilot.manifest.json",
            ".specify/integrations/speckit.manifest.json",
            ".specify/.gitignore",
            ".specify/scripts/powershell/check-prerequisites.ps1",
            ".specify/scripts/powershell/common.ps1",
            ".specify/scripts/powershell/create-new-feature.ps1",
            ".specify/scripts/powershell/markdown_sections.py",
            ".specify/scripts/powershell/resolve-template.ps1",
            ".specify/scripts/powershell/setup-plan.ps1",
            ".specify/scripts/powershell/setup-tasks.ps1",
            ".specify/templates/checklist-template.md",
            ".specify/templates/constitution-template.md",
            ".specify/templates/plan-template.md",
            ".specify/templates/spec-template.md",
            ".specify/templates/tasks-template.md",
            ".specify/memory/.constitution-template.json",
            ".specify/memory/constitution.md",
            ".specify/workflows/speckit/workflow.yml",
            ".specify/workflows/workflow-registry.json",
        ])
        assert actual == expected, (
            f"Missing: {sorted(set(expected) - set(actual))}\n"
            f"Extra: {sorted(set(actual) - set(expected))}"
        )

class TestCopilotSkillsMode:
    """Tests for Copilot's default skills mode."""

    _SKILL_COMMANDS = [
        "analyze", "clarify", "constitution", "converge", "implement",
        "plan", "checklist", "specify", "tasks",
    ]

    def _make_copilot(self):
        from specify_cli.integrations.copilot import CopilotIntegration
        return CopilotIntegration()

    def _setup_skills(self, copilot, tmp_path):
        m = IntegrationManifest("copilot", tmp_path)
        created = copilot.setup(tmp_path, m)
        return created, m

    # -- Options ----------------------------------------------------------

    def test_options_include_skills_flag(self):
        copilot = get_integration("copilot")
        opts = copilot.options()
        skills_opts = [o for o in opts if o.name == "--skills"]
        assert len(skills_opts) == 1
        assert skills_opts[0].is_flag is True
        assert skills_opts[0].default is False

    def test_options_include_commands_flag(self):
        copilot = get_integration("copilot")
        commands_opts = [o for o in copilot.options() if o.name == "--commands"]
        assert len(commands_opts) == 1
        assert commands_opts[0].is_flag is True
        assert commands_opts[0].default is False

    def test_default_is_skills_mode(self):
        copilot = self._make_copilot()
        assert copilot.is_skills_mode() is True
        assert copilot.is_skills_mode({}) is True

    def test_commands_flag_disables_skills_mode(self):
        copilot = self._make_copilot()
        assert copilot.is_skills_mode({"commands": True}) is False

    def test_existing_commands_layout_is_preserved(self, tmp_path):
        copilot = self._make_copilot()
        agents_dir = tmp_path / ".github" / "agents"
        agents_dir.mkdir(parents=True)
        (agents_dir / "speckit.plan.agent.md").write_text(
            "# plan\n", encoding="utf-8"
        )
        assert copilot.is_skills_mode(project_root=tmp_path) is False

    def test_setup_preserves_existing_commands_without_stored_options(
        self, tmp_path
    ):
        copilot = self._make_copilot()
        agents_dir = tmp_path / ".github" / "agents"
        agents_dir.mkdir(parents=True)
        (agents_dir / "speckit.plan.agent.md").write_text(
            "# old plan\n", encoding="utf-8"
        )
        manifest = IntegrationManifest("copilot", tmp_path)

        created = copilot.setup(tmp_path, manifest)

        assert any(path.name.endswith(".agent.md") for path in created)
        assert not (tmp_path / ".github" / "skills").exists()
        assert copilot._skills_mode is False

    def test_existing_skills_layout_stays_in_skills_mode(self, tmp_path):
        copilot = self._make_copilot()
        (tmp_path / ".github" / "skills" / "speckit-plan").mkdir(parents=True)
        assert copilot.is_skills_mode(project_root=tmp_path) is True

    def test_commands_manifest_wins_over_untracked_skill(self, tmp_path):
        copilot = self._make_copilot()
        manifest = IntegrationManifest("copilot", tmp_path)
        copilot.setup(
            tmp_path, manifest, parsed_options={"commands": True}
        )
        manifest.save()
        stale_skill = (
            tmp_path
            / ".github"
            / "skills"
            / "speckit-plan"
            / "SKILL.md"
        )
        stale_skill.parent.mkdir(parents=True)
        stale_skill.write_text("# user-authored skill\n", encoding="utf-8")

        assert copilot.is_skills_mode(project_root=tmp_path) is False

    def test_skills_manifest_wins_over_untracked_command(self, tmp_path):
        copilot = self._make_copilot()
        manifest = IntegrationManifest("copilot", tmp_path)
        copilot.setup(tmp_path, manifest)
        manifest.save()
        stale_agent = (
            tmp_path
            / ".github"
            / "agents"
            / "speckit.plan.agent.md"
        )
        stale_agent.parent.mkdir(parents=True)
        stale_agent.write_text("# stale command\n", encoding="utf-8")

        assert copilot.is_skills_mode(project_root=tmp_path) is True

    def test_explicit_skills_forces_migration_from_commands(self, tmp_path):
        copilot = self._make_copilot()
        agents_dir = tmp_path / ".github" / "agents"
        agents_dir.mkdir(parents=True)
        (agents_dir / "speckit.plan.agent.md").write_text(
            "# plan\n", encoding="utf-8"
        )
        assert (
            copilot.is_skills_mode({"skills": True}, project_root=tmp_path)
            is True
        )

    def test_skills_and_commands_flags_are_mutually_exclusive(self):
        copilot = self._make_copilot()
        with pytest.raises(typer.Exit):
            copilot.is_skills_mode({"skills": True, "commands": True})

    def test_cli_rejects_skills_and_commands_together(self, tmp_path):
        from typer.testing import CliRunner

        from specify_cli import app

        project = tmp_path / "conflicting-modes"
        project.mkdir()
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = CliRunner().invoke(
                app,
                [
                    "init",
                    "--here",
                    "--integration",
                    "copilot",
                    "--integration-options",
                    "--skills --commands",
                    "--script",
                    "sh",
                ],
                catch_exceptions=False,
            )
        finally:
            os.chdir(old_cwd)

        assert result.exit_code == 1
        assert "--skills and --commands are mutually exclusive" in result.output
        assert not (project / ".github" / "skills").exists()
        assert not (project / ".github" / "agents").exists()

    # -- Skills directory structure ---------------------------------------

    def test_skills_creates_skill_files(self, tmp_path):
        copilot = self._make_copilot()
        created, _ = self._setup_skills(copilot, tmp_path)
        assert len(created) > 0
        skill_files = [f for f in created if f.name == "SKILL.md"]
        assert len(skill_files) > 0
        for f in skill_files:
            assert f.exists()
            assert f.parent.name.startswith("speckit-")

    def test_skills_directory_under_github_skills(self, tmp_path):
        copilot = self._make_copilot()
        created, _ = self._setup_skills(copilot, tmp_path)
        skills_dir = tmp_path / ".github" / "skills"
        assert skills_dir.is_dir()
        skill_files = [f for f in created if f.name == "SKILL.md"]
        for f in skill_files:
            assert f.resolve().parent.parent == skills_dir.resolve(), (
                f"{f} is not under {skills_dir}"
            )

    def test_skills_directory_structure(self, tmp_path):
        """Each command produces speckit-<name>/SKILL.md."""
        copilot = self._make_copilot()
        created, _ = self._setup_skills(copilot, tmp_path)
        skill_files = [f for f in created if f.name == "SKILL.md"]
        expected_commands = set(self._SKILL_COMMANDS)
        actual_commands = set()
        for f in skill_files:
            skill_dir_name = f.parent.name
            assert skill_dir_name.startswith("speckit-")
            actual_commands.add(skill_dir_name.removeprefix("speckit-"))
        assert actual_commands == expected_commands

    # -- No companion files in skills mode --------------------------------

    def test_skills_no_prompt_md_companions(self, tmp_path):
        """Skills mode must not generate .prompt.md companion files."""
        copilot = self._make_copilot()
        created, _ = self._setup_skills(copilot, tmp_path)
        prompt_files = [f for f in created if f.name.endswith(".prompt.md")]
        assert prompt_files == []
        prompts_dir = tmp_path / ".github" / "prompts"
        if prompts_dir.exists():
            assert list(prompts_dir.iterdir()) == []

    def test_skills_no_vscode_settings(self, tmp_path):
        """Skills mode must not create or merge .vscode/settings.json."""
        copilot = self._make_copilot()
        self._setup_skills(copilot, tmp_path)
        settings = tmp_path / ".vscode" / "settings.json"
        assert not settings.exists()

    def test_skills_no_agent_md_files(self, tmp_path):
        """Skills mode must not produce .agent.md files."""
        copilot = self._make_copilot()
        created, _ = self._setup_skills(copilot, tmp_path)
        agent_files = [f for f in created if f.name.endswith(".agent.md")]
        assert agent_files == []

    # -- Frontmatter structure --------------------------------------------

    def test_skill_frontmatter_structure(self, tmp_path):
        """SKILL.md must have name, description, compatibility, metadata."""
        copilot = self._make_copilot()
        created, _ = self._setup_skills(copilot, tmp_path)
        skill_files = [f for f in created if f.name == "SKILL.md"]
        for f in skill_files:
            content = f.read_text(encoding="utf-8")
            assert content.startswith("---\n"), f"{f} missing frontmatter"
            parts = content.split("---", 2)
            fm = yaml.safe_load(parts[1])
            assert "name" in fm, f"{f} frontmatter missing 'name'"
            assert "description" in fm, f"{f} frontmatter missing 'description'"
            assert "compatibility" in fm, f"{f} frontmatter missing 'compatibility'"
            assert "metadata" in fm, f"{f} frontmatter missing 'metadata'"
            assert fm["metadata"]["author"] == "github-spec-kit"

    # -- Copilot-specific post-processing ---------------------------------

    def test_post_process_skill_content_does_not_inject_mode(self):
        """post_process_skill_content() must NOT inject mode: — VS Code Copilot does not support it."""
        copilot = self._make_copilot()
        content = (
            "---\n"
            'name: "speckit-plan"\n'
            'description: "Plan workflow"\n'
            "---\n"
            "\nBody content\n"
        )
        updated = copilot.post_process_skill_content(content)
        assert "mode:" not in updated

    def test_post_process_skill_content_injects_hook_note(self):
        """post_process_skill_content() should inject shared hook guidance but not mode:."""
        copilot = self._make_copilot()
        content = (
            "---\n"
            'name: "speckit-specify"\n'
            'description: "Specify workflow"\n'
            "---\n"
            "\n- For each executable hook, output the following\n"
        )
        updated = copilot.post_process_skill_content(content)
        assert "replace dots" in updated
        assert "mode:" not in updated

    def test_post_process_idempotent(self):
        """post_process_skill_content() must be idempotent."""
        copilot = self._make_copilot()
        content = (
            "---\n"
            'name: "speckit-plan"\n'
            'description: "Plan workflow"\n'
            "---\n"
            "\nBody content\n"
        )
        first = copilot.post_process_skill_content(content)
        second = copilot.post_process_skill_content(first)
        assert first == second

    def test_skills_do_not_have_mode_in_frontmatter(self, tmp_path):
        """Generated SKILL.md files must NOT contain mode: — VS Code Copilot does not support it."""
        copilot = self._make_copilot()
        created, _ = self._setup_skills(copilot, tmp_path)
        skill_files = [f for f in created if f.name == "SKILL.md"]
        assert len(skill_files) > 0
        for f in skill_files:
            content = f.read_text(encoding="utf-8")
            parts = content.split("---", 2)
            fm = yaml.safe_load(parts[1])
            assert "mode" not in fm, f"{f} frontmatter must not contain unsupported 'mode' field"

    def test_skills_hook_sections_explain_dotted_command_conversion(self, tmp_path):
        """Generated skills with hook sections should include shared hook guidance."""
        copilot = self._make_copilot()
        self._setup_skills(copilot, tmp_path)
        specify_skill = tmp_path / ".github" / "skills" / "speckit-specify" / "SKILL.md"
        content = specify_skill.read_text(encoding="utf-8")
        assert "replace dots" in content

    # -- Template processing ----------------------------------------------

    def test_skills_templates_are_processed(self, tmp_path):
        """Skill body must have placeholders replaced."""
        copilot = self._make_copilot()
        created, _ = self._setup_skills(copilot, tmp_path)
        skill_files = [f for f in created if f.name == "SKILL.md"]
        assert len(skill_files) > 0
        for f in skill_files:
            content = f.read_text(encoding="utf-8")
            assert "{SCRIPT}" not in content, f"{f.name} has unprocessed {{SCRIPT}}"
            assert "__AGENT__" not in content, f"{f.name} has unprocessed __AGENT__"
            assert "{ARGS}" not in content, f"{f.name} has unprocessed {{ARGS}}"
            assert "__SPECKIT_COMMAND_" not in content, f"{f.name} has unprocessed __SPECKIT_COMMAND_*__"

    def test_skills_command_refs_use_hyphen(self, tmp_path):
        """Copilot skills mode must use /speckit-<name> not /speckit.<name>."""
        copilot = self._make_copilot()
        created, _ = self._setup_skills(copilot, tmp_path)
        skill_files = [f for f in created if f.name == "SKILL.md"]
        assert len(skill_files) > 0
        for f in skill_files:
            content = f.read_text(encoding="utf-8")
            assert "/speckit." not in content, (
                f"{f.name} contains dot-notation /speckit. reference; "
                f"skills mode must use /speckit-<name>"
            )

    def test_skills_mode_invoke_separator(self):
        """Copilot effective_invoke_separator should reflect skills mode."""
        copilot = self._make_copilot()
        assert copilot.effective_invoke_separator() == "-"
        assert copilot.effective_invoke_separator({"skills": True}) == "-"
        assert copilot.effective_invoke_separator({"commands": True}) == "."

    def test_invoke_separator_for_mode_tracks_persisted_state(self):
        """Regression (review #3415): registration paths (preset/extension
        command refs) must resolve the separator from the persisted ai_skills
        state. A Copilot skills project renders ``/speckit-<cmd>`` (hyphen),
        matching ``build_command_invocation``; commands mode renders
        ``/speckit.<cmd>`` (dot).
        """
        copilot = self._make_copilot()
        assert copilot.invoke_separator_for_mode(True) == "-"
        assert copilot.invoke_separator_for_mode(False) == "."

    def test_skill_body_has_content(self, tmp_path):
        """Each SKILL.md body should contain template content."""
        copilot = self._make_copilot()
        created, _ = self._setup_skills(copilot, tmp_path)
        skill_files = [f for f in created if f.name == "SKILL.md"]
        for f in skill_files:
            content = f.read_text(encoding="utf-8")
            parts = content.split("---", 2)
            body = parts[2].strip() if len(parts) >= 3 else ""
            assert len(body) > 0, f"{f} has empty body"

    def test_plan_skill_has_no_context_placeholder(self, tmp_path):
        """The core plan skill must not carry a context-file placeholder —
        agent context files are owned by the opt-in agent-context extension."""
        copilot = self._make_copilot()
        self._setup_skills(copilot, tmp_path)
        plan_file = tmp_path / ".github" / "skills" / "speckit-plan" / "SKILL.md"
        assert plan_file.exists()
        content = plan_file.read_text(encoding="utf-8")
        assert "__CONTEXT_FILE__" not in content

    # -- Manifest tracking ------------------------------------------------

    def test_all_files_tracked_in_manifest(self, tmp_path):
        copilot = self._make_copilot()
        created, m = self._setup_skills(copilot, tmp_path)
        for f in created:
            rel = f.resolve().relative_to(tmp_path.resolve()).as_posix()
            assert rel in m.files, f"{rel} not tracked in manifest"

    # -- Install/uninstall roundtrip --------------------------------------

    def test_install_uninstall_roundtrip(self, tmp_path):
        copilot = self._make_copilot()
        m = IntegrationManifest("copilot", tmp_path)
        created = copilot.install(tmp_path, m)
        assert len(created) > 0
        m.save()
        for f in created:
            assert f.exists()
        removed, skipped = copilot.uninstall(tmp_path, m)
        assert len(removed) == len(created)
        assert skipped == []

    def test_modified_file_survives_uninstall(self, tmp_path):
        copilot = self._make_copilot()
        m = IntegrationManifest("copilot", tmp_path)
        created = copilot.install(tmp_path, m)
        m.save()
        modified_file = created[0]
        modified_file.write_text("user modified this", encoding="utf-8")
        removed, skipped = copilot.uninstall(tmp_path, m)
        assert modified_file.exists()
        assert modified_file in skipped

    # -- build_command_invocation -----------------------------------------

    def test_build_command_invocation_skills_mode(self):
        copilot = self._make_copilot()
        copilot._skills_mode = True
        assert copilot.build_command_invocation("speckit.plan") == "/speckit-plan"
        assert copilot.build_command_invocation("plan") == "/speckit-plan"
        assert copilot.build_command_invocation("plan", "my args") == "/speckit-plan my args"

    def test_build_command_invocation_skills_extension_command(self):
        copilot = self._make_copilot()
        copilot._skills_mode = True
        assert copilot.build_command_invocation("speckit.git.commit") == "/speckit-git-commit"
        assert copilot.build_command_invocation("git.commit") == "/speckit-git-commit"

    def test_build_command_invocation_default_mode(self):
        copilot = self._make_copilot()
        assert copilot.build_command_invocation("plan", "my args") == "/speckit-plan my args"
        assert copilot.build_command_invocation("plan") == "/speckit-plan"

    def test_build_command_invocation_commands_mode(self):
        copilot = self._make_copilot()
        copilot._skills_mode = False
        assert copilot.build_command_invocation("plan", "my args") == "my args"
        assert copilot.build_command_invocation("plan") == ""

    # -- Context section ---------------------------------------------------

    def test_skills_setup_does_not_write_context_section(self, tmp_path):
        copilot = self._make_copilot()
        self._setup_skills(copilot, tmp_path)
        for path in tmp_path.rglob("*"):
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="ignore")
                assert "<!-- SPECKIT START -->" not in text

    # -- CLI integration test ---------------------------------------------

    def test_init_defaults_to_skills(self, tmp_path):
        """specify init --integration copilot scaffolds skills by default."""
        from typer.testing import CliRunner
        from specify_cli import app
        project = tmp_path / "copilot-skills"
        project.mkdir()
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = CliRunner().invoke(app, [
                "init", "--here", "--integration", "copilot",
                "--script", "sh",
            ], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0, f"init failed: {result.output}"
        skills_dir = project / ".github" / "skills"
        assert skills_dir.is_dir(), "Skills directory was not created"
        plan_skill = skills_dir / "speckit-plan" / "SKILL.md"
        assert plan_skill.exists(), "speckit-plan/SKILL.md not found"
        # Verify no default-mode artifacts
        assert not (project / ".github" / "agents").exists()
        assert not (project / ".github" / "prompts").exists()
        assert not (project / ".vscode" / "settings.json").exists()

    def test_complete_file_inventory_skills_sh(self, tmp_path):
        """Every file produced by default Copilot init with shell scripts."""
        from typer.testing import CliRunner
        from specify_cli import app
        project = tmp_path / "inventory-skills-sh"
        project.mkdir()
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = CliRunner().invoke(app, [
                "init", "--here", "--integration", "copilot",
                "--script", "sh",
            ], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0, f"init failed: {result.output}"
        actual = sorted(p.relative_to(project).as_posix() for p in project.rglob("*") if p.is_file() and ".git" not in p.parts)
        expected = sorted([
            ".github/hooks/speckit.json",
            ".specify/events.py",
            # Skill files (core commands)
            *[f".github/skills/speckit-{cmd}/SKILL.md" for cmd in self._SKILL_COMMANDS],
            # Integration metadata
            ".specify/init-options.json",
            ".specify/integration.json",
            ".specify/integrations/copilot.manifest.json",
            ".specify/integrations/speckit.manifest.json",
            ".specify/.gitignore",
            # Scripts (sh)
            ".specify/scripts/bash/check-prerequisites.sh",
            ".specify/scripts/bash/common.sh",
            ".specify/scripts/bash/create-new-feature.sh",
            ".specify/scripts/bash/markdown_sections.py",
            ".specify/scripts/bash/resolve-template.sh",
            ".specify/scripts/bash/setup-plan.sh",
            ".specify/scripts/bash/setup-tasks.sh",
            # Templates
            ".specify/templates/checklist-template.md",
            ".specify/templates/constitution-template.md",
            ".specify/templates/plan-template.md",
            ".specify/templates/spec-template.md",
            ".specify/templates/tasks-template.md",
            ".specify/memory/.constitution-template.json",
            ".specify/memory/constitution.md",
            # Bundled workflow
            ".specify/workflows/speckit/workflow.yml",
            ".specify/workflows/workflow-registry.json",
        ])
        assert actual == expected, (
            f"Missing: {sorted(set(expected) - set(actual))}\n"
            f"Extra: {sorted(set(actual) - set(expected))}"
        )

    # -- Singleton leak: _skills_mode must reset --------------------------

    def test_skills_mode_resets_between_layouts(self, tmp_path):
        """setup() must reset the singleton mode for each selected layout."""
        copilot = self._make_copilot()

        # First call: default skills mode
        (tmp_path / "proj1").mkdir()
        m1 = IntegrationManifest("copilot", tmp_path / "proj1")
        copilot.setup(tmp_path / "proj1", m1)
        assert copilot._skills_mode is True

        # Second call: explicit commands mode
        (tmp_path / "proj2").mkdir()
        m2 = IntegrationManifest("copilot", tmp_path / "proj2")
        copilot.setup(
            tmp_path / "proj2", m2, parsed_options={"commands": True}
        )
        assert copilot._skills_mode is False
        assert copilot.build_command_invocation("plan", "args") == "args"

        # Third call: a fresh default project must switch back to skills.
        (tmp_path / "proj3").mkdir()
        m3 = IntegrationManifest("copilot", tmp_path / "proj3")
        copilot.setup(tmp_path / "proj3", m3)
        assert copilot._skills_mode is True
        assert copilot.build_command_invocation("plan") == "/speckit-plan"

    # -- Auto-detection must preserve managed commands --------------------

    def test_dispatch_preserves_commands_with_unrelated_skills(self, tmp_path):
        """Unrelated skills must not migrate a managed commands layout."""
        copilot = self._make_copilot()
        agents_dir = tmp_path / ".github" / "agents"
        agents_dir.mkdir(parents=True)
        (agents_dir / "speckit.plan.agent.md").write_text(
            "# plan\n", encoding="utf-8"
        )
        unrelated = tmp_path / ".github" / "skills" / "introduction-to-github"
        unrelated.mkdir(parents=True)
        (unrelated / "README.md").write_text("# GitHub Skills training\n")

        import unittest.mock as mock
        with mock.patch("subprocess.run") as mock_run:
            mock_run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            copilot.dispatch_command("plan", "my args", project_root=tmp_path, stream=False)
            call_args = mock_run.call_args[0][0]
            assert "--agent" in call_args, (
                f"Expected --agent in cli_args but got: {call_args}"
            )
            assert "speckit.plan" in call_args

    def test_dispatch_detects_speckit_skills_layout(self, tmp_path):
        """dispatch_command() detects speckit-*/SKILL.md as skills mode."""
        copilot = self._make_copilot()
        skill_dir = tmp_path / ".github" / "skills" / "speckit-plan"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\nname: speckit-plan\n---\n")

        import unittest.mock as mock
        with mock.patch("subprocess.run") as mock_run:
            mock_run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            copilot.dispatch_command("plan", "my args", project_root=tmp_path, stream=False)
            call_args = mock_run.call_args[0][0]
            assert "--agent" not in call_args, (
                f"Skills mode should not use --agent, got: {call_args}"
            )
            prompt = call_args[call_args.index("-p") + 1]
            assert "/speckit-plan" in prompt, (
                f"Skills mode prompt should invoke /speckit-plan, got: {prompt}"
            )
            assert "my args" in prompt, (
                f"Skills mode prompt should preserve user args, got: {prompt}"
            )


class TestCopilotNoModelInvocationOption:
    """``--integration-options="--no-model-invocation"`` opts out of model invocation (#2654)."""

    def test_options_include_no_model_invocation_flag(self):
        opts = get_integration("copilot").options()
        matching = [o for o in opts if o.name == "--no-model-invocation"]
        assert len(matching) == 1
        assert matching[0].is_flag is True
        # Opt-in: skills stay model-invocable unless the flag is passed.
        assert matching[0].default is False

    def test_default_skills_omit_disable_model_invocation(self, tmp_path):
        i = get_integration("copilot")
        created = i.setup(tmp_path, IntegrationManifest("copilot", tmp_path), script_type="sh")
        skill_files = [f for f in created if f.name == "SKILL.md"]
        assert len(skill_files) > 0
        for f in skill_files:
            assert "disable-model-invocation" not in f.read_text(encoding="utf-8")

    def test_setup_with_option_sets_disable_model_invocation_true(self, tmp_path):
        i = get_integration("copilot")
        m = IntegrationManifest("copilot", tmp_path)
        created = i.setup(
            tmp_path, m, parsed_options={"no_model_invocation": True}, script_type="sh"
        )
        skill_files = [f for f in created if f.name == "SKILL.md"]
        assert len(skill_files) > 0
        for f in skill_files:
            fm = _skill_frontmatter(f)
            assert fm["disable-model-invocation"] is True, f.parent.name
            assert f.read_text(encoding="utf-8").count("disable-model-invocation:") == 1

    def test_post_process_follows_option_from_setup(self, tmp_path):
        """Preset overrides of core commands re-registered in the same run as
        ``setup()`` (init, upgrade) get the same value."""
        i = get_integration("copilot")
        i.setup(
            tmp_path,
            IntegrationManifest("copilot", tmp_path),
            parsed_options={"no_model_invocation": True},
            script_type="sh",
        )
        result = i.post_process_skill_content("---\nname: speckit-plan\n---\n\nBody\n")
        assert "disable-model-invocation: true" in result

    def test_extension_skills_stay_model_invocable(self, tmp_path):
        """Mandatory extension hooks rely on the model invoking the hook skill,
        so the option never applies to extension commands."""
        i = get_integration("copilot")
        i.setup(
            tmp_path,
            IntegrationManifest("copilot", tmp_path),
            parsed_options={"no_model_invocation": True},
            script_type="sh",
        )
        result = i.post_process_skill_content(
            "---\nname: speckit-git-feature\n---\n\nBody\n"
        )
        assert "disable-model-invocation" not in result

    def test_option_requires_speckit_prefixed_core_name(self, tmp_path):
        """A skill merely named like a core stem is not a core command skill."""
        i = get_integration("copilot")
        i.setup(
            tmp_path,
            IntegrationManifest("copilot", tmp_path),
            parsed_options={"no_model_invocation": True},
            script_type="sh",
        )
        result = i.post_process_skill_content("---\nname: tasks\n---\n\nBody\n")
        assert "disable-model-invocation" not in result

    def test_injection_preserves_crlf(self, tmp_path):
        i = get_integration("copilot")
        i.setup(
            tmp_path,
            IntegrationManifest("copilot", tmp_path),
            parsed_options={"no_model_invocation": True},
            script_type="sh",
        )
        result = i.post_process_skill_content("---\r\nname: speckit-plan\r\n---\r\nBody\r\n")
        assert "disable-model-invocation: true\r\n---" in result
        assert "true\n---" not in result.replace("\r\n", "")

    def test_commands_layout_ignores_option(self, tmp_path):
        i = get_integration("copilot")
        created = i.setup(
            tmp_path,
            IntegrationManifest("copilot", tmp_path),
            parsed_options={"commands": True, "no_model_invocation": True},
            script_type="sh",
        )
        assert not (tmp_path / ".github" / "skills").exists()
        for f in created:
            if f.suffix == ".md":
                assert "disable-model-invocation" not in f.read_text(encoding="utf-8")
        result = i.post_process_skill_content("---\nname: speckit-plan\n---\n\nBody\n")
        assert "disable-model-invocation" not in result

    @pytest.mark.parametrize("failing", ["setup", "emit_events"])
    def test_failed_setup_does_not_leave_option_set(self, tmp_path, failing):
        i = get_integration("copilot")
        target = SkillsIntegration if failing == "setup" else type(i)
        with patch.object(target, failing, side_effect=RuntimeError("boom")):
            with pytest.raises(RuntimeError):
                i.setup(
                    tmp_path,
                    IntegrationManifest("copilot", tmp_path),
                    parsed_options={"no_model_invocation": True},
                    script_type="sh",
                )
        result = i.post_process_skill_content("---\nname: speckit-plan\n---\n\nBody\n")
        assert "disable-model-invocation" not in result

    def test_setup_without_option_resets(self, tmp_path):
        i = get_integration("copilot")
        first = tmp_path / "first"
        first.mkdir()
        i.setup(
            first,
            IntegrationManifest("copilot", first),
            parsed_options={"no_model_invocation": True},
            script_type="sh",
        )
        second = tmp_path / "second"
        second.mkdir()
        created = i.setup(second, IntegrationManifest("copilot", second), script_type="sh")
        for f in (f for f in created if f.name == "SKILL.md"):
            assert "disable-model-invocation" not in f.read_text(encoding="utf-8")
        result = i.post_process_skill_content("---\nname: speckit-plan\n---\n\nBody\n")
        assert "disable-model-invocation" not in result

    def test_cli_rejects_value_for_flag(self, tmp_path):
        from typer.testing import CliRunner
        from specify_cli import app

        project = tmp_path / "copilot-bad-option"
        project.mkdir()
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = CliRunner().invoke(
                app,
                [
                    "init",
                    "--here",
                    "--integration",
                    "copilot",
                    "--integration-options",
                    "--no-model-invocation=yes",
                    "--script",
                    "sh",
                    "--ignore-agent-tools",
                ],
                catch_exceptions=False,
            )
        finally:
            os.chdir(old_cwd)

        assert result.exit_code != 0
        assert "does not accept a value" in result.output
        assert not (project / ".github" / "skills").exists()

    def test_option_persists_across_upgrade_and_can_be_cleared(self, tmp_path):
        from tests.specify_cli.integrations._helpers import _init_project, _run_in_project

        project = _init_project(tmp_path, "copilot", "--no-model-invocation")
        skills_dir = project / ".github" / "skills"
        skill_files = sorted(skills_dir.glob("speckit-*/SKILL.md"))
        assert len(skill_files) > 0
        for f in skill_files:
            assert _skill_frontmatter(f)["disable-model-invocation"] is True, f.parent.name

        state = json.loads((project / ".specify" / "integration.json").read_text(encoding="utf-8"))
        settings = state["integration_settings"]["copilot"]
        assert settings["raw_options"] == "--no-model-invocation"
        assert settings["parsed_options"] == {"no_model_invocation": True}

        # A later ``specify integration upgrade`` is a new process: drop the
        # in-memory value so only the persisted options can supply it.
        get_integration("copilot")._disable_model_invocation = False
        result = _run_in_project(project, ["integration", "upgrade", "copilot", "--force"])
        assert result.exit_code == 0, result.output
        for f in skill_files:
            assert _skill_frontmatter(f)["disable-model-invocation"] is True, f.parent.name

        # Passing replacement options (here: none) clears it.
        result = _run_in_project(
            project,
            ["integration", "upgrade", "copilot", "--force", "--integration-options", ""],
        )
        assert result.exit_code == 0, result.output
        for f in skill_files:
            assert "disable-model-invocation" not in f.read_text(encoding="utf-8"), f.parent.name
        state = json.loads((project / ".specify" / "integration.json").read_text(encoding="utf-8"))
        assert "parsed_options" not in state["integration_settings"]["copilot"]

    def test_upgrade_reapplies_option_to_preset_overrides(self, tmp_path):
        """``preset add`` runs without ``setup()`` (documented limitation);
        ``integration upgrade copilot --force`` reapplies the option to the
        core-command skills a preset overrides."""
        from tests.specify_cli.integrations._helpers import _init_project, _run_in_project

        project = _init_project(tmp_path, "copilot", "--no-model-invocation")
        skill_file = project / ".github" / "skills" / "speckit-plan" / "SKILL.md"
        assert _skill_frontmatter(skill_file)["disable-model-invocation"] is True

        get_integration("copilot")._disable_model_invocation = False
        result = _run_in_project(
            project, ["preset", "add", "--dev", str(REPO_ROOT / "presets" / "lean")]
        )
        assert result.exit_code == 0, result.output
        fm = _skill_frontmatter(skill_file)
        assert fm["metadata"]["source"] == "preset:lean"
        # Documented in docs/integrations/copilot.md; update the docs if
        # preset commands start honouring the option.
        assert "disable-model-invocation" not in fm

        # The docs say ``--force`` is needed here: preset add modified
        # installed skill files, so a plain upgrade refuses.
        result = _run_in_project(project, ["integration", "upgrade", "copilot"])
        assert result.exit_code != 0
        assert "modified since installation" in result.output
        assert "disable-model-invocation" not in _skill_frontmatter(skill_file)

        get_integration("copilot")._disable_model_invocation = False
        result = _run_in_project(project, ["integration", "upgrade", "copilot", "--force"])
        assert result.exit_code == 0, result.output
        fm = _skill_frontmatter(skill_file)
        assert fm["metadata"]["source"] == "preset:lean"
        assert fm["disable-model-invocation"] is True

    def test_extension_hook_skills_stay_model_invocable_after_upgrade(self, tmp_path):
        """``integration upgrade`` re-registers extension skills in the same
        process as ``setup()``; they must stay model-invocable so mandatory
        hooks (e.g. ``speckit.git.feature``) can still be invoked by the model."""
        from tests.specify_cli.integrations._helpers import _init_project, _run_in_project

        project = _init_project(tmp_path, "copilot", "--no-model-invocation")
        result = _run_in_project(
            project, ["extension", "add", "--dev", str(REPO_ROOT / "extensions" / "git")]
        )
        assert result.exit_code == 0, result.output
        get_integration("copilot")._disable_model_invocation = False
        result = _run_in_project(project, ["integration", "upgrade", "copilot", "--force"])
        assert result.exit_code == 0, result.output

        skills_dir = project / ".github" / "skills"
        git_skills = sorted(skills_dir.glob("speckit-git-*/SKILL.md"))
        assert git_skills, "git extension skills were not generated"
        for f in git_skills:
            assert "disable-model-invocation" not in f.read_text(encoding="utf-8"), f.parent.name
        assert _skill_frontmatter(skills_dir / "speckit-specify" / "SKILL.md")[
            "disable-model-invocation"
        ] is True


class _LegacyBuilderCopilot(CopilotIntegration):
    """Overrides only ``build_exec_args``, with the signature that predates
    per-step dispatch settings."""

    def build_exec_args(
        self,
        prompt,
        *,
        model=None,
        output_json=True,
        integration_args=None,
        integration_options=None,
        project_root=None,
    ):
        return super().build_exec_args(
            prompt,
            model=model,
            output_json=output_json,
            integration_args=integration_args,
            integration_options=integration_options,
            project_root=project_root,
        )


_COMMAND_STEP = (CommandStep, {"command": "speckit.plan", "input": {"args": "body"}})
_PROMPT_STEP = (PromptStep, {"type": "prompt", "prompt": "Summarise"})
# Captured agent output that passes the host's value pattern, so only
# Copilot's own value check rejects it.
_SECRET_OUTPUT = "FAKEsecret0123456789"
_ACCEPTED_VALUES = pytest.mark.parametrize(
    ("setting", "flag", "value"),
    [("reasoning_effort", "--reasoning-effort", v) for v in REASONING_EFFORT_LEVELS]
    + [("context_size", "--context", v) for v in CONTEXT_TIERS],
)


class TestCopilotDispatchSettings:
    """Per-step ``reasoning_effort`` and ``context_size`` (#4916)."""

    _LAYOUTS = pytest.mark.parametrize(
        ("skills_mode", "dispatch_head"),
        [
            (True, ["copilot", "-p", "/speckit-plan body"]),
            (False, ["copilot", "-p", "body", "--agent", "speckit.plan"]),
        ],
        ids=["skills", "commands"],
    )

    @pytest.fixture(autouse=True)
    def _deterministic_argv(self, monkeypatch):
        monkeypatch.setenv("SPECKIT_INTEGRATION_COPILOT_EXECUTABLE", "copilot")
        monkeypatch.setenv("SPECKIT_COPILOT_ALLOW_ALL_TOOLS", "0")

    @pytest.fixture
    def runs(self, monkeypatch):
        calls = []

        def fake_run(args, **kwargs):
            calls.append(list(args))
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        monkeypatch.setattr(subprocess, "run", fake_run)
        return calls

    @pytest.fixture
    def no_runs(self, monkeypatch):
        def fail(*args, **kwargs):
            raise AssertionError("the Copilot CLI must not start")

        monkeypatch.setattr(subprocess, "run", fail)

    @staticmethod
    def _copilot(skills_mode=True, cls=CopilotIntegration):
        copilot = cls()
        copilot._skills_mode = skills_mode
        return copilot

    @pytest.mark.parametrize("via", ["dispatch_command", "build_exec_args"])
    def test_both_receiving_methods_declare_both_settings(self, via):
        assert effective_dispatch_settings(
            get_integration("copilot"), via=via
        ) == frozenset({"reasoning_effort", "context_size"})

    @pytest.mark.parametrize("skills_mode", [True, False], ids=["skills", "commands"])
    def test_build_exec_args_emits_flags_after_model(self, skills_mode):
        args = self._copilot(skills_mode).build_exec_args(
            "do it",
            model="gpt-5",
            reasoning_effort="high",
            context_size="long_context",
        )
        assert args == [
            "copilot", "-p", "do it",
            "--model", "gpt-5",
            "--reasoning-effort", "high",
            "--context", "long_context",
            "--output-format", "json",
        ]

    @pytest.mark.parametrize(
        ("settings", "flags"),
        [
            ({"reasoning_effort": "low"}, ["--reasoning-effort", "low"]),
            ({"context_size": "default"}, ["--context", "default"]),
        ],
        ids=["reasoning_effort", "context_size"],
    )
    def test_build_exec_args_without_model_emits_only_requested_flags(
        self, settings, flags
    ):
        args = self._copilot().build_exec_args("do it", **settings)
        assert args == ["copilot", "-p", "do it", *flags, "--output-format", "json"]

    @_LAYOUTS
    def test_dispatch_command_emits_flags_after_model(
        self, runs, skills_mode, dispatch_head
    ):
        result = self._copilot(skills_mode).dispatch_command(
            "speckit.plan",
            "body",
            model="gpt-5",
            stream=False,
            reasoning_effort="xhigh",
            context_size="long_context",
        )
        assert result["exit_code"] == 0
        assert runs == [
            [
                *dispatch_head,
                "--model", "gpt-5",
                "--reasoning-effort", "xhigh",
                "--context", "long_context",
                "--output-format", "json",
            ]
        ]

    @_LAYOUTS
    def test_unset_settings_leave_argv_unchanged(
        self, runs, skills_mode, dispatch_head
    ):
        copilot = self._copilot(skills_mode)
        baseline = [
            "copilot", "-p", "do it", "--model", "gpt-5", "--output-format", "json"
        ]
        assert copilot.build_exec_args("do it", model="gpt-5") == baseline
        assert copilot.build_exec_args(
            "do it", model="gpt-5", reasoning_effort=None, context_size=None
        ) == baseline

        copilot.dispatch_command("speckit.plan", "body", model="gpt-5", stream=False)
        copilot.dispatch_command(
            "speckit.plan",
            "body",
            model="gpt-5",
            stream=False,
            reasoning_effort=None,
            context_size=None,
        )
        expected = [*dispatch_head, "--model", "gpt-5", "--output-format", "json"]
        assert runs == [expected, expected]

    def test_accepted_values_match_copilot_cli(self):
        assert REASONING_EFFORT_LEVELS == (
            "none", "minimal", "low", "medium", "high", "xhigh", "max"
        )
        assert CONTEXT_TIERS == ("default", "long_context")

    @_ACCEPTED_VALUES
    def test_every_accepted_value_reaches_the_cli(self, runs, setting, flag, value):
        copilot = self._copilot()
        assert copilot.build_exec_args("do it", **{setting: value}) == [
            "copilot", "-p", "do it", flag, value, "--output-format", "json"
        ]
        copilot.dispatch_command(
            "speckit.plan", "body", stream=False, **{setting: value}
        )
        assert runs == [
            ["copilot", "-p", "/speckit-plan body", flag, value,
             "--output-format", "json"]
        ]

    @pytest.mark.usefixtures("no_runs")
    @pytest.mark.parametrize(
        ("setting", "value", "accepted", "hatch"),
        [
            ("reasoning_effort", "bogus", REASONING_EFFORT_LEVELS, "--reasoning-effort"),
            ("reasoning_effort", "HIGH", REASONING_EFFORT_LEVELS, "--reasoning-effort"),
            ("reasoning_effort", _SECRET_OUTPUT, REASONING_EFFORT_LEVELS, "--reasoning-effort"),
            ("context_size", "huge", CONTEXT_TIERS, "--context"),
            ("context_size", "200000", CONTEXT_TIERS, "--context"),
            ("context_size", _SECRET_OUTPUT, CONTEXT_TIERS, "--context"),
        ],
    )
    def test_unknown_values_fail_before_the_cli_starts(
        self, setting, value, accepted, hatch
    ):
        copilot = self._copilot()
        with pytest.raises(DispatchSettingsError) as built:
            copilot.build_exec_args("do it", **{setting: value})
        with pytest.raises(DispatchSettingsError) as dispatched:
            copilot.dispatch_command("speckit.plan", stream=False, **{setting: value})
        for excinfo in (built, dispatched):
            message = str(excinfo.value)
            assert excinfo.value.setting == setting
            assert value not in message
            assert f"must be one of {', '.join(accepted)}." in message
            assert (
                f'SPECKIT_INTEGRATION_COPILOT_EXTRA_ARGS="{hatch} <value>"' in message
            )

    def test_extra_args_escape_hatch_passes_newer_values(self, monkeypatch):
        monkeypatch.setenv(
            "SPECKIT_INTEGRATION_COPILOT_EXTRA_ARGS", "--reasoning-effort ultra"
        )
        assert self._copilot().build_exec_args("do it") == [
            "copilot", "-p", "do it", "--reasoning-effort", "ultra",
            "--output-format", "json",
        ]

    @pytest.mark.parametrize(
        ("skills_mode", "dispatch_head"),
        [
            (True, ["copilot", "-p", "/speckit-plan body", "--log-level", "debug"]),
            (
                False,
                [
                    "copilot", "-p", "body", "--log-level", "debug",
                    "--agent", "speckit.plan",
                ],
            ),
        ],
        ids=["skills", "commands"],
    )
    def test_flags_follow_extra_args(
        self, monkeypatch, runs, skills_mode, dispatch_head
    ):
        monkeypatch.setenv(
            "SPECKIT_INTEGRATION_COPILOT_EXTRA_ARGS", "--log-level debug"
        )
        copilot = self._copilot(skills_mode)
        settings = {"reasoning_effort": "high", "context_size": "long_context"}
        tail = [
            "--model", "gpt-5",
            "--reasoning-effort", "high",
            "--context", "long_context",
            "--output-format", "json",
        ]
        assert copilot.build_exec_args("do it", model="gpt-5", **settings) == [
            "copilot", "-p", "do it", "--log-level", "debug", *tail
        ]
        copilot.dispatch_command(
            "speckit.plan", "body", model="gpt-5", stream=False, **settings
        )
        assert runs == [[*dispatch_head, *tail]]

    @pytest.mark.usefixtures("no_runs")
    @pytest.mark.parametrize(
        ("setting", "value"),
        [
            ("reasoning_effort", ""),
            ("context_size", ""),
            ("reasoning_effort", "--yolo"),
            ("context_size", "long context"),
        ],
    )
    def test_direct_calls_reject_malformed_values(self, setting, value):
        copilot = self._copilot()
        with pytest.raises(DispatchSettingsError) as built:
            copilot.build_exec_args("do it", **{setting: value})
        with pytest.raises(DispatchSettingsError) as dispatched:
            copilot.dispatch_command("speckit.plan", stream=False, **{setting: value})
        assert built.value.setting == setting
        assert dispatched.value.setting == setting

    def test_legacy_builder_subclass_keeps_the_command_path(self, runs):
        legacy = self._copilot(cls=_LegacyBuilderCopilot)
        settings = {"reasoning_effort": "high", "context_size": "long_context"}

        assert effective_dispatch_settings(
            legacy, via="dispatch_command"
        ) == frozenset(settings)
        check_dispatch_settings(legacy, settings, via="dispatch_command")
        legacy.dispatch_command("speckit.plan", "body", stream=False, **settings)
        assert runs == [
            [
                "copilot", "-p", "/speckit-plan body",
                "--reasoning-effort", "high",
                "--context", "long_context",
                "--output-format", "json",
            ]
        ]

    def test_legacy_builder_subclass_rejects_the_prompt_path(self):
        legacy = self._copilot(cls=_LegacyBuilderCopilot)

        assert effective_dispatch_settings(legacy, via="build_exec_args") == frozenset()
        with pytest.raises(
            DispatchSettingsError,
            match="does not support per-step 'reasoning_effort'",
        ) as excinfo:
            check_dispatch_settings(
                legacy, {"reasoning_effort": "high"}, via="build_exec_args"
            )
        assert excinfo.value.setting == "reasoning_effort"

    @pytest.mark.parametrize(
        ("step", "config", "prompt"),
        [(*_COMMAND_STEP, "/speckit-plan body"), (*_PROMPT_STEP, "Summarise")],
        ids=["command", "prompt"],
    )
    def test_workflow_steps_dispatch_settings(
        self, monkeypatch, tmp_path, runs, step, config, prompt
    ):
        for module in (
            "specify_cli.workflows.step.command",
            "specify_cli.workflows.step.prompt",
        ):
            monkeypatch.setattr(f"{module}.dispatch_which", lambda name: name)
        result = step().execute(
            {
                "id": "ask",
                **config,
                "reasoning_effort": "high",
                "context_size": "long_context",
            },
            StepContext(default_integration="copilot", project_root=str(tmp_path)),
        )
        assert result.status == StepStatus.COMPLETED, result.error
        assert result.output["reasoning_effort"] == "high"
        assert result.output["context_size"] == "long_context"
        (args,) = runs
        assert args[1:] == [
            "-p", prompt, "--reasoning-effort", "high", "--context", "long_context"
        ]

    @pytest.mark.parametrize("setting", ["reasoning_effort", "context_size"])
    @pytest.mark.parametrize(
        ("label", "step"),
        [("Command", _COMMAND_STEP[1]), ("Prompt", _PROMPT_STEP[1])],
        ids=["command", "prompt"],
    )
    def test_captured_secret_stays_out_of_the_cli_error_and_log(
        self, monkeypatch, tmp_path, label, step, setting
    ):
        """A streaming step that reads captured output into a setting fails
        before Copilot CLI could repeat the value."""
        captured, streamed = [], []

        def run_captured(args, **kwargs):
            captured.append(list(args))
            return CapturedProcess(exit_code=0, stdout=_SECRET_OUTPUT, stderr="")

        def run(args, **kwargs):
            streamed.append(list(args))
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="")

        for module in (
            "specify_cli.workflows.step.command",
            "specify_cli.workflows.step.prompt",
        ):
            monkeypatch.setattr(f"{module}.dispatch_which", lambda name: name)
        monkeypatch.setattr(
            "specify_cli.workflows.step.prompt.run_captured", run_captured
        )
        monkeypatch.setattr(subprocess, "run", run)
        (tmp_path / ".specify" / "workflows").mkdir(parents=True)
        definition = WorkflowDefinition(
            {
                "schema_version": "1.0",
                "workflow": {
                    "id": "leak",
                    "name": "leak",
                    "version": "1.0.0",
                    "integration": "copilot",
                },
                "steps": [
                    {
                        "id": "read",
                        "type": "prompt",
                        "prompt": "Print the token",
                        "capture": True,
                    },
                    {"id": "ask", **step, setting: "{{ steps.read.output.stdout }}"},
                ],
            }
        )

        state = WorkflowEngine(tmp_path).execute(definition)

        assert state.step_results["read"]["output"]["stdout"] == _SECRET_OUTPUT
        assert len(captured) == 1
        assert streamed == []
        assert state.status is RunStatus.FAILED
        error = state.step_results["ask"]["error"]
        assert error.startswith(
            f"{label} step 'ask': GitHub Copilot '{setting}' must be one of "
        )
        assert error.endswith(" (set by step)")
        assert _SECRET_OUTPUT not in error
        log = (
            tmp_path / ".specify" / "workflows" / "runs" / state.run_id / "log.jsonl"
        ).read_text(encoding="utf-8")
        assert _SECRET_OUTPUT not in log


@pytest.mark.parametrize("action", ["install", "switch", "upgrade"])
@pytest.mark.parametrize("case", ["default", "disabled-present", "disabled-absent", "disabled-dangling", "empty-override"])
def test_copilot_hook_preflight_with_symlinked_directory(tmp_path, action, case):
    if action in ("install", "switch"):
        project = _init_project(tmp_path, "claude")
        if action == "install":
            # Install would recreate missing shared infrastructure before setup.
            (project / ".specify/templates/plan-template.md").unlink()
    else:
        project = _init_project(tmp_path, "copilot", "--events false")
        # A forced upgrade would overwrite this template and skill before hooks.
        (project / ".specify/templates/plan-template.md").write_text("local template\n", encoding="utf-8")
        (project / ".github/skills/speckit-plan/SKILL.md").write_text("local skill\n", encoding="utf-8")

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "sentinel").write_text("outside file\n", encoding="utf-8")
    config = outside / "speckit.json"
    if case == "disabled-present":
        config.write_text('{"hooks":{"sessionStart":[{"__speckit_event__":true}]}}\n', encoding="utf-8")
    elif case == "disabled-dangling":
        _symlink_or_skip(config, outside / "missing.json")
    hooks = project / ".github/hooks"
    hooks.parent.mkdir(exist_ok=True)
    _symlink_or_skip(hooks, outside, directory=True)

    args = ["integration", action, "copilot"]
    if action != "switch":
        args.append("--force")
    if case.startswith("disabled-") and action in ("install", "switch"):
        args.append("--integration-options=--events false")
    elif not case.startswith("disabled-") and action == "upgrade":
        args.append("--integration-options=")  # Clear the persisted --events false.
    if case == "empty-override":
        (project / ".specify/integration-events.yml").write_text(
            "integrations:\n  copilot:\n    events: {}\n", encoding="utf-8",
        )

    before_project, before_outside = _tree(project), _tree(outside)
    result = _run_in_project(project, args)
    if case in ("default", "disabled-present"):
        assert result.exit_code == 1, result.output
        assert _tree(project) == before_project
        output = " ".join(result.output.replace("\\", "/").split())
        assert ".github/hooks/speckit.json (symlinked at .github/hooks)" in output
        assert "No files were changed." in output
    else:
        assert result.exit_code == 0, result.output
        assert (project / ".github/skills/speckit-plan/SKILL.md").is_file()
        assert not (project / ".specify/events.py").exists()
        if action == "switch":
            assert not (project / ".claude/commands/speckit.plan.md").exists()
            assert not (project / ".specify/integrations/claude.manifest.json").exists()
            state = json.loads((project / ".specify/integration.json").read_text(encoding="utf-8"))
            assert state["default_integration"] == "copilot"
            assert state["installed_integrations"] == ["copilot"]
    assert hooks.is_symlink()
    assert _tree(outside) == before_outside


@pytest.mark.parametrize("case", ["unowned", "referenced"])
def test_copilot_hook_preflight_allows_preserved_symlinked_dispatcher_on_disable(tmp_path, case):
    from specify_cli.events import EVENTS_DISPATCHER_REL, install_integration_events
    from specify_cli.integrations.claude import ClaudeIntegration

    if case == "unowned":
        project = _init_project(tmp_path, "copilot", "--events false")
        # Recreate a non-empty native config so disable still cleans hooks while skipping unowned dispatcher.
        hooks_path = project / ".github/hooks/speckit.json"
        hooks_path.parent.mkdir(parents=True, exist_ok=True)
        hooks_path.write_text('{"hooks":{"sessionStart":[{"__speckit_event__":true}]}}\n', encoding="utf-8")
    else:
        project = _init_project(tmp_path, "copilot")
        install_res = _run_in_project(
            project,
            ["integration", "install", "claude", "--force", "--script", "sh"],
        )
        assert install_res.exit_code == 0, install_res.output
        claude = ClaudeIntegration()
        claude_manifest = IntegrationManifest("claude", project)
        install_integration_events(
            claude,
            project,
            claude_manifest,
            {"pre_tool_use": [{"command": "speckit.check"}]},
        )
        claude_manifest.save()
        assert EVENTS_DISPATCHER_REL in IntegrationManifest.load("claude", project).files

    sibling = tmp_path / "sibling.py"
    sibling.write_bytes(b"# preserved sibling\n")
    dispatcher = project / ".specify/events.py"
    if dispatcher.exists() or dispatcher.is_symlink():
        dispatcher.unlink()
    _symlink_or_skip(dispatcher, sibling)

    result = _run_in_project(
        project,
        ["integration", "upgrade", "copilot", "--force", "--integration-options=--events false"],
    )

    assert result.exit_code == 0, result.output
    assert dispatcher.is_symlink()
    assert sibling.read_bytes() == b"# preserved sibling\n"
    assert not (project / ".github/hooks/speckit.json").exists()


@pytest.mark.parametrize(
    "content",
    [
        '{"hooks": {"sessionStart": {"bash": "user-hook"}}}',
        '{"hooks": []}',
    ],
    ids=["non-list-event-entry", "non-dict-hooks"],
)
def test_copilot_upgrade_preserves_malformed_hooks_config(tmp_path, caplog, content):
    project = _init_project(tmp_path, "copilot")
    hooks_path = project / ".github/hooks/speckit.json"
    hooks_path.write_text(content, encoding="utf-8")
    caplog.clear()

    result = _run_in_project(project, ["integration", "upgrade", "copilot", "--force"])

    assert result.exit_code == 0, result.output
    assert hooks_path.read_text(encoding="utf-8") == content
    assert "Malformed 'hooks' structure" in caplog.text


def test_copilot_switch_to_claude_refuses_symlinked_dispatcher_before_deleting_hooks(tmp_path):
    project = _init_project(tmp_path, "copilot")
    hooks_path = project / ".github/hooks/speckit.json"
    manifest_path = project / ".specify/integrations/copilot.manifest.json"
    state_path = project / ".specify/integration.json"
    assert hooks_path.is_file()
    assert manifest_path.is_file()
    assert state_path.is_file()

    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "events.py"
    target.write_text("# external\n", encoding="utf-8")
    dispatcher = project / ".specify/events.py"
    dispatcher.unlink()
    _symlink_or_skip(dispatcher, target)
    before, before_outside = _tree(project), _tree(outside)

    result = _run_in_project(project, ["integration", "switch", "claude", "--script", "sh"])

    output = " ".join(strip_ansi(result.output).split()).replace("\\", "/")
    assert result.exit_code == 1, output
    assert "Cannot switch from integration 'copilot'" in output
    assert ".specify/events.py" in output
    assert "No files were changed." in output
    assert "Uninstalling current integration:" not in output
    assert _tree(project) == before
    assert _tree(outside) == before_outside
    assert hooks_path.is_file()
    assert manifest_path.is_file()
    assert json.loads(state_path.read_text(encoding="utf-8"))["default_integration"] == "copilot"


@pytest.fixture
def context_delivery_install(tmp_path):
    from specify_cli.events import install_integration_events, resolve_events

    copilot = get_integration("copilot")
    state = tmp_path / ".specify/integration.json"
    state.parent.mkdir()
    state.write_text(json.dumps({
        "default_integration": "copilot", "installed_integrations": ["copilot"]
    }), encoding="utf-8")
    manifest = IntegrationManifest("copilot", tmp_path, version="test")
    install_integration_events(copilot, tmp_path, manifest, resolve_events("copilot", copilot.config, tmp_path, None))
    return copilot


def test_copilot_context_delivery_install(tmp_path, context_delivery_install):
    from specify_cli.events import (
        ADDITIONAL_CONTEXT_HANDLER,
        InstalledEventHandler,
        context_delivery_error,
    )

    copilot = context_delivery_install
    native = json.loads((tmp_path / copilot.events_config_file).read_text(encoding="utf-8"))
    entry = native["hooks"]["sessionStart"][0]
    assert entry["type"] == "command"
    assert entry["__speckit_event__"] is True
    assert all(ADDITIONAL_CONTEXT_HANDLER in entry[field] for field in ("bash", "powershell"))
    assert copilot.installed_event_handlers(tmp_path) == {
        "session_start": [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)]
    }
    assert context_delivery_error(copilot, tmp_path) is None


@pytest.mark.parametrize("damage", [
    "wrong_native_event", "wrong_type", "null_type", "wrong_command", "wrong_canonical_event",
    "wrong_envelope", "unmarked", "marker_not_true", "stale_dispatcher", "modified_dispatcher",
])
def test_copilot_context_delivery_rejects_damaged_install(tmp_path, context_delivery_install, damage):
    from specify_cli.events import ADDITIONAL_CONTEXT_HANDLER, context_delivery_error

    copilot = context_delivery_install
    path = tmp_path / copilot.events_config_file
    native = json.loads(path.read_text(encoding="utf-8"))
    entry = native["hooks"]["sessionStart"][0]
    if damage == "wrong_native_event":
        native["hooks"]["sessionEnd"] = native["hooks"].pop("sessionStart")
    elif damage == "wrong_type":
        entry["type"] = "prompt"
    elif damage == "null_type":
        entry["type"] = None
    elif damage in ("wrong_command", "wrong_canonical_event", "wrong_envelope"):
        original, replacement = {
            "wrong_command": (ADDITIONAL_CONTEXT_HANDLER, "other-handler"),
            "wrong_canonical_event": ("session_start", "session_end"),
            "wrong_envelope": ("additionalContext", "plain"),
        }[damage]
        for field in ("bash", "powershell"):
            entry[field] = entry[field].replace(original, replacement)
    elif damage == "unmarked":
        entry.pop("__speckit_event__")
    elif damage == "marker_not_true":
        entry["__speckit_event__"] = 1
    elif damage in ("stale_dispatcher", "modified_dispatcher"):
        dispatcher = tmp_path / ".specify/events.py"
        dispatcher.write_text("# stale\n" if damage == "stale_dispatcher" else
                              dispatcher.read_text(encoding="utf-8") + "# modified\n", encoding="utf-8")
    path.write_text(json.dumps(native), encoding="utf-8")
    error = context_delivery_error(copilot, tmp_path)
    assert "missing or outdated" in error
    assert "specify integration upgrade copilot" in error


@pytest.mark.parametrize("target,selected,other", [("posix", "bash", "powershell"), ("nt", "powershell", "bash")])
def test_copilot_context_delivery_selects_current_platform_command(
    tmp_path, context_delivery_install, monkeypatch, target, selected, other
):
    from types import SimpleNamespace

    from specify_cli.events import ADDITIONAL_CONTEXT_HANDLER, InstalledEventHandler

    copilot = context_delivery_install
    path = tmp_path / copilot.events_config_file
    native = json.loads(path.read_text(encoding="utf-8"))
    entry = native["hooks"]["sessionStart"][0]
    valid = entry[other]
    entry[other] = "broken"
    path.write_text(json.dumps(native), encoding="utf-8")
    with monkeypatch.context() as patcher:
        patcher.setattr("specify_cli.events.os", SimpleNamespace(name=target))
        assert copilot.installed_event_handlers(tmp_path) == {
            "session_start": [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)]
        }
        entry[other], entry[selected] = valid, "broken"
        path.write_text(json.dumps(native), encoding="utf-8")
        assert copilot.installed_event_handlers(tmp_path) == {}


def test_copilot_context_delivery_reader_maps_owned_handlers(tmp_path, context_delivery_install):
    from specify_cli.events import (
        ADDITIONAL_CONTEXT_HANDLER,
        InstalledEventHandler,
        _dispatcher_command,
    )

    copilot = context_delivery_install
    path = tmp_path / copilot.events_config_file
    native = json.loads(path.read_text(encoding="utf-8"))
    start = native["hooks"]["sessionStart"][0]
    command = _dispatcher_command(copilot, tmp_path, "end-handler", "session_end", target_os="posix")
    ps_command = _dispatcher_command(copilot, tmp_path, "end-handler", "session_end", target_os="windows")
    end = {"__speckit_event__": True, "bash": command, "powershell": ps_command}
    native["hooks"]["sessionStart"].extend([None, {}, {**start, "__speckit_event__": False}, start])
    native["hooks"]["sessionEnd"] = [end]
    native["hooks"]["unknown"] = [start]
    path.write_text(json.dumps(native), encoding="utf-8")
    assert copilot.installed_event_handlers(tmp_path) == {
        "session_start": [
            InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True),
            InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True),
        ],
        "session_end": [InstalledEventHandler("end-handler", True)],
    }


@pytest.mark.parametrize("link_kind", ["file", "parent"])
def test_copilot_context_delivery_rejects_symlinked_config(tmp_path, context_delivery_install, link_kind):
    import shutil

    from specify_cli.events import context_delivery_error

    copilot = context_delivery_install
    path = tmp_path / copilot.events_config_file
    assert context_delivery_error(copilot, tmp_path) is None
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    if link_kind == "file":
        target = outside / path.name
        shutil.move(path, target)
        _symlink_or_skip(path, target)
    else:
        target = outside / path.parent.name
        shutil.move(path.parent, target)
        _symlink_or_skip(path.parent, target, directory=True)
        target = target / path.name
    original = target.read_bytes()

    assert copilot.installed_event_handlers(tmp_path) is None
    error = context_delivery_error(copilot, tmp_path)
    assert "native events config '.github/hooks/speckit.json' could not be read" in error
    assert "Fix '.github/hooks/speckit.json' or move it aside" in error
    assert target.read_bytes() == original


@pytest.mark.parametrize("content", ["{", '{// comment\n"hooks": {}}', "[]"], ids=["malformed", "jsonc", "non-object"])
def test_copilot_context_delivery_unreadable_config_requires_repair(tmp_path, context_delivery_install, content):
    from specify_cli.events import context_delivery_error

    copilot = context_delivery_install
    path = tmp_path / copilot.events_config_file
    path.write_text(content, encoding="utf-8")
    error = context_delivery_error(copilot, tmp_path)
    assert "native events config '.github/hooks/speckit.json' could not be read" in error
    assert "Fix '.github/hooks/speckit.json' or move it aside, then run 'specify integration upgrade copilot'." in error
    assert copilot.installed_event_handlers(tmp_path) is None
    assert path.read_text(encoding="utf-8") == content


@pytest.mark.parametrize("version", [0, 2, -1, "1", None, True, False, [], {}])
def test_copilot_context_delivery_invalid_version_requires_repair(
    tmp_path, context_delivery_install, version
):
    from specify_cli.events import context_delivery_error

    copilot = context_delivery_install
    path = tmp_path / copilot.events_config_file
    native = json.loads(path.read_text(encoding="utf-8"))
    native["version"] = version
    content = json.dumps(native)
    path.write_text(content, encoding="utf-8")

    assert copilot.installed_event_handlers(tmp_path) is None
    error = context_delivery_error(copilot, tmp_path)
    assert "native events config '.github/hooks/speckit.json' could not be read" in error
    assert "Fix '.github/hooks/speckit.json' or move it aside" in error
    assert path.read_text(encoding="utf-8") == content


@pytest.mark.parametrize("version", [1, 1.0])
def test_copilot_context_delivery_accepts_version_one(tmp_path, context_delivery_install, version):
    from specify_cli.events import context_delivery_error

    copilot = context_delivery_install
    path = tmp_path / copilot.events_config_file
    native = json.loads(path.read_text(encoding="utf-8"))
    native["version"] = version
    path.write_text(json.dumps(native), encoding="utf-8")
    assert context_delivery_error(copilot, tmp_path) is None


def test_copilot_context_delivery_missing_version_requires_upgrade(tmp_path, context_delivery_install):
    from specify_cli.events import context_delivery_error

    copilot = context_delivery_install
    path = tmp_path / copilot.events_config_file
    native = json.loads(path.read_text(encoding="utf-8"))
    del native["version"]
    path.write_text(json.dumps(native), encoding="utf-8")
    error = context_delivery_error(copilot, tmp_path)
    assert "missing or outdated" in error
    assert "Run 'specify integration upgrade copilot'." in error


def test_copilot_upgrade_with_invalid_hook_version_requires_repair(tmp_path):
    from specify_cli.events import context_delivery_error

    project = _init_project(tmp_path, "copilot", "--events false")
    path = project / ".github/hooks/speckit.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"version": 0, "hooks": {}}\n', encoding="utf-8")

    result = _run_in_project(project, ["integration", "upgrade", "copilot", "--integration-options="])
    assert result.exit_code == 0, result.output
    content = path.read_text(encoding="utf-8")
    assert json.loads(content)["version"] == 0
    assert "sessionStart" in json.loads(content)["hooks"]
    error = context_delivery_error(get_integration("copilot"), project)
    assert "Fix '.github/hooks/speckit.json' or move it aside" in error
    assert path.read_text(encoding="utf-8") == content


def test_copilot_context_delivery_missing_config_only_requires_upgrade(tmp_path, context_delivery_install):
    from specify_cli.events import context_delivery_error

    copilot = context_delivery_install
    (tmp_path / copilot.events_config_file).unlink()
    error = context_delivery_error(copilot, tmp_path)
    assert "missing or outdated" in error
    assert "Run 'specify integration upgrade copilot'." in error
    assert copilot.installed_event_handlers(tmp_path) == {}


@pytest.mark.parametrize(
    "payload",
    [
        '{"hooks": []}',
        '{"hooks": null}',
        '{"hooks": {"sessionStart": {}}}',
        "mixed-sibling",
    ],
    ids=["non-dict-hooks", "null-hooks", "non-list-session-start", "valid-session-start-with-non-list-sibling"],
)
def test_copilot_context_delivery_reader_rejects_invalid_hooks(
    tmp_path, context_delivery_install, payload
):
    from specify_cli.events import context_delivery_error

    copilot = context_delivery_install
    path = tmp_path / copilot.events_config_file
    if payload == "mixed-sibling":
        native = json.loads(path.read_text(encoding="utf-8"))
        native["hooks"]["postToolUse"] = {}
        content = json.dumps(native)
    else:
        content = payload
    path.write_text(content, encoding="utf-8")
    assert copilot.installed_event_handlers(tmp_path) is None
    error = context_delivery_error(copilot, tmp_path)
    assert "native events config '.github/hooks/speckit.json' could not be read" in error
    assert "Fix '.github/hooks/speckit.json' or move it aside, then run 'specify integration upgrade copilot'." in error


def test_copilot_context_delivery_accepts_root_cwd_variants(tmp_path, context_delivery_install):
    from specify_cli.events import (
        ADDITIONAL_CONTEXT_HANDLER,
        InstalledEventHandler,
        context_delivery_error,
    )

    copilot = context_delivery_install
    path = tmp_path / copilot.events_config_file
    for cwd in (".", "./", "./.", str(tmp_path), str(tmp_path.absolute())):
        native = json.loads(path.read_text(encoding="utf-8"))
        native["hooks"]["sessionStart"][0]["cwd"] = cwd
        path.write_text(json.dumps(native), encoding="utf-8")
        assert copilot.installed_event_handlers(tmp_path) == {
            "session_start": [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)]
        }, cwd
        assert context_delivery_error(copilot, tmp_path) is None, cwd


@pytest.mark.parametrize(
    "cwd",
    [
        "docs",
        "../outside",
        "docs/..",
        "cycle",
        "",
        "   ",
        None,
        123,
        ["."],
        False,
    ],
    ids=["subdir", "parent", "traversal", "symlink_cycle", "empty", "whitespace", "null", "int", "list", "bool"],
)
def test_copilot_context_delivery_rejects_non_root_or_invalid_cwd(
    tmp_path, context_delivery_install, cwd
):
    from specify_cli.events import context_delivery_error

    copilot = context_delivery_install
    (tmp_path / "docs").mkdir(exist_ok=True)
    if cwd == "cycle":
        _symlink_or_skip(tmp_path / "cycle", tmp_path / "cycle")
    path = tmp_path / copilot.events_config_file
    native = json.loads(path.read_text(encoding="utf-8"))
    native["hooks"]["sessionStart"][0]["cwd"] = cwd
    path.write_text(json.dumps(native), encoding="utf-8")

    assert copilot.installed_event_handlers(tmp_path) == {}
    error = context_delivery_error(copilot, tmp_path)
    assert "missing or outdated" in error
    assert "specify integration upgrade copilot" in error


@pytest.mark.parametrize(
    ("target_os", "env_value", "accepted"),
    [
        ("posix", {"SPECKIT_ADDITIONAL_CONTEXT": "stale"}, False),
        ("nt", {"SPECKIT_ADDITIONAL_CONTEXT": "stale"}, False),
        ("nt", {"speckit_additional_context": "stale"}, False),
        ("posix", [], False),
        ("posix", None, False),
        ("posix", "bad", False),
        ("posix", {"OTHER_VAR": "ok"}, True),
        ("nt", {"OTHER_VAR": "ok"}, True),
        ("posix", {"speckit_additional_context": "ok"}, True),
    ],
    ids=[
        "posix-exact-override",
        "nt-exact-override",
        "nt-case-insensitive-override",
        "list-env",
        "null-env",
        "string-env",
        "posix-unrelated",
        "nt-unrelated",
        "posix-lowercase-distinct",
    ],
)
def test_copilot_context_delivery_env_handling(
    tmp_path, context_delivery_install, monkeypatch, target_os, env_value, accepted
):
    from types import SimpleNamespace

    from specify_cli.events import (
        ADDITIONAL_CONTEXT_HANDLER,
        InstalledEventHandler,
        context_delivery_error,
    )

    copilot = context_delivery_install
    path = tmp_path / copilot.events_config_file
    native = json.loads(path.read_text(encoding="utf-8"))
    native["hooks"]["sessionStart"][0]["env"] = env_value
    path.write_text(json.dumps(native), encoding="utf-8")

    with monkeypatch.context() as patcher:
        patcher.setattr("specify_cli.events.os", SimpleNamespace(name=target_os))
        if accepted:
            assert copilot.installed_event_handlers(tmp_path) == {
                "session_start": [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)]
            }
            assert context_delivery_error(copilot, tmp_path) is None
        else:
            assert copilot.installed_event_handlers(tmp_path) == {}
            error = context_delivery_error(copilot, tmp_path)
            assert "missing or outdated" in error
            assert "specify integration upgrade copilot" in error
