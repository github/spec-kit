"""Tests for JunieIntegration."""

import os
import pytest

from specify_cli.integrations import get_integration
from specify_cli.integrations.junie import (
    _hyphenate_frontmatter_refs,
    format_junie_command_name,
    hyphenate_command_refs,
)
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

    def test_junie_body_refs_keep_md_file_names(self):
        """Command references are hyphenated but ``speckit.*.md`` file names keep ``.md``."""
        body = (
            "Edit `.specify/extensions/git/commands/speckit.git.commit.md`, "
            "then run /speckit.git.commit."
        )
        assert hyphenate_command_refs(body) == (
            "Edit `.specify/extensions/git/commands/speckit.git.commit.md`, "
            "then run /speckit-git-commit."
        )

    def test_junie_refs_keep_md_file_names_at_a_windows_drive_root_and_env_paths(self):
        """Drive roots, ``(x86)``, ``[old]`` and ``%VAR%`` paths stay file names; commands hyphenate."""
        body = (
            "Open C:\\speckit.foo.md, C:\\Program Files (x86)\\speckit.git.commit.md, "
            "%TEMP%\\speckit.git.commit.md or ./commands[old]/speckit.git.commit.md, "
            "then run /speckit.foo.md and [/speckit.bar.md]."
        )
        assert hyphenate_command_refs(body) == (
            "Open C:\\speckit.foo.md, C:\\Program Files (x86)\\speckit.git.commit.md, "
            "%TEMP%\\speckit.git.commit.md or ./commands[old]/speckit.git.commit.md, "
            "then run /speckit-foo-md and [/speckit-bar-md]."
        )
        refs = _hyphenate_frontmatter_refs(
            {"file": "C:\\speckit.foo.md", "agent": "speckit.foo.md"}
        )
        assert refs == {"file": "C:\\speckit.foo.md", "agent": "speckit-foo-md"}

    def _register_junie_command(
        self,
        tmp_path,
        source_id,
        body,
        frontmatter="",
        *,
        extension_id=None,
        description="Commit",
    ):
        from specify_cli.agents import CommandRegistrar

        source = tmp_path / "src"
        (source / "commands").mkdir(parents=True)
        (source / "commands" / "commit.md").write_text(
            f"---\ndescription: {description}\n{frontmatter}---\n\n{body}",
            encoding="utf-8",
        )
        project = tmp_path / "project"
        project.mkdir()
        CommandRegistrar().register_commands(
            "junie",
            [{"name": "speckit.git.commit", "file": "commands/commit.md"}],
            source_id,
            source,
            project,
            extension_id=extension_id,
        )
        out = project / ".junie" / "commands" / "speckit-git-commit.md"
        return out.read_text(encoding="utf-8")

    def test_registered_extension_command_keeps_md_file_names(self, tmp_path):
        """Registering an extension command for Junie hyphenates command
        references in the body and frontmatter but keeps ``.md`` file names."""
        text = self._register_junie_command(
            tmp_path,
            "git",
            "Edit `.specify/extensions/git/commands/speckit.git.commit.md`, "
            "then run /speckit.git.status.\n",
            frontmatter="handoff: speckit.git.status\nsource_file: commands/speckit.git.commit.md\n",
        )
        assert "`.specify/extensions/git/commands/speckit.git.commit.md`" in text
        assert "then run /speckit-git-status." in text
        assert "handoff: speckit-git-status" in text
        assert "source_file: commands/speckit.git.commit.md" in text
        assert "speckit-git-commit-md" not in text

    def test_registered_extension_command_keeps_bracketed_and_env_paths(self, tmp_path):
        """Registration keeps ``.md`` file names under ``(x86)``, ``[old]`` and
        ``%TEMP%`` directories in the body and frontmatter."""
        text = self._register_junie_command(
            tmp_path,
            "git",
            "Copy C:\\Program Files (x86)\\speckit.git.commit.md and "
            "./commands[old]/speckit.git.commit.md, then run /speckit.git.status.\n",
            frontmatter="source_file: '%TEMP%\\speckit.git.commit.md'\n",
        )
        assert "C:\\Program Files (x86)\\speckit.git.commit.md" in text
        assert "./commands[old]/speckit.git.commit.md" in text
        assert "%TEMP%\\speckit.git.commit.md" in text
        assert "then run /speckit-git-status." in text
        assert "speckit-git-commit-md" not in text

    def test_registered_extension_command_keeps_glob_and_spaced_bracket_paths(
        self, tmp_path
    ):
        """Glob directories and spaced bracket/parenthesis components remain paths."""
        text = self._register_junie_command(
            tmp_path,
            "git",
            "bash scripts/*/speckit.git.commit.sh and "
            "commands/?/speckit.git.commit.md, "
            "open ./[old files]/speckit.git.commit.md and "
            "/tmp/(old versions)/speckit.git.commit.md, "
            "then run /speckit.git.status.\n",
            extension_id="git",
        )
        assert "scripts/*/speckit.git.commit.sh" in text
        assert "commands/?/speckit.git.commit.md" in text
        assert "./[old files]/speckit.git.commit.md" in text
        assert "/tmp/(old versions)/speckit.git.commit.md" in text
        assert "then run /speckit-git-status." in text
        assert "speckit-git-commit-sh" not in text
        assert "speckit-git-commit-md" not in text

    def test_asterisk_emphasis_still_normalizes_command_reference(self):
        """A leading glob-looking emphasis marker is not a directory path."""
        assert hyphenate_command_refs("*/speckit.plan*") == "*/speckit-plan*"

    def test_registered_core_command_is_not_rewritten(self, tmp_path):
        """The rewrite stays limited to extension and preset commands."""
        text = self._register_junie_command(
            tmp_path, "core", "Then run /speckit.git.status.\n"
        )
        assert "Then run /speckit.git.status." in text

    def test_process_registered_command_hook(self):
        junie = get_integration("junie")
        frontmatter = {"handoff": "speckit.plan", "file": "commands/speckit.plan.md"}
        body = "Run /speckit.plan; see commands/speckit.plan.md."
        assert junie.process_registered_command(
            frontmatter, body, source_id="core"
        ) == (frontmatter, body)
        assert junie.process_registered_command(
            frontmatter, body, source_id="my-preset"
        ) == (
            {"handoff": "speckit-plan", "file": "commands/speckit.plan.md"},
            "Run /speckit-plan; see commands/speckit.plan.md.",
        )

    def test_registered_extension_command_keeps_script_paths_and_dotted_directories(
        self, tmp_path
    ):
        """Non-.md path-qualified names, `{SCRIPT}`, and dotted directories keep dots."""
        text = self._register_junie_command(
            tmp_path,
            "git",
            "Invoke {SCRIPT}, read scripts/speckit.git.commit.sh, "
            "open /tmp/speckit.demo/commands/speckit.git.commit.md and "
            "speckit.demo/commands/speckit.git.commit.md, "
            "then run /speckit.git.status and /speckit.foo.sh.\n",
            frontmatter=(
                "scripts:\n"
                '  sh: \'scripts/speckit.git.commit.sh "{ARGS}"\'\n'
                "notes: /tmp/speckit.demo/commands/speckit.git.commit.md\n"
            ),
            extension_id="git",
        )
        assert '.specify/extensions/git/scripts/speckit.git.commit.sh "$ARGUMENTS"' in text
        assert "scripts/speckit.git.commit.sh" in text
        assert "/tmp/speckit.demo/commands/speckit.git.commit.md" in text
        assert "speckit.demo/commands/speckit.git.commit.md" in text
        assert "notes: /tmp/speckit.demo/commands/speckit.git.commit.md" in text
        assert "then run /speckit-git-status and /speckit-foo-sh." in text
        assert "speckit-demo" not in text
        assert "speckit-git-commit-sh" not in text

    def test_frontmatter_refs_memoize_shared_and_cyclic_yaml_aliases(self, tmp_path):
        """Shared YAML aliases keep identity and cyclic containers do not overflow."""
        import yaml
        from specify_cli.agents import CommandRegistrar

        shared_yaml = (
            "shared: &shared\n"
            "  next: /speckit.git.status\n"
            "  script: scripts/speckit.git.commit.sh\n"
            "first: *shared\n"
            "second: *shared\n"
        )
        loaded = yaml.safe_load(shared_yaml)
        out = _hyphenate_frontmatter_refs(loaded)
        assert out["first"] is out["second"]
        assert out["shared"] is out["first"]
        assert out["first"] == {
            "next": "/speckit-git-status",
            "script": "scripts/speckit.git.commit.sh",
        }
        assert loaded["shared"]["next"] == "/speckit.git.status"

        # Same YAML alias mapping referenced in both a preserved scripts field
        # and a prose field must memoize per preservation context separately.
        mixed_ctx_yaml = (
            "scripts: &shared_scripts\n"
            "  sh: 'scripts/my speckit.git.commit.sh'\n"
            "prose_copy: *shared_scripts\n"
        )
        mixed_out = _hyphenate_frontmatter_refs(yaml.safe_load(mixed_ctx_yaml))
        assert mixed_out["scripts"] is not mixed_out["prose_copy"]
        assert mixed_out["scripts"] == {"sh": "scripts/my speckit.git.commit.sh"}
        assert mixed_out["prose_copy"] == {"sh": "scripts/my speckit-git-commit-sh"}

        # End-to-end registration with YAML aliases in frontmatter.
        source = tmp_path / "src"
        (source / "commands").mkdir(parents=True)
        (source / "commands" / "commit.md").write_text(
            f"---\ndescription: Commit\n{shared_yaml}---\n\nRun /speckit.git.status.\n",
            encoding="utf-8",
        )
        project = tmp_path / "project"
        project.mkdir()
        CommandRegistrar().register_commands(
            "junie",
            [{"name": "speckit.git.commit", "file": "commands/commit.md"}],
            "git",
            source,
            project,
        )
        rendered = (
            project / ".junie" / "commands" / "speckit-git-commit.md"
        ).read_text(encoding="utf-8")
        assert "/speckit-git-status" in rendered
        assert "scripts/speckit.git.commit.sh" in rendered

        # Cyclic dict and cyclic list must not recurse infinitely or mutate inputs.
        cyclic_dict: dict[str, object] = {"cmd": "speckit.plan"}
        cyclic_dict["self"] = cyclic_dict
        transformed_dict = _hyphenate_frontmatter_refs(cyclic_dict)
        assert transformed_dict is not cyclic_dict
        assert transformed_dict["cmd"] == "speckit-plan"
        assert transformed_dict["self"] is transformed_dict
        assert cyclic_dict["cmd"] == "speckit.plan"

        cyclic_list: list[object] = ["speckit.plan"]
        cyclic_list.append(cyclic_list)
        transformed_list = _hyphenate_frontmatter_refs(cyclic_list)
        assert transformed_list is not cyclic_list
        assert transformed_list[0] == "speckit-plan"
        assert transformed_list[1] is transformed_list
        assert cyclic_list[0] == "speckit.plan"

    def test_registered_extension_command_keeps_prefixed_filenames_and_spaced_bracket_dirs(
        self, tmp_path
    ):
        """Prefixed filenames inside paths and spaced bracketed directories stay intact."""
        text = self._register_junie_command(
            tmp_path,
            "git",
            "Invoke {SCRIPT}, read commands/archived.speckit.git.commit.md, "
            "open C:\\Program Files (old versions)\\speckit.git.commit.md, "
            "C:/Program Files (old versions)/speckit.git.commit.md, "
            "./commands[old files]/speckit.git.commit.md, "
            "commands[old files]/speckit.git.commit.md, and "
            "/tmp/my-speckit.demo (old versions)/commands/archived.speckit.git.commit.md. "
            "Also check (see docs)/speckit.foo.md, [Run command]/speckit.foo.md, "
            "Edit C:\\foo\\bar.txt, then run (see docs)/speckit.foo.md, "
            "and /speckit.git.status.\n",
            frontmatter=(
                "scripts:\n"
                '  sh: \'scripts/run-speckit.git.commit.sh "{ARGS}"\'\n'
                "spaced_dir: 'C:\\Program Files (old versions)\\speckit.git.commit.md'\n"
                "archived: commands/archived.speckit.git.commit.md\n"
            ),
            extension_id="git",
        )
        assert '.specify/extensions/git/scripts/run-speckit.git.commit.sh "$ARGUMENTS"' in text
        assert "commands/archived.speckit.git.commit.md" in text
        assert "C:\\Program Files (old versions)\\speckit.git.commit.md" in text
        assert "C:/Program Files (old versions)/speckit.git.commit.md" in text
        assert "./commands[old files]/speckit.git.commit.md" in text
        assert "commands[old files]/speckit.git.commit.md" in text
        assert "/tmp/my-speckit.demo (old versions)/commands/archived.speckit.git.commit.md" in text
        assert "(see docs)/speckit-foo-md" in text
        assert "[Run command]/speckit-foo-md" in text
        assert "Edit C:\\foo\\bar.txt, then run (see docs)/speckit-foo-md" in text
        assert "and /speckit-git-status." in text
        assert "run-speckit-git-commit-sh" not in text
        assert "archived-speckit-git-commit-md" not in text
        assert "my-speckit-demo" not in text

    def test_registered_extension_command_keeps_plus_quoted_and_bracketed_paths(
        self, tmp_path
    ):
        """Plus-named dirs, script-field spaced paths, and bracketed segments stay intact."""
        text = self._register_junie_command(
            tmp_path,
            "git",
            "Invoke {SCRIPT}, read C:\\C++\\speckit.git.commit.md, "
            '"scripts/speckit.git.commit.sh", '
            "'scripts/speckit.git.commit.sh', "
            "`scripts/speckit.git.commit.sh`, "
            '"C:\\Program Files\\speckit.git.commit.sh", '
            '"/tmp/my dir/speckit.git.commit.md", '
            "commands/[old]speckit.git.commit.md, "
            "speckit.demo[old]/commands/speckit.git.commit.md, and "
            "speckit.demo[old files]/commands/speckit.git.commit.md. "
            'Compare "Run /speckit.git.commit", "/speckit.foo.md", '
            '"ab:/speckit.foo.md", "Run speckit.plan and edit scripts/foo.sh", '
            '"don\'t run /speckit.git.status", [/speckit.foo.md], '
            "([/speckit.foo.md]), and [Run](/speckit.foo.md).\n",
            frontmatter=(
                "scripts:\n"
                '  sh: \'"scripts/my speckit.git.commit.sh" "{ARGS}"\'\n'
                'quoted: "scripts/speckit.git.commit.sh"\n'
                "bracketed: commands/[old]speckit.git.commit.md\n"
            ),
            extension_id="git",
        )
        assert '".specify/extensions/git/scripts/my speckit.git.commit.sh" "$ARGUMENTS"' in text
        assert "C:\\C++\\speckit.git.commit.md" in text
        assert '".specify/extensions/git/scripts/speckit.git.commit.sh"' in text
        assert "'.specify/extensions/git/scripts/speckit.git.commit.sh'" in text
        assert "`.specify/extensions/git/scripts/speckit.git.commit.sh`" in text
        assert '"C:\\Program Files\\speckit.git.commit.sh"' in text
        assert '"/tmp/my dir/speckit.git.commit.md"' in text
        assert "commands/[old]speckit.git.commit.md" in text
        assert "speckit.demo[old]/commands/speckit.git.commit.md" in text
        assert "speckit.demo[old files]/commands/speckit.git.commit.md" in text
        assert "quoted: scripts/speckit.git.commit.sh" in text
        assert "bracketed: commands/[old]speckit.git.commit.md" in text
        assert '"Run /speckit-git-commit"' in text
        assert '"/speckit-foo-md"' in text
        assert '"ab:/speckit-foo-md"' in text
        assert '"Run speckit-plan and edit .specify/extensions/git/scripts/foo.sh"' in text
        assert '"don\'t run /speckit-git-status"' in text
        assert "[/speckit-foo-md], ([/speckit-foo-md]), and [Run](/speckit-foo-md)." in text
        assert "my speckit-git-commit" not in text

    def test_hyphenate_command_refs_linear_scaling_in_long_segment(self):
        """Scanning many matches in one segment or unmatched brackets scales linearly."""
        import time

        t0 = time.monotonic()
        non_path = "a" + "-speckit.x" * 10_000
        assert hyphenate_command_refs(non_path) == "a" + "-speckit-x" * 10_000

        path_seg = "scripts/a" + "-speckit.x" * 10_000
        assert hyphenate_command_refs(path_seg) == path_seg

        unmatched = "]" * 20_000 + "/speckit.foo"
        assert hyphenate_command_refs(unmatched) == "]" * 20_000 + "/speckit-foo"

        contractions = "'" + "don't " * 10_000 + "/speckit.foo'"
        assert hyphenate_command_refs(contractions) == "'" + "don't " * 10_000 + "/speckit-foo'"
        elapsed = time.monotonic() - t0
        assert elapsed < 5.0, f"linear normalization took too long: {elapsed:.2f}s"

    def test_spaced_first_dir_quoted_path_leading_prose_and_bounded_memory(self, tmp_path):
        """Explicit slash-adjacent paths stay intact, scripts field keeps spaced paths, prose hyphenates, and large inputs stay memory-bounded."""
        import tracemalloc

        # Spaced first directory component with explicit `/` before filename stays intact.
        assert (
            hyphenate_command_refs('"my scripts/speckit.git.commit.sh"')
            == '"my scripts/speckit.git.commit.sh"'
        )
        # Field context preserves spaced script filenames under scripts/agent_scripts.
        assert _hyphenate_frontmatter_refs(
            {
                "scripts": {"sh": "my scripts/my speckit.git.commit.sh"},
                "agent_scripts": {"sh": "scripts/my notes and speckit.git.commit.sh"},
            }
        ) == {
            "scripts": {"sh": "my scripts/my speckit.git.commit.sh"},
            "agent_scripts": {"sh": "scripts/my notes and speckit.git.commit.sh"},
        }

        # Path-leading prose and multiline frontmatter values still hyphenate commands.
        assert (
            hyphenate_command_refs('"docs/setup.md then run speckit.plan"')
            == '"docs/setup.md then run speckit-plan"'
        )
        fm_prose = _hyphenate_frontmatter_refs(
            {
                "prose_path": "docs/setup.md then run speckit.plan",
                "multiline": "docs/usage.md\n/speckit.plan",
            }
        )
        assert fm_prose == {
            "prose_path": "docs/setup.md then run speckit-plan",
            "multiline": "docs/usage.md\n/speckit-plan",
        }

        text = self._register_junie_command(
            tmp_path,
            "git",
            'Invoke {SCRIPT}, "my scripts/speckit.git.commit.sh" vs "docs/setup.md then run speckit.plan".\n',
            frontmatter=(
                "scripts:\n"
                '  sh: \'"my scripts/my speckit.git.commit.sh" "{ARGS}"\'\n'
                'spaced_first: "my scripts/speckit.git.commit.sh"\n'
                'prose_path: "docs/setup.md then run speckit.plan"\n'
                'multiline: |\n'
                '  docs/usage.md\n'
                '  /speckit.plan\n'
            ),
        )
        assert '"my .specify/scripts/my speckit.git.commit.sh" "$ARGUMENTS"' in text
        assert '"my .specify/scripts/speckit.git.commit.sh"' in text
        assert '"docs/setup.md then run speckit-plan"' in text
        assert "spaced_first: my scripts/speckit.git.commit.sh" in text
        assert "prose_path: docs/setup.md then run speckit-plan" in text
        assert "/speckit-plan" in text

        # Bounded extra memory on ~1 MiB commands (both multi-line and single-line).
        big_line = "a/b[c]/d/e(f)/" * 8
        big_doc = (big_line + "\n") * 9_000 + "Run /speckit.git.status\n"
        single_line = big_line * 8_000 + " Run /speckit.git.status"
        for sample in (big_doc, single_line):
            tracemalloc.start()
            try:
                normalized = hyphenate_command_refs(sample)
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            assert normalized.rstrip("\n").endswith("Run /speckit-git-status")
            assert peak < 4 * len(sample), f"excessive peak memory: {peak} bytes"

    def test_round5_hash_dirs_spaced_dotted_dirs_arbitrary_suffixes_and_punct_prose(
        self, tmp_path
    ):
        """# dirs, explicit dotted dirs, scripts field paths, and punctuated prose."""
        assert (
            hyphenate_command_refs("Open C:\\C#\\speckit.git.commit.md")
            == "Open C:\\C#\\speckit.git.commit.md"
        )
        assert (
            hyphenate_command_refs('"/tmp/speckit.demo (v1)/commands/speckit.git.commit.md"')
            == '"/tmp/speckit.demo (v1)/commands/speckit.git.commit.md"'
        )
        assert (
            hyphenate_command_refs('"Run speckit.plan. Then read docs/usage.md"')
            == '"Run speckit-plan. Then read docs/usage.md"'
        )
        assert (
            hyphenate_command_refs('"Run `speckit.plan` then read docs/setup.md"')
            == '"Run `speckit-plan` then read docs/setup.md"'
        )

        fm_in = {
            "csharp": "C:\\C#\\speckit.git.commit.md",
            "dotted_dir": "/tmp/speckit.demo (v1)/commands/speckit.git.commit.md",
            "scripts": {"sh": "scripts/v1.0 speckit.git.commit.sh"},
            "agent_scripts": {"sh": "migrations/my speckit.schema.sql"},
            "sentence": "Run speckit.plan. Then read docs/usage.md",
            "backticked": "Run `speckit.plan` then read docs/setup.md",
        }
        assert _hyphenate_frontmatter_refs(fm_in) == {
            "csharp": "C:\\C#\\speckit.git.commit.md",
            "dotted_dir": "/tmp/speckit.demo (v1)/commands/speckit.git.commit.md",
            "scripts": {"sh": "scripts/v1.0 speckit.git.commit.sh"},
            "agent_scripts": {"sh": "migrations/my speckit.schema.sql"},
            "sentence": "Run speckit-plan. Then read docs/usage.md",
            "backticked": "Run `speckit-plan` then read docs/setup.md",
        }

        text = self._register_junie_command(
            tmp_path,
            "git",
            'Invoke {SCRIPT}, Open C:\\C#\\speckit.git.commit.md, '
            '"/tmp/speckit.demo (v1)/commands/speckit.git.commit.md", '
            '"Run speckit.plan. Then read docs/usage.md", '
            'and "Run `speckit.plan` then read docs/setup.md".\n',
            frontmatter=(
                "scripts:\n"
                '  sh: \'"scripts/v1.0 speckit.git.commit.sh" "{ARGS}"\'\n'
                "csharp: C:\\C#\\speckit.git.commit.md\n"
                "dotted_dir: /tmp/speckit.demo (v1)/commands/speckit.git.commit.md\n"
                'sentence: "Run speckit.plan. Then read docs/usage.md"\n'
                'backticked: "Run `speckit.plan` then read docs/setup.md"\n'
            ),
            extension_id="git",
        )
        assert "Open C:\\C#\\speckit.git.commit.md" in text
        assert '"/tmp/speckit.demo (v1)/commands/speckit.git.commit.md"' in text
        assert '"Run speckit-plan. Then read docs/usage.md"' in text
        assert '"Run `speckit-plan` then read docs/setup.md"' in text
        assert "csharp: C:\\C#\\speckit.git.commit.md" in text
        assert "dotted_dir: /tmp/speckit.demo (v1)/commands/speckit.git.commit.md" in text
        assert "sentence: Run speckit-plan. Then read docs/usage.md" in text
        assert "backticked: Run `speckit-plan` then read docs/setup.md" in text
        assert '".specify/extensions/git/scripts/v1.0 speckit.git.commit.sh" "$ARGUMENTS"' in text

    def test_quoted_and_frontmatter_slash_commands_with_path_args(self, tmp_path):
        """Leading slash-commands with path arguments still hyphenate in quotes and frontmatter."""
        assert (
            hyphenate_command_refs("Run `/speckit.plan docs/design.md` now.")
            == "Run `/speckit-plan docs/design.md` now."
        )
        assert (
            hyphenate_command_refs('Run "/speckit.plan generates specs/plan.md".')
            == 'Run "/speckit-plan generates specs/plan.md".'
        )
        assert (
            hyphenate_command_refs("See `/speckit.foo.md docs/speckit.git.commit.md`.")
            == "See `/speckit-foo-md docs/speckit.git.commit.md`."
        )
        assert (
            hyphenate_command_refs('Open "/speckit.demo/my dir/speckit.git.commit.md".')
            == 'Open "/speckit.demo/my dir/speckit.git.commit.md".'
        )

        fm_out = _hyphenate_frontmatter_refs(
            {
                "cmd": "/speckit.plan docs/design.md",
                "summary": "/speckit.plan generates specs/plan.md",
                "abs_path": "/speckit.demo/my dir/speckit.git.commit.md",
            }
        )
        assert fm_out == {
            "cmd": "/speckit-plan docs/design.md",
            "summary": "/speckit-plan generates specs/plan.md",
            "abs_path": "/speckit.demo/my dir/speckit.git.commit.md",
        }

        text = self._register_junie_command(
            tmp_path,
            "git",
            "Run `/speckit.plan docs/design.md`, "
            '"/speckit.plan generates specs/plan.md", '
            "and `/speckit.foo.md docs/speckit.git.commit.md`. "
            'Keep "/speckit.demo/my dir/speckit.git.commit.md".\n',
            frontmatter=(
                "cmd: /speckit.plan docs/design.md\n"
                "summary: /speckit.plan generates specs/plan.md\n"
                "abs_path: /speckit.demo/my dir/speckit.git.commit.md\n"
            ),
        )
        assert "`/speckit-plan docs/design.md`" in text
        assert '"/speckit-plan generates specs/plan.md"' in text
        assert "`/speckit-foo-md docs/speckit.git.commit.md`" in text
        assert '"/speckit.demo/my dir/speckit.git.commit.md"' in text
        assert "cmd: /speckit-plan docs/design.md" in text
        assert "summary: /speckit-plan generates specs/plan.md" in text
        assert "abs_path: /speckit.demo/my dir/speckit.git.commit.md" in text

    def test_quoted_and_frontmatter_bare_commands_with_path_args(self, tmp_path):
        """Bare command invocations with path arguments hyphenate while spaced dotted dirs stay intact."""
        assert (
            hyphenate_command_refs("Run `speckit.plan docs/design.md` now.")
            == "Run `speckit-plan docs/design.md` now."
        )
        assert (
            hyphenate_command_refs('Run "speckit.plan generates specs/plan.md".')
            == 'Run "speckit-plan generates specs/plan.md".'
        )
        assert (
            hyphenate_command_refs("See `speckit.foo.md docs/speckit.git.commit.md`.")
            == "See `speckit-foo-md docs/speckit.git.commit.md`."
        )
        assert (
            hyphenate_command_refs('Run "speckit.plan docs/specs/design.md".')
            == 'Run "speckit-plan docs/specs/design.md".'
        )
        assert (
            hyphenate_command_refs(
                'Run "speckit.plan .specify/extensions/git/commands/speckit.git.commit.md".'
            )
            == 'Run "speckit-plan .specify/extensions/git/commands/speckit.git.commit.md".'
        )
        assert (
            hyphenate_command_refs('"speckit.demo/commands/speckit.git.commit.md"')
            == '"speckit.demo/commands/speckit.git.commit.md"'
        )

        fm_out = _hyphenate_frontmatter_refs(
            {
                "cmd": "speckit.plan docs/design.md",
                "summary": "speckit.plan generates specs/plan.md",
                "nested": "speckit.plan docs/specs/design.md",
                "dotpath": "speckit.plan .specify/extensions/git/commands/speckit.git.commit.md",
                "dotted_dir": "speckit.demo/commands/speckit.git.commit.md",
            }
        )
        assert fm_out == {
            "cmd": "speckit-plan docs/design.md",
            "summary": "speckit-plan generates specs/plan.md",
            "nested": "speckit-plan docs/specs/design.md",
            "dotpath": "speckit-plan .specify/extensions/git/commands/speckit.git.commit.md",
            "dotted_dir": "speckit.demo/commands/speckit.git.commit.md",
        }

        text = self._register_junie_command(
            tmp_path,
            "git",
            "Run `speckit.plan docs/design.md`, "
            '"speckit.plan generates specs/plan.md", '
            "and `speckit.foo.md docs/speckit.git.commit.md`. "
            'Keep "speckit.demo/commands/speckit.git.commit.md".\n',
            frontmatter=(
                "cmd: speckit.plan docs/design.md\n"
                "summary: speckit.plan generates specs/plan.md\n"
                "nested: speckit.plan docs/specs/design.md\n"
                "dotpath: speckit.plan .specify/extensions/git/commands/speckit.git.commit.md\n"
                "dotted_dir: speckit.demo/commands/speckit.git.commit.md\n"
            ),
        )
        assert "`speckit-plan docs/design.md`" in text
        assert '"speckit-plan generates specs/plan.md"' in text
        assert "`speckit-foo-md docs/speckit.git.commit.md`" in text
        assert '"speckit.demo/commands/speckit.git.commit.md"' in text
        assert "cmd: speckit-plan docs/design.md" in text
        assert "summary: speckit-plan generates specs/plan.md" in text
        assert "nested: speckit-plan docs/specs/design.md" in text
        assert "dotpath: speckit-plan .specify/extensions/git/commands/speckit.git.commit.md" in text
        assert "dotted_dir: speckit.demo/commands/speckit.git.commit.md" in text

    def test_comma_and_dotted_word_spaced_filenames_and_prose(self, tmp_path):
        """Preserve spaced script paths via scripts field context while hyphenating prose."""
        assert (
            hyphenate_command_refs('"docs/setup.md, then run speckit.plan"')
            == '"docs/setup.md, then run speckit-plan"'
        )
        assert (
            hyphenate_command_refs('"docs/setup.md, speckit.plan"')
            == '"docs/setup.md, speckit-plan"'
        )
        assert (
            hyphenate_command_refs('"docs/setup.md then run speckit.plan"')
            == '"docs/setup.md then run speckit-plan"'
        )

        fm_out = _hyphenate_frontmatter_refs(
            {
                "scripts": {"sh": '"scripts/my, speckit.git.commit.sh" "{ARGS}"'},
                "agent_scripts": {"sh": '"scripts/release.old speckit.git.commit.sh" "{ARGS}"'},
                "prose_comma": "docs/setup.md, then run speckit.plan",
                "prose_short": "docs/setup.md, speckit.plan",
            }
        )
        assert fm_out == {
            "scripts": {"sh": '"scripts/my, speckit.git.commit.sh" "{ARGS}"'},
            "agent_scripts": {"sh": '"scripts/release.old speckit.git.commit.sh" "{ARGS}"'},
            "prose_comma": "docs/setup.md, then run speckit-plan",
            "prose_short": "docs/setup.md, speckit-plan",
        }

        text = self._register_junie_command(
            tmp_path,
            "git",
            'Invoke {SCRIPT} and "docs/setup.md, then run speckit.plan".\n',
            frontmatter=(
                "scripts:\n"
                '  sh: \'"scripts/my, speckit.git.commit.sh" "{ARGS}"\'\n'
                "agent_scripts:\n"
                '  sh: \'"scripts/release.old speckit.git.commit.sh" "{ARGS}"\'\n'
                'prose_comma: "docs/setup.md, then run speckit.plan"\n'
            ),
        )
        assert '".specify/scripts/my, speckit.git.commit.sh" "$ARGUMENTS"' in text
        assert "scripts/release.old speckit.git.commit.sh" in text
        assert '"docs/setup.md, then run speckit-plan"' in text
        assert "prose_comma: docs/setup.md, then run speckit-plan" in text

    def test_spaced_dotted_dir_non_speckit_basename_and_nested_speckit_arg(
        self, tmp_path
    ):
        """Decide path vs command from explicit syntax and field context, not a later speckit. substring."""
        assert (
            hyphenate_command_refs('"speckit.demo/commands/README.md"')
            == '"speckit.demo/commands/README.md"'
        )
        assert (
            hyphenate_command_refs('Run "speckit.plan docs/specs/speckit.git.commit.md".')
            == 'Run "speckit-plan docs/specs/speckit.git.commit.md".'
        )
        assert (
            hyphenate_command_refs("`speckit.plan docs/specs/speckit.git.commit.md`")
            == "`speckit-plan docs/specs/speckit.git.commit.md`"
        )
        assert (
            hyphenate_command_refs(
                'Run "speckit.git.commit docs/specs/speckit.git.commit.md".'
            )
            == 'Run "speckit-git-commit docs/specs/speckit.git.commit.md".'
        )

        fm_out = _hyphenate_frontmatter_refs(
            {
                "dotted_readme": "speckit.demo/commands/README.md",
                "nested_speckit": "speckit.plan docs/specs/speckit.git.commit.md",
                "cmd": "speckit.git.commit docs/specs/speckit.git.commit.md",
            }
        )
        assert fm_out == {
            "dotted_readme": "speckit.demo/commands/README.md",
            "nested_speckit": "speckit-plan docs/specs/speckit.git.commit.md",
            "cmd": "speckit-git-commit docs/specs/speckit.git.commit.md",
        }

        text = self._register_junie_command(
            tmp_path,
            "git",
            'Keep "speckit.demo/commands/README.md" and '
            'Run "speckit.plan docs/specs/speckit.git.commit.md".\n',
            frontmatter=(
                'dotted_readme: "speckit.demo/commands/README.md"\n'
                'nested_speckit: "speckit.plan docs/specs/speckit.git.commit.md"\n'
                'cmd: "speckit.git.commit docs/specs/speckit.git.commit.md"\n'
            ),
        )
        assert '"speckit.demo/commands/README.md"' in text
        assert 'Run "speckit-plan docs/specs/speckit.git.commit.md".' in text
        assert "dotted_readme: speckit.demo/commands/README.md" in text
        assert "nested_speckit: speckit-plan docs/specs/speckit.git.commit.md" in text
        assert "cmd: speckit-git-commit docs/specs/speckit.git.commit.md" in text

    def test_underscore_emphasis_slash_commands_and_real_underscore_paths(
        self, tmp_path
    ):
        """Hyphenate _/speckit.*_ emphasis while preserving real underscore paths."""
        import time

        assert hyphenate_command_refs("Run _/speckit.plan_ next.") == "Run _/speckit-plan_ next."
        assert (
            hyphenate_command_refs("Run __/speckit.plan__ next.")
            == "Run __/speckit-plan__ next."
        )
        assert (
            hyphenate_command_refs("(_/speckit.git.commit_)")
            == "(_/speckit-git-commit_)"
        )
        assert (
            hyphenate_command_refs("Run _/speckit.plan_ and _/speckit.git.status_ now.")
            == "Run _/speckit-plan_ and _/speckit-git-status_ now."
        )
        assert _hyphenate_frontmatter_refs({"note": "_/speckit.plan_"}) == {
            "note": "_/speckit-plan_"
        }

        for preserved in (
            "Open _/speckit.git.commit.md now.",
            "Open _/speckit.git.commit.md and see _notes_ later.",
            "Open foo_/speckit.git.commit.md now.",
            "Open a/_/speckit.git.commit.md now.",
            "Open _dir/speckit.git.commit.md now.",
            "Open _/speckit.git.commit_v2.md now.",
        ):
            assert hyphenate_command_refs(preserved) == preserved

        t0 = time.monotonic()
        repeated = " _/speckit.x" * 10_000
        assert hyphenate_command_refs(repeated) == repeated
        mixed = " _/speckit.x" + " a_b" * 10_000
        assert hyphenate_command_refs(mixed) == mixed
        assert time.monotonic() - t0 < 5.0

        text = self._register_junie_command(
            tmp_path,
            "git",
            "Run _/speckit.plan_ next and open _dir/speckit.git.commit.md.\n",
            frontmatter="note: _/speckit.plan_\n",
        )
        assert "Run _/speckit-plan_ next" in text
        assert "_dir/speckit.git.commit.md" in text
        assert "note: _/speckit-plan_" in text

    def test_em_dash_and_dash_separated_prose_after_paths(self, tmp_path):
        """Normalize speckit.* commands separated from prose paths by dashes."""
        assert (
            hyphenate_command_refs('"Read docs/setup.md — speckit.plan"')
            == '"Read docs/setup.md — speckit-plan"'
        )
        assert (
            hyphenate_command_refs('"Read docs/setup.md—speckit.plan"')
            == '"Read docs/setup.md—speckit-plan"'
        )
        assert (
            hyphenate_command_refs('"Read docs/setup.md – speckit.plan"')
            == '"Read docs/setup.md – speckit-plan"'
        )
        assert (
            hyphenate_command_refs('"Read docs/setup.md -- speckit.plan"')
            == '"Read docs/setup.md -- speckit-plan"'
        )
        assert (
            hyphenate_command_refs('"Read docs/setup.md - speckit.plan"')
            == '"Read docs/setup.md - speckit-plan"'
        )
        assert (
            hyphenate_command_refs('"Read docs/speckit.setup.md — speckit.plan"')
            == '"Read docs/speckit.setup.md — speckit-plan"'
        )

        for preserved in (
            '"docs/notes — draft/speckit.git.commit.md"',
            '"docs/speckit.demo.md — notes"',
        ):
            assert hyphenate_command_refs(preserved) == preserved
        assert _hyphenate_frontmatter_refs(
            {"scripts": {"sh": '"scripts/v1.0 - speckit.git.commit.sh"'}}
        ) == {"scripts": {"sh": '"scripts/v1.0 - speckit.git.commit.sh"'}}

        fm_out = _hyphenate_frontmatter_refs(
            {
                "note": "Read docs/setup.md — speckit.plan",
                "dir_dash": "docs/notes — draft/speckit.git.commit.md",
            }
        )
        assert fm_out == {
            "note": "Read docs/setup.md — speckit-plan",
            "dir_dash": "docs/notes — draft/speckit.git.commit.md",
        }

        text = self._register_junie_command(
            tmp_path,
            "git",
            '"Read docs/setup.md — speckit.plan".\n',
            frontmatter='note: "Read docs/setup.md — speckit.plan"\n',
        )
        assert '"Read docs/setup.md — speckit-plan".' in text
        assert "note: Read docs/setup.md — speckit-plan" in text

    def test_repeated_dash_tokens_scale_linearly(self):
        """Repeated ``--`` tokens after a path must scale linearly in O(n)."""
        import time

        t0 = time.monotonic()
        preserved = '"speckit.demo/files/readme' + " --" * 15_000 + '"'
        assert hyphenate_command_refs(preserved) == preserved
        assert _hyphenate_frontmatter_refs({"note": preserved.strip('"')}) == {
            "note": preserved.strip('"')
        }

        prose = '"speckit.demo/files/readme' + " --" * 15_000 + ' speckit.plan"'
        expected_prose = (
            '"speckit.demo/files/readme' + " --" * 15_000 + ' speckit-plan"'
        )
        assert hyphenate_command_refs(prose) == expected_prose
        elapsed = time.monotonic() - t0
        assert elapsed < 2.0, f"repeated dash scan took too long: {elapsed:.2f}s"

    def test_bare_underscore_emphasis_commands_and_identifiers(self, tmp_path):
        """Normalize _speckit.*_ / __speckit.*__ emphasis while preserving identifiers."""
        import time

        assert (
            hyphenate_command_refs("Run _speckit.plan_ next.")
            == "Run _speckit-plan_ next."
        )
        assert (
            hyphenate_command_refs("Run __speckit.git.status__ next.")
            == "Run __speckit-git-status__ next."
        )
        assert (
            hyphenate_command_refs("Run ___speckit.plan___ next.")
            == "Run ___speckit-plan___ next."
        )
        assert (
            hyphenate_command_refs("(_speckit.git.commit_).")
            == "(_speckit-git-commit_)."
        )
        assert (
            hyphenate_command_refs("Run _speckit.plan_. Next.")
            == "Run _speckit-plan_. Next."
        )
        assert (
            hyphenate_command_refs("Run _speckit.plan now_.")
            == "Run _speckit-plan now_."
        )
        assert (
            hyphenate_command_refs('"_speckit.plan docs/design.md_"')
            == '"_speckit-plan docs/design.md_"'
        )

        fm_out = _hyphenate_frontmatter_refs(
            {
                "note": "Run _speckit.plan_ next.",
                "bold": "Run __speckit.git.status__ next.",
                "cmd": "_speckit.plan docs/design.md_",
            }
        )
        assert fm_out == {
            "note": "Run _speckit-plan_ next.",
            "bold": "Run __speckit-git-status__ next.",
            "cmd": "_speckit-plan docs/design.md_",
        }

        for preserved in (
            "foo_speckit.plan",
            "foo_speckit.plan_",
            "_speckit.plan",
            "__speckit.git.status",
            "_speckit.git.commit_v2",
            "____speckit.plan____",
            "_speckit.demo_/commands/speckit.git.commit.md",
            '"_speckit.demo_/commands/speckit.git.commit.md"',
        ):
            assert hyphenate_command_refs(preserved) == preserved

        t0 = time.monotonic()
        comma_openers = ",_speckit.x" * 10_000
        assert hyphenate_command_refs(comma_openers) == comma_openers
        space_openers = " _speckit.x" * 10_000
        assert hyphenate_command_refs(space_openers) == space_openers
        assert time.monotonic() - t0 < 2.0

        text = self._register_junie_command(
            tmp_path,
            "git",
            "Run _speckit.plan_ and __speckit.git.status__, keep foo_speckit.plan.\n",
            frontmatter=(
                "note: Run _speckit.plan_ next.\n"
                "bold: Run __speckit.git.status__ next.\n"
            ),
        )
        assert "Run _speckit-plan_ and __speckit-git-status__, keep foo_speckit.plan." in text
        assert "note: Run _speckit-plan_ next." in text
        assert "bold: Run __speckit-git-status__ next." in text

    def test_quoted_and_frontmatter_unc_paths(self, tmp_path):
        """Quoted and frontmatter UNC paths keep dots while UNC-like prose hyphenates."""
        for preserved in (
            '"\\\\server\\share\\speckit.git.commit.md"',
            '"\\\\server\\my share\\sub\\speckit.git.commit.md"',
            '"//server/share/speckit.git.commit.md"',
        ):
            assert hyphenate_command_refs(preserved) == preserved

        assert (
            hyphenate_command_refs('"// Run speckit.plan and edit docs/a.md"')
            == '"// Run speckit-plan and edit docs/a.md"'
        )
        assert (
            hyphenate_command_refs('"//server/speckit.plan"')
            == '"//server/speckit.plan"'
        )
        assert (
            hyphenate_command_refs(
                '"\\\\server\\share\\docs\\setup.md then run speckit.plan"'
            )
            == '"\\\\server\\share\\docs\\setup.md then run speckit-plan"'
        )

        fm_out = _hyphenate_frontmatter_refs(
            {
                "unc": "\\\\server\\share\\speckit.git.commit.md",
                "scripts": {"ps": "\\\\server\\share\\my speckit.git.commit.ps1"},
            }
        )
        assert fm_out == {
            "unc": "\\\\server\\share\\speckit.git.commit.md",
            "scripts": {"ps": "\\\\server\\share\\my speckit.git.commit.ps1"},
        }

        text = self._register_junie_command(
            tmp_path,
            "git",
            '"\\\\server\\share\\speckit.git.commit.md" and '
            '"// Run speckit.plan and edit docs/a.md".\n',
            frontmatter="unc: '\\\\server\\share\\speckit.git.commit.md'\n",
        )
        assert '"\\\\server\\share\\speckit.git.commit.md"' in text
        assert '"// Run speckit-plan and edit docs/a.md"' in text
        assert "unc: \\\\server\\share\\speckit.git.commit.md" in text

    def test_quoted_and_frontmatter_bang_and_semicolon_filenames_vs_prose(
        self, tmp_path
    ):
        """Prose/shell punctuation (!, ;) splits paths while scripts/agent_scripts preserve any filename."""
        assert _hyphenate_frontmatter_refs(
            {
                "scripts": {"sh": "scripts/my! speckit.git.commit.sh"},
                "agent_scripts": {"sh": "scripts/my; speckit.git.commit.sh"},
            }
        ) == {
            "scripts": {"sh": "scripts/my! speckit.git.commit.sh"},
            "agent_scripts": {"sh": "scripts/my; speckit.git.commit.sh"},
        }

        assert (
            hyphenate_command_refs('"docs/setup.md! speckit.plan"')
            == '"docs/setup.md! speckit-plan"'
        )
        assert (
            hyphenate_command_refs('"docs/setup.md; speckit.git.status"')
            == '"docs/setup.md; speckit-git-status"'
        )
        assert (
            hyphenate_command_refs('"scripts/run.sh;speckit.plan"')
            == '"scripts/run.sh;speckit-plan"'
        )
        assert (
            hyphenate_command_refs('"docs/readme! Run speckit.plan"')
            == '"docs/readme! Run speckit-plan"'
        )
        assert (
            hyphenate_command_refs('"cd scripts/foo; speckit.git.status"')
            == '"cd scripts/foo; speckit-git-status"'
        )
        assert (
            hyphenate_command_refs('"docs/readme; speckit.plan"')
            == '"docs/readme; speckit-plan"'
        )
        assert _hyphenate_frontmatter_refs(
            {"description": "Read docs/readme; speckit.git.status"}
        ) == {"description": "Read docs/readme; speckit-git-status"}

        text = self._register_junie_command(
            tmp_path,
            "git",
            'Invoke {SCRIPT}, "scripts/speckit.git.commit.sh" and "docs/readme! Run speckit.plan".\n',
            frontmatter=(
                "scripts:\n"
                '  sh: \'"scripts/my! speckit.git.commit.sh" "{ARGS}"\'\n'
                'file: "scripts/speckit.git.commit.sh"\n'
                'prose: "Read docs/readme; speckit.git.status"\n'
            ),
        )
        assert '".specify/scripts/my! speckit.git.commit.sh" "$ARGUMENTS"' in text
        assert '".specify/scripts/speckit.git.commit.sh"' in text
        assert '"docs/readme! Run speckit-plan"' in text
        assert "file: scripts/speckit.git.commit.sh" in text
        assert "prose: Read docs/readme; speckit-git-status" in text

    def test_using_and_invocation_prose_after_paths(self, tmp_path):
        """Connector prose with ``using``/``via``/``with``/``alongside`` hyphenates consistently without a prose-keyword whitelist."""
        assert (
            hyphenate_command_refs('"Read docs/setup.md using speckit.plan"')
            == '"Read docs/setup.md using speckit-plan"'
        )
        assert (
            hyphenate_command_refs('"docs/setup.md using speckit.plan"')
            == '"docs/setup.md using speckit-plan"'
        )
        assert (
            hyphenate_command_refs('"docs/setup.md via speckit.plan"')
            == '"docs/setup.md via speckit-plan"'
        )
        assert (
            hyphenate_command_refs('"Read docs/setup.md with speckit.plan"')
            == '"Read docs/setup.md with speckit-plan"'
        )
        assert (
            hyphenate_command_refs('"Consult docs/setup.md alongside speckit.git.commit"')
            == '"Consult docs/setup.md alongside speckit-git-commit"'
        )
        assert (
            hyphenate_command_refs('"scripts/speckit.git.commit.sh"')
            == '"scripts/speckit.git.commit.sh"'
        )

        fm_out = _hyphenate_frontmatter_refs(
            {
                "description": "Read docs/setup.md using speckit.plan",
                "note": "Read docs/setup.md using speckit.plan",
                "kept": "scripts/speckit.git.commit.sh",
            }
        )
        assert fm_out == {
            "description": "Read docs/setup.md using speckit-plan",
            "note": "Read docs/setup.md using speckit-plan",
            "kept": "scripts/speckit.git.commit.sh",
        }

        text = self._register_junie_command(
            tmp_path,
            "git",
            '"Read docs/setup.md using speckit.plan" and '
            '"scripts/speckit.git.commit.sh".\n',
            description="Read docs/setup.md using speckit.plan",
        )
        assert '"Read docs/setup.md using speckit-plan"' in text
        assert '".specify/scripts/speckit.git.commit.sh"' in text
        assert "description: Read docs/setup.md using speckit-plan" in text

    @pytest.mark.parametrize(
        ("source_id", "extension_id", "expected_script_dir"),
        [
            ("git", "git", ".specify/extensions/git/scripts"),
            ("my-preset", None, ".specify/scripts"),
        ],
    )
    def test_registrar_preserves_quoted_spaced_script_and_hyphenates_alongside_prose(
        self, tmp_path, source_id, extension_id, expected_script_dir
    ):
        """Both extension and preset registration keep ``scripts``/``agent_scripts`` verbatim while hyphenating prose refs."""
        text = self._register_junie_command(
            tmp_path,
            source_id,
            'Run {SCRIPT}. "Consult docs/setup.md alongside speckit.git.commit" '
            "and 'Consult docs/setup.md alongside speckit.git.commit' "
            "or `Consult docs/setup.md alongside speckit.git.commit`.\n",
            description="Consult docs/setup.md alongside speckit.git.commit",
            frontmatter=(
                "scripts:\n"
                '  sh: \'"scripts/my notes and speckit.git.commit.sh" "{ARGS}"\'\n'
                "agent_scripts:\n"
                '  sh: "scripts/agent notes and speckit.git.commit.sh"\n'
            ),
            extension_id=extension_id,
        )
        assert (
            f'"{expected_script_dir}/my notes and speckit.git.commit.sh" "$ARGUMENTS"'
            in text
        )
        assert "speckit-git-commit-sh" not in text
        assert (
            'agent_scripts:\n  sh: "scripts/agent notes and speckit.git.commit.sh"' in text
            or "agent_scripts:\n  sh: scripts/agent notes and speckit.git.commit.sh" in text
        )
        assert "description: Consult docs/setup.md alongside speckit-git-commit" in text
        assert '"Consult docs/setup.md alongside speckit-git-commit"' in text
        assert "'Consult docs/setup.md alongside speckit-git-commit'" in text
        assert "`Consult docs/setup.md alongside speckit-git-commit`" in text

    def test_angle_bracket_links_and_escaped_space_shell_paths(self):
        """Explicit angle-bracket link destinations and backslash-escaped spaces keep dots while non-paths hyphenate."""
        import time

        for preserved in (
            "[Run script](<scripts/my speckit.git.commit.sh>)",
            "[Run script]( <scripts/my speckit.git.commit.sh> )",
            "[Run script](<./my speckit.git.commit.sh>)",
            "[Run script](</usr/local/my speckit.git.commit.sh>)",
            "[Run script](<C:\\my scripts\\speckit.git.commit.ps1>)",
            "![Diagram](<assets/my speckit.git.commit.png>)",
            "[run-script]: <scripts/my speckit.git.commit.sh>",
            "   [run-script]: <scripts/my speckit.git.commit.sh>",
            "> [run-script]: <scripts/my speckit.git.commit.sh>",
            ">> [run-script]: <scripts/my speckit.git.commit.sh>",
            "> > [run-script]: <scripts/my speckit.git.commit.sh>",
            "- [run-script]: <scripts/my speckit.git.commit.sh>",
            "1. [run-script]: <scripts/my speckit.git.commit.sh>",
            "scripts/my\\ speckit.git.commit.sh",
            "scripts/my\\ nested\\ dir/my\\ speckit.git.commit.sh",
            "my\\ dir/speckit.git.commit.sh",
            "my\\ /speckit.git.commit.sh",
            "scripts/\\ speckit.git.commit.sh",
            "C:\\my\\ speckit.git.commit.ps1",
            "`scripts/my\\ speckit.git.commit.sh`",
        ):
            assert hyphenate_command_refs(preserved) == preserved

        assert (
            hyphenate_command_refs(
                "[Run speckit.git.commit](<scripts/my speckit.git.commit.sh>)"
            )
            == "[Run speckit-git-commit](<scripts/my speckit.git.commit.sh>)"
        )
        assert (
            hyphenate_command_refs(
                '[Run script](<scripts/my speckit.git.commit.sh> "run speckit.git.commit")'
            )
            == '[Run script](<scripts/my speckit.git.commit.sh> "run speckit-git-commit")'
        )
        assert (
            hyphenate_command_refs(
                "[Run scripts/a.sh or speckit.git.commit](<scripts/my speckit.git.commit.sh>)"
            )
            == "[Run scripts/a.sh or speckit-git-commit](<scripts/my speckit.git.commit.sh>)"
        )
        assert hyphenate_command_refs("[Run](</speckit.git.commit>)") == "[Run](</speckit-git-commit>)"
        assert hyphenate_command_refs("[Run](<speckit.git.commit>)") == "[Run](<speckit.git.commit>)"
        assert hyphenate_command_refs("Use <speckit.git.commit>") == "Use <speckit-git-commit>"
        assert (
            hyphenate_command_refs("Run scripts/my\\ speckit.git.commit.sh then speckit.plan")
            == "Run scripts/my\\ speckit.git.commit.sh then speckit-plan"
        )
        assert hyphenate_command_refs("foo\\ speckit.git.commit") == "foo\\ speckit-git-commit"
        assert hyphenate_command_refs("foo\\\\ speckit.git.commit") == "foo\\\\ speckit-git-commit"
        assert hyphenate_command_refs("/speckit.plan\\ foo") == "/speckit-plan\\ foo"

        assert (
            hyphenate_command_refs(
                "    [run-script]: <scripts/my speckit.git.commit.sh>"
            )
            == "    [run-script]: <scripts/my speckit-git-commit-sh>"
        )
        assert (
            hyphenate_command_refs(
                ">     [run-script]: <scripts/my speckit.git.commit.sh>"
            )
            == ">     [run-script]: <scripts/my speckit-git-commit-sh>"
        )

        unclosed = "[Run](<scripts/my speckit.git.commit.sh"
        assert isinstance(hyphenate_command_refs(unclosed), str)

        t0 = time.monotonic()
        assert hyphenate_command_refs("](<" * 10_000 + " speckit.plan").endswith(
            " speckit-plan"
        )
        assert hyphenate_command_refs("](<\\<](<" * 10_000 + " speckit.plan").endswith(
            " speckit-plan"
        )
        assert hyphenate_command_refs(" [a]: <x> " * 10_000 + "speckit.plan").endswith(
            "speckit-plan"
        )
        assert hyphenate_command_refs(
            "   [a]: <scripts/x> " * 10_000 + "speckit.plan"
        ).endswith("speckit-plan")
        assert hyphenate_command_refs(
            ">" * 10_000 + " [a]: <x> " * 10_000 + "speckit.plan"
        ).endswith("speckit-plan")
        assert hyphenate_command_refs(
            "> " * 5_000 + "[a]: <scripts/x> " * 5_000 + "speckit.plan"
        ).endswith("speckit-plan")
        assert time.monotonic() - t0 < 2.0

    @pytest.mark.parametrize(
        "destination",
        ["<scripts/my speckit.git.commit.sh>", "scripts/speckit.git.commit.sh"],
    )
    @pytest.mark.parametrize(
        "link",
        [
            "[Run](\n{}\n)",
            "[Run](\n  {}\n)",
            "[Run]({}\n)",
            "[Run](\n{})",
            '[Run](\n{}\n "title")',
            '[Run]({}\n "title"\n)',
            '[Run](\n{}\n "title"\n)',
            '[Run](\n{}\n "line 1\n line 2"\n)',
            "[Run]({}\n 'line 1\n line 2'\n)",
            "[Run]({}\n (line 1\n line 2)\n)",
            '[Run]({} "line 1\n line 2"\n)',
            '[Run]({}\n "line \\"1\\"\n line 2"\n)',
            "> - [Run](\n>   {}\n>   )",
            '> - [Run](\n>   {}\n>   "line 1\n>   line 2"\n>   )',
            "[run]:\n  {}",
            "> [run]:\n>   {}",
            "1. [run]:\n   {}",
        ],
    )
    def test_multiline_markdown_link_destinations(self, destination, link):
        link = link.format(destination)
        assert hyphenate_command_refs(f"{link}\nRun speckit.plan\n") == (
            f"{link}\nRun speckit-plan\n"
        )

    @pytest.mark.parametrize(
        "prefix",
        ["[run]:\n\n", "[run]:\nRun ", "[Run](\n"],
    )
    def test_multiline_markdown_link_context_does_not_leak(self, prefix):
        assert hyphenate_command_refs(
            f"{prefix}<scripts/my speckit.git.commit.sh>\nRun speckit.plan"
        ) == (
            f"{prefix}<scripts/my speckit-git-commit-sh>\nRun speckit-plan"
        )

    def test_multiline_markdown_links_still_rewrite_prose(self):
        assert hyphenate_command_refs("[run]:\n  speckit.plan") == "[run]:\n  speckit-plan"
        assert hyphenate_command_refs(
            '[Run speckit.plan](\n <scripts/my speckit.git.commit.sh> "Use speckit.plan"\n)'
        ) == '[Run speckit-plan](\n <scripts/my speckit.git.commit.sh> "Use speckit-plan"\n)'

    @pytest.mark.parametrize("title", ['"', "'", "("])
    def test_multiline_markdown_title_rewrites_prose(self, title):
        closer = ")" if title == "(" else title
        text = (
            "[Run speckit.plan](\n<scripts/my speckit.git.commit.sh>\n"
            f" {title}Use speckit.plan\n then speckit.plan{closer}\n)\nRun speckit.plan"
        )
        assert hyphenate_command_refs(text) == text.replace("speckit.plan", "speckit-plan")

    @pytest.mark.parametrize(
        "tail",
        [
            '\n "unclosed\nRun speckit.plan',
            '\n "title"\nRun speckit.plan',
            '\n "title"\n\n)\nRun speckit.plan',
            '\n "line 1\n\n line 2"\n)\nRun speckit.plan',
            '\n "unclosed )\nRun speckit.plan',
        ],
    )
    def test_invalid_multiline_markdown_title_does_not_preserve_destination(self, tail):
        text = "[Run](<scripts/my speckit.git.commit.sh>" + tail
        assert hyphenate_command_refs(text) == text.replace(
            "speckit.git.commit.sh", "speckit-git-commit-sh"
        ).replace("speckit.plan", "speckit-plan")

    def test_long_multiline_markdown_title(self):
        text = '[Run](<scripts/my speckit.git.commit.sh>\n "' + "line speckit.plan\n" * 1000
        text += 'end"\n)\nRun speckit.plan'
        assert hyphenate_command_refs(text) == text.replace("speckit.plan", "speckit-plan")

    @pytest.mark.parametrize(
        ("source_id", "extension_id"),
        [
            ("git", "git"),
            ("my-preset", None),
        ],
    )
    def test_registrar_preserves_bare_angle_dest_and_rewrites_escaped_slash_command(
        self, tmp_path, source_id, extension_id
    ):
        """Both extension and preset registration keep bare <file> link destinations and hyphenate \\/speckit.*."""
        text = self._register_junie_command(
            tmp_path,
            source_id,
            (
                "Read [Guide](<my speckit.git.commit.md>) and [Spaced]( <my speckit.git.commit.md> ).\n"
                "Open [Bare](speckit.git.commit.md) or [Slash](/speckit.git.commit).\n"
                "[Ref]: <my speckit.git.commit.md>\n"
                "[guide]: speckit.git.commit.md\n"
                "Run \\/speckit.git.commit (or \\/speckit.plan) after reading.\n"
            ),
            extension_id=extension_id,
        )
        assert "[Guide](<my speckit.git.commit.md>)" in text
        assert "[Spaced]( <my speckit.git.commit.md> )" in text
        assert "[Bare](speckit.git.commit.md)" in text
        assert "[Slash](/speckit-git-commit)" in text
        assert "[Ref]: <my speckit.git.commit.md>" in text
        assert "[guide]: speckit.git.commit.md" in text
        assert "speckit-git-commit-md" not in text
        assert "Run \\/speckit-git-commit (or \\/speckit-plan) after reading." in text

    @pytest.mark.parametrize(
        ("source_id", "extension_id", "expected_script_dir"),
        [
            ("git", "git", ".specify/extensions/git/scripts"),
            ("my-preset", None, ".specify/scripts"),
        ],
    )
    def test_registrar_preserves_angle_bracket_and_escaped_space_script_refs(
        self, tmp_path, source_id, extension_id, expected_script_dir
    ):
        """Both extension and preset registration keep angle-bracket and escaped-space script paths while hyphenating prose refs."""
        text = self._register_junie_command(
            tmp_path,
            source_id,
            (
                "[Run script](<scripts/my speckit.git.commit.sh>) and "
                "scripts/my\\ speckit.git.commit.sh.\n"
                "> [run-script]: <scripts/my speckit.git.commit.sh>\n"
                "Run speckit.plan and consult docs/setup.md alongside speckit.git.commit.\n"
            ),
            extension_id=extension_id,
        )
        assert (
            f"[Run script](<{expected_script_dir}/my speckit.git.commit.sh>)" in text
        )
        assert f"{expected_script_dir}/my\\ speckit.git.commit.sh" in text
        assert f"> [run-script]: <{expected_script_dir}/my speckit.git.commit.sh>" in text
        assert "speckit-git-commit-sh" not in text
        assert "Run speckit-plan and consult docs/setup.md alongside speckit-git-commit." in text

    def test_windows_root_relative_paths(self, tmp_path):
        """Windows root-relative backslash paths keep dots while slash-only command refs hyphenate."""
        for preserved in (
            "\\speckit.git.commit.md",
            "Open \\speckit.git.commit.md",
            '"\\speckit.git.commit.md"',
            "\\Program Files (x86)\\speckit.git.commit.md",
            "path=\\speckit.git.commit.md",
        ):
            assert hyphenate_command_refs(preserved) == preserved

        assert (
            hyphenate_command_refs("Open \\speckit.git.commit.md and run speckit.plan")
            == "Open \\speckit.git.commit.md and run speckit-plan"
        )
        assert hyphenate_command_refs("\\ speckit.git.commit") == "\\ speckit-git-commit"
        assert hyphenate_command_refs("/speckit.git.commit.md") == "/speckit-git-commit-md"

        fm_out = _hyphenate_frontmatter_refs(
            {
                "file": "\\speckit.git.commit.md",
                "note": "Open \\speckit.git.commit.md and run speckit.plan",
            }
        )
        assert fm_out == {
            "file": "\\speckit.git.commit.md",
            "note": "Open \\speckit.git.commit.md and run speckit-plan",
        }

        text = self._register_junie_command(
            tmp_path,
            "git",
            "Open \\speckit.git.commit.md and run speckit.plan.\n",
            frontmatter="root_path: '\\speckit.git.commit.md'\n",
        )
        assert "Open \\speckit.git.commit.md and run speckit-plan." in text
        assert "root_path: \\speckit.git.commit.md" in text

    def test_quoted_directory_components_before_slash(self, tmp_path):
        """Shell quoted directory components before '/' keep script dots while quoted '/speckit.*' still hyphenates."""
        for preserved in (
            'bash ".specify/extensions/git/scripts"/speckit.git.commit.sh',
            "bash '.specify/extensions/git/scripts'/speckit.git.commit.sh",
            'bash ".specify/extensions/git/scripts/"speckit.git.commit.sh',
            "bash '.specify/extensions/git/scripts/'speckit.git.commit.sh",
            'bash "my speckit.dir"/speckit.git.commit.sh',
            "bash 'my speckit.dir'/speckit.git.commit.sh",
            'bash "$REPO_ROOT"/speckit.git.commit.sh',
            'bash "dir\\"quoted"/speckit.git.commit.sh',
            'scripts/"sub dir"/speckit.git.commit.sh',
            'bash ".specify/extensions/git/scripts"/"my speckit.git.commit.sh"',
            'sh: \'bash ".specify/extensions/git/scripts"/speckit.git.commit.sh\'',
        ):
            assert hyphenate_command_refs(preserved) == preserved

        assert (
            hyphenate_command_refs(
                'Run "/speckit.plan" and \'/speckit.tasks\' then bash ".specify/extensions/git/scripts"/speckit.git.commit.sh'
            )
            == 'Run "/speckit-plan" and \'/speckit-tasks\' then bash ".specify/extensions/git/scripts"/speckit.git.commit.sh'
        )
        assert (
            hyphenate_command_refs("Don't run '/speckit.plan' before '/speckit.tasks'")
            == "Don't run '/speckit-plan' before '/speckit-tasks'"
        )
        assert hyphenate_command_refs('""/speckit.plan') == '""/speckit-plan'
        assert hyphenate_command_refs('" "/speckit.plan') == '" "/speckit-plan'
        assert hyphenate_command_refs('echo \\"/speckit.plan') == 'echo \\"/speckit-plan'

        text = self._register_junie_command(
            tmp_path,
            "git",
            'Run "/speckit.plan" then bash ".specify/extensions/git/scripts"/speckit.git.commit.sh '
            'and bash ".specify/extensions/git/scripts/"speckit.git.commit.sh '
            "and bash '.specify/extensions/git/scripts/'speckit.git.commit.sh.\n",
        )
        assert 'Run "/speckit-plan"' in text
        assert 'bash ".specify/extensions/git/scripts"/speckit.git.commit.sh' in text
        assert 'bash ".specify/extensions/git/scripts/"speckit.git.commit.sh' in text
        assert "bash '.specify/extensions/git/scripts/'speckit.git.commit.sh" in text
        assert "speckit-git-commit-sh" not in text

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
