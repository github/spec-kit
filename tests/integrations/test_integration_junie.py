"""Tests for JunieIntegration."""

import os
import pytest

from specify_cli.integrations import get_integration
from specify_cli.integrations.junie import format_junie_command_name
from .test_integration_base_markdown import MarkdownIntegrationTests

class TestJunieCommandNameFormatter:
    """Test the junie command name formatter."""

    def test_simple_name_without_prefix(self):
        """Test formatting a simple name without 'speckit.' prefix."""
        assert format_junie_command_name("plan") == "speckit-plan"
        assert format_junie_command_name("tasks") == "speckit-tasks"
        assert format_junie_command_name("specify") == "speckit-specify"

    def test_name_with_speckit_prefix(self):
        """Test formatting a name that already has 'speckit.' prefix."""
        assert format_junie_command_name("speckit.plan") == "speckit-plan"
        assert format_junie_command_name("speckit.tasks") == "speckit-tasks"

    def test_extension_command_name(self):
        """Test formatting extension command names with dots."""
        assert (
            format_junie_command_name("speckit.my-extension.example")
            == "speckit-my-extension-example"
        )
        assert (
            format_junie_command_name("my-extension.example")
            == "speckit-my-extension-example"
        )

    def test_idempotent_already_hyphenated(self):
        """Test that already-hyphenated names are returned unchanged (idempotent)."""
        assert format_junie_command_name("speckit-plan") == "speckit-plan"
        assert (
            format_junie_command_name("speckit-my-extension-example")
            == "speckit-my-extension-example"
        )




