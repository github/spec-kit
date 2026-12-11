"""Tests for ForgeIntegration."""

import pytest

from specify_cli.integrations import get_integration
from specify_cli.integrations.manifest import IntegrationManifest
from specify_cli.integrations.forge import format_forge_command_name


class TestForgeCommandNameFormatter:
    """Test the centralized Forge command name formatter."""

    def test_simple_name_without_prefix(self):
        """Test formatting a simple name without 'speckit.' prefix."""
        assert format_forge_command_name("plan") == "speckit-plan"
        assert format_forge_command_name("tasks") == "speckit-tasks"
        assert format_forge_command_name("specify") == "speckit-specify"

    def test_name_with_speckit_prefix(self):
        """Test formatting a name that already has 'speckit.' prefix."""
        assert format_forge_command_name("speckit.plan") == "speckit-plan"
        assert format_forge_command_name("speckit.tasks") == "speckit-tasks"

    def test_extension_command_name(self):
        """Test formatting extension command names with dots."""
        assert format_forge_command_name("speckit.my-extension.example") == "speckit-my-extension-example"
        assert format_forge_command_name("my-extension.example") == "speckit-my-extension-example"

    def test_complex_nested_name(self):
        """Test formatting deeply nested command names."""
        assert format_forge_command_name("speckit.jira.sync-status") == "speckit-jira-sync-status"
        assert format_forge_command_name("speckit.foo.bar.baz") == "speckit-foo-bar-baz"

    def test_name_with_hyphens_preserved(self):
        """Test that existing hyphens are preserved."""
        assert format_forge_command_name("my-extension") == "speckit-my-extension"
        assert format_forge_command_name("speckit.my-ext.test-cmd") == "speckit-my-ext-test-cmd"

    def test_alias_formatting(self):
        """Test formatting alias names."""
        assert format_forge_command_name("speckit.my-extension.example-short") == "speckit-my-extension-example-short"

    def test_idempotent_already_hyphenated(self):
        """Test that already-hyphenated names are returned unchanged (idempotent)."""
        assert format_forge_command_name("speckit-plan") == "speckit-plan"
        assert format_forge_command_name("speckit-my-extension-example") == "speckit-my-extension-example"
        assert format_forge_command_name("speckit-jira-sync-status") == "speckit-jira-sync-status"


