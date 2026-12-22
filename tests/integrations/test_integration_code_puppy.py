"""Tests for CodePuppyIntegration: skills by default, commands for Code Puppy before 1.0."""

import json
import re
import shutil
import subprocess
from types import SimpleNamespace

import pytest
import typer
import yaml
from typer.testing import CliRunner

from specify_cli import app
from specify_cli._file_policy import ProjectPolicyError
from specify_cli.integrations import get_integration
from specify_cli.integrations.manifest import IntegrationManifest

KEY = "code-puppy"
CORE_COMMANDS = {
    "analyze", "checklist", "clarify", "constitution", "converge",
    "implement", "plan", "specify", "tasks",
}
# Code Puppy 1.0 skips a SKILL.md whose name differs from its directory, is
# not lowercase letters and digits joined by single hyphens, or whose
# description is empty.
_SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_ARGUMENT_NOTE = "appended at the end of this prompt"


def _skill_heading(name, directory):
    """The lines Code Puppy 1.0 puts before a skill body it runs as a command."""
    return (
        f"# Skill: {name}\n\nSkill directory: `{directory}`. "
        "Relative paths in this skill resolve against it.\n\n"
    )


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


def _dispatched_prompt(monkeypatch, project, command, args):
    """Run the real dispatch path and return the ``-p`` prompt it passes."""
    monkeypatch.delenv("SPECKIT_INTEGRATION_CODE_PUPPY_EXECUTABLE", raising=False)
    monkeypatch.delenv("SPECKIT_INTEGRATION_CODE_PUPPY_EXTRA_ARGS", raising=False)
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(shutil, "which", lambda _: None)
    result = get_integration(KEY).dispatch_command(
        command, args, project_root=project, stream=False
    )

    assert result["exit_code"] == 0
    [argv] = calls
    assert argv[:2] == ["code-puppy", "-p"]
    assert len(argv) == 3
    return argv[2]


def _write_skill(project, name, text):
    skill = project / ".agents" / "skills" / name / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(text, encoding="utf-8")
    return skill.parent


def _commands_project(tmp_path):
    """A project whose Code Puppy manifest records the commands layout."""
    project = tmp_path / "project"
    project.mkdir()
    manifest = IntegrationManifest(KEY, project)
    get_integration(KEY).setup(project, manifest, {"commands": True})
    manifest.save()
    return project


def _symlink_or_skip(link, target, *, target_is_directory=False):
    """Create *link* to *target*, or skip where symlinks cannot be created."""
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlinks unavailable: {exc}")


