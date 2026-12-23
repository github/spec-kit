"""Tests for CommandRegistrar directory traversal guards around issue #2229."""

import errno
from pathlib import Path

import pytest

from specify_cli.agents import CommandRegistrar
from specify_cli._utils import relative_extension_path_violation


TRAVERSAL_PAYLOADS = [
    "../pwned",
    "../../etc/passwd",
    "subdir/../../escape",
    "link/../victim",
    "/absolute/evil",
    "NUL",
    "name:stream",
    "x?y",
    "trailing.",
    "group\\run",
]


def _write_source(ext_dir: Path) -> Path:
    ext_dir.mkdir(parents=True, exist_ok=True)
    (ext_dir / "commands").mkdir(exist_ok=True)
    (ext_dir / "commands" / "cmd.md").write_text(
        "---\ndescription: test\n---\n\nbody\n", encoding="utf-8"
    )
    return ext_dir


def _cmd(name: str, aliases: list[str] | None = None) -> dict[str, object]:
    return {
        "name": name,
        "file": "commands/cmd.md",
        "aliases": list(aliases or []),
    }


def _project_and_source(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    ext_dir = _write_source(tmp_path / "ext-src")
    return project, ext_dir


def _assert_no_stray_files(tmp_root: Path, marker: str) -> None:
    """Fail if a file matching ``marker`` exists outside the project tree."""
    stray = [
        p for p in tmp_root.rglob("*")
        if p.is_file() and marker in p.name and "project" not in p.parts
    ]
    assert stray == [], (
        f"Traversal payload leaked files outside the project tree: {stray}"
    )


class TestPrimaryCommandTraversal:
    """Primary command names must not escape the agent's commands directory."""

    @pytest.mark.parametrize("bad_name", TRAVERSAL_PAYLOADS)
    def test_gemini_rejects_traversal_in_primary_name(self, tmp_path, bad_name):
        project, ext_dir = _project_and_source(tmp_path)
        (project / ".gemini" / "commands").mkdir(parents=True)

        registrar = CommandRegistrar()
        with pytest.raises(ValueError, match="escapes|outside|Invalid"):
            registrar.register_commands(
                "gemini", [_cmd(bad_name)], "myext", ext_dir, project
            )

        _assert_no_stray_files(tmp_path, Path(bad_name).name.replace("/", ""))

    @pytest.mark.parametrize("bad_name", TRAVERSAL_PAYLOADS)
    def test_copilot_rejects_traversal_in_primary_name(self, tmp_path, bad_name):
        project, ext_dir = _project_and_source(tmp_path)
        (project / ".github" / "agents").mkdir(parents=True)
        (project / ".github" / "prompts").mkdir(parents=True)

        registrar = CommandRegistrar()
        with pytest.raises(ValueError, match="escapes|outside|Invalid"):
            registrar.register_commands(
                "copilot", [_cmd(bad_name)], "myext", ext_dir, project
            )

        _assert_no_stray_files(tmp_path, Path(bad_name).name.replace("/", ""))


class TestAliasTraversal:
    """Free-form aliases must not escape commands_dir (regression for b67b285)."""

    @pytest.mark.parametrize("bad_alias", TRAVERSAL_PAYLOADS)
    def test_gemini_rejects_traversal_in_alias(self, tmp_path, bad_alias):
        project, ext_dir = _project_and_source(tmp_path)
        commands_dir = project / ".gemini" / "commands"
        commands_dir.mkdir(parents=True)

        registrar = CommandRegistrar()
        with pytest.raises(ValueError, match="escapes|outside|Invalid"):
            registrar.register_commands(
                "gemini",
                [_cmd("speckit.myext.ok", [bad_alias])],
                "myext",
                ext_dir,
                project,
            )

        _assert_no_stray_files(tmp_path, Path(bad_alias).name.replace("/", ""))
        assert list(commands_dir.rglob("*")) == []

    @pytest.mark.parametrize("bad_alias", TRAVERSAL_PAYLOADS)
    def test_copilot_rejects_traversal_in_alias(self, tmp_path, bad_alias):
        project, ext_dir = _project_and_source(tmp_path)
        agents_dir = project / ".github" / "agents"
        prompts_dir = project / ".github" / "prompts"
        agents_dir.mkdir(parents=True)
        prompts_dir.mkdir(parents=True)

        registrar = CommandRegistrar()
        with pytest.raises(ValueError, match="escapes|outside|Invalid"):
            registrar.register_commands(
                "copilot",
                [_cmd("speckit.myext.ok", [bad_alias])],
                "myext",
                ext_dir,
                project,
            )

        _assert_no_stray_files(tmp_path, Path(bad_alias).name.replace("/", ""))
        assert list(agents_dir.rglob("*")) == []
        assert list(prompts_dir.rglob("*")) == []


class TestCopilotPromptTraversal:
    """`write_copilot_prompt` is a public static method — guard it directly."""

    @pytest.mark.parametrize("bad_name", TRAVERSAL_PAYLOADS)
    def test_rejects_traversal_names(self, tmp_path, bad_name):
        project = tmp_path / "project"
        (project / ".github" / "prompts").mkdir(parents=True)

        with pytest.raises(ValueError, match="escapes|outside|Invalid"):
            CommandRegistrar.write_copilot_prompt(project, bad_name)

        _assert_no_stray_files(tmp_path, Path(bad_name).name.replace("/", ""))

    @staticmethod
    def _symlink_or_skip(link: Path, target: Path, *, directory: bool = False) -> None:
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlinks unavailable: {exc}")

    def test_refuses_symlinked_prompt_file_outside_project(self, tmp_path):
        project = tmp_path / "project"
        prompts_dir = project / ".github" / "prompts"
        prompts_dir.mkdir(parents=True)
        outside = tmp_path / "outside.txt"
        outside.write_text("keep me\n", encoding="utf-8")
        self._symlink_or_skip(prompts_dir / "speckit.demo.run.prompt.md", outside)

        with pytest.raises(ValueError, match="[Ss]ymlink"):
            CommandRegistrar.write_copilot_prompt(project, "speckit.demo.run")

        assert outside.read_text(encoding="utf-8") == "keep me\n"

    def test_refuses_symlinked_prompts_directory_outside_project(self, tmp_path):
        project = tmp_path / "project"
        (project / ".github").mkdir(parents=True)
        outside_dir = tmp_path / "outside-prompts"
        outside_dir.mkdir()
        self._symlink_or_skip(
            project / ".github" / "prompts", outside_dir, directory=True
        )

        with pytest.raises(ValueError, match="[Ss]ymlink"):
            CommandRegistrar.write_copilot_prompt(project, "speckit.demo.run")

        assert list(outside_dir.iterdir()) == []

    def test_writes_prompt_when_no_symlinks(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()

        CommandRegistrar.write_copilot_prompt(project, "speckit.demo.run")

        prompt = project / ".github" / "prompts" / "speckit.demo.run.prompt.md"
        assert prompt.read_text(encoding="utf-8") == "---\nagent: speckit.demo.run\n---\n"

    def test_refuses_escaping_prompt_symlink_even_when_allow_symlinks_enabled(self, tmp_path):
        import json

        project = tmp_path / "project"
        (project / ".specify").mkdir(parents=True)
        (project / ".specify" / "init-options.json").write_text(
            json.dumps({"allow_symlinks": True}), encoding="utf-8"
        )
        prompts_dir = project / ".github" / "prompts"
        prompts_dir.mkdir(parents=True)
        outside = tmp_path / "outside.txt"
        outside.write_text("keep me\n", encoding="utf-8")
        self._symlink_or_skip(prompts_dir / "speckit.demo.run.prompt.md", outside)

        with pytest.raises(ValueError, match="outside root"):
            CommandRegistrar.write_copilot_prompt(project, "speckit.demo.run")

        assert outside.read_text(encoding="utf-8") == "keep me\n"

    def test_register_commands_passes_explicit_file_helper_to_copilot_prompt(self, tmp_path):
        from specify_cli.file_helper import FileHelper

        project, ext_dir = _project_and_source(tmp_path)
        (project / ".github" / "agents").mkdir(parents=True)
        prompts_dir = project / ".github" / "prompts"
        prompts_dir.mkdir(parents=True)
        contained = project / ".github" / "contained.prompt.md"
        contained.write_text("before\n", encoding="utf-8")
        self._symlink_or_skip(prompts_dir / "speckit.myext.ok.prompt.md", contained)

        registrar = CommandRegistrar()
        with FileHelper(project, allow_symlinks=True) as files:
            registered = registrar.register_commands(
                "copilot",
                [_cmd("speckit.myext.ok")],
                "myext",
                ext_dir,
                project,
                files=files,
            )

        assert registered == ["speckit.myext.ok"]
        assert contained.read_text(encoding="utf-8") == "---\nagent: speckit.myext.ok\n---\n"


ABS_OUTSIDE = "__ABS_OUTSIDE__"

FILE_FIELD_PAYLOADS = [
    "../outside.txt",
    "../../outside.txt",
    "commands/../../outside.txt",
    "C:outside.txt",
    ABS_OUTSIDE,
]


def _resolve_payload(bad_file: str, outside_file: Path) -> str:
    """Map the absolute-path sentinel to the real, existing outside file.

    Using the temp file's own absolute path (instead of ``/etc/passwd``)
    guarantees the file exists on every platform — so the test fails if the
    absolute-path guard regresses, rather than passing because the target
    happens not to exist (e.g. on Windows runners).
    """
    return str(outside_file) if bad_file == ABS_OUTSIDE else bad_file


def _assert_no_marker_leak(project: Path, marker: str) -> None:
    """Fail if ``marker`` content was written into any file under ``project``."""
    leaked = [
        p for p in project.rglob("*")
        if p.is_file() and marker in p.read_text(encoding="utf-8", errors="ignore")
    ]
    assert leaked == [], f"Outside file leaked into generated command: {leaked}"


class TestCommandFileTraversal:
    """The manifest ``file`` field must not read files outside source_dir.

    Regression for GHSA-w5fv-7w9x-7fc5: ``register_commands`` read
    ``source_dir / cmd_file`` with no containment check, so a manifest with
    a traversal (``file: ../../../outside.txt``) or an absolute path read an
    arbitrary host file verbatim into the generated agent command.
    """

    @pytest.mark.parametrize("bad_file", FILE_FIELD_PAYLOADS)
    def test_claude_skips_traversal_in_file_field(self, tmp_path, bad_file):
        project, ext_dir = _project_and_source(tmp_path)
        (project / ".claude" / "skills").mkdir(parents=True)

        outside_file = tmp_path / "outside.txt"
        outside_file.write_text("OUTSIDE-FILE-MARKER", encoding="utf-8")

        registrar = CommandRegistrar()
        registered = registrar.register_commands(
            "claude",
            [{"name": "speckit.myext.hello", "file": _resolve_payload(bad_file, outside_file), "aliases": []}],
            "myext",
            ext_dir,
            project,
        )

        assert registered == []
        _assert_no_marker_leak(project, "OUTSIDE-FILE-MARKER")

    @pytest.mark.parametrize("bad_file", FILE_FIELD_PAYLOADS)
    def test_gemini_skips_traversal_in_file_field(self, tmp_path, bad_file):
        project, ext_dir = _project_and_source(tmp_path)
        (project / ".gemini" / "commands").mkdir(parents=True)

        outside_file = tmp_path / "outside.txt"
        outside_file.write_text("OUTSIDE-FILE-MARKER", encoding="utf-8")

        registrar = CommandRegistrar()
        registered = registrar.register_commands(
            "gemini",
            [{"name": "speckit.myext.hello", "file": _resolve_payload(bad_file, outside_file), "aliases": []}],
            "myext",
            ext_dir,
            project,
        )

        assert registered == []
        _assert_no_marker_leak(project, "OUTSIDE-FILE-MARKER")

    @pytest.mark.parametrize("bad_value", [None, 123, "", ["x"]])
    def test_non_string_file_is_skipped(self, tmp_path, bad_value):
        """A non-string/empty ``file`` must be skipped, not raise TypeError."""
        project, ext_dir = _project_and_source(tmp_path)
        (project / ".gemini" / "commands").mkdir(parents=True)

        registrar = CommandRegistrar()
        registered = registrar.register_commands(
            "gemini",
            [{"name": "speckit.myext.hello", "file": bad_value, "aliases": []}],
            "myext",
            ext_dir,
            project,
        )

        assert registered == []

    def test_dotdot_rejected_even_when_target_is_in_bounds(self, tmp_path):
        """An in-bounds ``..`` payload is rejected by the ``..`` check itself.

        ``commands/../cmd.md`` resolves to ``ext_dir/cmd.md`` — inside
        source_dir — so the resolve()/relative_to() containment backstop would
        allow it. Creating that target file ensures the command is skipped
        because of the ``..`` rejection, not merely because the file is absent.
        """
        project, ext_dir = _project_and_source(tmp_path)
        (project / ".gemini" / "commands").mkdir(parents=True)
        (ext_dir / "cmd.md").write_text(
            "---\ndescription: test\n---\n\nbody\n", encoding="utf-8"
        )

        registrar = CommandRegistrar()
        registered = registrar.register_commands(
            "gemini",
            [{"name": "speckit.myext.hello", "file": "commands/../cmd.md", "aliases": []}],
            "myext",
            ext_dir,
            project,
        )

        assert registered == []


class TestRelativeExtensionPathPolicy:
    """Unit tests for the shared ``relative_extension_path_violation`` policy."""

    @pytest.mark.parametrize(
        "value",
        [
            "commands/hello.md",
            "hello.md",
            "a/b/c/hello.md",
        ],
    )
    def test_safe_relative_paths_have_no_violation(self, value):
        assert relative_extension_path_violation(value) is None

    @pytest.mark.parametrize(
        "value",
        [
            None,
            123,
            ["x"],
            "",
            "   ",
            " hello.md",
            "hello.md ",
            "/abs/outside.md",
            "/etc/passwd",
            "C:foo.md",
            "C:\\Windows\\system32",
            "\\\\server\\share\\x.md",
            "../escape.md",
            "commands/../../escape.md",
            "NUL",
            "commands/CON.md",
            "commands\\run.md",
            "name:stream",
            "x?y",
            "trailing.",
            "directory/",
        ],
    )
    def test_unsafe_values_report_violation(self, value):
        assert relative_extension_path_violation(value) is not None


class TestReadSkipWarning:
    """Unregisterable but in-bounds files warn instead of failing silently."""

    def test_unreadable_target_warns_and_skips(self, tmp_path):
        project, ext_dir = _project_and_source(tmp_path)
        (project / ".gemini" / "commands").mkdir(parents=True)
        (ext_dir / "cmd.md").write_bytes(b"\xff\xfe\x00\x80bad")

        registrar = CommandRegistrar()
        with pytest.warns(UserWarning):
            registered = registrar.register_commands(
                "gemini",
                [{"name": "speckit.myext.hello", "file": "cmd.md", "aliases": []}],
                "myext",
                ext_dir,
                project,
            )

        assert registered == []

    def test_symlinked_subdir_under_commands_dir_is_preserved(self, tmp_path):
        """Lexical check must not block legitimately symlinked sub-directories.

        Teams sometimes symlink shared skills into their agent commands dir
        (e.g. ``.gemini/commands/shared -> /team/shared-commands``). The
        guard is purely lexical, so such a setup continues to work even though
        the resolved target lives outside commands_dir on disk.
        """
        project, ext_dir = _project_and_source(tmp_path)
        commands_dir = project / ".gemini" / "commands"
        commands_dir.mkdir(parents=True)

        external_shared = tmp_path / "external-shared"
        external_shared.mkdir()
        try:
            (commands_dir / "shared").symlink_to(
                external_shared, target_is_directory=True
            )
        except OSError as exc:
            if exc.errno in {errno.EPERM, errno.EACCES}:
                pytest.skip("symlink creation is not permitted in this environment")
            raise

        registrar = CommandRegistrar()
        registered = registrar.register_commands(
            "gemini",
            [_cmd("shared/hello")],
            "myext",
            ext_dir,
            project,
        )

        assert registered == ["shared/hello"]
        assert (external_shared / "hello.toml").exists()

    def test_safe_command_and_alias_still_register(self, tmp_path):
        project, ext_dir = _project_and_source(tmp_path)
        (project / ".claude" / "skills").mkdir(parents=True)

        registrar = CommandRegistrar()
        registered = registrar.register_commands(
            "claude",
            [_cmd("speckit.myext.hello", ["speckit.myext.hi"])],
            "myext",
            ext_dir,
            project,
        )

        assert "speckit.myext.hello" in registered
        assert "speckit.myext.hi" in registered
        assert (
            project
            / ".claude"
            / "skills"
            / "speckit-myext-hello"
            / "SKILL.md"
        ).exists()
        assert (
            project
            / ".claude"
            / "skills"
            / "speckit-myext-hi"
            / "SKILL.md"
        ).exists()

    def test_copilot_nested_alias_creates_companion_prompt(self, tmp_path):
        project, ext_dir = _project_and_source(tmp_path)
        agents_dir = project / ".github" / "agents"
        agents_dir.mkdir(parents=True)

        registrar = CommandRegistrar()
        registered = registrar.register_commands(
            "copilot",
            [_cmd("speckit.myext.hello", ["group/run"])],
            "myext",
            ext_dir,
            project,
        )

        assert registered == ["speckit.myext.hello", "group/run"]
        assert (agents_dir / "group" / "run.agent.md").is_file()
        assert (
            project
            / ".github"
            / "prompts"
            / "group"
            / "run.prompt.md"
        ).is_file()

    def test_copilot_unregister_removes_commands_aliases_and_prompts(self, tmp_path):
        project, ext_dir = _project_and_source(tmp_path)
        agents_dir = project / ".github" / "agents"
        agents_dir.mkdir(parents=True)

        registrar = CommandRegistrar()
        registered = registrar.register_commands(
            "copilot",
            [_cmd("speckit.myext.hello", ["group/run"])],
            "myext",
            ext_dir,
            project,
        )

        expected_commands = ["speckit.myext.hello", "group/run"]
        assert registered == expected_commands
        for command_name in expected_commands:
            assert (agents_dir / f"{command_name}.agent.md").is_file()
            assert (
                project
                / ".github"
                / "prompts"
                / f"{command_name}.prompt.md"
            ).is_file()

        registrar.unregister_commands({"copilot": registered}, project)

        for command_name in expected_commands:
            assert not (agents_dir / f"{command_name}.agent.md").exists()
            assert not (
                project
                / ".github"
                / "prompts"
                / f"{command_name}.prompt.md"
            ).exists()


def test_prompt_write_rechecks_target_and_removal_only_unlinks_prompt(tmp_path: Path) -> None:
    from specify_cli.agents import CommandRegistrar
    from specify_cli.file_helper import FileHelper
    from specify_cli.integrations._file_changes import unlink
    from specify_cli.integrations._refresh import protect_edits, refresh_files, track_refresh
    from tests.specify_cli.integrations._helpers import _symlink_or_skip

    project = tmp_path.resolve()
    prompt = project / ".github/prompts/speckit.demo.prompt.md"
    prompt.parent.mkdir(parents=True)
    target = project / "edited.md"
    target.write_bytes(b"local edits")
    with track_refresh(), FileHelper(project, allow_symlinks=True) as files, refresh_files(files):
        protect_edits(project, {"edited.md"})
        files.preflight_write(prompt)
        _symlink_or_skip(prompt, target)
        with pytest.raises(OSError, match="Preserving local edits"):
            CommandRegistrar.write_copilot_prompt(project, "speckit.demo", files=files)
        unlink(prompt)
        assert not prompt.is_symlink()
        assert target.read_bytes() == b"local edits"