class TestForgeIntegration:
    def test_forge_key_and_config(self):
        forge = get_integration("forge")
        assert forge is not None
        assert forge.key == "forge"
        assert forge.config["folder"] == ".forge/"
        assert forge.config["commands_subdir"] == "commands"
        assert forge.config["requires_cli"] is True
        assert forge.registrar_config["args"] == "{{parameters}}"
        assert forge.registrar_config["extension"] == ".md"

    def test_command_filename_md(self):
        forge = get_integration("forge")
        assert forge.command_filename("plan") == "speckit-plan.md"

    def test_setup_creates_md_files(self, tmp_path):
        from specify_cli.integrations.forge import ForgeIntegration
        forge = ForgeIntegration()
        m = IntegrationManifest("forge", tmp_path)
        created = forge.setup(tmp_path, m)
        assert len(created) > 0
        # Separate command files from scripts
        command_files = [f for f in created if f.parent == tmp_path / ".forge" / "commands"]
        assert len(command_files) > 0
        for f in command_files:
            assert f.name.endswith(".md")

    def test_setup_does_not_write_context_section(self, tmp_path):
        from specify_cli.integrations.forge import ForgeIntegration
        forge = ForgeIntegration()
        m = IntegrationManifest("forge", tmp_path)
        forge.setup(tmp_path, m)
        for path in tmp_path.rglob("*"):
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="ignore")
                assert "<!-- SPECKIT START -->" not in text

    def test_all_created_files_tracked_in_manifest(self, tmp_path):
        from specify_cli.integrations.forge import ForgeIntegration
        forge = ForgeIntegration()
        m = IntegrationManifest("forge", tmp_path)
        created = forge.setup(tmp_path, m)
        for f in created:
            rel = f.resolve().relative_to(tmp_path.resolve()).as_posix()
            assert rel in m.files, f"Created file {rel} not tracked in manifest"

    def test_install_uninstall_roundtrip(self, tmp_path):
        from specify_cli.integrations.forge import ForgeIntegration
        forge = ForgeIntegration()
        m = IntegrationManifest("forge", tmp_path)
        created = forge.install(tmp_path, m)
        assert len(created) > 0
        m.save()
        for f in created:
            assert f.exists()
        removed, skipped = forge.uninstall(tmp_path, m)
        assert len(removed) == len(created)
        assert skipped == []

    def test_modified_file_survives_uninstall(self, tmp_path):
        from specify_cli.integrations.forge import ForgeIntegration
        forge = ForgeIntegration()
        m = IntegrationManifest("forge", tmp_path)
        created = forge.install(tmp_path, m)
        m.save()
        # Modify a command file (not a script)
        command_files = [f for f in created if f.parent == tmp_path / ".forge" / "commands"]
        modified_file = command_files[0]
        modified_file.write_text("user modified this", encoding="utf-8")
        removed, skipped = forge.uninstall(tmp_path, m)
        assert modified_file.exists()
        assert modified_file in skipped

    def test_directory_structure(self, tmp_path):
        from specify_cli.integrations.forge import ForgeIntegration
        forge = ForgeIntegration()
        m = IntegrationManifest("forge", tmp_path)
        forge.setup(tmp_path, m)
        commands_dir = tmp_path / ".forge" / "commands"
        assert commands_dir.is_dir()

        # Derive expected command names from the Forge command templates so the test
        # stays in sync if templates are added/removed.
        templates = forge.list_command_templates()
        expected_commands = {t.stem for t in templates}
        assert len(expected_commands) > 0, "No command templates found"

        # Check generated files match templates
        command_files = sorted(commands_dir.glob("speckit-*.md"))
        assert len(command_files) == len(expected_commands)
        actual_commands = {f.name.removeprefix("speckit-").removesuffix(".md") for f in command_files}
        assert actual_commands == expected_commands

    def test_templates_are_processed(self, tmp_path):
        import re
        from specify_cli.integrations.forge import ForgeIntegration
        forge = ForgeIntegration()
        m = IntegrationManifest("forge", tmp_path)
        forge.setup(tmp_path, m)
        commands_dir = tmp_path / ".forge" / "commands"
        for cmd_file in commands_dir.glob("speckit-*.md"):
            content = cmd_file.read_text(encoding="utf-8")
            # Check standard replacements
            assert "{SCRIPT}" not in content, f"{cmd_file.name} has unprocessed {{SCRIPT}}"
            assert "__AGENT__" not in content, f"{cmd_file.name} has unprocessed __AGENT__"
            assert "{ARGS}" not in content, f"{cmd_file.name} has unprocessed {{ARGS}}"
            assert "__SPECKIT_COMMAND_" not in content, f"{cmd_file.name} has unprocessed __SPECKIT_COMMAND_*__"
            # Check Forge-specific: $ARGUMENTS should be replaced with {{parameters}}
            assert "$ARGUMENTS" not in content, f"{cmd_file.name} has unprocessed $ARGUMENTS"
            # Frontmatter sections should be stripped
            assert "\nscripts:\n" not in content
            # Check Forge-specific: command references use hyphen notation, not dot notation
            assert not re.search(r"/speckit\.[a-z]", content), (
                f"{cmd_file.name} contains dot-notation command reference (/speckit.<cmd>); "
                "Forge requires hyphen notation (/speckit-<cmd>) for ZSH compatibility"
            )

    def test_plan_command_has_no_context_placeholder(self, tmp_path):
        """The core plan command must not carry a context-file placeholder —
        agent context files are owned by the opt-in agent-context extension."""
        from specify_cli.integrations.forge import ForgeIntegration
        forge = ForgeIntegration()
        m = IntegrationManifest("forge", tmp_path)
        forge.setup(tmp_path, m)
        plan_file = tmp_path / ".forge" / "commands" / "speckit-plan.md"
        assert plan_file.exists()
        content = plan_file.read_text(encoding="utf-8")
        assert "__CONTEXT_FILE__" not in content

    def test_forge_specific_transformations(self, tmp_path):
        """Test Forge-specific processing: name injection and handoffs stripping."""
        from specify_cli.integrations.forge import ForgeIntegration
        from specify_cli.agents import CommandRegistrar
        forge = ForgeIntegration()
        m = IntegrationManifest("forge", tmp_path)
        forge.setup(tmp_path, m)
        commands_dir = tmp_path / ".forge" / "commands"

        registrar = CommandRegistrar()
        for cmd_file in commands_dir.glob("speckit-*.md"):
            content = cmd_file.read_text(encoding="utf-8")
            frontmatter, _ = registrar.parse_frontmatter(content)

            # Check that name field is injected in frontmatter
            assert "name" in frontmatter, f"{cmd_file.name} missing injected 'name' field in frontmatter"

            # Check that handoffs frontmatter key is stripped
            assert "handoffs" not in frontmatter, f"{cmd_file.name} has unstripped 'handoffs' key in frontmatter"

    def test_uses_parameters_placeholder(self, tmp_path):
        """Verify Forge replaces $ARGUMENTS with {{parameters}} in generated files."""
        from specify_cli.integrations.forge import ForgeIntegration
        forge = ForgeIntegration()

        # The registrar_config should specify {{parameters}}
        assert forge.registrar_config["args"] == "{{parameters}}"

        # Generate files and verify $ARGUMENTS is replaced with {{parameters}}
        from specify_cli.integrations.manifest import IntegrationManifest
        m = IntegrationManifest("forge", tmp_path)
        forge.setup(tmp_path, m)
        commands_dir = tmp_path / ".forge" / "commands"

        # Check all generated command files
        for cmd_file in commands_dir.glob("speckit-*.md"):
            content = cmd_file.read_text(encoding="utf-8")
            # $ARGUMENTS should be replaced with {{parameters}}
            assert "$ARGUMENTS" not in content, (
                f"{cmd_file.name} still contains $ARGUMENTS - it should be replaced with {{{{parameters}}}}"
            )
            # At least some files should have {{parameters}} (those with user input sections)
            # We'll check the checklist file specifically as it has a User Input section

        # Verify checklist specifically has {{parameters}} in the User Input section
        checklist = commands_dir / "speckit-checklist.md"
        if checklist.exists():
            content = checklist.read_text(encoding="utf-8")
            assert "{{parameters}}" in content, (
                "checklist should contain {{parameters}} in User Input section"
            )

    def test_command_refs_use_hyphen_notation(self, tmp_path):
        """Verify all generated Forge command files use /speckit-foo, not /speckit.foo."""
        import re
        from specify_cli.integrations.forge import ForgeIntegration
        forge = ForgeIntegration()
        m = IntegrationManifest("forge", tmp_path)
        forge.setup(tmp_path, m)
        commands_dir = tmp_path / ".forge" / "commands"

        files_with_refs = []
        files_with_dot_refs = []
        for cmd_file in commands_dir.glob("speckit-*.md"):
            content = cmd_file.read_text(encoding="utf-8")
            if re.search(r"/speckit-[a-z]", content):
                files_with_refs.append(cmd_file.name)
            if re.search(r"/speckit\.[a-z]", content):
                files_with_dot_refs.append(cmd_file.name)

        assert files_with_dot_refs == [], (
            f"Files contain dot-notation command references: {files_with_dot_refs}. "
            "Forge requires hyphen notation (/speckit-<cmd>) for ZSH compatibility."
        )
        assert len(files_with_refs) > 0, (
            "Expected at least one generated Forge command to contain /speckit-<cmd> reference, "
            "but none were found. Check that __SPECKIT_COMMAND_*__ tokens are being resolved."
        )

    def test_name_field_uses_hyphenated_format(self, tmp_path):
        """Verify that injected name fields use hyphenated format (speckit-plan, not speckit.plan)."""
        from specify_cli.integrations.forge import ForgeIntegration
        from specify_cli.agents import CommandRegistrar
        forge = ForgeIntegration()
        m = IntegrationManifest("forge", tmp_path)
        forge.setup(tmp_path, m)
        commands_dir = tmp_path / ".forge" / "commands"

        # Check that name fields use hyphenated format
        registrar = CommandRegistrar()
        for cmd_file in commands_dir.glob("speckit-*.md"):
            content = cmd_file.read_text(encoding="utf-8")
            # Extract the name field from frontmatter using the parser
            frontmatter, _ = registrar.parse_frontmatter(content)
            assert "name" in frontmatter, (
                f"{cmd_file.name} missing injected 'name' field in frontmatter"
            )
            name_value = frontmatter["name"]
            # Name should use hyphens, not dots
            assert "." not in name_value, (
                f"{cmd_file.name} has name field with dots: {name_value} "
                f"(should use hyphens for Forge/ZSH compatibility)"
            )
            assert name_value.startswith("speckit-"), (
                f"{cmd_file.name} name field should start with 'speckit-': {name_value}"
            )

    def test_build_exec_args_uses_prompt_flag(self):
        """Forge dispatches through ``-p``, with no extra flags appended.

        Forge accepts ``-p/--prompt``, but the inherited ``--model`` and
        ``--output-format`` do not exist in its CLI; sending them aborts the
        run at argument parsing with ``unexpected argument`` (#4666).
        """
        integration = get_integration("forge")

        args = integration.build_exec_args(
            "/speckit-specify build a login page",
            model="gpt-4o",
            output_json=True,
        )

        assert args == [
            "forge",
            "-p",
            "/speckit-specify build a login page",
        ]

    def test_build_exec_args_omits_output_format(self):
        """Forge has no ``--output-format``; requesting JSON must not add one."""
        integration = get_integration("forge")

        args = integration.build_exec_args("/speckit-plan add OAuth", output_json=True)

        assert args == ["forge", "-p", "/speckit-plan add OAuth"]
        assert "--output-format" not in args
        assert "json" not in args

    def test_build_exec_args_omits_model_flag(self):
        """Forge exposes no model-selection flag, so ``model`` is not forwarded.

        Model choice is a persisted setting (``forge config set model``).
        ``--agent`` takes an agent ID, not a model identifier, so remapping the
        caller's model onto it would select the wrong thing.
        """
        integration = get_integration("forge")

        args = integration.build_exec_args(
            "explain this repository",
            model="gpt-4o",
            output_json=False,
        )

        assert args == ["forge", "-p", "explain this repository"]
        assert "--model" not in args
        assert "gpt-4o" not in args

    def test_build_exec_args_applies_extra_args_before_prompt(self, monkeypatch):
        """Operator-injected flags precede ``-p`` so they stay global.

        Forge parses its global flags ahead of ``-p`` (``forge --verbose -p x``
        is accepted), matching the opencode / goose / codex ordering.
        """
        monkeypatch.setenv("SPECKIT_INTEGRATION_FORGE_EXTRA_ARGS", "--verbose")
        integration = get_integration("forge")

        args = integration.build_exec_args("check the build", output_json=True)

        assert args == [
            "forge",
            "--verbose",
            "-p",
            "check the build",
        ]