class TestSkillsLayout:
    def test_init_installs_skills_code_puppy_can_load(self, tmp_path):
        project, output = _init(tmp_path)

        skills = sorted((project / ".agents" / "skills").glob("speckit-*/SKILL.md"))
        assert {path.parent.name.removeprefix("speckit-") for path in skills} == CORE_COMMANDS
        for skill in skills:
            frontmatter = yaml.safe_load(skill.read_text(encoding="utf-8").split("---", 2)[1])
            name = frontmatter["name"]
            assert name == skill.parent.name
            assert len(name) <= 64 and _SKILL_NAME.fullmatch(name), name
            assert str(frontmatter.get("description") or "").strip(), name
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

    @pytest.mark.parametrize("linked", ["manifest", "directory"])
    def test_linked_manifest_is_not_followed_by_default(self, tmp_path, linked):
        """Without allow_symlinks, a linked manifest or manifest directory records nothing."""
        project = _commands_project(tmp_path)
        integrations = project / ".specify" / "integrations"
        link = integrations / f"{KEY}.manifest.json" if linked == "manifest" else integrations
        target = project / "moved"
        link.rename(target)
        _symlink_or_skip(link, target, target_is_directory=linked == "directory")

        assert get_integration(KEY).is_skills_mode(None, project) is True

    @pytest.mark.parametrize(
        ("contained", "skills"), [(True, False), (False, True)], ids=["contained", "escaping"]
    )
    def test_allowed_manifest_link_must_stay_in_the_project(self, tmp_path, contained, skills):
        """allow_symlinks follows a manifest link inside the project, never one leaving it."""
        project = _commands_project(tmp_path)
        (project / ".specify" / "init-options.json").write_text(
            '{"allow_symlinks": true}', encoding="utf-8"
        )
        link = project / ".specify" / "integrations" / f"{KEY}.manifest.json"
        target = (project if contained else tmp_path) / "moved.json"
        link.rename(target)
        _symlink_or_skip(link, target)

        assert get_integration(KEY).is_skills_mode(None, project) is skills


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

    def test_skills_dispatch_sends_the_installed_skill(self, tmp_path, monkeypatch):
        """Code Puppy 1.0 does not expand /speckit-<command> in a -p prompt.

        Send the skill the way its chat command renders it instead: heading,
        skill directory, then the body with $ARGUMENTS replaced.
        """
        project, _ = _init(tmp_path)
        skill_dir = project.resolve() / ".agents" / "skills" / "speckit-plan"
        text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
        body = text.split("\n---\n", 1)[1].strip("\n")

        prompt = _dispatched_prompt(monkeypatch, project, "plan", "auth flow")

        assert "$ARGUMENTS" in body
        assert prompt == _skill_heading("speckit-plan", skill_dir) + body.replace(
            "$ARGUMENTS", "auth flow"
        )

    @pytest.mark.parametrize(
        ("body", "rendered"),
        [
            (
                "Use $ARGUMENTS, not $ARGUMENTS[0] or $ARGUMENTSX, in ${SKILL_DIR}.",
                "Use auth flow, not $ARGUMENTS[0] or $ARGUMENTSX, in {directory}.",
            ),
            ("Plan the work.", "Plan the work.\n\nARGUMENTS: auth flow"),
        ],
        ids=["placeholders", "no-placeholder"],
    )
    def test_skills_dispatch_renders_like_code_puppy(
        self, tmp_path, monkeypatch, body, rendered
    ):
        """Mirror Code Puppy 1.0, which appends ARGUMENTS when no $ARGUMENTS is present."""
        skill_dir = _write_skill(
            tmp_path,
            "speckit-my-ext-run",
            f"---\nname: speckit-my-ext-run\ndescription: Run.\n---\n\n{body}\n\n",
        )

        prompt = _dispatched_prompt(monkeypatch, tmp_path, "speckit.my-ext.run", "auth flow")

        directory = skill_dir.resolve()
        assert prompt == _skill_heading("speckit-my-ext-run", directory) + rendered.format(
            directory=directory
        )

    @pytest.mark.parametrize(
        "skill_text",
        [None, "No frontmatter, so Code Puppy would not load it.\n", "---\nname: x\n"],
        ids=["missing", "no-frontmatter", "unclosed-frontmatter"],
    )
    def test_skills_dispatch_falls_back_to_the_command(
        self, tmp_path, monkeypatch, skill_text
    ):
        """Without a readable skill, send the command Code Puppy's chat accepts."""
        if skill_text is not None:
            _write_skill(tmp_path, "speckit-plan", skill_text)

        prompt = _dispatched_prompt(monkeypatch, tmp_path, "plan", "auth flow")

        assert prompt == "/speckit-plan auth flow"

    def test_skills_dispatch_falls_back_from_a_refused_skill_link(self, tmp_path, monkeypatch):
        """A skill the project's symlink policy refuses is unreadable, so send the command."""
        project, _ = _init(tmp_path)
        skill_dir = project / ".agents" / "skills" / "speckit-plan"
        target = project / "moved-skill"
        skill_dir.rename(target)
        _symlink_or_skip(skill_dir, target, target_is_directory=True)

        prompt = _dispatched_prompt(monkeypatch, project, "plan", "auth flow")

        assert prompt == "/speckit-plan auth flow"

    @pytest.mark.parametrize(
        "options", ['{"allow_symlinks": "yes"}', "{"], ids=["invalid-value", "invalid-json"]
    )
    def test_dispatch_reports_invalid_project_configuration(
        self, tmp_path, monkeypatch, options
    ):
        """A configuration error fails dispatch instead of falling back to the command."""
        project, _ = _init(tmp_path)
        (project / ".specify" / "init-options.json").write_text(options, encoding="utf-8")

        with pytest.raises(ProjectPolicyError):
            _dispatched_prompt(monkeypatch, project, "plan", "auth flow")

    def test_commands_dispatch_sends_the_command(self, tmp_path, monkeypatch):
        """Code Puppy before 1.0 runs a /speckit.<command> -p prompt as that command."""
        project, _ = _init(tmp_path, "--commands")

        prompt = _dispatched_prompt(monkeypatch, project, "plan", "auth flow")

        assert prompt == "/speckit.plan auth flow"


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
