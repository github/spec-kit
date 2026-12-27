"""Tests for AtomcodeIntegration — skills-based integration (AtomCode)."""

import subprocess
from types import SimpleNamespace

import pytest

from specify_cli.integrations import get_integration
from specify_cli.integrations.manifest import IntegrationManifest

from .test_integration_base_skills import SkillsIntegrationTests

_NOTE = "are relative to the project root, not to this skill's directory."


class TestAtomcodeIntegration(SkillsIntegrationTests):
    KEY = "atomcode"
    FOLDER = ".atomcode/"
    COMMANDS_SUBDIR = "skills"
    REGISTRAR_DIR = ".atomcode/skills"


class TestAtomcodeDispatch:
    """Headless ``atomcode`` invocations."""

    def test_prompt_is_attached_to_its_flag(self):
        """``-p`` with a separate value fails when the prompt starts with ``-``."""
        args = get_integration("atomcode").build_exec_args(
            "- review the plan", output_json=False
        )

        assert args == ["atomcode", "--prompt=- review the plan"]

    def test_structured_output_is_jsonl(self):
        """AtomCode accepts ``text`` and ``jsonl``, not ``json``."""
        args = get_integration("atomcode").build_exec_args(
            "/speckit-plan add OAuth", output_json=True
        )

        assert args == [
            "atomcode",
            "--prompt=/speckit-plan add OAuth",
            "--output-format",
            "jsonl",
        ]

    def test_model_follows_extra_args(self, monkeypatch):
        monkeypatch.setenv(
            "SPECKIT_INTEGRATION_ATOMCODE_EXTRA_ARGS", "--provider work --verbose"
        )

        args = get_integration("atomcode").build_exec_args(
            "check the build", model="glm-5", output_json=False
        )

        assert args == [
            "atomcode",
            "--prompt=check the build",
            "--provider",
            "work",
            "--verbose",
            "--model",
            "glm-5",
        ]

    def test_executable_override(self, monkeypatch):
        monkeypatch.setenv(
            "SPECKIT_INTEGRATION_ATOMCODE_EXECUTABLE", "/opt/atomcode/bin/atomcode"
        )

        args = get_integration("atomcode").build_exec_args("hi", output_json=False)

        assert args == ["/opt/atomcode/bin/atomcode", "--prompt=hi"]

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"integration_args": ["--yolo"]},
            {"integration_options": {"safety": "strict"}},
        ],
    )
    def test_per_step_runtime_config_is_rejected(self, kwargs):
        with pytest.raises(ValueError, match="does not support per-step"):
            get_integration("atomcode").build_exec_args("hi", **kwargs)

    @pytest.mark.parametrize(
        ("command", "invocation"),
        [
            ("speckit.specify", "/speckit-specify Add a health check"),
            ("speckit.git.commit", "/speckit-git-commit Add a health check"),
        ],
    )
    def test_dispatch_command_argv(self, monkeypatch, tmp_path, command, invocation):
        calls = []

        def run(args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")

        monkeypatch.setattr(subprocess, "run", run)
        monkeypatch.setattr("shutil.which", lambda _: None)

        result = get_integration("atomcode").dispatch_command(
            command, "Add a health check", project_root=tmp_path, stream=False
        )

        assert result == {"exit_code": 0, "stdout": "ok", "stderr": ""}
        [(args, kwargs)] = calls
        assert args == [
            "atomcode",
            f"--prompt={invocation}",
            "--output-format",
            "jsonl",
        ]
        assert kwargs["cwd"] == str(tmp_path)


class TestAtomcodeProjectPathsNote:
    """Skills say that Spec Kit's paths are not relative to the skill directory."""

    def test_every_installed_skill_starts_with_the_note(self, tmp_path):
        integration = get_integration("atomcode")
        created = integration.setup(tmp_path, IntegrationManifest("atomcode", tmp_path))

        assert created
        for path in created:
            body = path.read_text(encoding="utf-8").split("\n---\n", 1)[1]
            assert body.lstrip("\n").splitlines()[0].endswith(_NOTE), path
            assert body.count(_NOTE) == 1

    def test_note_is_added_once(self):
        integration = get_integration("atomcode")
        once = integration.post_process_skill_content("---\nname: x\n---\n\n# Body\n")

        assert once.startswith("---\nname: x\n---\n\n> Paths in this skill")
        assert once.endswith("\n\n# Body\n")
        assert integration.post_process_skill_content(once) == once

    def test_crlf_line_endings_are_kept(self):
        content = get_integration("atomcode").post_process_skill_content(
            "---\r\nname: x\r\n---\r\n\r\n# Body\r\n"
        )

        assert _NOTE in content
        assert "\n" not in content.replace("\r\n", "")

    def test_frontmatter_without_a_body(self):
        content = get_integration("atomcode").post_process_skill_content(
            "---\nname: x\n---"
        )

        assert content.startswith("---\nname: x\n---\n\n> Paths in this skill")

    @pytest.mark.parametrize("content", ["# No frontmatter\n", "---\nname: x\n", ""])
    def test_content_without_closed_frontmatter_is_unchanged(self, content):
        assert (
            get_integration("atomcode").post_process_skill_content(content) == content
        )


def test_next_steps_show_slash_skill_invocation(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from specify_cli import app

    project = tmp_path / "atomcode-next-steps"
    project.mkdir()
    monkeypatch.chdir(project)
    result = CliRunner().invoke(
        app,
        [
            "init",
            "--here",
            "--integration",
            "atomcode",
            "--ignore-agent-tools",
            "--script",
            "sh",
        ],
        catch_exceptions=False,
    )

    assert result.exit_code == 0
    assert "Start AtomCode" in result.output
    assert "/speckit-constitution" in result.output
    assert "/speckit.constitution" not in result.output