class TestForgeExecArgs:
    """Forge only accepts `-p/--prompt`; `--model` and `--output-format` do
    not exist in the Forge CLI and abort dispatch with exit code 2 (#4666)."""

    def test_build_exec_args_uses_prompt_flag_only(self):
        forge = get_integration("forge")

        args = forge.build_exec_args("/speckit-plan add OAuth", output_json=False)

        assert args == ["forge", "-p", "/speckit-plan add OAuth"]

    def test_build_exec_args_omits_output_format_flag(self):
        """`--output-format` is not a Forge flag; requesting JSON output must
        not append it."""
        forge = get_integration("forge")

        args = forge.build_exec_args("hello", output_json=True)

        assert args == ["forge", "-p", "hello"]
        assert "--output-format" not in args

    def test_build_exec_args_omits_model_flag(self):
        """Forge has no model-selection flag; `model` is set out of band via
        `forge config set model`, so it must not be forwarded onto `--model`
        or `--agent` (the latter selects an agent ID, not a model)."""
        forge = get_integration("forge")

        args = forge.build_exec_args("hello", model="gpt-4o", output_json=True)

        assert args == ["forge", "-p", "hello"]
        assert "--model" not in args
        assert "--agent" not in args
        assert "gpt-4o" not in args

    def test_build_exec_args_applies_extra_args_before_prompt(self, monkeypatch):
        """Forge's global flags parse before -p, so operator-injected extra
        args go first (matches opencode / goose / codex / cursor-agent)."""
        monkeypatch.setenv("SPECKIT_INTEGRATION_FORGE_EXTRA_ARGS", "--verbose")
        forge = get_integration("forge")

        args = forge.build_exec_args("check the build", output_json=False)

        assert args == ["forge", "--verbose", "-p", "check the build"]