class TestJunieIntegration(MarkdownIntegrationTests):
    KEY = "junie"
    FOLDER = ".junie/"
    COMMANDS_SUBDIR = "commands"
    REGISTRAR_DIR = ".junie/commands"

    @pytest.mark.parametrize(
        "cmd_name, expected_filename",
        [
            ("plan", "speckit-plan.md"),
            ("speckit.plan", "speckit-plan.md"),
            ("speckit.git.commit", "speckit-git-commit.md"),
            ("speckit", "speckit-speckit.md"),
            ("speckitfoo", "speckit-speckitfoo.md"),
        ],
    )

    def test_junie_command_filename(self, cmd_name, expected_filename):
        """Verify junie uses hyphenated filenames."""
        junie = get_integration("junie")
        assert junie.command_filename(cmd_name) == expected_filename

    def test_junie_invoke_separator(self):
        """Verify junie uses hyphen as invoke separator."""
        junie = get_integration("junie")
        assert junie.invoke_separator == "-"
        assert junie.registrar_config["invoke_separator"] == "-"

    def test_junie_name_injection_and_formatting(self):
        """Verify junie has inject_name and format_name configured."""
        junie = get_integration("junie")
        assert junie.registrar_config["inject_name"] is True
        assert junie.registrar_config[
                   "format_name"] == format_junie_command_name

    def test_junie_handoff_rewrite(self):
        """Verify junie rewrites agent: speckit.foo to agent: speckit-foo."""
        junie = get_integration("junie")
        content = "---\nagent: speckit.plan\n---\n"
        rewritten = junie._rewrite_handoff_references(content)
        assert rewritten == "---\nagent: speckit-plan\n---\n"

    def test_junie_hook_instruction_injection(self):
        """Verify junie injects the dot-to-hyphen note for hooks."""
        junie = get_integration("junie")
        content = "- For each executable hook, output the following:\n"
        injected = junie._inject_hook_command_note(content)
        assert "replace dots (`.`) with hyphens (`-`)" in injected
        assert "- For each executable hook, output the following:" in injected

    def test_junie_hook_instruction_injection_no_trailing_newline(self):
        """Note must not collapse onto the instruction line when the
        instruction is the final line with no trailing newline.

        The injection regex matches the end-of-line via ``(\\r\\n|\\n|$)``, so
        the captured ``eol`` is empty on a file's last line that lacks a
        trailing newline. Without an ``or "\\n"`` fallback the note text and
        the instruction are emitted on the same line.
        """
        junie = get_integration("junie")
        content = "- For each executable hook, output the following:"  # no trailing \n
        injected = junie._inject_hook_command_note(content)
        assert "replace dots (`.`) with hyphens (`-`)" in injected
        # Instruction stays on its own line rather than being mashed onto the note.
        assert "\n- For each executable hook, output the following:" in injected

    def test_junie_argument_placeholders_adapted(self):
        """$ARGUMENTS / $speckit-... must not become required Junie arguments."""
        junie = get_integration("junie")
        content = (
            "---\ndescription: x\n---\n$ARGUMENTS\n"
            "run as `/skill:speckit-...` or `$speckit-...`).\n"
        )
        out = junie.post_process_command_content(content)
        assert out.startswith("---\nallowPromptArgument: true\n")
        assert "$prompt" in out
        assert "$ARGUMENTS" not in out
        assert "$speckit" not in out

    def test_junie_allow_prompt_argument_false_is_enabled(self):
        junie = get_integration("junie")
        content = "---\nallowPromptArgument: false\n---\n$ARGUMENTS\n"
        out = junie.post_process_command_content(content)
        assert out == "---\nallowPromptArgument: true\n---\n$prompt\n"
        body = "---\ndescription: x\n---\nallowPromptArgument: no\n$ARGUMENTS\n"
        out = junie.post_process_command_content(body)
        assert out.startswith("---\nallowPromptArgument: true\ndescription: x\n---\n")

    def test_junie_setup_leaves_no_stray_dollar_arguments(self, tmp_path):
        """Installed commands only reference Junie's own ``$prompt`` token."""
        import re
        from specify_cli.integrations.manifest import IntegrationManifest

        junie = get_integration("junie")
        m = IntegrationManifest("junie", tmp_path)
        junie.setup(tmp_path, m, script_type="sh")
        files = list((tmp_path / ".junie" / "commands").glob("*.md"))
        assert files
        for f in files:
            text = f.read_text(encoding="utf-8")
            assert set(re.findall(r"\$[A-Za-z_][A-Za-z0-9_-]*", text)) <= {"$prompt"}, f
            assert "allowPromptArgument: true" in text

    def test_junie_hook_note_not_suppressed_by_unrelated_prose(self):
        """Unrelated prose must not suppress the note for a real instruction."""
        junie = get_integration("junie")
        content = (
            "# DB extension command\n\n"
            "When normalizing table names, replace dots with underscores.\n\n"
            "## Pre-Execution Hooks\n"
            "- For each executable hook, output the following:\n"
        )
        injected = junie._inject_hook_command_note(content)
        assert "`/speckit-git-commit`" in injected, injected
        assert "replace dots with underscores" in injected

    def test_junie_hook_note_added_to_every_un_noted_instruction(self):
        """A second, un-noted hook section must still get its own note."""
        junie = get_integration("junie")
        instruction = "- For each executable hook, output the following:\n"
        first = junie._inject_hook_command_note("## Hooks A\n" + instruction)
        content = first + "\n## Hooks B\n" + instruction

        injected = junie._inject_hook_command_note(content)
        assert injected.count("replace dots (`.`) with hyphens (`-`)") == 2, injected
        assert junie._inject_hook_command_note(injected) == injected

    def test_junie_hook_note_sits_directly_above_indented_instruction(self):
        """No blank line may be inserted between the note and the instruction."""
        junie = get_integration("junie")
        content = "## Hooks\n\n  - For each executable hook, output the following:\n"
        injected = junie._inject_hook_command_note(content)
        lines = injected.splitlines()
        instruction_idx = next(
            i for i, line in enumerate(lines) if "For each executable hook" in line
        )
        assert "replace dots" in lines[instruction_idx - 1], injected
        assert lines[instruction_idx].startswith("  - For each")
        assert lines[instruction_idx - 1].startswith("  - When constructing")

    def test_registered_extension_command_keeps_hook_note_with_unrelated_prose(self, tmp_path):
        """Extension command registration must inject the hook note even when prose mentions 'replace dots'."""
        from specify_cli.agents import CommandRegistrar

        ext = tmp_path / "ext"
        (ext / "commands").mkdir(parents=True)
        (ext / "commands" / "check.md").write_text(
            "---\ndescription: Check\n---\n\n"
            "When normalizing table names, replace dots with underscores.\n\n"
            "## Pre-Execution Hooks\n"
            "- For each executable hook, output the following:\n",
            encoding="utf-8",
        )
        project = tmp_path / "project"
        project.mkdir()
        CommandRegistrar().register_commands(
            "junie",
            [{"name": "speckit.db.check", "file": "commands/check.md"}],
            "db",
            ext,
            project,
        )
        out = (project / ".junie" / "commands" / "speckit-db-check.md").read_text(
            encoding="utf-8"
        )
        assert "`/speckit-git-commit`" in out
        assert "replace dots with underscores" in out

    def test_junie_hook_note_bounded_lookback_crlf_and_many_sections(self):
        """Bounded lookback handles CRLF, non-exact suffixes, and many hook sections."""
        junie = get_integration("junie")
        instruction = "- For each executable hook, output the following:"
        crlf_doc = f"## Hooks\r\n  {instruction}\r\n"
        injected_crlf = junie._inject_hook_command_note(crlf_doc)
        assert injected_crlf.count("replace dots (`.`) with hyphens (`-`)") == 1
        assert junie._inject_hook_command_note(injected_crlf) == injected_crlf

        suffix_only_doc = (
            "prefix - When constructing slash commands from hook command names, "
            "replace dots (`.`) with hyphens (`-`). "
            "For example, `speckit.git.commit` \u2192 `/speckit-git-commit`.\n"
            f"{instruction}\n"
        )
        injected_suffix = junie._inject_hook_command_note(suffix_only_doc)
        assert injected_suffix.count("replace dots (`.`) with hyphens (`-`)") == 2

        many_sections = "\n".join(
            f"## Section {idx}\n{instruction}\n" for idx in range(500)
        )
        injected_many = junie._inject_hook_command_note(many_sections)
        assert injected_many.count("replace dots (`.`) with hyphens (`-`)") == 500
        assert junie._inject_hook_command_note(injected_many) == injected_many

    def test_init_next_steps_show_hyphenated_commands(self, tmp_path):
        """Next Steps must list the `/speckit-<name>` commands Junie installs."""
        from typer.testing import CliRunner

        from specify_cli import app

        result = CliRunner().invoke(
            app,
            [
                "init",
                str(tmp_path / "junie-next-steps"),
                "--integration",
                self.KEY,
                "--script",
                "sh",
                "--ignore-agent-tools",
            ],
            catch_exceptions=False,
        )

        assert result.exit_code == 0, result.output
        assert "/speckit-plan" in result.output
        assert "/speckit.plan" not in result.output

    def test_build_exec_args_passes_prompt_as_task(self):
        """Junie's `-p` is `--project <path>`; the prompt goes to `--task`."""
        integration = get_integration(self.KEY)

        args = integration.build_exec_args(
            "/speckit-specify build a login page",
            output_json=False,
        )

        assert args == ["junie", "--task", "/speckit-specify build a login page"]
        assert "-p" not in args

    def test_build_exec_args_requests_json_output(self):
        integration = get_integration(self.KEY)

        args = integration.build_exec_args("/speckit-plan add OAuth", output_json=True)

        assert args == [
            "junie",
            "--task",
            "/speckit-plan add OAuth",
            "--output-format",
            "json",
        ]

    def test_build_exec_args_forwards_model(self):
        integration = get_integration(self.KEY)

        args = integration.build_exec_args(
            "/speckit-specify build a login page",
            model="sonnet",
            output_json=False,
        )

        assert args == [
            "junie",
            "--task",
            "/speckit-specify build a login page",
            "--model",
            "sonnet",
        ]

    def test_build_exec_args_applies_extra_args(self, monkeypatch):
        monkeypatch.setenv("SPECKIT_INTEGRATION_JUNIE_EXTRA_ARGS", "--skip-update-check")
        integration = get_integration(self.KEY)

        args = integration.build_exec_args(
            "check the build", model="sonnet", output_json=True
        )

        assert args == [
            "junie",
            "--task",
            "check the build",
            "--skip-update-check",
            "--model",
            "sonnet",
            "--output-format",
            "json",
        ]

    # -- Overrides for MarkdownIntegrationTests ---------------------------

    def test_setup_creates_files(self, tmp_path):
        from specify_cli.integrations.manifest import IntegrationManifest

        i = get_integration(self.KEY)
        m = IntegrationManifest(self.KEY, tmp_path)
        created = i.setup(tmp_path, m)
        assert len(created) > 0
        cmd_files = [
            f
            for f in created
            if "scripts" not in f.parts
               and f.suffix == ".md"
        ]
        for f in cmd_files:
            assert f.exists()
            assert f.name.startswith("speckit-")
            assert f.name.endswith(".md")

        specify_file = next(
            (f for f in cmd_files if f.name == "speckit-specify.md"), None
        )
        assert specify_file is not None
        specify_contents = specify_file.read_text(encoding="utf-8")
        assert "/speckit-plan" in specify_contents
        assert "/speckit.plan" not in specify_contents

    def test_integration_flag_creates_files(self, tmp_path):
        from typer.testing import CliRunner
        from specify_cli import app

        project = tmp_path / f"int-{self.KEY}"
        project.mkdir()
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            runner = CliRunner()
            result = runner.invoke(
                app,
                [
                    "init",
                    "--here",
                    "--integration",
                    self.KEY,
                    "--script",
                    "sh",
                    "--ignore-agent-tools",
                ],
                catch_exceptions=False,
            )
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0
        i = get_integration(self.KEY)
        cmd_dir = i.commands_dest(project)
        assert cmd_dir.is_dir()
        commands = sorted(cmd_dir.glob("speckit-*"))
        assert len(commands) > 0

    def _expected_files(self, script_variant: str) -> list[str]:
        """Override to expect hyphenated speckit- prefix."""
        i = get_integration(self.KEY)
        cmd_dir = i.registrar_config["dir"]
        files = []

        # Command files
        for stem in (
            self.COMMANDS_SUBDIR_STEMS
            if hasattr(self, "COMMANDS_SUBDIR_STEMS")
            else self.COMMAND_STEMS
        ):
            files.append(f"{cmd_dir}/speckit-{stem.replace('.', '-')}.md")

        # Framework files
        files.append(".specify/integration.json")
        files.append(".specify/init-options.json")
        files.append(f".specify/integrations/{self.KEY}.manifest.json")
        files.append(".specify/integrations/speckit.manifest.json")
        files.append(".specify/.gitignore")

        if script_variant == "sh":
            for name in [
                "check-prerequisites.sh",
                "common.sh",
                "create-new-feature.sh",
                "markdown_sections.py",
                "resolve-template.sh",
                "setup-plan.sh",
                "setup-tasks.sh",
            ]:
                files.append(f".specify/scripts/bash/{name}")
        else:
            for name in [
                "check-prerequisites.ps1",
                "common.ps1",
                "create-new-feature.ps1",
                "markdown_sections.py",
                "resolve-template.ps1",
                "setup-plan.ps1",
                "setup-tasks.ps1",
            ]:
                files.append(f".specify/scripts/powershell/{name}")

        for name in [
            "checklist-template.md",
            "constitution-template.md",
            "plan-template.md",
            "spec-template.md",
            "tasks-template.md",
        ]:
            files.append(f".specify/templates/{name}")

        files.append(".specify/memory/.constitution-template.json")
        files.append(".specify/memory/constitution.md")
        # Bundled workflow
        files.append(".specify/workflows/speckit/workflow.yml")
        files.append(".specify/workflows/workflow-registry.json")

        return sorted(files)
