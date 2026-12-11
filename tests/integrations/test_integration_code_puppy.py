"""Tests for CodePuppyIntegration: skills by default, commands for Code Puppy before 1.0."""

import json
import re

import pytest
import typer
import yaml
from typer.testing import CliRunner

from specify_cli import app
from specify_cli.integrations import get_integration
from specify_cli.integrations.manifest import IntegrationManifest

KEY = "code-puppy"
CORE_COMMANDS = {
    "analyze", "checklist", "clarify", "constitution", "converge",
    "implement", "plan", "specify", "tasks",
}
# Code Puppy 1.0 skips a SKILL.md whose name differs from its directory or is
# not lowercase letters and digits joined by single hyphens.
_SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_ARGUMENT_NOTE = "appended at the end of this prompt"


def _init(tmp_path, integration_options=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    project = tmp_path / "project"
    args = ["init", str(project), "--integration", KEY, "--ignore-agent-tools", "--script", "sh"]
    if integration_options:
        args.append(f"--integration-options={integration_options}")
    result = CliRunner().invoke(app, args, catch_exceptions=False)
    assert result.exit_code == 0, result.output
    return project, result.output


def _run(project, monkeypatch, *args):
    monkeypatch.chdir(project)
    return CliRunner().invoke(app, list(args), catch_exceptions=False)


def _init_options(project):
    return json.loads((project / ".specify" / "init-options.json").read_text(encoding="utf-8"))


class TestSkillsLayout:
    def test_init_installs_skills_code_puppy_can_load(self, tmp_path):
        project, output = _init(tmp_path)

        skills = sorted((project / ".agents" / "skills").glob("speckit-*/SKILL.md"))
        assert {path.parent.name.removeprefix("speckit-") for path in skills} == CORE_COMMANDS
        for skill in skills:
            name = yaml.safe_load(skill.read_text(encoding="utf-8").split("---", 2)[1])["name"]
            assert name == skill.parent.name
            assert len(name) <= 64 and _SKILL_NAME.fullmatch(name), name
        assert "$ARGUMENTS" in (project / ".agents/skills/speckit-specify/SKILL.md").read_text(
            encoding="utf-8"
        )
        assert not (project / ".agents" / "commands").exists()
        assert _init_options(project)["ai_skills"] is True
        assert "Start Code Puppy in this project directory" in output
        assert "/speckit-constitution" in output
        assert "/speckit.constitution" not in output

    def test_extension_registers_skills(self, tmp_path, monkeypatch):
        project, _ = _init(tmp_path)

        result = _run(project, monkeypatch, "extension", "add", "git")

        assert result.exit_code == 0, result.output
        assert (project / ".agents/skills/speckit-git-commit/SKILL.md").is_file()
        assert not (project / ".agents" / "commands").exists()


class TestCommandsLayout:
    def test_init_installs_commands_with_argument_note(self, tmp_path):
        project, output = _init(tmp_path, "--commands")

        commands = sorted((project / ".agents" / "commands").glob("speckit.*.md"))
        assert {path.name[len("speckit."):-len(".md")] for path in commands} == CORE_COMMANDS
        for command in commands:
            assert "$ARGUMENTS" not in command.read_text(encoding="utf-8"), command.name
        specify = (project / ".agents/commands/speckit.specify.md").read_text(encoding="utf-8")
        assert _ARGUMENT_NOTE in specify
        assert "/speckit.plan" in specify
        assert "/speckit-plan" not in specify
        assert not (project / ".agents" / "skills").exists()
        assert "ai_skills" not in _init_options(project)
        assert "/speckit.constitution" in output
        assert "/speckit-constitution" not in output

    def test_extension_registers_commands(self, tmp_path, monkeypatch):
        project, _ = _init(tmp_path, "--commands")

        result = _run(project, monkeypatch, "extension", "add", "git")

        assert result.exit_code == 0, result.output
        commit = project / ".agents/commands/speckit.git.commit.md"
        assert commit.is_file()
        assert "$ARGUMENTS" not in commit.read_text(encoding="utf-8")
        assert not (project / ".agents" / "skills").exists()

    def test_upgrade_keeps_commands_until_skills_requested(self, tmp_path, monkeypatch):
        project, _ = _init(tmp_path, "--commands")
        commands_dir = project / ".agents" / "commands"

        kept = _run(project, monkeypatch, "integration", "upgrade", KEY)

        assert kept.exit_code == 0, kept.output
        assert (commands_dir / "speckit.plan.md").is_file()
        assert not (project / ".agents" / "skills").exists()

        migrated = _run(
            project, monkeypatch, "integration", "upgrade", KEY, "--integration-options=--skills"
        )

        assert migrated.exit_code == 0, migrated.output
        assert (project / ".agents/skills/speckit-plan/SKILL.md").is_file()
        assert not list(commands_dir.glob("speckit.*.md"))
        assert _init_options(project)["ai_skills"] is True


class TestModeResolution:
    def test_flags_select_the_layout(self):
        integration = get_integration(KEY)

        assert integration.is_skills_mode() is True
        assert integration.is_skills_mode({"skills": True}) is True
        assert integration.is_skills_mode({"commands": True}) is False

    def test_skills_and_commands_are_mutually_exclusive(self):
        with pytest.raises(typer.Exit):
            get_integration(KEY).is_skills_mode({"skills": True, "commands": True})

    def test_recorded_commands_layout_is_kept_without_flags(self, tmp_path):
        integration = get_integration(KEY)
        manifest = IntegrationManifest(KEY, tmp_path)
        integration.setup(tmp_path, manifest, {"commands": True})
        manifest.save()

        assert integration.is_skills_mode(None, tmp_path) is False
        assert integration.effective_invoke_separator(None, tmp_path) == "."

    @pytest.mark.parametrize(
        "foreign_file", [".agents/commands/speckit.plan.md", ".agents/skills/speckit-plan/SKILL.md"]
    )
    def test_other_agents_files_do_not_select_a_layout(self, tmp_path, foreign_file):
        """Amp writes .agents/commands and Codex .agents/skills; only Code Puppy's manifest counts."""
        path = tmp_path / foreign_file
        path.parent.mkdir(parents=True)
        path.write_text("---\ndescription: other agent\n---\n", encoding="utf-8")

        assert get_integration(KEY).is_skills_mode(None, tmp_path) is True


class TestDispatch:
    def test_exec_args_match_released_code_puppy_clis(self, monkeypatch):
        monkeypatch.delenv("SPECKIT_INTEGRATION_CODE_PUPPY_EXECUTABLE", raising=False)
        monkeypatch.delenv("SPECKIT_INTEGRATION_CODE_PUPPY_EXTRA_ARGS", raising=False)
        integration = get_integration(KEY)

        assert integration.build_exec_args("do it") == ["code-puppy", "-p", "do it"]
        assert integration.build_exec_args("do it", model="openai:gpt-6.2-sol") == [
            "code-puppy", "-p", "do it", "--model", "openai:gpt-6.2-sol",
        ]

    def test_invocation_follows_the_project_layout(self, tmp_path):
        skills_project, _ = _init(tmp_path / "skills")
        commands_project, _ = _init(tmp_path / "commands", "--commands")
        integration = get_integration(KEY)

        assert integration.build_command_invocation(
            "speckit.git.commit", "now", project_root=skills_project
        ) == "/speckit-git-commit now"
        assert integration.build_command_invocation(
            "speckit.git.commit", "now", project_root=commands_project
        ) == "/speckit.git.commit now"


def test_install_beside_codex_requires_force(tmp_path, monkeypatch):
    """Code Puppy and Codex share .agents/skills, so co-install stays opt-in."""
    project = tmp_path / "project"
    result = CliRunner().invoke(app, [
        "init", str(project), "--integration", "codex", "--ignore-agent-tools", "--script", "sh",
    ], catch_exceptions=False)
    assert result.exit_code == 0, result.output

    result = _run(project, monkeypatch, "integration", "install", KEY)

    assert result.exit_code == 1, result.output
    assert "multi-install safe" in result.output
    assert not (project / ".specify/integrations/code-puppy.manifest.json").exists()