class TestForgeCommandRegistrar:
    """Test CommandRegistrar's Forge-specific name formatting."""

    def test_registrar_formats_extension_command_names_for_forge(self, tmp_path):
        """Verify CommandRegistrar converts dot notation to hyphens for Forge."""
        from specify_cli.agents import CommandRegistrar

        # Create a mock extension command file
        ext_dir = tmp_path / "extension"
        ext_dir.mkdir()
        cmd_dir = ext_dir / "commands"
        cmd_dir.mkdir()

        # Create a test command with dot notation name
        cmd_file = cmd_dir / "example.md"
        cmd_file.write_text(
            "---\n"
            "description: Test extension command\n"
            "---\n\n"
            "Test content with $ARGUMENTS\n",
            encoding="utf-8"
        )

        # Register with Forge
        registrar = CommandRegistrar()
        commands = [
            {
                "name": "speckit.my-extension.example",
                "file": "commands/example.md"
            }
        ]

        registered = registrar.register_commands(
            "forge",
            commands,
            "test-extension",
            ext_dir,
            tmp_path
        )

        # Verify registration succeeded
        assert "speckit.my-extension.example" in registered

        # Check the generated file has hyphenated name in frontmatter
        forge_cmd = tmp_path / ".forge" / "commands" / "speckit-my-extension-example.md"
        assert forge_cmd.exists()

        content = forge_cmd.read_text(encoding="utf-8")
        # Parse frontmatter to validate name field precisely
        frontmatter, _ = registrar.parse_frontmatter(content)
        assert "name" in frontmatter, "name field should be injected in frontmatter"
        # Name field should use hyphens, not dots
        assert frontmatter["name"] == "speckit-my-extension-example"

    def test_registrar_formats_alias_names_for_forge(self, tmp_path):
        """Verify CommandRegistrar converts alias names to hyphens for Forge."""
        from specify_cli.agents import CommandRegistrar

        # Create a mock extension command file
        ext_dir = tmp_path / "extension"
        ext_dir.mkdir()
        cmd_dir = ext_dir / "commands"
        cmd_dir.mkdir()

        cmd_file = cmd_dir / "example.md"
        cmd_file.write_text(
            "---\n"
            "description: Test command with alias\n"
            "---\n\n"
            "Test content\n",
            encoding="utf-8"
        )

        # Register with Forge including an alias
        registrar = CommandRegistrar()
        commands = [
            {
                "name": "speckit.my-extension.example",
                "file": "commands/example.md",
                "aliases": ["speckit.my-extension.ex"]
            }
        ]

        registrar.register_commands(
            "forge",
            commands,
            "test-extension",
            ext_dir,
            tmp_path
        )

        # Check the alias file has hyphenated name in frontmatter
        alias_file = tmp_path / ".forge" / "commands" / "speckit-my-extension-ex.md"
        assert alias_file.exists()

        content = alias_file.read_text(encoding="utf-8")
        # Parse frontmatter to validate alias name field precisely
        frontmatter, _ = registrar.parse_frontmatter(content)
        assert "name" in frontmatter, "name field should be injected in alias frontmatter"
        # Alias name field should also use hyphens
        assert frontmatter["name"] == "speckit-my-extension-ex"

    def test_registrar_does_not_affect_other_agents(self, tmp_path):
        """Verify format_name callback is Forge-specific and doesn't affect other agents."""
        from specify_cli.agents import CommandRegistrar

        # Create a mock extension command file
        ext_dir = tmp_path / "extension"
        ext_dir.mkdir()
        cmd_dir = ext_dir / "commands"
        cmd_dir.mkdir()

        cmd_file = cmd_dir / "example.md"
        cmd_file.write_text(
            "---\n"
            "description: Test command\n"
            "---\n\n"
            "Test content with $ARGUMENTS\n",
            encoding="utf-8"
        )

        # Register with Kilo Code (standard markdown agent without inject_name)
        registrar = CommandRegistrar()
        commands = [
            {
                "name": "speckit.my-extension.example",
                "file": "commands/example.md"
            }
        ]

        registrar.register_commands(
            "kilocode",
            commands,
            "test-extension",
            ext_dir,
            tmp_path
        )

        # Kilo Code uses standard markdown format without name injection.
        # The format_name callback should not be invoked for non-Forge agents.
        kilocode_cmd = (
            tmp_path
            / ".kilo"
            / "commands"
            / "speckit.my-extension.example.md"
        )
        assert kilocode_cmd.exists()

        content = kilocode_cmd.read_text(encoding="utf-8")
        # Kilo Code should NOT have a name field injected
        assert "name:" not in content, (
            "Kilo Code should not inject name field - format_name callback should be Forge-only"
        )

    def test_git_extension_command_uses_hyphen_notation(self, tmp_path):
        """Verify the git extension's feature command uses /speckit-specify (not /speckit.specify) for Forge."""
        from pathlib import Path
        from specify_cli.agents import CommandRegistrar

        # Locate the real git extension command source file
        repo_root = Path(__file__).resolve().parent.parent.parent
        ext_dir = repo_root / "extensions" / "git"
        cmd_source = ext_dir / "commands" / "speckit.git.feature.md"
        assert cmd_source.exists(), (
            f"Git extension command source not found at {cmd_source}. "
            "Ensure extensions/git/commands/speckit.git.feature.md exists."
        )

        registrar = CommandRegistrar()
        commands = [
            {
                "name": "speckit.git.feature",
                "file": "commands/speckit.git.feature.md",
            }
        ]

        registered = registrar.register_commands(
            "forge",
            commands,
            "git",
            ext_dir,
            tmp_path,
        )

        assert "speckit.git.feature" in registered

        forge_cmd = tmp_path / ".forge" / "commands" / "speckit-git-feature.md"
        assert forge_cmd.exists(), "Expected Forge command file was not created"

        content = forge_cmd.read_text(encoding="utf-8")
        assert "/speckit-specify" in content, (
            "Expected '/speckit-specify' (hyphen) in generated Forge git.feature command body, "
            "but it was not found. Check that __SPECKIT_COMMAND_SPECIFY__ is resolved correctly."
        )
        assert "/speckit.specify" not in content, (
            "Found '/speckit.specify' (dot notation) in generated Forge git.feature command body. "
            "Forge requires hyphen notation for ZSH compatibility."
        )


class TestForgePresetCommands:
    """Presets and core setup must agree on Forge command filenames."""

    def test_preset_replaces_core_commands_and_removal_restores_them(self, tmp_path):
        from tests.specify_cli.integrations._helpers import _init_project, _run_in_project

        project = _init_project(tmp_path, "forge")
        commands_dir = project / ".forge" / "commands"
        installed = {path.name for path in commands_dir.iterdir()}
        plan = commands_dir / "speckit-plan.md"
        core_body = plan.read_text(encoding="utf-8").split("## User Input", 1)[1].strip()

        result = _run_in_project(project, ["preset", "add", "lean"])
        assert result.exit_code == 0, result.output
        assert {path.name for path in commands_dir.iterdir()} == installed
        assert core_body not in plan.read_text(encoding="utf-8")

        result = _run_in_project(project, ["preset", "remove", "lean"])
        assert result.exit_code == 0, result.output
        assert {path.name for path in commands_dir.iterdir()} == installed
        assert core_body in plan.read_text(encoding="utf-8")


class TestForgeDottedFilenameMigration:
    """Projects set up while core commands were named ``speckit.<command>.md``."""

    @pytest.fixture
    def project(self, tmp_path, monkeypatch):
        return self._legacy(tmp_path / "proj", monkeypatch)

    @classmethod
    def _legacy(cls, project, monkeypatch, script="sh"):
        from specify_cli.integrations.base import MarkdownIntegration
        from specify_cli.integrations.forge import ForgeIntegration

        project.mkdir(exist_ok=True)
        with monkeypatch.context() as patch:
            patch.setattr(
                ForgeIntegration, "command_filename", MarkdownIntegration.command_filename
            )
            cls._run(
                project, "init", "--here", "--force", "--integration", "forge",
                "--script", script, "--ignore-agent-tools",
            )
        assert (project / ".forge/commands/speckit.plan.md").is_file()
        return project

    @staticmethod
    def _run(project, *args, exit_code=0):
        from tests.specify_cli.integrations._helpers import _run_in_project

        result = _run_in_project(project, list(args))
        assert result.exit_code == exit_code, result.output
        return result.output

    @staticmethod
    def _files(project):
        return {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}

    @pytest.mark.parametrize(
        "steps",
        [
            [],
            [("preset", "add", "lean")],
            [("preset", "add", "lean"), ("preset", "remove", "lean")],
            [
                ("preset", "add", "lean"),
                ("integration", "install", "claude", "--script", "sh", "--force"),
                ("integration", "use", "claude"),
            ],
        ],
        ids=["core", "preset", "removed-preset", "not-default"],
    )
    def test_upgrade_replaces_dotted_command_files(self, project, steps):
        """Generated files never need --force, including a preset's."""
        commands_dir = project / ".forge" / "commands"
        dotted = {path.name for path in commands_dir.iterdir()}
        for step in steps:
            self._run(project, *step)

        self._run(project, "integration", "upgrade", "forge", "--script", "sh")

        assert {path.name for path in commands_dir.iterdir()} == {
            name.replace("speckit.", "speckit-", 1) for name in dotted
        }

    @pytest.mark.parametrize("preset", [False, True], ids=["custom", "edited-preset"])
    def test_upgrade_keeps_files_it_did_not_generate(self, project, preset):
        plan = project / ".forge" / "commands" / "speckit-plan.md"
        if preset:
            self._run(project, "preset", "add", "lean")
        with plan.open("ab") as file:
            file.write(b"Team rule\n")
        before = self._files(project)

        output = self._run(
            project, "integration", "upgrade", "forge", "--script", "sh", exit_code=1
        )

        assert ".forge/commands/speckit-plan.md" in output
        assert "speckit-tasks.md" not in output
        assert self._files(project) == before
        self._run(project, "integration", "upgrade", "forge", "--script", "sh", "--force")
        assert b"Team rule" not in plan.read_bytes()

    def test_reinit_stops_until_the_project_is_upgraded(self, project):
        commands_dir = project / ".forge" / "commands"
        reinit = (
            "init", "--here", "--force", "--non-interactive", "--integration", "forge",
            "--script", "sh", "--ignore-agent-tools",
        )
        before = self._files(project)

        output = self._run(project, *reinit, exit_code=1)

        assert "specify integration upgrade forge" in " ".join(output.split())
        assert self._files(project) == before
        self._run(project, "integration", "upgrade", "forge", "--script", "sh")
        self._run(project, *reinit)
        assert not list(commands_dir.glob("speckit.*"))
        self._run(project, "integration", "uninstall", "forge")
        assert not commands_dir.exists() or not list(commands_dir.iterdir())

    def test_upgrade_renders_with_the_project_interpreter(self, tmp_path, monkeypatch):
        """Commands restored after a preset is removed name the project's .venv."""
        python = tmp_path / "proj" / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_bytes(b"")
        project = self._legacy(tmp_path / "proj", monkeypatch, script="py")
        self._run(project, "preset", "add", "lean")
        self._run(project, "preset", "remove", "lean")
        assert b".venv/bin/python" in (project / ".forge/commands/speckit-plan.md").read_bytes()

        self._run(project, "integration", "upgrade", "forge", "--script", "py")

        assert not list((project / ".forge" / "commands").glob("speckit.*"))

    def test_check_writes_nothing_through_linked_presets(self, project, tmp_path):
        """Rendering for the check must not record Forge in a preset's registry entry."""
        self._run(project, "integration", "install", "claude", "--script", "sh", "--force")
        self._run(project, "integration", "use", "claude")
        self._run(project, "preset", "add", "lean")
        (project / ".forge" / "commands" / "speckit-plan.md").write_bytes(b"Team plan\n")
        presets, shared = project / ".specify" / "presets", tmp_path / "shared-presets"
        presets.rename(shared)
        try:
            presets.symlink_to(shared, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks are unavailable")
        before = {path: path.read_bytes() for path in shared.rglob("*") if path.is_file()}

        self._run(project, "integration", "upgrade", "forge", "--script", "sh", exit_code=1)

        assert {path: path.read_bytes() for path in shared.rglob("*") if path.is_file()} == before
