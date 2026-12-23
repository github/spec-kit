"""Tests for CodexIntegration."""

import errno
import os
import shutil
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from specify_cli.integrations import get_integration
from specify_cli.integrations.base import (
    DispatchSettingsError,
    effective_dispatch_settings,
)
from specify_cli.extensions import CORE_COMMAND_NAMES
from specify_cli.integrations.manifest import IntegrationManifest
from specify_cli.workflows.base import StepContext, StepStatus
from specify_cli.workflows.step.command import CommandStep
from specify_cli.workflows.step.prompt import PromptStep

from .test_integration_base_skills import SkillsIntegrationTests

REPO_ROOT = Path(__file__).resolve().parents[2]


def _access(path: Path):
    """The POSIX permission bits, or on Windows the access-control list as SDDL."""
    if os.name != "nt":
        return stat.S_IMODE(path.stat().st_mode)
    import ctypes
    from ctypes import wintypes

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    get = advapi.GetNamedSecurityInfoW
    get.argtypes = [
        wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID,
        wintypes.LPVOID, wintypes.LPVOID, ctypes.POINTER(ctypes.c_void_p),
    ]
    get.restype = wintypes.DWORD
    descriptor = ctypes.c_void_p()
    code = get(str(path), 1, 0x4, None, None, None, None, ctypes.byref(descriptor))  # SE_FILE_OBJECT, DACL
    if code:
        raise ctypes.WinError(code)
    return _sddl_of(descriptor)


def _is_policy_write(rel, skill: str) -> bool:
    """Whether a ``create_bytes`` call writes ``skill``'s policy, staged beside it or not."""
    posix = Path(rel).as_posix()
    return f"{skill}/agents/" in posix and posix.endswith("/openai.yaml")


def _split_dacl(sddl: str) -> tuple[str, list[str]]:
    """The DACL flags and ACEs of an SDDL string such as ``D:PAI(A;;FA;;;S-1-...)``."""
    import re

    match = re.search(r"D:([A-Z]*)((?:\([^)]*\))*)", sddl)
    assert match, sddl
    return match.group(1), re.findall(r"\([^)]*\)", match.group(2))


def _canonical_sddl(sddl: str) -> str:
    """``sddl`` as Windows writes it back, so aliases such as ``WD`` compare equal."""
    import ctypes
    from ctypes import wintypes

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), wintypes.LPVOID,
    ]
    convert.restype = wintypes.BOOL
    descriptor = ctypes.c_void_p()
    if not convert(sddl, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    return _sddl_of(descriptor)


def _sddl_of(descriptor) -> str:
    """The DACL of a ``LocalAlloc``ed security descriptor as SDDL; frees it."""
    import ctypes
    from ctypes import wintypes

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    to_text = advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW
    to_text.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(wintypes.LPWSTR), wintypes.LPVOID,
    ]
    to_text.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    dacl = 0x4  # DACL_SECURITY_INFORMATION
    try:
        text = wintypes.LPWSTR()
        if not to_text(descriptor, 1, dacl, ctypes.byref(text), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return text.value
        finally:
            kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    finally:
        kernel.LocalFree(descriptor)


class TestCodexIntegration(SkillsIntegrationTests):
    KEY = "codex"
    FOLDER = ".agents/"
    COMMANDS_SUBDIR = "skills"
    REGISTRAR_DIR = ".agents/skills"

class TestCodexInitFlow:
    """--integration codex creates expected files."""

    def test_integration_codex_creates_skills(self, tmp_path):
        """--integration codex should create skills in .agents/skills."""
        from typer.testing import CliRunner
        from specify_cli import app

        runner = CliRunner()
        target = tmp_path / "test-proj"
        result = runner.invoke(app, ["init", str(target), "--integration", "codex", "--ignore-agent-tools", "--script", "sh"])

        assert result.exit_code == 0, f"init --integration codex failed: {result.output}"
        assert (target / ".agents" / "skills" / "speckit-plan" / "SKILL.md").exists()

    def test_plan_skill_has_no_context_placeholder(self, tmp_path):
        """The core plan skill must not carry a context-file placeholder —
        agent context files are owned by the opt-in agent-context extension."""
        target = tmp_path / "test-proj"
        target.mkdir()

        integration = get_integration("codex")
        manifest = IntegrationManifest("codex", target)
        integration.setup(target, manifest, script_type="sh")

        plan_skill = target / ".agents" / "skills" / "speckit-plan" / "SKILL.md"
        content = plan_skill.read_text(encoding="utf-8")
        assert "__CONTEXT_FILE__" not in content

    def test_plan_skill_ignores_extension_config(self, tmp_path):
        """The extension config must not influence rendered commands: the CLI
        no longer reads any context-file metadata when rendering."""
        import yaml

        target = tmp_path / "test-proj"
        target.mkdir()
        ext_cfg = (
            target
            / ".specify"
            / "extensions"
            / "agent-context"
            / "agent-context-config.yml"
        )
        ext_cfg.parent.mkdir(parents=True, exist_ok=True)
        ext_cfg.write_text(
            yaml.safe_dump(
                {
                    "context_file": "FROM_CONFIG.md",
                    "context_files": ["FROM_CONFIG.md", "ALSO_CONFIG.md"],
                }
            ),
            encoding="utf-8",
        )

        integration = get_integration("codex")
        manifest = IntegrationManifest("codex", target)
        integration.setup(target, manifest, script_type="sh")

        plan_skill = target / ".agents" / "skills" / "speckit-plan" / "SKILL.md"
        content = plan_skill.read_text(encoding="utf-8")
        assert "FROM_CONFIG.md" not in content
        assert "ALSO_CONFIG.md" not in content
        assert "__CONTEXT_FILE__" not in content


class TestCodexHookCommandNote:
    """Verify dot-to-hyphen normalization note is injected in hook sections.

    Hook commands in ``extensions.yml`` use dotted ids like
    ``speckit.git.commit`` but Codex skills are named with hyphens
    (``speckit-git-commit``). Without this note, Codex emits
    ``/speckit.git.commit``, which does not resolve.
    """

    def test_hook_note_injected_in_skills_with_hooks(self, tmp_path):
        """Skills that have hook sections should get the normalization note."""
        i = get_integration("codex")
        m = IntegrationManifest("codex", tmp_path)
        i.setup(tmp_path, m, script_type="sh")
        specify_skill = tmp_path / ".agents/skills/speckit-specify/SKILL.md"
        assert specify_skill.exists()
        content = specify_skill.read_text(encoding="utf-8")
        assert "replace dots" in content, (
            "speckit-specify should have dot-to-hyphen hook note"
        )
        assert "constructing command invocations" in content
        assert "constructing slash commands" not in content

    def test_hook_note_not_in_skills_without_hooks(self):
        """Skills without hook sections should not get the note."""
        from specify_cli.integrations.codex import CodexIntegration

        content = "---\nname: test\ndescription: test\n---\n\nNo hooks here.\n"
        result = CodexIntegration._inject_hook_command_note(content)
        assert "replace dots" not in result

    def test_hook_note_idempotent(self):
        """Injecting the note twice should not duplicate it."""
        from specify_cli.integrations.codex import CodexIntegration

        content = (
            "---\nname: test\n---\n\n"
            "- For each executable hook, output the following based on its flag:\n"
        )
        once = CodexIntegration._inject_hook_command_note(content)
        twice = CodexIntegration._inject_hook_command_note(once)
        assert once == twice, "Hook note injection should be idempotent"

    def test_hook_note_fills_missing_repeated_instructions(self):
        """Already-noted hook sections should not suppress later sections."""
        from specify_cli.integrations.base import _HOOK_COMMAND_NOTE
        from specify_cli.integrations.codex import CodexIntegration

        content = (
            "---\nname: test\n---\n\n"
            f"{_HOOK_COMMAND_NOTE}"
            "- For each executable hook, output the following based on its flag:\n"
            "\n"
            "  - For each executable hook, output the following based on its flag:\n"
        )
        result = CodexIntegration._inject_hook_command_note(content)
        assert result.count("replace dots (`.`) with hyphens") == 2

    def test_hook_note_not_suppressed_by_unrelated_phrase(self):
        """Unrelated text should not trip the hook-note idempotence guard."""
        from specify_cli.integrations.codex import CodexIntegration

        content = (
            "---\nname: test\n---\n\n"
            "This paragraph says replace dots in a different context.\n"
            "- For each executable hook, output the following based on its flag:\n"
        )
        result = CodexIntegration._inject_hook_command_note(content)
        assert "This paragraph says replace dots in a different context." in result
        assert result.count("replace dots (`.`) with hyphens") == 1

    def test_hook_note_preserves_indentation(self):
        """The injected note should match the indentation of the target line."""
        from specify_cli.integrations.codex import CodexIntegration

        content = (
            "---\nname: test\n---\n\n"
            "   - For each executable hook, output the following\n"
        )
        result = CodexIntegration._inject_hook_command_note(content)
        lines = result.splitlines()
        note_line = [line for line in lines if "replace dots" in line][0]
        assert note_line.startswith("   "), "Note should preserve indentation"

    def test_hook_note_when_instruction_is_final_line_without_newline(self):
        """Note must not collapse onto the instruction line when the file
        ends without a trailing newline and the preceding line is not blank.
        """
        from specify_cli.integrations.codex import CodexIntegration

        # No blank line before the instruction and no trailing newline:
        # this is the case where the captured ``eol`` is empty and the
        # captured indent is also empty, so a missing line separator would
        # cause the note and instruction to collapse onto one line.
        content = (
            "---\nname: test\n---\n"
            "Body line\n"
            "- For each executable hook, output the following"
        )
        result = CodexIntegration._inject_hook_command_note(content)
        lines = result.splitlines()
        note_line_idx = next(
            i for i, line in enumerate(lines) if "replace dots" in line
        )
        instruction_line_idx = next(
            i for i, line in enumerate(lines)
            if line.lstrip().startswith("- For each executable hook")
        )
        assert note_line_idx < instruction_line_idx, (
            "Note must appear before the instruction"
        )
        assert "For each executable hook" not in lines[note_line_idx], (
            "Note and instruction must not be on the same line"
        )


class TestCodexNoModelInvocationOption:
    """``--integration-options="--no-model-invocation"`` opts core skills out of implicit invocation (#2654)."""

    @staticmethod
    def _policy(skill_dir):
        import yaml

        return yaml.safe_load((skill_dir / "agents" / "openai.yaml").read_text(encoding="utf-8"))

    def test_options_include_no_model_invocation_flag(self):
        opts = get_integration("codex").options()
        matching = [o for o in opts if o.name == "--no-model-invocation"]
        assert len(matching) == 1
        assert matching[0].is_flag is True
        assert matching[0].default is False

    def test_setup_with_option_writes_policy_for_core_skills(self, tmp_path):
        i = get_integration("codex")
        m = IntegrationManifest("codex", tmp_path)
        created = i.setup(
            tmp_path, m, parsed_options={"no_model_invocation": True}, script_type="sh"
        )
        skill_files = [f for f in created if f.name == "SKILL.md"]
        assert len(skill_files) > 0
        for f in skill_files:
            assert self._policy(f.parent) == {"policy": {"allow_implicit_invocation": False}}, f.parent.name
        yamls = [f for f in created if f.name == "openai.yaml"]
        assert len(yamls) == len(skill_files)
        assert all(
            y.relative_to(tmp_path).as_posix() in m.files for y in yamls
        )

    def test_setup_without_option_writes_no_policy(self, tmp_path):
        i = get_integration("codex")
        created = i.setup(tmp_path, IntegrationManifest("codex", tmp_path), script_type="sh")
        assert not [f for f in created if f.name == "openai.yaml"]
        assert not list((tmp_path / ".agents" / "skills").glob("*/agents"))

    def test_extension_named_skill_dirs_are_not_core(self):
        i = get_integration("codex")
        assert i._is_core_command_skill_dir("speckit-plan")
        assert not i._is_core_command_skill_dir("speckit-git-feature")
        assert not i._is_core_command_skill_dir("plan")

    def test_cli_rejects_value_for_flag(self, tmp_path):
        import os

        from typer.testing import CliRunner
        from specify_cli import app

        project = tmp_path / "codex-bad-option"
        project.mkdir()
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = CliRunner().invoke(
                app,
                ["init", "--here", "--integration", "codex", "--integration-options",
                 "--no-model-invocation=yes", "--script", "sh", "--ignore-agent-tools"],
                catch_exceptions=False,
            )
        finally:
            os.chdir(old_cwd)
        assert result.exit_code != 0
        assert "does not accept a value" in result.output
        assert not (project / ".agents" / "skills").exists()

    def test_option_persists_across_upgrade_and_clearing_removes_policy(self, tmp_path):
        import json

        from tests.specify_cli.integrations._helpers import _init_project, _run_in_project

        project = _init_project(tmp_path, "codex", "--no-model-invocation")
        skills_dir = project / ".agents" / "skills"
        policies = sorted(skills_dir.glob("*/agents/openai.yaml"))
        assert len(policies) > 0
        state = json.loads((project / ".specify" / "integration.json").read_text(encoding="utf-8"))
        assert state["integration_settings"]["codex"]["parsed_options"] == {"no_model_invocation": True}

        result = _run_in_project(project, ["integration", "upgrade", "codex", "--force"])
        assert result.exit_code == 0, result.output
        assert sorted(skills_dir.glob("*/agents/openai.yaml")) == policies

        result = _run_in_project(
            project,
            ["integration", "upgrade", "codex", "--force", "--integration-options", ""],
        )
        assert result.exit_code == 0, result.output
        assert not list(skills_dir.glob("*/agents/openai.yaml"))
        manifest = (project / ".specify" / "integrations" / "codex.manifest.json").read_text(encoding="utf-8")
        assert "openai.yaml" not in manifest

    def test_extension_skills_have_no_policy_after_upgrade(self, tmp_path):
        from tests.specify_cli.integrations._helpers import _init_project, _run_in_project

        project = _init_project(tmp_path, "codex", "--no-model-invocation")
        result = _run_in_project(
            project, ["extension", "add", "--dev", str(REPO_ROOT / "extensions" / "git")]
        )
        assert result.exit_code == 0, result.output
        result = _run_in_project(project, ["integration", "upgrade", "codex", "--force"])
        assert result.exit_code == 0, result.output
        skills_dir = project / ".agents" / "skills"
        git_skills = sorted(skills_dir.glob("speckit-git-*/SKILL.md"))
        assert git_skills, "git extension skills were not generated"
        for f in git_skills:
            assert not (f.parent / "agents").exists(), f.parent.name
        assert (skills_dir / "speckit-specify" / "agents" / "openai.yaml").exists()

    def test_existing_openai_yaml_keys_are_preserved(self, tmp_path):
        import yaml

        existing = tmp_path / ".agents" / "skills" / "speckit-plan" / "agents" / "openai.yaml"
        existing.parent.mkdir(parents=True)
        existing.write_text("interface:\n  display_name: Plan\n", encoding="utf-8")
        i = get_integration("codex")
        i.setup(
            tmp_path,
            IntegrationManifest("codex", tmp_path),
            parsed_options={"no_model_invocation": True},
            script_type="sh",
        )
        data = yaml.safe_load(existing.read_text(encoding="utf-8"))
        assert data == {
            "interface": {"display_name": "Plan"},
            "policy": {"allow_implicit_invocation": False},
        }


class TestCodexNoModelInvocationOwnership:
    """``agents/openai.yaml`` handling must never destroy user configuration (#2654)."""

    PLAN_REL = ".agents/skills/speckit-plan/agents/openai.yaml"
    POLICY = {"allow_implicit_invocation": False}

    @staticmethod
    def _setup(project, enabled=True, manifest=None):
        manifest = manifest or IntegrationManifest("codex", project)
        get_integration("codex").setup(
            project,
            manifest,
            parsed_options={"no_model_invocation": True} if enabled else None,
            script_type="sh",
        )
        return manifest

    @staticmethod
    def _init(project, *options):
        from tests.specify_cli.integrations._helpers import _run_in_project

        args = ["init", "--here", "--force", "--integration", "codex",
                "--script", "sh", "--ignore-agent-tools"]
        if options:
            args += ["--integration-options", " ".join(options)]
        result = _run_in_project(project, args)
        assert result.exit_code == 0, result.output
        return result

    @staticmethod
    def _manifest(project):
        return IntegrationManifest.load("codex", project)

    @staticmethod
    def _yaml(path):
        import yaml

        return yaml.safe_load(path.read_text(encoding="utf-8"))

    def _seed(self, project, content=b"interface:\n  display_name: Plan\n"):
        path = project / self.PLAN_REL
        path.parent.mkdir(parents=True)
        path.write_bytes(content)
        return path

    def _other_policies(self, project):
        return [
            p for p in (project / ".agents" / "skills").glob("*/agents/openai.yaml")
            if p.relative_to(project).as_posix() != self.PLAN_REL
        ]

    @pytest.mark.parametrize(
        "content",
        [
            b"interface: [unclosed\n",
            b"- not\n- a mapping\n",
            b"policy: not-a-mapping\n",
            b"\xff\xfe\x00 invalid utf-8\n",
        ],
        ids=["invalid-yaml", "list-root", "scalar-policy", "invalid-utf8"],
    )
    def test_unusable_existing_file_aborts_without_overwriting(self, tmp_path, content):
        path = self._seed(tmp_path, content)
        with pytest.raises(ValueError, match="speckit-plan/agents/openai.yaml"):
            self._setup(tmp_path)
        assert path.read_bytes() == content
        assert self._other_policies(tmp_path) == []
        assert not list((tmp_path / ".agents" / "skills").glob("*/SKILL.md"))

    def test_unreadable_existing_file_aborts_without_overwriting(self, tmp_path, monkeypatch):
        path = self._seed(tmp_path)
        original = path.read_bytes()
        from specify_cli.file_helper import FileHelper

        real_read_bytes = FileHelper.read_bytes

        def read_bytes(self, rel, *args, **kwargs):
            if Path(rel).name == "openai.yaml":
                raise PermissionError("denied")
            return real_read_bytes(self, rel, *args, **kwargs)

        monkeypatch.setattr(FileHelper, "read_bytes", read_bytes)
        with pytest.raises(ValueError, match="speckit-plan/agents/openai.yaml"):
            self._setup(tmp_path)
        monkeypatch.undo()
        assert path.read_bytes() == original

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks are unavailable")
    @pytest.mark.parametrize("linked", ["file", "agents-dir"])
    def test_symlink_outside_project_is_not_written(self, tmp_path, linked):
        project = tmp_path / "proj"
        outside = tmp_path / "outside"
        outside.mkdir()
        external = outside / "openai.yaml"
        external.write_bytes(b"interface:\n  display_name: External\n")
        agents_dir = project / ".agents" / "skills" / "speckit-plan" / "agents"
        if linked == "file":
            agents_dir.mkdir(parents=True)
            (agents_dir / "openai.yaml").symlink_to(external)
        else:
            agents_dir.parent.mkdir(parents=True)
            agents_dir.symlink_to(outside, target_is_directory=True)
        with pytest.raises(ValueError, match="symlink"):
            self._setup(project)
        assert external.read_bytes() == b"interface:\n  display_name: External\n"

    def test_existing_user_file_is_partial_and_keeps_its_keys(self, tmp_path):
        path = self._seed(tmp_path)
        manifest = self._setup(tmp_path)
        assert self._yaml(path) == {
            "interface": {"display_name": "Plan"},
            "policy": self.POLICY,
        }
        assert manifest.ownership_modes[self.PLAN_REL] == "partial"
        generated = self._other_policies(tmp_path)[0].relative_to(tmp_path).as_posix()
        assert manifest.ownership_modes[generated] == "whole"

    def test_user_file_already_disabling_implicit_invocation_is_not_claimed(self, tmp_path):
        content = b"policy:\n  allow_implicit_invocation: false\n"
        path = self._seed(tmp_path, content)
        manifest = self._setup(tmp_path)
        assert self.PLAN_REL not in manifest.files
        get_integration("codex").teardown(tmp_path, manifest)
        assert path.read_bytes() == content

    def test_teardown_removes_only_the_managed_policy_from_user_file(self, tmp_path):
        path = self._seed(tmp_path)
        manifest = self._setup(tmp_path)
        get_integration("codex").teardown(tmp_path, manifest)
        assert self._yaml(path) == {"interface": {"display_name": "Plan"}}
        assert self._other_policies(tmp_path) == []

    def test_user_file_survives_upgrade_option_clearing_and_uninstall(self, tmp_path):
        from tests.specify_cli.integrations._helpers import _run_in_project

        path = self._seed(tmp_path)
        self._init(tmp_path, "--no-model-invocation")
        assert self._manifest(tmp_path).ownership_modes[self.PLAN_REL] == "partial"

        result = _run_in_project(tmp_path, ["integration", "upgrade", "codex", "--force"])
        assert result.exit_code == 0, result.output
        assert self._manifest(tmp_path).ownership_modes[self.PLAN_REL] == "partial"
        assert self._yaml(path)["policy"] == self.POLICY

        result = _run_in_project(
            tmp_path, ["integration", "upgrade", "codex", "--force", "--integration-options", ""]
        )
        assert result.exit_code == 0, result.output
        assert self._yaml(path) == {"interface": {"display_name": "Plan"}}
        assert self._other_policies(tmp_path) == []
        assert not [k for k in self._manifest(tmp_path).files if k.endswith("openai.yaml")]

        result = _run_in_project(
            tmp_path,
            ["integration", "upgrade", "codex", "--force",
             "--integration-options", "--no-model-invocation"],
        )
        assert result.exit_code == 0, result.output
        assert self._yaml(path)["policy"] == self.POLICY

        result = _run_in_project(tmp_path, ["integration", "uninstall", "codex"])
        assert result.exit_code == 0, result.output
        assert self._yaml(path) == {"interface": {"display_name": "Plan"}}
        assert self._other_policies(tmp_path) == []

    def test_reinit_without_option_reconciles_previous_policies(self, tmp_path):
        path = self._seed(tmp_path)
        self._init(tmp_path, "--no-model-invocation")
        assert self._other_policies(tmp_path)

        self._init(tmp_path)
        assert self._yaml(path) == {"interface": {"display_name": "Plan"}}
        assert self._other_policies(tmp_path) == []
        assert not list((tmp_path / ".agents" / "skills").glob("speckit-specify/agents"))
        assert not [k for k in self._manifest(tmp_path).files if k.endswith("openai.yaml")]

    def test_clearing_option_keeps_user_edits_to_a_generated_file(self, tmp_path):
        from tests.specify_cli.integrations._helpers import _run_in_project

        self._init(tmp_path, "--no-model-invocation")
        path = tmp_path / self.PLAN_REL
        assert self._manifest(tmp_path).ownership_modes[self.PLAN_REL] == "whole"
        path.write_text(
            "interface:\n  display_name: Plan\npolicy:\n  allow_implicit_invocation: false\n",
            encoding="utf-8",
        )

        result = _run_in_project(
            tmp_path, ["integration", "upgrade", "codex", "--force", "--integration-options", ""]
        )
        assert result.exit_code == 0, result.output
        assert self._yaml(path) == {"interface": {"display_name": "Plan"}}
        assert self._other_policies(tmp_path) == []

    def test_teardown_does_not_report_cleaned_user_file_as_preserved(self, tmp_path):
        path = self._seed(tmp_path)
        manifest = self._setup(tmp_path)
        _, skipped = get_integration("codex").teardown(tmp_path, manifest)
        assert path.resolve() not in [p.resolve() for p in skipped]

    def test_setup_accepts_unresolved_project_root(self, tmp_path):
        if not hasattr(os, "symlink"):
            pytest.skip("symlinks are unavailable")
        real = tmp_path / "real"
        real.mkdir()
        link = tmp_path / "link"
        link.symlink_to(real, target_is_directory=True)
        manifest = self._setup(link)
        assert self._yaml(real / self.PLAN_REL) == {"policy": self.POLICY}
        assert self.PLAN_REL in manifest.files

    @pytest.mark.parametrize(
        "edited",
        [b"interface: [half-edited\n", b"\xff\xfe\x00 invalid utf-8\n"],
        ids=["invalid-yaml", "invalid-utf8"],
    )
    def test_clearing_option_keeps_unparseable_edit_of_generated_file(self, tmp_path, edited):
        from tests.specify_cli.integrations._helpers import _run_in_project

        self._init(tmp_path, "--no-model-invocation")
        path = tmp_path / self.PLAN_REL
        path.write_bytes(edited)

        result = _run_in_project(
            tmp_path, ["integration", "upgrade", "codex", "--force", "--integration-options", ""]
        )
        assert result.exit_code == 0, result.output
        assert path.read_bytes() == edited
        assert self._other_policies(tmp_path) == []
        # Upgrade's resync re-hashes the edit, so it must not stay ``whole``.
        assert self._manifest(tmp_path).ownership_modes[self.PLAN_REL] == "partial"

        result = _run_in_project(
            tmp_path, ["integration", "upgrade", "codex", "--force", "--integration-options", ""]
        )
        assert result.exit_code == 0, result.output
        assert path.read_bytes() == edited
        assert self._manifest(tmp_path).ownership_modes[self.PLAN_REL] == "partial"

        result = _run_in_project(tmp_path, ["integration", "uninstall", "codex"])
        assert result.exit_code == 0, result.output
        assert path.read_bytes() == edited

    def test_clearing_option_deletes_generated_file_after_cosmetic_change(self, tmp_path):
        from tests.specify_cli.integrations._helpers import _run_in_project

        self._init(tmp_path, "--no-model-invocation")
        path = tmp_path / self.PLAN_REL
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n") + b"# note\r\n")

        result = _run_in_project(tmp_path, ["integration", "upgrade", "codex", "--force"])
        assert result.exit_code == 0, result.output
        assert self._manifest(tmp_path).ownership_modes[self.PLAN_REL] == "whole"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n") + b"# note\r\n")

        self._init(tmp_path)
        assert not path.exists()
        assert self._other_policies(tmp_path) == []

    def test_teardown_strips_policy_from_edited_generated_file(self, tmp_path):
        manifest = self._setup(tmp_path)
        path = tmp_path / self.PLAN_REL
        path.write_text(
            "interface:\n  display_name: Plan\npolicy:\n  allow_implicit_invocation: false\n",
            encoding="utf-8",
        )
        get_integration("codex").teardown(tmp_path, manifest)
        assert self._yaml(path) == {"interface": {"display_name": "Plan"}}
        assert self._other_policies(tmp_path) == []

    def test_teardown_deletes_generated_file_after_cosmetic_change(self, tmp_path):
        manifest = self._setup(tmp_path)
        path = tmp_path / self.PLAN_REL
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n") + b"# note\r\n")
        get_integration("codex").teardown(tmp_path, manifest)
        assert not path.exists()

    def test_user_file_whose_policy_cannot_be_removed_stays_tracked(self, tmp_path):
        path = self._seed(tmp_path)
        self._setup(tmp_path).save()
        broken = path.read_bytes() + b"interface: [broken\n"
        path.write_bytes(broken)
        manifest = self._setup(tmp_path, enabled=False)
        assert path.read_bytes() == broken
        assert manifest.ownership_modes[self.PLAN_REL] == "partial"

    @pytest.mark.skipif(
        os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
        reason="needs POSIX permissions enforced for the current user",
    )
    def test_clearing_option_keeps_unreadable_edit_of_generated_file(self, tmp_path):
        from tests.specify_cli.integrations._helpers import _run_in_project

        self._init(tmp_path, "--no-model-invocation")
        path = tmp_path / self.PLAN_REL
        edited = b"interface:\n  display_name: Plan\npolicy:\n  allow_implicit_invocation: false\n"
        path.write_bytes(edited)
        path.chmod(0)
        try:
            result = _run_in_project(
                tmp_path, ["integration", "upgrade", "codex", "--force", "--integration-options", ""]
            )
        finally:
            path.chmod(0o644)
        assert result.exit_code == 0, result.output
        assert path.read_bytes() == edited
        assert self.PLAN_REL in self._manifest(tmp_path).files
        assert self._other_policies(tmp_path) == []

        self._init(tmp_path)
        assert self._yaml(path) == {"interface": {"display_name": "Plan"}}
        assert self.PLAN_REL not in self._manifest(tmp_path).files

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks are unavailable")
    def test_teardown_preserves_generated_file_under_symlinked_agents_dir(self, tmp_path):
        manifest = self._setup(tmp_path)
        agents_dir = (tmp_path / self.PLAN_REL).parent
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "openai.yaml").write_bytes((agents_dir / "openai.yaml").read_bytes())
        (agents_dir / "openai.yaml").unlink()
        agents_dir.rmdir()
        agents_dir.symlink_to(elsewhere, target_is_directory=True)
        content = (elsewhere / "openai.yaml").read_bytes()

        get_integration("codex").teardown(tmp_path, manifest)
        assert (elsewhere / "openai.yaml").read_bytes() == content
        assert agents_dir.is_symlink()
        assert self._other_policies(tmp_path) == []

    def test_policy_the_user_sets_after_clearing_is_never_claimed(self, tmp_path):
        from tests.specify_cli.integrations._helpers import _run_in_project

        def upgrade(options):
            result = _run_in_project(
                tmp_path, ["integration", "upgrade", "codex", "--force", "--integration-options", options]
            )
            assert result.exit_code == 0, result.output

        self._init(tmp_path, "--no-model-invocation")
        path = tmp_path / self.PLAN_REL
        path.write_text(
            "interface:\n  display_name: Plan\npolicy:\n  allow_implicit_invocation: false\n",
            encoding="utf-8",
        )
        upgrade("")
        assert self._yaml(path) == {"interface": {"display_name": "Plan"}}
        assert self.PLAN_REL not in self._manifest(tmp_path).files

        user_owned = "interface:\n  display_name: Plan\npolicy:\n  allow_implicit_invocation: false\n"
        path.write_text(user_owned, encoding="utf-8")
        upgrade("--no-model-invocation")
        assert self.PLAN_REL not in self._manifest(tmp_path).files
        upgrade("")
        assert path.read_text(encoding="utf-8") == user_owned

    def test_generated_file_that_cannot_be_deleted_stays_tracked_for_retry(self, tmp_path, monkeypatch):
        self._setup(tmp_path).save()
        path = tmp_path / self.PLAN_REL
        real_unlink = Path.unlink

        def unlink(self, *args, **kwargs):
            if self.resolve() == path.resolve():
                raise PermissionError("locked")
            return real_unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", unlink)
        manifest = self._setup(tmp_path, enabled=False)
        monkeypatch.undo()
        assert path.exists()
        assert manifest.ownership_modes[self.PLAN_REL] == "whole"
        assert self._other_policies(tmp_path) == []
        manifest.save()

        manifest = self._setup(tmp_path, enabled=False)
        assert not path.exists()
        assert self.PLAN_REL not in manifest.files

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks are unavailable")
    def test_symlinked_skills_dir_inside_project_is_rejected_before_writing(self, tmp_path):
        shared = tmp_path / "shared-skills"
        shared.mkdir()
        (tmp_path / ".agents").mkdir()
        (tmp_path / ".agents" / "skills").symlink_to(shared, target_is_directory=True)

        with pytest.raises(ValueError, match="--no-model-invocation.*symlink"):
            self._setup(tmp_path)
        assert not list(shared.rglob("*"))

        manifest = self._setup(tmp_path, enabled=False)
        assert list(shared.glob("*/SKILL.md"))
        assert not [k for k in manifest.files if k.endswith("openai.yaml")]

    @pytest.mark.parametrize(
        "junctioned", [".agents/skills", ".agents/skills/speckit-plan/agents"],
    )
    def test_reparse_point_inside_project_is_rejected_before_writing(
        self, tmp_path, monkeypatch, junctioned
    ):
        # A junction is not a symlink to ``is_symlink`` and is followed when
        # the skills directory is resolved, so the policies' lexical paths
        # would never match the files setup wrote. On other platforms the
        # attribute Windows sets on one is simulated where ``FileHelper``
        # reads it.
        import types

        linked = (tmp_path / junctioned).resolve()
        linked.mkdir(parents=True)
        real_lstat = Path.lstat

        def lstat(self, *args, **kwargs):
            info = real_lstat(self, *args, **kwargs)
            if self == linked:
                return types.SimpleNamespace(
                    st_mode=info.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
                )
            return info

        monkeypatch.setattr(Path, "lstat", lstat)
        integration = get_integration("codex")
        options = {"no_model_invocation": True}
        with pytest.raises(ValueError, match=f"--no-model-invocation.*reparse point at {junctioned}$"):
            integration.preflight_setup(tmp_path, options, script_type="sh")
        with pytest.raises(ValueError, match="--no-model-invocation.*reparse point"):
            self._setup(tmp_path)
        assert not [p for p in tmp_path.rglob("*") if p.is_file()]

    def test_unreadable_entry_on_a_policy_path_is_not_taken_as_no_reparse_point(
        self, tmp_path, monkeypatch
    ):
        from specify_cli.file_helper import FileHelper

        skills = tmp_path / ".agents" / "skills"
        skills.mkdir(parents=True)
        real_stat = FileHelper.stat

        def helper_stat(self, path):
            if (self.root / path).resolve() == skills.resolve():
                raise PermissionError(errno.EACCES, "Access is denied", str(skills))
            return real_stat(self, path)

        monkeypatch.setattr(FileHelper, "stat", helper_stat)
        with pytest.raises(ValueError, match="--no-model-invocation: could not check .agents/skills"):
            get_integration("codex").preflight_setup(
                tmp_path, {"no_model_invocation": True}, script_type="sh",
            )

    @pytest.mark.skipif(sys.platform != "win32", reason="needs Windows junctions")
    def test_junctioned_skills_dir_inside_project_is_rejected_before_writing(self, tmp_path):
        shared = tmp_path / "shared-skills"
        shared.mkdir()
        (tmp_path / ".agents").mkdir()
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(tmp_path / ".agents" / "skills"), str(shared)],
            check=True, capture_output=True,
        )
        with pytest.raises(ValueError, match="--no-model-invocation.*reparse point"):
            self._setup(tmp_path)
        assert not list(shared.rglob("*"))

    @pytest.mark.skipif(
        os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
        reason="needs POSIX permissions enforced for the current user",
    )
    def test_generated_file_unreadable_at_cleanup_is_deleted_on_retry(self, tmp_path):
        self._setup(tmp_path).save()
        path = tmp_path / self.PLAN_REL
        path.chmod(0)
        try:
            manifest = self._setup(tmp_path, enabled=False)
        finally:
            path.chmod(0o644)
        assert manifest.ownership_modes[self.PLAN_REL] == "whole"
        manifest.save()

        self._setup(tmp_path, enabled=False)
        assert not path.exists()
        assert not path.parent.exists()

    def test_cleaned_edit_of_a_former_core_policy_survives_upgrade(self, tmp_path):
        from tests.specify_cli.integrations._helpers import _run_in_project

        self._init(tmp_path)
        rel = ".agents/skills/speckit-retired/agents/openai.yaml"
        path = tmp_path / rel
        path.parent.mkdir(parents=True)
        path.write_text(
            "interface:\n  display_name: Retired\npolicy:\n  allow_implicit_invocation: false\n",
            encoding="utf-8",
        )
        manifest = self._manifest(tmp_path)
        manifest._files[rel] = "0" * 64
        manifest._ownership_modes[rel] = "whole"
        manifest.save()

        result = _run_in_project(tmp_path, ["integration", "upgrade", "codex", "--force"])
        assert result.exit_code == 0, result.output
        assert self._yaml(path) == {"interface": {"display_name": "Retired"}}
        # Once the policy is gone the file is the user's, not tracked.
        assert rel not in self._manifest(tmp_path).files

        user_owned = "interface:\n  display_name: Retired\npolicy:\n  allow_implicit_invocation: false\n"
        path.write_text(user_owned, encoding="utf-8")
        result = _run_in_project(tmp_path, ["integration", "upgrade", "codex", "--force"])
        assert result.exit_code == 0, result.output
        result = _run_in_project(tmp_path, ["integration", "uninstall", "codex"])
        assert result.exit_code == 0, result.output
        assert path.read_text(encoding="utf-8") == user_owned

    def test_directory_at_policy_path_is_not_kept_tracked(self, tmp_path):
        self._setup(tmp_path).save()
        path = tmp_path / self.PLAN_REL
        path.unlink()
        path.mkdir()
        manifest = self._setup(tmp_path, enabled=False)
        assert path.is_dir()
        assert self.PLAN_REL not in manifest.files

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks are unavailable")
    def test_symlinked_skill_dir_is_rejected_before_writing(self, tmp_path):
        shared = tmp_path / "shared-plan"
        shared.mkdir()
        skills = tmp_path / ".agents" / "skills"
        skills.mkdir(parents=True)
        (skills / "speckit-plan").symlink_to(shared, target_is_directory=True)

        with pytest.raises(ValueError, match="--no-model-invocation.*symlink"):
            self._setup(tmp_path)
        assert not list(skills.glob("*/SKILL.md"))
        assert not list(shared.iterdir())

    def test_round_trip_keeps_values_yaml_1_1_would_reinterpret(self, tmp_path):
        content = (
            "interface:\n"
            "  display_name: On\n"
            "  short_description: no\n"
            "  default_prompt: 1:30\n"
            "  brand_color: '0o12'\n"
            "  icon_small: =\n"
            "custom:\n"
            "  count: 010\n"
            "  big: 1_000\n"
            "  ratio: 1e3\n"
            "  when: 2026-01-01\n"
            "  enabled: yes\n"
        )
        path = self._seed(tmp_path, content.encode("utf-8"))
        manifest = self._setup(tmp_path)
        # The strings are written quoted, so YAML 1.1 readers see them too.
        assert self._yaml(path)["interface"]["display_name"] == "On"
        assert self._yaml(path)["custom"]["enabled"] == "yes"

        import yaml
        from specify_cli.integrations.codex._openai_yaml import Yaml12Loader

        original = yaml.load(content, Loader=Yaml12Loader)
        assert original["interface"]["display_name"] == "On"
        written = path.read_text(encoding="utf-8")
        assert yaml.load(written, Loader=Yaml12Loader) == {**original, "policy": self.POLICY}
        assert "count: 010\n" in written and "ratio: 1e3\n" in written

        get_integration("codex").teardown(tmp_path, manifest)
        assert yaml.load(path.read_text(encoding="utf-8"), Loader=Yaml12Loader) == original

    def test_round_trip_keeps_the_text_of_numbers(self, tmp_path):
        content = (
            b"interface:\n  display_name: 1.10\n  short_description: 007\n"
            b"  brand_color: 0x1F\n  default_prompt: +1\n"
            b"dependencies:\n  tools:\n  - type: mcp\n    value: docs\n"
            b"    oauth:\n      callbackPort: 8080\n"
        )
        path = self._seed(tmp_path, content)
        manifest = self._setup(tmp_path)
        assert path.read_bytes().startswith(content)
        get_integration("codex").teardown(tmp_path, manifest)
        assert path.read_bytes() == content

    @pytest.mark.parametrize("word", ["True", "TRUE", "false", "FALSE"])
    def test_round_trip_keeps_the_text_of_booleans_in_text_fields(self, tmp_path, word):
        content = (
            f"interface:\n  default_prompt: {word}\n"
            f"dependencies:\n  tools:\n  - type: mcp\n    command: {word}\n"
            f"custom: {word}\n"
        ).encode("utf-8")
        path = self._seed(tmp_path, content)
        manifest = self._setup(tmp_path)
        data = self._yaml(path)
        # serde_yaml reads a text field as the scalar's own text.
        assert data["interface"]["default_prompt"] == word
        assert data["dependencies"]["tools"][0]["command"] == word
        assert data["custom"] is (word.lower() == "true")

        path.write_bytes(content + b"policy:\n  allow_implicit_invocation: false\n")
        get_integration("codex").teardown(tmp_path, manifest)
        data = self._yaml(path)
        assert data["interface"]["default_prompt"] == word
        assert data["dependencies"]["tools"][0]["command"] == word
        assert "policy" not in data

    def test_boolean_text_field_aliased_by_the_policy_keeps_both_meanings(self, tmp_path):
        import yaml
        from specify_cli.integrations.codex._openai_yaml import Yaml12Loader

        content = b"interface:\n  default_prompt: &f FALSE\npolicy:\n  allow_implicit_invocation: *f\n"
        loaded = yaml.load(content.decode("utf-8"), Loader=Yaml12Loader)
        assert loaded["interface"]["default_prompt"] == "FALSE"
        assert loaded["policy"]["allow_implicit_invocation"] is False
        path = self._seed(tmp_path, content)
        manifest = self._setup(tmp_path)
        assert self.PLAN_REL not in manifest.files  # the user's own policy is left alone
        assert path.read_bytes() == content

    @pytest.mark.parametrize(
        ("content", "elsewhere"),
        [
            (b"interface: &i\n  default_prompt: TRUE\ncustom: *i\n", {"default_prompt": True}),
            (
                b"interface: &i\n  default_prompt: TRUE\ncustom:\n  !!merge <<: *i\n",
                {"<<": {"default_prompt": True}},
            ),
            (
                b"dependencies:\n  tools:\n  - &t\n    command: TRUE\ncustom: *t\n",
                {"command": True},
            ),
            (
                b"dependencies:\n  tools: &s\n  - command: TRUE\ncustom: *s\n",
                [{"command": True}],
            ),
            (
                b"dependencies: &d\n  tools:\n  - command: TRUE\ncustom: *d\n",
                {"tools": [{"command": True}]},
            ),
        ],
    )
    def test_alias_of_a_mapping_holding_a_text_field_keeps_its_boolean(
        self, tmp_path, content, elsewhere
    ):
        import yaml
        from specify_cli.integrations.codex._openai_yaml import Yaml12Loader

        path = self._seed(tmp_path, content)
        self._setup(tmp_path)
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=Yaml12Loader)
        assert data["custom"] == elsewhere
        assert "TRUE" in (
            data.get("interface", {}).get("default_prompt"),
            (data.get("dependencies") or {}).get("tools", [{}])[0].get("command"),
        )

    @pytest.mark.parametrize("key", ["!!merge <<", "<<"])
    def test_merge_key_is_kept_unapplied_as_codex_reads_it(self, tmp_path, key):
        # Codex applies no merges, so this file does not set the policy.
        merged = {"allow_implicit_invocation": False}
        content = f"defaults: &d {{allow_implicit_invocation: false}}\npolicy: {{{key}: *d}}\n"
        path = self._seed(tmp_path, content.encode())
        manifest = self._setup(tmp_path)
        assert self._yaml(path) == {"defaults": merged, "policy": {"<<": merged, **self.POLICY}}
        get_integration("codex").teardown(tmp_path, manifest)
        assert self._yaml(path) == {"defaults": merged, "policy": {"<<": merged}}

    @pytest.mark.parametrize("word", ["no", "No", "off", "yes", "fAlse"])
    def test_tagged_yaml11_boolean_aborts_without_overwriting(self, tmp_path, word):
        content = f"policy: {{allow_implicit_invocation: !!bool {word}}}\n".encode()
        path = self._seed(tmp_path, content)
        with pytest.raises(ValueError, match="speckit-plan/agents/openai.yaml.*tagged !!bool"):
            self._setup(tmp_path)
        assert path.read_bytes() == content
        assert self._other_policies(tmp_path) == []

    @pytest.mark.parametrize("word", ["false", "False", "FALSE"])
    def test_tagged_yaml12_boolean_is_the_users_own_policy(self, tmp_path, word):
        content = f"policy: {{allow_implicit_invocation: !!bool {word}}}\n".encode()
        path = self._seed(tmp_path, content)
        assert self.PLAN_REL not in self._setup(tmp_path).files
        assert path.read_bytes() == content

    def test_int_and_string_keys_with_the_same_text_are_both_kept(self, tmp_path):
        content = b"custom:\n  1: a\n  '1': b\n"
        path = self._seed(tmp_path, content)
        manifest = self._setup(tmp_path)
        assert self._yaml(path)["custom"] == {1: "a", "1": "b"}
        get_integration("codex").teardown(tmp_path, manifest)
        assert path.read_bytes() == content

    @pytest.mark.parametrize("content", [b"x: !!int abc\n", b"x: !!float abc\n"])
    def test_invalid_tagged_number_aborts_without_overwriting(self, tmp_path, content):
        path = self._seed(tmp_path, content)
        with pytest.raises(ValueError, match="speckit-plan/agents/openai.yaml"):
            self._setup(tmp_path)
        assert path.read_bytes() == content

    def test_schema_error_names_the_yaml_type(self, tmp_path):
        self._seed(tmp_path, b"interface: 5\n")
        with pytest.raises(ValueError, match="'interface' must be a mapping, got int$"):
            self._setup(tmp_path)

    @pytest.mark.parametrize(
        ("content", "message"),
        [
            (b"interface:\n  display_name: {en: Plan}\n", "'interface.display_name' must be text, got dict"),
            (b"interface:\n  icon_small: [a.png]\n", "'interface.icon_small' must be text, got list"),
            (b"interface:\n  icon_small: !!set {a.png}\n", "'interface.icon_small' must be text, got set"),
            (
                b"dependencies:\n  tools:\n  - type: mcp\n    value: !!set {docs}\n",
                r"'dependencies.tools\[0\].value' must be text, got set",
            ),
            (b"policy:\n  products: [codex, null]\n", r"'policy.products\[1\]' must be text, got null"),
            (b"policy:\n  products: [[codex]]\n", r"'policy.products\[0\]' must be text, got list"),
            (b"policy:\n  products: [codex, 5]\n", r"'policy.products\[1\]' must be text, got int"),
            (
                b"dependencies:\n  tools:\n  - type: mcp\n    value: [docs]\n",
                r"'dependencies.tools\[0\].value' must be text, got list",
            ),
            (
                b"dependencies:\n  tools:\n  - oauth:\n      callbackPort: 65536\n",
                r"'dependencies.tools\[0\].oauth.callbackPort' must be between 0 and 65535, got 65536",
            ),
            (
                b"dependencies:\n  tools:\n  - oauth:\n      callback_port: -1\n",
                r"'dependencies.tools\[0\].oauth.callback_port' must be between 0 and 65535, got -1",
            ),
            (
                b"dependencies:\n  tools:\n  - oauth:\n      callbackPort: '8080'\n",
                r"'dependencies.tools\[0\].oauth.callbackPort' must be an integer port, got str",
            ),
            (
                b"dependencies:\n  tools:\n  - oauth:\n      callbackPort: true\n",
                r"'dependencies.tools\[0\].oauth.callbackPort' must be an integer port, got bool",
            ),
            (
                b"dependencies:\n  tools:\n  - oauth:\n      callbackPort: 80.5\n",
                r"'dependencies.tools\[0\].oauth.callbackPort' must be an integer port, got float",
            ),
            (
                b"dependencies:\n  tools:\n  - oauth:\n      callbackPort: 1\n      callback_port: 2\n",
                r"'dependencies.tools\[0\].oauth' must not set both callbackPort and callback_port",
            ),
        ],
        ids=["display-name-mapping", "icon-list", "icon-set", "tool-value-set", "products-null-entry",
             "products-nested-list", "products-int-entry", "tool-value-list", "port-too-high", "port-negative",
             "port-string", "port-bool", "port-float", "port-both-spellings"],
    )
    def test_metadata_codex_cannot_read_aborts_without_overwriting(self, tmp_path, content, message):
        # Codex rejects the whole file for any of these, opt-out policy included.
        path = self._seed(tmp_path, content)
        with pytest.raises(ValueError, match=f"Codex would ignore this file.*{message}"):
            self._setup(tmp_path)
        assert path.read_bytes() == content
        assert self._other_policies(tmp_path) == []

    @pytest.mark.parametrize(
        "content",
        [
            b"interface:\n  display_name: 5\n  short_description: true\n  brand_color: ~\n",
            b"dependencies:\n  tools:\n  - oauth:\n      callbackPort: 0\n",
            b"dependencies:\n  tools:\n  - oauth:\n      callback_port: 65535\n",
            b"dependencies:\n  tools:\n  - oauth:\n      callbackPort: 0x1F90\n",
            b"dependencies:\n  tools:\n  - oauth:\n      callbackPort: null\n",
        ],
        ids=["scalar-text", "port-zero", "port-max-snake-case", "port-hex", "port-null"],
    )
    def test_metadata_codex_reads_is_accepted(self, tmp_path, content):
        path = self._seed(tmp_path, content)
        self._setup(tmp_path)
        assert self._yaml(path)["policy"]["allow_implicit_invocation"] is False

    @pytest.mark.parametrize(
        ("content", "field"),
        [
            (b"dependencies:\n  tools: null\n", "dependencies.tools"),
            (b"dependencies:\n  tools:\n", "dependencies.tools"),
            (b"policy:\n  products: null\n", "policy.products"),
        ],
        ids=["tools-null", "tools-empty", "products-null"],
    )
    def test_explicit_null_list_aborts_without_overwriting(self, tmp_path, content, field):
        # Codex reads both as lists that may be missing but not null, and
        # ignores the whole file, opt-out policy included, if one is null.
        path = self._seed(tmp_path, content)
        with pytest.raises(ValueError, match=f"'{field}' must be a list, got null$"):
            self._setup(tmp_path)
        assert path.read_bytes() == content
        assert self._other_policies(tmp_path) == []

    @pytest.mark.parametrize(
        "content", [b"dependencies: {}\n", b"policy:\n  allow_implicit_invocation: true\n"],
        ids=["no-tools", "no-products"],
    )
    def test_missing_list_is_accepted(self, tmp_path, content):
        path = self._seed(tmp_path, content)
        self._setup(tmp_path)
        assert self._yaml(path)["policy"]["allow_implicit_invocation"] is False

    def test_tracked_file_already_holding_the_policy_is_not_rewritten(self, tmp_path):
        path = self._seed(tmp_path)
        self._setup(tmp_path).save()
        commented = b"# my note\n" + path.read_bytes()
        path.write_bytes(commented)
        manifest = self._setup(tmp_path)
        assert path.read_bytes() == commented
        assert manifest.ownership_modes[self.PLAN_REL] == "partial"

    @pytest.mark.skipif(
        os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
        reason="needs POSIX permissions enforced for the current user",
    )
    def test_read_only_user_file_is_not_replaced(self, tmp_path):
        path = self._seed(tmp_path)
        original = path.read_bytes()
        path.chmod(0o444)
        try:
            with pytest.raises(ValueError, match="speckit-plan/agents/openai.yaml.*read-only"):
                self._setup(tmp_path)
            assert path.read_bytes() == original
            assert not list((tmp_path / ".agents" / "skills").glob("*/SKILL.md"))
        finally:
            path.chmod(0o644)

    def test_user_file_this_user_cannot_write_is_not_replaced(self, tmp_path, monkeypatch):
        # Write bits set, but owned by someone else or on a read-only mount:
        # only the access check shows that.
        from specify_cli.file_helper import FileHelper

        path = self._seed(tmp_path)
        original = path.read_bytes()
        real_access = FileHelper.access

        def access(self, rel, mode):
            if mode & os.W_OK and Path(rel).name == "openai.yaml":
                return False
            return real_access(self, rel, mode)

        monkeypatch.setattr(FileHelper, "access", access)
        with pytest.raises(ValueError, match="speckit-plan/agents/openai.yaml.*read-only"):
            get_integration("codex").preflight_setup(
                tmp_path, {"no_model_invocation": True}, script_type="sh",
            )
        with pytest.raises(ValueError, match="speckit-plan/agents/openai.yaml.*read-only"):
            self._setup(tmp_path)
        assert path.read_bytes() == original
        assert not list((tmp_path / ".agents" / "skills").glob("*/SKILL.md"))

    @pytest.mark.parametrize("refusal", ["symlink", "special"])
    def test_policy_file_swapped_after_classification_names_the_file(
        self, tmp_path, monkeypatch, refusal
    ):
        from specify_cli.file_helper import FileHelper, SymlinkDeniedError, UnsupportedPathError

        self._seed(tmp_path)
        error = SymlinkDeniedError if refusal == "symlink" else UnsupportedPathError

        real_access = FileHelper.access

        def access(self, rel, mode):
            if Path(rel).name == "openai.yaml":
                raise error(f"Refusing {rel}")
            return real_access(self, rel, mode)

        monkeypatch.setattr(FileHelper, "access", access)
        with pytest.raises(ValueError, match=r"^Cannot update .*speckit-plan/agents/openai.yaml: Refusing"):
            get_integration("codex").preflight_setup(
                tmp_path, {"no_model_invocation": True}, script_type="sh",
            )

    def test_checking_a_user_file_is_writable_leaves_it_untouched(self, tmp_path, monkeypatch):
        # Checking must not change the file; on POSIX it must not even open it
        # for writing.
        from specify_cli.file_helper import FileHelper

        def open_rewrite(self, rel):
            raise AssertionError(f"preflight opened {rel} for writing")

        if os.name != "nt":
            # Windows opens it to check its ACL, without writing.
            monkeypatch.setattr(FileHelper, "open_rewrite", open_rewrite)
        path = self._seed(tmp_path)
        original = path.read_bytes()
        os.utime(path, ns=(1_000_000_000_000_000_000, 1_000_000_000_000_000_000))
        before = path.stat()
        get_integration("codex").preflight_setup(
            tmp_path, {"no_model_invocation": True}, script_type="sh",
        )
        after = path.stat()
        assert path.read_bytes() == original
        assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)

    def test_generated_file_with_a_non_boolean_policy_is_not_deleted(self, tmp_path):
        manifest = self._setup(tmp_path)
        path = tmp_path / self.PLAN_REL
        edited = b"policy:\n  allow_implicit_invocation: 0  # keep off\n"
        path.write_bytes(edited)
        get_integration("codex").teardown(tmp_path, manifest)
        assert path.read_bytes() == edited

    def test_teardown_warns_when_a_user_file_keeps_the_policy(self, tmp_path, caplog):
        path = self._seed(tmp_path)
        manifest = self._setup(tmp_path)
        broken = path.read_bytes() + b"interface: [broken\n"
        path.write_bytes(broken)
        with caplog.at_level("WARNING", logger="specify_cli.integrations.codex"):
            get_integration("codex").teardown(tmp_path, manifest)
        assert path.read_bytes() == broken
        assert "remove it by hand" in caplog.text

    @pytest.mark.parametrize(
        "content",
        [
            b"interface: invalid\n",
            b"dependencies: invalid\n",
            b"dependencies:\n  tools: invalid\n",
            b"dependencies:\n  tools:\n    - not-a-mapping\n",
            b"dependencies:\n  tools:\n    - type: mcp\n      oauth: 8080\n",
            b"policy:\n  products: codex\n",
            b"dependencies:\n  tools:\n    - null\n",
            b"interface: invalid\npolicy:\n  allow_implicit_invocation: false\n",
        ],
        ids=[
            "interface", "dependencies", "tools", "tool-item", "oauth", "products",
            "null-tool-item", "untracked-already-set",
        ],
    )
    def test_file_codex_would_ignore_aborts_without_overwriting(self, tmp_path, content):
        path = self._seed(tmp_path, content)
        with pytest.raises(ValueError, match="speckit-plan/agents/openai.yaml.*Codex would ignore"):
            self._setup(tmp_path)
        assert path.read_bytes() == content
        assert not list((tmp_path / ".agents" / "skills").glob("*/SKILL.md"))

    def test_file_with_every_supported_field_is_accepted(self, tmp_path):
        content = (
            b"interface:\n  display_name: Plan\n  short_description: Plans\n"
            b"dependencies:\n  tools:\n    - type: mcp\n      value: docs\n"
            b"      oauth:\n        callbackPort: 8080\n"
            b"policy:\n  products: [codex]\n"
        )
        path = self._seed(tmp_path, content)
        self._setup(tmp_path)
        assert self._yaml(path)["policy"] == {"products": ["codex"], **self.POLICY}
        assert self._yaml(path)["dependencies"]["tools"][0]["oauth"] == {"callbackPort": 8080}

    @staticmethod
    def _fail_policy_writes(monkeypatch):
        """Simulate a rewrite of an existing file that fails part-way.

        Each rewrite fails and the restore that follows it succeeds.
        """
        from specify_cli.integrations import codex

        real_write = codex._write_fd
        calls = []

        def write_fd(fd, content):
            calls.append(content)
            if len(calls) % 2:
                real_write(fd, content[:5])
                raise OSError("disk full")
            real_write(fd, content)

        monkeypatch.setattr(codex, "_write_fd", write_fd)

    def test_failed_write_at_setup_leaves_user_file_intact(self, tmp_path, monkeypatch):
        path = self._seed(tmp_path)
        original = path.read_bytes()
        self._fail_policy_writes(monkeypatch)
        with pytest.raises(OSError, match="disk full"):
            self._setup(tmp_path)
        monkeypatch.undo()
        assert path.read_bytes() == original
        assert [p.name for p in path.parent.iterdir()] == ["openai.yaml"]

    def test_failed_write_at_cleanup_leaves_user_file_intact_and_tracked(self, tmp_path, monkeypatch):
        path = self._seed(tmp_path)
        self._setup(tmp_path).save()
        with_policy = path.read_bytes()
        self._fail_policy_writes(monkeypatch)
        manifest = self._setup(tmp_path, enabled=False)
        monkeypatch.undo()
        assert path.read_bytes() == with_policy
        assert manifest.ownership_modes[self.PLAN_REL] == "partial"
        assert [p.name for p in path.parent.iterdir()] == ["openai.yaml"]

        manifest.save()
        self._setup(tmp_path, enabled=False)
        assert self._yaml(path) == {"interface": {"display_name": "Plan"}}

    @pytest.mark.skipif(os.name == "nt", reason="needs POSIX file modes")
    def test_rewritten_user_file_keeps_its_mode(self, tmp_path):
        path = self._seed(tmp_path)
        path.chmod(0o640)
        manifest = self._setup(tmp_path)
        assert stat.S_IMODE(path.stat().st_mode) == 0o640
        get_integration("codex").teardown(tmp_path, manifest)
        assert stat.S_IMODE(path.stat().st_mode) == 0o640

    def test_rewritten_user_file_keeps_its_inode(self, tmp_path):
        # The same inode keeps the owner, group and access-control list, which
        # a sibling-and-rename swap would replace.
        path = self._seed(tmp_path)
        inode = path.stat().st_ino
        manifest = self._setup(tmp_path)
        assert path.stat().st_ino == inode
        assert self._yaml(path)["policy"] == self.POLICY
        get_integration("codex").teardown(tmp_path, manifest)
        assert path.stat().st_ino == inode
        assert self._yaml(path) == {"interface": {"display_name": "Plan"}}
        assert [p.name for p in path.parent.iterdir()] == ["openai.yaml"]

    @pytest.mark.skipif(not hasattr(os, "link"), reason="hard links are unavailable")
    def test_hard_linked_user_file_is_not_rewritten(self, tmp_path):
        path = self._seed(tmp_path)
        original = path.read_bytes()
        outside = tmp_path / "shared-template.yaml"
        os.link(path, outside)
        with pytest.raises(ValueError, match="speckit-plan/agents/openai.yaml.*hard links"):
            self._setup(tmp_path)
        assert outside.read_bytes() == original

    def test_failed_restore_keeps_a_backup_of_the_previous_content(
        self, tmp_path, monkeypatch, caplog
    ):
        from specify_cli.integrations import codex

        path = self._seed(tmp_path)
        original = path.read_bytes()
        real_write = codex._write_fd

        def write_fd(fd, content):
            real_write(fd, content[:5])
            raise OSError("disk full")

        monkeypatch.setattr(codex, "_write_fd", write_fd)
        with caplog.at_level("WARNING", logger="specify_cli.integrations.codex"):
            with pytest.raises(OSError, match="disk full"):
                self._setup(tmp_path)
        backup = path.with_name("openai.yaml.speckit-backup")
        assert backup.read_bytes() == original
        assert backup.name in caplog.text

    def test_journalled_rollback_keeps_the_backup_of_a_failed_restore(self, tmp_path, monkeypatch):
        from specify_cli.integrations import codex
        from tests.specify_cli.integrations._helpers import _run_in_project

        path = self._seed(tmp_path)
        original = path.read_bytes()
        real_write = codex._write_fd

        def write_fd(fd, content):
            real_write(fd, content[:5])
            raise OSError("disk full")

        monkeypatch.setattr(codex, "_write_fd", write_fd)
        result = _run_in_project(tmp_path, [
            "init", "--here", "--force", "--integration", "codex", "--script", "sh",
            "--ignore-agent-tools", "--integration-options", "--no-model-invocation",
        ])
        monkeypatch.undo()
        assert result.exit_code != 0
        # The rollback keeps the partial file, so the backup is the only
        # copy of the previous content left in the project.
        backup = path.with_name("openai.yaml.speckit-backup")
        assert backup.read_bytes() == original

    def test_retry_after_a_failed_restore_keeps_the_backup(self, tmp_path, monkeypatch):
        from specify_cli.integrations import codex

        path = self._seed(tmp_path)
        original = path.read_bytes()
        real_write = codex._write_fd

        def write_fd(fd, content):
            real_write(fd, content[:5])
            raise OSError("disk full")

        monkeypatch.setattr(codex, "_write_fd", write_fd)
        with pytest.raises(OSError, match="disk full"):
            self._setup(tmp_path)
        monkeypatch.undo()
        backup = path.with_name("openai.yaml.speckit-backup")
        # A half-written file can still be valid YAML.
        path.write_bytes(b"interface: {}\n")
        with pytest.raises(ValueError, match="speckit-backup is left from an interrupted update"):
            self._setup(tmp_path)
        assert backup.read_bytes() == original
        assert path.read_bytes() == b"interface: {}\n"
        assert self._other_policies(tmp_path) == []

    def test_leftover_backup_stops_policy_cleanup(self, tmp_path, caplog):
        path = self._seed(tmp_path)
        self._setup(tmp_path).save()
        with_policy = path.read_bytes()
        backup = path.with_name("openai.yaml.speckit-backup")
        backup.write_bytes(b"interface:\n  display_name: Earlier\n")
        with caplog.at_level("WARNING", logger="specify_cli.integrations.codex"):
            manifest = self._setup(tmp_path, enabled=False)
        assert path.read_bytes() == with_policy
        assert backup.read_bytes() == b"interface:\n  display_name: Earlier\n"
        assert manifest.ownership_modes[self.PLAN_REL] == "partial"
        assert "interrupted update" in caplog.text

    def test_edit_made_after_planning_is_not_overwritten(self, tmp_path, monkeypatch):
        from specify_cli.integrations.base import SkillsIntegration

        path = self._seed(tmp_path)
        edited = b"interface:\n  display_name: Edited\n"
        real_setup = SkillsIntegration.setup

        def setup(self, *args, **kwargs):
            # Runs between planning and writing the policies.
            created = real_setup(self, *args, **kwargs)
            path.write_bytes(edited)
            return created

        monkeypatch.setattr(SkillsIntegration, "setup", setup)
        with pytest.raises(PermissionError, match="changed since it was read"):
            self._setup(tmp_path)
        assert path.read_bytes() == edited
        assert not list(tmp_path.rglob("*.speckit-backup"))

    def test_edit_made_while_backing_up_is_not_overwritten(self, tmp_path, monkeypatch):
        from specify_cli.file_helper import FileHelper

        path = self._seed(tmp_path)
        real_create_private = FileHelper.create_private_bytes

        def create_private(helper, rel, content):
            made = real_create_private(helper, rel, content)
            with path.open("ab") as stream:  # in place, so the inode is unchanged
                stream.write(b"# edited\n")
            return made

        monkeypatch.setattr(FileHelper, "create_private_bytes", create_private)
        with pytest.raises(PermissionError, match="changed while being updated"):
            self._setup(tmp_path)
        assert path.read_bytes().endswith(b"# edited\n")
        assert not list(tmp_path.rglob("*.speckit-backup"))

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks are unavailable")
    def test_read_does_not_follow_an_ancestor_swapped_for_a_symlink(self, tmp_path, monkeypatch):
        from specify_cli.file_helper import FileHelper

        project = tmp_path / "proj"
        project.mkdir()
        path = self._seed(project)
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "openai.yaml").write_bytes(b"interface:\n  display_name: Secret\n")
        real_read_bytes = FileHelper.read_bytes
        reads = []

        def read_bytes(self, rel, *args, **kwargs):
            if Path(rel).as_posix() == self_rel and not reads:
                # Every earlier check passed; swap just before the read.
                path.parent.rename(project / "moved-agents")
                path.parent.symlink_to(outside, target_is_directory=True)
            try:
                content = real_read_bytes(self, rel, *args, **kwargs)
            except BaseException:
                reads.append(None)
                raise
            reads.append(content)
            return content

        self_rel = self.PLAN_REL
        monkeypatch.setattr(FileHelper, "read_bytes", read_bytes)
        with pytest.raises(ValueError, match="Cannot update .*speckit-plan/agents/openai.yaml: Refusing symlink"):
            self._setup(project)
        monkeypatch.undo()
        assert reads and reads[0] is None
        assert all(b"Secret" not in (content or b"") for content in reads)
        # Refused while planning, before any skill was written.
        assert not list((project / ".agents" / "skills").glob("*/SKILL.md"))

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks are unavailable")
    def test_new_policy_is_not_written_through_an_ancestor_swapped_for_a_symlink(
        self, tmp_path, monkeypatch
    ):
        from specify_cli.integrations.base import SkillsIntegration

        project = tmp_path / "proj"
        project.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        real_setup = SkillsIntegration.setup

        def setup(self, *args, **kwargs):
            # Runs between planning and writing the policies.
            created = real_setup(self, *args, **kwargs)
            (project / self_rel).parent.symlink_to(outside, target_is_directory=True)
            return created

        self_rel = self.PLAN_REL
        monkeypatch.setattr(SkillsIntegration, "setup", setup)
        with pytest.raises(ValueError, match="Refusing symlink"):
            self._setup(project)
        assert not list(outside.iterdir())

    def test_rollback_keeps_a_policy_someone_else_created(self, tmp_path, monkeypatch):
        from specify_cli.file_helper import FileHelper

        theirs = tmp_path / self.PLAN_REL
        real_create_bytes = FileHelper.create_bytes

        def create_bytes(self, rel, *args, **kwargs):
            if _is_policy_write(rel, "speckit-plan"):
                theirs.write_bytes(b"")  # appears just before the exclusive create
            return real_create_bytes(self, rel, *args, **kwargs)

        monkeypatch.setattr(FileHelper, "create_bytes", create_bytes)
        with pytest.raises(ValueError, match="created while updating"):
            self._setup(tmp_path)
        monkeypatch.undo()
        assert theirs.read_bytes() == b""
        assert self._other_policies(tmp_path) == []

    def test_rollback_deletes_a_policy_whose_write_failed_part_way(self, tmp_path, monkeypatch):
        from specify_cli.file_helper import FileHelper

        path = self._seed(tmp_path)
        original = path.read_bytes()
        real_create_bytes = FileHelper.create_bytes

        def create_bytes(self, rel, content, *args, **kwargs):
            if _is_policy_write(rel, "speckit-tasks"):
                real_create_bytes(self, rel, content[:5], *args, **kwargs)
                raise OSError("disk full")
            return real_create_bytes(self, rel, content, *args, **kwargs)

        monkeypatch.setattr(FileHelper, "create_bytes", create_bytes)
        with pytest.raises(OSError, match="disk full"):
            self._setup(tmp_path)
        monkeypatch.undo()
        assert path.read_bytes() == original
        assert self._other_policies(tmp_path) == []
        assert list((tmp_path / ".agents" / "skills").glob("*/agents")) == [path.parent]

    def test_preflight_without_the_option_reads_nothing(self, tmp_path, monkeypatch):
        from specify_cli.integrations import codex

        self._seed(tmp_path, b"- not\n- a mapping\n")

        def unexpected(*args, **kwargs):
            raise AssertionError("preflight read a policy file")

        monkeypatch.setattr(codex, "_read_policy", unexpected)
        assert get_integration("codex").preflight_setup(tmp_path, {}, script_type="sh") is None

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks are unavailable")
    def test_rollback_does_not_delete_through_an_ancestor_swapped_for_a_symlink(
        self, tmp_path, monkeypatch
    ):
        from specify_cli.integrations.codex import CodexIntegration

        project = tmp_path / "proj"
        project.mkdir()
        path = self._seed(project)
        original = path.read_bytes()
        outside = tmp_path / "outside"
        self._fail_policy_record(monkeypatch, project)
        real_roll_back = CodexIntegration._roll_back_policies
        swapped = []

        def roll_back(root, written, manifest):
            # A policy setup created, rather than rewrote.
            rel = next(entry[0] for entry in written if entry[1] is None)
            agents = (root / rel).parent
            agents.rename(outside)
            agents.symlink_to(outside, target_is_directory=True)
            swapped.append(outside / "openai.yaml")
            real_roll_back(root, written, manifest)

        monkeypatch.setattr(CodexIntegration, "_roll_back_policies", staticmethod(roll_back))
        with pytest.raises(OSError, match="disk full"):
            self._setup(project)
        monkeypatch.undo()
        assert swapped[0].is_file()
        # Refusing one path does not stop the rest of the rollback.
        assert path.read_bytes() == original
        remaining = [
            p for p in self._other_policies(project)
            if not p.parent.is_symlink()
        ]
        assert remaining == []

    def test_clearing_the_option_keeps_a_generated_file_beside_a_backup(self, tmp_path, caplog):
        self._setup(tmp_path).save()
        path = tmp_path / self.PLAN_REL
        generated = path.read_bytes()
        backup = path.with_name("openai.yaml.speckit-backup")
        backup.write_bytes(b"interface:\n  display_name: Earlier\n")
        with caplog.at_level("WARNING", logger="specify_cli.integrations.codex"):
            manifest = self._setup(tmp_path, enabled=False)
        assert path.read_bytes() == generated
        assert backup.exists()
        assert manifest.ownership_modes[self.PLAN_REL] == "whole"
        assert "interrupted update" in caplog.text
        manifest.save()

        backup.unlink()
        manifest = self._setup(tmp_path, enabled=False)
        assert not path.exists()
        assert self.PLAN_REL not in manifest.files

    @pytest.mark.parametrize("force", [False, True])
    def test_uninstall_keeps_a_generated_file_beside_a_backup(self, tmp_path, force):
        manifest = self._setup(tmp_path)
        path = tmp_path / self.PLAN_REL
        backup = path.with_name("openai.yaml.speckit-backup")
        backup.write_bytes(b"interface:\n  display_name: Earlier\n")
        _, skipped = get_integration("codex").teardown(tmp_path, manifest, force=force)
        assert path.exists()
        assert backup.exists()
        assert path.resolve() in [p.resolve() for p in skipped]

    def test_preflight_refuses_a_switch_before_the_outgoing_integration_is_removed(self, tmp_path):
        from tests.specify_cli.integrations._helpers import _init_project, _run_in_project

        project = _init_project(tmp_path, "claude")
        bad = project / self.PLAN_REL
        bad.parent.mkdir(parents=True)
        bad.write_bytes(b"- not\n- a mapping\n")
        state = (project / ".specify" / "integration.json").read_bytes()
        claude_skills = sorted((project / ".claude" / "skills").glob("*/SKILL.md"))
        assert claude_skills

        result = _run_in_project(project, [
            "integration", "switch", "codex", "--script", "sh",
            "--integration-options", "--no-model-invocation",
        ])

        assert result.exit_code == 1, result.output
        assert "openai.yaml" in " ".join(result.output.split())
        assert (project / ".specify" / "integration.json").read_bytes() == state
        assert sorted((project / ".claude" / "skills").glob("*/SKILL.md")) == claude_skills
        assert not list((project / ".agents" / "skills").glob("*/SKILL.md"))

    @pytest.mark.parametrize("command", ["switch", "install"])
    @pytest.mark.parametrize(
        ("change", "kept"),
        [
            # An edit is kept; a policy it still holds is removed, so a retry
            # does not take that policy for the user's own.
            ("edit", b"interface:\n  display_name: Mine\n"),
            ("edit-keeping-policy", b"interface:\n  display_name: Mine\n"),
            # Another file put in its place is not setup's, policy included.
            (
                "replace",
                b"interface:\n  display_name: Mine\npolicy:\n  allow_implicit_invocation: false\n",
            ),
        ],
    )
    def test_failed_cli_setup_keeps_a_policy_changed_before_the_failure(
        self, tmp_path, monkeypatch, command, change, kept
    ):
        from specify_cli.file_helper import FileHelper
        from tests.specify_cli.integrations._helpers import _init_project, _run_in_project

        # Built-in integrations only, so no lifecycle journal: setup's own
        # rollback runs, then the command's forced teardown.
        project = _init_project(tmp_path, "claude")
        real_create_bytes = FileHelper.create_bytes
        changed = []
        mine = b"interface:\n  display_name: Mine\n"
        policy = b"policy:\n  allow_implicit_invocation: false\n"

        def create_bytes(self, rel, *args, **kwargs):
            if _is_policy_write(rel, "speckit-tasks"):
                path = next((project / ".agents" / "skills").glob("*/agents/openai.yaml"))
                if change == "replace":
                    theirs = path.with_name("theirs")
                    theirs.write_bytes(mine + policy)
                    os.replace(theirs, path)
                else:
                    path.write_bytes(mine + (policy if change == "edit-keeping-policy" else b""))
                changed.append(path)
                raise OSError("disk full")
            return real_create_bytes(self, rel, *args, **kwargs)

        monkeypatch.setattr(FileHelper, "create_bytes", create_bytes)
        result = _run_in_project(project, [
            "integration", command, "codex", "--script", "sh",
            "--integration-options", "--no-model-invocation",
        ])
        monkeypatch.undo()

        assert result.exit_code != 0, result.output
        assert "disk full" in result.output
        assert changed
        assert changed[0].read_bytes() == kept

    @pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="POSIX modes")
    @pytest.mark.parametrize("command", ["switch", "install"])
    def test_failed_cli_setup_keeps_an_edited_policy_it_can_no_longer_read(
        self, tmp_path, monkeypatch, command
    ):
        from specify_cli.file_helper import FileHelper
        from tests.specify_cli.integrations._helpers import _init_project, _run_in_project

        project = _init_project(tmp_path, "claude")
        real_create_bytes = FileHelper.create_bytes
        mine = b"interface:\n  display_name: Mine\n"
        changed = []

        def create_bytes(self, rel, *args, **kwargs):
            if _is_policy_write(rel, "speckit-tasks"):
                path = next((project / ".agents" / "skills").glob("*/agents/openai.yaml"))
                path.write_bytes(mine)
                path.chmod(0)
                changed.append(path)
                raise OSError("disk full")
            return real_create_bytes(self, rel, *args, **kwargs)

        monkeypatch.setattr(FileHelper, "create_bytes", create_bytes)
        result = _run_in_project(project, [
            "integration", command, "codex", "--script", "sh",
            "--integration-options", "--no-model-invocation",
        ])
        monkeypatch.undo()

        assert result.exit_code != 0, result.output
        assert changed[0].exists()
        changed[0].chmod(0o600)
        assert changed[0].read_bytes() == mine

    @pytest.mark.parametrize("command", ["switch", "install"])
    def test_failed_cli_setup_cleans_an_edited_policy_it_never_recorded(
        self, tmp_path, monkeypatch, command
    ):
        from tests.specify_cli.integrations._helpers import _init_project, _run_in_project

        project = _init_project(tmp_path, "claude")
        real_record = IntegrationManifest.record_existing
        mine = b"interface:\n  display_name: Mine\n"
        changed = []

        def record_existing(self, rel, **kwargs):
            if not changed and str(rel).endswith("agents/openai.yaml"):
                path = project / rel
                path.write_bytes(mine + path.read_bytes())
                changed.append(path)
                raise OSError("cannot hash")
            return real_record(self, rel, **kwargs)

        monkeypatch.setattr(IntegrationManifest, "record_existing", record_existing)
        result = _run_in_project(project, [
            "integration", command, "codex", "--script", "sh",
            "--integration-options", "--no-model-invocation",
        ])
        monkeypatch.undo()

        assert result.exit_code != 0, result.output
        # The edit stays; the policy goes, so a retry does not take it for the user's.
        assert changed[0].read_bytes() == mine

    @pytest.mark.parametrize("command", ["install", "switch"])
    def test_failed_cli_setup_keeps_an_identical_replacement_of_a_rewritten_policy(
        self, tmp_path, monkeypatch, command
    ):
        from specify_cli.file_helper import FileHelper
        from tests.specify_cli.integrations._helpers import _init_project, _run_in_project

        project = _init_project(tmp_path, "claude")
        path = self._seed(project)
        real_create_bytes = FileHelper.create_bytes
        rewritten = []

        def create_bytes(self, rel, *args, **kwargs):
            if _is_policy_write(rel, "speckit-tasks"):
                rewritten.append(path.read_bytes())
                theirs = path.with_name("theirs")
                theirs.write_bytes(rewritten[0])
                os.replace(theirs, path)
                raise OSError("disk full")
            return real_create_bytes(self, rel, *args, **kwargs)

        monkeypatch.setattr(FileHelper, "create_bytes", create_bytes)
        result = _run_in_project(project, [
            "integration", command, "codex", "--script", "sh",
            "--integration-options", "--no-model-invocation",
        ])
        monkeypatch.undo()

        assert result.exit_code != 0, result.output
        assert b"allow_implicit_invocation" in rewritten[0]
        assert path.read_bytes() == rewritten[0]

    def test_leftover_backup_beside_a_deleted_file_stops_setup(self, tmp_path):
        path = self._seed(tmp_path)
        backup = path.with_name("openai.yaml.speckit-backup")
        backup.write_bytes(b"interface:\n  display_name: Earlier\n")
        path.unlink()
        with pytest.raises(ValueError, match="speckit-backup is left from an interrupted update"):
            self._setup(tmp_path)
        assert not path.exists()
        assert backup.read_bytes() == b"interface:\n  display_name: Earlier\n"

    @pytest.mark.parametrize("tracked", [False, True])
    def test_leftover_backup_beside_a_file_that_already_holds_the_policy_stops_setup(
        self, tmp_path, tracked
    ):
        # An interrupted rewrite can leave the new policy written and the
        # backup in place; a retry must not take the file for the user's own.
        if tracked:
            self._setup(tmp_path).save()
            path = tmp_path / self.PLAN_REL
        else:
            path = self._seed(
                tmp_path,
                b"interface:\n  display_name: Plan\npolicy:\n  allow_implicit_invocation: false\n",
            )
        before = path.read_bytes()
        backup = path.with_name("openai.yaml.speckit-backup")
        backup.write_bytes(b"interface:\n  display_name: Earlier\n")
        with pytest.raises(ValueError, match="speckit-backup is left from an interrupted update"):
            self._setup(tmp_path)
        assert path.read_bytes() == before
        assert backup.read_bytes() == b"interface:\n  display_name: Earlier\n"

        backup.unlink()
        self._setup(tmp_path)
        assert path.read_bytes() == before
        assert len(self._other_policies(tmp_path)) == len(CORE_COMMAND_NAMES) - 1

    def test_clearing_option_beside_a_backup_keeps_user_edits_after_recovery(self, tmp_path):
        from tests.specify_cli.integrations._helpers import _run_in_project

        self._init(tmp_path, "--no-model-invocation")
        path = tmp_path / self.PLAN_REL
        edited = b"interface:\n  display_name: Mine\npolicy:\n  allow_implicit_invocation: false\n"
        path.write_bytes(edited)
        backup = path.with_name("openai.yaml.speckit-backup")
        backup.write_bytes(b"interface:\n  display_name: Earlier\n")
        clear = ["integration", "upgrade", "codex", "--force", "--integration-options", ""]

        result = _run_in_project(tmp_path, clear)
        assert result.exit_code == 0, result.output
        assert path.read_bytes() == edited
        assert self._manifest(tmp_path).ownership_modes[self.PLAN_REL] == "partial"

        backup.unlink()
        result = _run_in_project(tmp_path, clear)
        assert result.exit_code == 0, result.output
        assert self._yaml(path) == {"interface": {"display_name": "Mine"}}
        assert self.PLAN_REL not in self._manifest(tmp_path).files

    def test_clearing_option_beside_a_backup_keeps_a_policy_only_file_generated(self, tmp_path):
        self._setup(tmp_path).save()
        path = tmp_path / self.PLAN_REL
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        backup = path.with_name("openai.yaml.speckit-backup")
        backup.write_bytes(b"interface:\n  display_name: Earlier\n")
        manifest = self._setup(tmp_path, enabled=False)
        assert manifest.ownership_modes[self.PLAN_REL] == "whole"
        manifest.save()

        backup.unlink()
        manifest = self._setup(tmp_path, enabled=False)
        assert not path.exists()
        assert self.PLAN_REL not in manifest.files

    def test_generated_file_edited_during_cleanup_is_kept(self, tmp_path, monkeypatch):
        self._setup(tmp_path).save()
        path = tmp_path / self.PLAN_REL
        edited = b"interface:\n  display_name: Mine\npolicy:\n  allow_implicit_invocation: false\n"
        real_uninstall = IntegrationManifest.uninstall

        def uninstall(self, *args, **kwargs):
            # Runs after the generated-file check, just before the delete.
            if self.version == "policy-cleanup":
                path.write_bytes(edited)
            return real_uninstall(self, *args, **kwargs)

        monkeypatch.setattr(IntegrationManifest, "uninstall", uninstall)
        manifest = self._setup(tmp_path, enabled=False)
        assert path.read_bytes() == edited
        assert manifest.ownership_modes[self.PLAN_REL] == "partial"
        monkeypatch.undo()
        manifest.save()

        manifest = self._setup(tmp_path, enabled=False)
        assert self._yaml(path) == {"interface": {"display_name": "Mine"}}
        assert self.PLAN_REL not in manifest.files

    @pytest.mark.parametrize("edited", [
        b"interface:\n  display_name: Mine\npolicy:\n  allow_implicit_invocation: false\n",
        b"policy:\n  allow_implicit_invocation: true\n",
    ])
    def test_tracked_policy_edited_after_planning_stops_setup(self, tmp_path, monkeypatch, edited):
        from specify_cli.integrations.base import SkillsIntegration

        self._setup(tmp_path).save()
        path = tmp_path / self.PLAN_REL
        real_setup = SkillsIntegration.setup

        def setup(self, *args, **kwargs):
            # Runs between planning and recording the policies.
            created = real_setup(self, *args, **kwargs)
            path.write_bytes(edited)
            return created

        monkeypatch.setattr(SkillsIntegration, "setup", setup)
        with pytest.raises(ValueError, match="changed while updating"):
            self._setup(tmp_path)
        assert path.read_bytes() == edited

    def test_failed_restore_keeps_the_original_exception(self, tmp_path, monkeypatch):
        from specify_cli.integrations import codex

        self._seed(tmp_path)
        calls = []

        def write_fd(fd, content):
            calls.append(content)
            if len(calls) == 1:
                raise KeyboardInterrupt
            raise OSError("disk full")

        monkeypatch.setattr(codex, "_write_fd", write_fd)
        with pytest.raises(KeyboardInterrupt):
            self._setup(tmp_path)

    def test_backup_is_readable_by_its_owner_only(self, tmp_path, monkeypatch):
        from specify_cli.integrations import codex

        if os.name == "nt":
            # Everyone may read anything created here unless inheritance is blocked.
            subprocess.run(
                ["icacls", str(tmp_path), "/grant", "*S-1-1-0:(OI)(CI)R"],
                check=True, capture_output=True,
            )
        path = self._seed(tmp_path)
        backup = path.with_name("openai.yaml.speckit-backup")
        seen = []
        real_write = codex._write_fd

        def write_fd(fd, content):
            if not seen:
                seen.append((backup.read_bytes(), _access(backup)))
            real_write(fd, content)

        monkeypatch.setattr(codex, "_write_fd", write_fd)
        original = path.read_bytes()
        self._setup(tmp_path)
        assert seen and seen[0][0] == original
        if os.name == "nt":
            from specify_cli._file_handles import _windows_owner_only_sddl as owner_only_sddl

            # NTFS may add AI (auto-inherited) to the flags; P is what blocks inheritance.
            flags, aces = _split_dacl(seen[0][1])
            want_flags, want_aces = _split_dacl(_canonical_sddl(owner_only_sddl()))
            assert "P" in flags and want_flags == "P"
            assert aces == want_aces and len(aces) == 1
            assert ";WD)" in _access(path)  # the inherited grant to Everyone did apply here
        else:
            assert seen[0][1] == 0o600
        assert not backup.exists()

    def test_failed_backup_removal_restores_the_original(self, tmp_path, monkeypatch):
        from specify_cli.integrations import codex

        path = self._seed(tmp_path)
        original = path.read_bytes()
        real_remove = codex._remove_backup
        calls = []

        def remove_backup(*args):
            calls.append(args)
            if len(calls) == 1:
                raise OSError("device busy")
            real_remove(*args)

        monkeypatch.setattr(codex, "_remove_backup", remove_backup)
        with pytest.raises(OSError, match="device busy"):
            self._setup(tmp_path)
        monkeypatch.undo()
        assert path.read_bytes() == original
        assert [p.name for p in path.parent.iterdir()] == ["openai.yaml"]
        assert self._other_policies(tmp_path) == []

        # Nothing was left untracked, so a retry claims and later clears the policy.
        self._setup(tmp_path).save()
        assert self._yaml(path)["policy"] == self.POLICY
        self._setup(tmp_path, enabled=False)
        assert self._yaml(path) == {"interface": {"display_name": "Plan"}}

    @pytest.mark.skipif(os.name == "nt", reason="needs POSIX symlinks")
    def test_parent_swapped_for_a_symlink_is_not_written_through(self, tmp_path, monkeypatch):
        from specify_cli.integrations import codex

        path = self._seed(tmp_path)
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "openai.yaml").write_bytes(b"interface:\n  display_name: Outside\n")
        real_changing_file = codex.changing_file

        def changing_file(target, **kwargs):
            # Swap the parent after every path check, just before the open.
            if target == path and path.parent.is_dir() and not path.parent.is_symlink():
                path.parent.rename(tmp_path / "moved")
                path.parent.symlink_to(outside, target_is_directory=True)
            return real_changing_file(target, **kwargs)

        monkeypatch.setattr(codex, "changing_file", changing_file)
        with pytest.raises((OSError, ValueError)):
            self._setup(tmp_path)
        assert (outside / "openai.yaml").read_bytes() == b"interface:\n  display_name: Outside\n"
        assert sorted(p.name for p in outside.iterdir()) == ["openai.yaml"]

    @pytest.mark.parametrize(
        "content",
        [
            b"custom:\n  true: first\n  1: second\n",
            b"custom:\n  1: first\n  1.0: second\n",
            b"custom:\n  a: first\n  a: second\n",
            b"custom: {!!merge <<: {x: first}, !!merge <<: {x: second}}\n",
            b"custom: {!!merge <<: {x: first, x: second}}\n",
        ],
        ids=["bool-and-int", "int-and-float", "repeated", "repeated-merge-key", "in-merge-value"],
    )
    def test_colliding_keys_abort_without_overwriting(self, tmp_path, content):
        path = self._seed(tmp_path, content)
        with pytest.raises(ValueError, match="speckit-plan/agents/openai.yaml.*keys that collide"):
            self._setup(tmp_path)
        assert path.read_bytes() == content
        assert self._other_policies(tmp_path) == []

    def test_nested_merge_keys_are_not_expanded(self, tmp_path):
        # Applied, these would double the keys at every level: 2**16 here.
        levels = ["l0: &l0 {k: 1}"] + [
            f"l{i}: &l{i} {{!!merge <<: [*l{i - 1}, *l{i - 1}]}}" for i in range(1, 17)
        ]
        path = self._seed(tmp_path, "\n".join([*levels, ""]).encode())
        self._setup(tmp_path)
        data = self._yaml(path)
        assert data["l1"] == {"<<": [{"k": 1}, {"k": 1}]}
        assert data["policy"] == self.POLICY
        assert path.stat().st_size < 2048

    def test_aliased_policy_is_changed_without_touching_its_anchor(self, tmp_path):
        path = self._seed(tmp_path, b"shared: &p\n  products: [codex]\npolicy: *p\n")
        manifest = self._setup(tmp_path)
        assert self._yaml(path) == {
            "shared": {"products": ["codex"]},
            "policy": {"products": ["codex"], **self.POLICY},
        }
        get_integration("codex").teardown(tmp_path, manifest)
        assert self._yaml(path) == {
            "shared": {"products": ["codex"]},
            "policy": {"products": ["codex"]},
        }

    def test_removing_an_aliased_policy_keeps_its_anchor(self, tmp_path):
        path = self._seed(tmp_path)
        manifest = self._setup(tmp_path)
        path.write_bytes(b"shared: &p\n  allow_implicit_invocation: false\npolicy: *p\n")
        get_integration("codex").teardown(tmp_path, manifest)
        assert self._yaml(path) == {"shared": self.POLICY}

    @pytest.mark.parametrize("rewritten", [True, False])
    def test_rollback_tracks_a_policy_it_cannot_prove_or_undo_as_partial(self, tmp_path, rewritten):
        from specify_cli.integrations.codex import CodexIntegration

        path = self._seed(tmp_path, b"edited\n" if rewritten else b"new\n")
        manifest = IntegrationManifest("codex", tmp_path)
        manifest.record_existing(self.PLAN_REL, ownership="whole")
        # A rewrite edited since cannot be undone; a created file whose
        # identity was never proven may still be setup's.
        entry = (self.PLAN_REL, b"old\n", b"new\n", False, None) if rewritten else (
            self.PLAN_REL, None, b"new\n", False, None
        )
        CodexIntegration._roll_back_policies(tmp_path, [entry], manifest)
        assert path.exists()
        assert manifest.ownership_modes[self.PLAN_REL] == "partial"

    def test_rollback_keeps_a_file_that_replaced_a_partly_created_policy(
        self, tmp_path, monkeypatch
    ):
        from specify_cli.file_helper import FileHelper
        from specify_cli.integrations.codex import CodexIntegration

        self._seed(tmp_path)
        real_create_bytes = FileHelper.create_bytes
        failing = tmp_path / ".agents/skills/speckit-tasks/agents/openai.yaml"

        def create_partly(self, rel, content, *args, **kwargs):
            if _is_policy_write(rel, "speckit-tasks"):
                real_create_bytes(self, rel, b"", *args, **kwargs)
                raise OSError("disk full")
            return real_create_bytes(self, rel, content, *args, **kwargs)

        real_roll_back = CodexIntegration._roll_back_policies

        def replace_then_roll_back(root, written, manifest):
            # Someone else's empty file, created while the partial one still
            # exists so it cannot reuse its inode. Empty bytes are a prefix
            # of anything setup writes.
            replacement = failing.with_name("theirs")
            replacement.write_bytes(b"")
            os.replace(replacement, failing)
            real_roll_back(root, written, manifest)

        monkeypatch.setattr(FileHelper, "create_bytes", create_partly)
        monkeypatch.setattr(
            CodexIntegration, "_roll_back_policies", staticmethod(replace_then_roll_back)
        )
        with pytest.raises(OSError, match="disk full"):
            self._setup(tmp_path)
        monkeypatch.undo()
        assert failing.read_bytes() == b""

    @pytest.mark.parametrize("edit", ["readable", "unparseable"])
    def test_edit_unreadable_at_cleanup_survives_the_upgrade_rehash(
        self, tmp_path, monkeypatch, edit
    ):
        import specify_cli.integrations.codex as codex
        from tests.specify_cli.integrations._helpers import _run_in_project

        self._init(tmp_path, "--no-model-invocation")
        path = tmp_path / self.PLAN_REL
        edited = (
            b"interface:\n  display_name: Mine\npolicy:\n  allow_implicit_invocation: false\n"
            if edit == "readable" else b"interface: [mine\n"
        )
        path.write_bytes(edited)
        real_read_policy = codex._read_policy

        def read_policy(root, rel):
            if rel == self.PLAN_REL:
                raise PermissionError("denied")
            return real_read_policy(root, rel)

        # Only the integration's reads fail; the resync afterwards succeeds.
        monkeypatch.setattr(codex, "_read_policy", read_policy)
        result = _run_in_project(
            tmp_path, ["integration", "upgrade", "codex", "--force", "--integration-options", ""]
        )
        monkeypatch.undo()
        assert result.exit_code == 0, result.output
        assert path.read_bytes() == edited

        result = _run_in_project(tmp_path, ["integration", "uninstall", "codex"])
        assert result.exit_code == 0, result.output
        if edit == "readable":
            assert self._yaml(path) == {"interface": {"display_name": "Mine"}}
        else:
            assert path.read_bytes() == edited

    @pytest.mark.parametrize("change", ["replaced", "metadata"])
    def test_rollback_leaves_a_rewritten_policy_that_changed_with_identical_bytes(
        self, tmp_path, monkeypatch, change
    ):
        from specify_cli.integrations.codex import CodexIntegration

        if change == "metadata" and os.name == "nt":
            pytest.skip("st_ctime is the creation time on Windows")
        path = self._seed(tmp_path)
        real_roll_back = CodexIntegration._roll_back_policies
        rewritten = []

        def change_then_roll_back(root, written, manifest):
            rewritten.append(path.read_bytes())
            if change == "replaced":
                theirs = path.with_name("theirs")
                theirs.write_bytes(rewritten[0])
                os.replace(theirs, path)
            else:
                before = path.stat().st_ctime_ns
                while path.stat().st_ctime_ns == before:
                    path.chmod(0o600)
            real_roll_back(root, written, manifest)

        self._fail_policy_record(monkeypatch, tmp_path)
        monkeypatch.setattr(
            CodexIntegration, "_roll_back_policies", staticmethod(change_then_roll_back)
        )
        manifest = IntegrationManifest("codex", tmp_path)
        with pytest.raises(OSError, match="disk full"):
            self._setup(tmp_path, manifest=manifest)
        monkeypatch.undo()
        assert path.read_bytes() == rewritten[0]
        if change == "replaced":
            assert self.PLAN_REL not in manifest.files
        else:
            assert manifest.ownership_modes[self.PLAN_REL] == "partial"

    @staticmethod
    def _fail_policy_record(monkeypatch, project, failing_skill="speckit-tasks"):
        """Fail the policy write for ``failing_skill``, after the plan file is rewritten."""
        from specify_cli.file_helper import FileHelper

        real_create_bytes = FileHelper.create_bytes
        plan = project / TestCodexNoModelInvocationOwnership.PLAN_REL

        def create_bytes(self, rel, *args, **kwargs):
            if _is_policy_write(rel, failing_skill):
                assert b"allow_implicit_invocation" in plan.read_bytes()
                raise OSError("disk full")
            return real_create_bytes(self, rel, *args, **kwargs)

        monkeypatch.setattr(FileHelper, "create_bytes", create_bytes)

    def test_failed_later_policy_write_rolls_back_so_a_retry_can_clear_them(
        self, tmp_path, monkeypatch
    ):
        path = self._seed(tmp_path)
        original = path.read_bytes()
        self._fail_policy_record(monkeypatch, tmp_path)
        with pytest.raises(OSError, match="disk full"):
            self._setup(tmp_path)
        monkeypatch.undo()
        assert path.read_bytes() == original
        assert self._other_policies(tmp_path) == []
        assert list((tmp_path / ".agents" / "skills").glob("*/agents")) == [path.parent]

        self._setup(tmp_path).save()
        assert len(self._other_policies(tmp_path)) == len(CORE_COMMAND_NAMES) - 1
        self._setup(tmp_path, enabled=False)
        assert self._yaml(path) == {"interface": {"display_name": "Plan"}}
        assert self._other_policies(tmp_path) == []

    def test_failed_release_of_prior_policies_rolls_back_new_ones(self, tmp_path, monkeypatch):
        from specify_cli.integrations.codex import CodexIntegration

        self._setup(tmp_path, enabled=False).save()
        path = self._seed(tmp_path)
        original = path.read_bytes()

        def release(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(CodexIntegration, "_release_prior_policies", release)
        with pytest.raises(OSError, match="disk full"):
            self._setup(tmp_path)
        assert path.read_bytes() == original
        assert self._other_policies(tmp_path) == []

    @staticmethod
    def _init_fails(project):
        from tests.specify_cli.integrations._helpers import _run_in_project

        args = ["init", "--here", "--force", "--integration", "codex", "--script", "sh",
                "--ignore-agent-tools", "--integration-options", "--no-model-invocation"]
        try:
            result = _run_in_project(project, args)
        except OSError:
            return
        assert result.exit_code != 0, result.output

    def test_journalled_failed_policy_write_leaves_nothing_for_a_retry(self, tmp_path, monkeypatch):
        from specify_cli.file_helper import FileHelper

        self._init(tmp_path)
        failing = tmp_path / ".agents/skills/speckit-tasks/agents/openai.yaml"
        real_create_bytes = FileHelper.create_bytes

        def create_partly(self, rel, content, *args, **kwargs):
            if _is_policy_write(rel, "speckit-tasks"):
                real_create_bytes(self, rel, content[:5], *args, **kwargs)
                raise OSError("disk full")
            return real_create_bytes(self, rel, content, *args, **kwargs)

        monkeypatch.setattr(FileHelper, "create_bytes", create_partly)
        self._init_fails(tmp_path)
        monkeypatch.undo()
        # A partial file here would be untracked, so a retry would take it for the user's own.
        assert not failing.exists()
        assert not list(failing.parent.parent.rglob(".speckit-*"))

        self._init(tmp_path, "--no-model-invocation")
        rel = failing.relative_to(tmp_path).as_posix()
        assert self._manifest(tmp_path).ownership_modes[rel] == "whole"
        self._init(tmp_path)
        assert not failing.exists()

    def test_journalled_failed_close_after_a_rewrite_restores_the_file(self, tmp_path, monkeypatch):
        from contextlib import contextmanager

        from specify_cli.file_helper import FileHelper

        self._init(tmp_path)
        path = self._seed_existing(tmp_path)
        original = path.read_bytes()
        real_open_rewrite = FileHelper.open_rewrite

        @contextmanager
        def open_rewrite(self, rel):
            with real_open_rewrite(self, rel) as fd:
                yield fd
            raise OSError(errno.EIO, "close failed")

        monkeypatch.setattr(FileHelper, "open_rewrite", open_rewrite)
        self._init_fails(tmp_path)
        monkeypatch.undo()
        # Left pending, the journal would keep the untracked policy as a conflict.
        assert path.read_bytes() == original
        assert not path.with_name("openai.yaml.speckit-backup").exists()

        self._init(tmp_path, "--no-model-invocation")
        assert self._yaml(path)["policy"] == self.POLICY
        self._init(tmp_path)
        assert self._yaml(path) == {"interface": {"display_name": "Plan"}}

    def _seed_existing(self, project):
        """Seed the plan's ``openai.yaml`` in a project that already has its skills."""
        path = project / self.PLAN_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"interface:\n  display_name: Plan\n")
        return path

    def test_a_backup_replaced_as_soon_as_it_is_created_is_left_in_place(
        self, tmp_path, monkeypatch
    ):
        from specify_cli.file_helper import FileHelper

        path = self._seed(tmp_path)
        original = path.read_bytes()
        backup = path.with_name("openai.yaml.speckit-backup")
        theirs = b"someone else's file\n"
        real_create = FileHelper.create_private_bytes

        def create_private_bytes(self, rel, content):
            made = real_create(self, rel, content)
            other = path.with_name("theirs")
            other.write_bytes(theirs)
            os.replace(other, backup)
            return made

        monkeypatch.setattr(FileHelper, "create_private_bytes", create_private_bytes)
        with pytest.raises(PermissionError, match="was replaced during the update"):
            self._setup(tmp_path)
        monkeypatch.undo()
        assert backup.read_bytes() == theirs
        assert path.read_bytes() == original

    def test_a_backup_replaced_during_the_rewrite_is_left_in_place(self, tmp_path, monkeypatch):
        from specify_cli.integrations import codex

        path = self._seed(tmp_path)
        original = path.read_bytes()
        backup = path.with_name("openai.yaml.speckit-backup")
        theirs = b"someone else's file\n"
        real_write = codex._write_fd
        replaced = []

        def write_fd(fd, content):
            if not replaced:
                other = path.with_name("theirs")
                other.write_bytes(theirs)
                os.replace(other, backup)
                replaced.append(True)
            real_write(fd, content)

        monkeypatch.setattr(codex, "_write_fd", write_fd)
        with pytest.raises(PermissionError, match="was replaced during the update"):
            self._setup(tmp_path)
        monkeypatch.undo()
        assert backup.read_bytes() == theirs
        assert path.read_bytes() == original

    def test_rollback_keeps_a_file_that_replaced_a_failed_new_policy(self, tmp_path, monkeypatch):
        from specify_cli.file_helper import FileHelper

        failing = tmp_path / self.PLAN_REL
        real_create_bytes = FileHelper.create_bytes

        def create_bytes(self, rel, content, *args, **kwargs):
            if _is_policy_write(rel, "speckit-plan"):
                # Someone else's empty file lands just as the write fails.
                # Empty bytes are a prefix of anything setup writes.
                failing.parent.mkdir(parents=True, exist_ok=True)
                other = failing.with_name("theirs")
                other.write_bytes(b"")
                os.replace(other, failing)
                raise OSError("disk full")
            return real_create_bytes(self, rel, content, *args, **kwargs)

        monkeypatch.setattr(FileHelper, "create_bytes", create_bytes)
        with pytest.raises(OSError, match="disk full"):
            self._setup(tmp_path)
        monkeypatch.undo()
        assert failing.read_bytes() == b""

    def test_a_generated_policy_that_cannot_be_removed_is_reported(self, tmp_path, monkeypatch, caplog):
        self._setup(tmp_path).save()
        path = tmp_path / self.PLAN_REL
        real_uninstall = IntegrationManifest.uninstall

        def uninstall(self, root, *args, **kwargs):
            if self.version == "policy-cleanup":
                return [], [root / rel for rel in self.files]
            return real_uninstall(self, root, *args, **kwargs)

        monkeypatch.setattr(IntegrationManifest, "uninstall", uninstall)
        with caplog.at_level("WARNING", logger="specify_cli.integrations.codex"):
            manifest = self._setup(tmp_path, enabled=False)
        assert path.exists()
        assert self.PLAN_REL in manifest.files
        assert f"Could not remove {self.PLAN_REL}" in caplog.text
        assert "upgrade codex` again to retry" in caplog.text

    @pytest.mark.skipif(
        os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
        reason="POSIX directory permissions, which root bypasses",
    )
    @pytest.mark.parametrize("existing", [True, False])
    def test_preflight_refuses_a_policy_directory_it_cannot_write(self, tmp_path, existing):
        if existing:
            # The rewrite's backup goes beside the writable file.
            agents = self._seed(tmp_path).parent
        else:
            agents = tmp_path / ".agents/skills/speckit-tasks/agents"
            agents.mkdir(parents=True)
        agents.chmod(0o555)
        try:
            with pytest.raises(ValueError, match="Directory is not writable"):
                get_integration("codex").preflight_setup(
                    tmp_path, {"no_model_invocation": True}, script_type="sh",
                )
        finally:
            agents.chmod(0o755)

    @pytest.mark.parametrize("sharing", [False, True])
    def test_preflight_probes_write_access_where_access_ignores_the_acl(
        self, tmp_path, monkeypatch, sharing
    ):
        from specify_cli.file_helper import FileHelper
        from specify_cli.integrations import codex

        class SharingViolation(PermissionError):
            winerror = 32

        self._seed(tmp_path)
        error = SharingViolation if sharing else PermissionError
        real_open_rewrite = FileHelper.open_rewrite

        def open_rewrite(self, rel):
            if Path(rel).name == "openai.yaml":
                raise error(errno.EACCES, "Access is denied")
            return real_open_rewrite(self, rel)

        # As on Windows, where ``os.access`` passes a file its ACL denies.
        monkeypatch.setattr(codex, "_PROBE_WRITE_ACCESS", True)
        monkeypatch.setattr(FileHelper, "open_rewrite", open_rewrite)
        def preflight():
            return get_integration("codex").preflight_setup(
                tmp_path, {"no_model_invocation": True}, script_type="sh",
            )

        if sharing:
            # Held open by another program is not a denial.
            assert preflight() is None
        else:
            with pytest.raises(ValueError, match="speckit-plan/agents/openai.yaml.*cannot be opened for writing"):
                preflight()

    @pytest.mark.skipif(os.name != "nt", reason="Windows access-control lists")
    def test_preflight_refuses_a_policy_file_its_acl_denies_writing(self, tmp_path):
        path = self._seed(tmp_path)
        subprocess.run(
            ["icacls", str(path), "/deny", "*S-1-1-0:(WD,AD)"], check=True, capture_output=True,
        )
        try:
            assert os.access(path, os.W_OK)  # the read-only attribute is not set
            with pytest.raises(ValueError, match="cannot be opened for writing"):
                get_integration("codex").preflight_setup(
                    tmp_path, {"no_model_invocation": True}, script_type="sh",
                )
        finally:
            subprocess.run(["icacls", str(path), "/reset"], check=True, capture_output=True)

    def test_failed_policy_write_is_left_to_an_active_lifecycle_journal(self, tmp_path, monkeypatch):
        from specify_cli.integrations._file_changes import file_change_observer

        self._seed(tmp_path)
        self._fail_policy_record(monkeypatch, tmp_path)
        token = file_change_observer.set(lambda *args: None)
        try:
            with pytest.raises(OSError, match="disk full"):
                self._setup(tmp_path)
        finally:
            file_change_observer.reset(token)
        assert self._yaml(tmp_path / self.PLAN_REL)["policy"] == self.POLICY
        # Every policy before the failing one, the plan aside.
        assert len(self._other_policies(tmp_path)) == len(CORE_COMMAND_NAMES) - 2

    def test_unreadable_prior_manifest_leaves_policies_in_place(self, tmp_path, caplog):
        path = self._seed(tmp_path)
        manifest = self._setup(tmp_path)
        manifest.save()
        policies = {p: p.read_bytes() for p in [path, *self._other_policies(tmp_path)]}
        manifest.manifest_path.write_text("{not json", encoding="utf-8")
        with caplog.at_level("WARNING", logger="specify_cli.integrations.codex"):
            self._setup(tmp_path, enabled=False)
        assert "Could not read prior manifest" in caplog.text
        assert {p: p.read_bytes() for p in policies} == policies

    def test_forced_teardown_deletes_an_edited_generated_file(self, tmp_path):
        manifest = self._setup(tmp_path)
        path = tmp_path / self.PLAN_REL
        path.write_text(
            "interface:\n  display_name: Plan\npolicy:\n  allow_implicit_invocation: false\n",
            encoding="utf-8",
        )
        get_integration("codex").teardown(tmp_path, manifest, force=True)
        assert not path.exists()
        assert self._other_policies(tmp_path) == []

    def test_teardown_keeps_a_generated_file_edited_after_it_was_verified(
        self, tmp_path, monkeypatch
    ):
        from specify_cli.integrations.codex import CodexIntegration

        manifest = self._setup(tmp_path)
        path = tmp_path / self.PLAN_REL
        edited = b"interface:\n  display_name: Mine\npolicy:\n  allow_implicit_invocation: false\n"
        real_is_generated = CodexIntegration._is_generated
        plan_rel = self.PLAN_REL

        def edit_after_check(integration, root, rel, prior, *args):
            generated = real_is_generated(integration, root, rel, prior, *args)
            if rel == plan_rel:
                path.write_bytes(edited)
            return generated

        monkeypatch.setattr(CodexIntegration, "_is_generated", edit_after_check)
        get_integration("codex").teardown(tmp_path, manifest)
        monkeypatch.undo()
        assert path.read_bytes() == edited
        assert self._other_policies(tmp_path) == []

    def test_forced_teardown_keeps_a_user_file_and_removes_only_the_policy(self, tmp_path):
        path = self._seed(tmp_path)
        manifest = self._setup(tmp_path)
        get_integration("codex").teardown(tmp_path, manifest, force=True)
        assert self._yaml(path) == {"interface": {"display_name": "Plan"}}
        assert self._other_policies(tmp_path) == []

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks are unavailable")
    def test_policy_behind_dangling_agents_symlink_stays_tracked(self, tmp_path):
        self._setup(tmp_path).save()
        path = tmp_path / self.PLAN_REL
        generated = path.read_bytes()
        agents_dir = path.parent
        path.unlink()
        agents_dir.rmdir()
        agents_dir.symlink_to(tmp_path / "missing", target_is_directory=True)

        manifest = self._setup(tmp_path, enabled=False)
        assert manifest.ownership_modes[self.PLAN_REL] == "whole"
        manifest.save()

        agents_dir.unlink()
        agents_dir.mkdir()
        path.write_bytes(generated)
        manifest = self._setup(tmp_path, enabled=False)
        assert not path.exists()
        assert self.PLAN_REL not in manifest.files

    @pytest.mark.parametrize(
        "blocker",
        [".agents/skills/speckit-plan/agents", ".agents/skills/speckit-plan"],
        ids=["agents-file", "skill-dir-file"],
    )
    def test_non_directory_on_policy_path_is_rejected_before_writing(self, tmp_path, blocker):
        (tmp_path / blocker).parent.mkdir(parents=True)
        (tmp_path / blocker).write_bytes(b"not a directory\n")
        with pytest.raises(ValueError, match=f"{blocker} is not a directory"):
            self._setup(tmp_path)
        assert not list((tmp_path / ".agents" / "skills").glob("*/SKILL.md"))
        assert (tmp_path / blocker).read_bytes() == b"not a directory\n"

    def test_stale_cleanup_never_deletes_policy_files(self):
        exclusions = get_integration("codex").stale_cleanup_exclusions()
        assert self.PLAN_REL in exclusions
        assert ".agents/skills/speckit-specify/agents/openai.yaml" in exclusions


@pytest.mark.filterwarnings("ignore:Cannot compose command 'speckit.wrap-test':UserWarning")
class TestCodexNoModelInvocationPresets:
    """Preset overrides rewrite ``SKILL.md`` without running ``setup()`` (#2654)."""

    SKILL = ".agents/skills/speckit-specify"

    @staticmethod
    def _add_and_remove_self_test_preset(project):
        from tests.specify_cli.integrations._helpers import _run_in_project

        skill_md = project / TestCodexNoModelInvocationPresets.SKILL / "SKILL.md"
        result = _run_in_project(
            project, ["preset", "add", "--dev", str(REPO_ROOT / "presets" / "self-test")]
        )
        assert result.exit_code == 0, result.output
        overridden = "preset:self-test" in skill_md.read_text(encoding="utf-8")
        policy_while_overridden = sorted((skill_md.parent).rglob("openai.yaml"))
        result = _run_in_project(project, ["preset", "remove", "self-test"])
        assert result.exit_code == 0, result.output
        assert "preset:self-test" not in skill_md.read_text(encoding="utf-8")
        return overridden, policy_while_overridden

    def test_policy_survives_preset_override_and_removal(self, tmp_path):
        import yaml

        from tests.specify_cli.integrations._helpers import _init_project

        project = _init_project(tmp_path, "codex", "--no-model-invocation")
        policy = project / self.SKILL / "agents" / "openai.yaml"
        before = policy.read_bytes()
        overridden, during = self._add_and_remove_self_test_preset(project)
        assert overridden
        assert during == [policy]
        assert policy.read_bytes() == before
        assert yaml.safe_load(before) == {"policy": {"allow_implicit_invocation": False}}

    def test_preset_override_adds_no_policy_without_option(self, tmp_path):
        from tests.specify_cli.integrations._helpers import _init_project

        project = _init_project(tmp_path, "codex")
        overridden, during = self._add_and_remove_self_test_preset(project)
        assert overridden
        assert during == []
        assert not (project / self.SKILL / "agents").exists()


class TestCodexRewriteDurability:
    """The rewrite does not depend on flushing the backup's directory."""

    @pytest.mark.skipif(os.name == "nt", reason="POSIX creation path")
    def test_rewrite_succeeds_when_the_directory_cannot_be_flushed(self, tmp_path, monkeypatch):
        owner = TestCodexNoModelInvocationOwnership()
        path = owner._seed(tmp_path)
        real_fsync = os.fsync

        def fsync(fd):
            # As on Linux's O_PATH and search-only directory descriptors.
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(errno.EBADF, "Bad file descriptor")
            return real_fsync(fd)

        monkeypatch.setattr(os, "fsync", fsync)
        owner._setup(tmp_path)
        monkeypatch.undo()
        assert owner._yaml(path)["policy"] == {"allow_implicit_invocation": False}
        assert not list(tmp_path.rglob("*.speckit-backup"))

    @pytest.mark.skipif(sys.platform != "darwin", reason="macOS F_FULLFSYNC")
    def test_rewrite_is_fully_flushed_before_the_backup_is_removed(self, tmp_path, monkeypatch):
        import fcntl

        owner = TestCodexNoModelInvocationOwnership()
        path = owner._seed(tmp_path)
        inode = path.stat().st_ino
        backup = path.with_name(path.name + ".speckit-backup")
        real_fcntl = fcntl.fcntl
        flushed = []

        def record(fd, command, *args):
            if command == fcntl.F_FULLFSYNC and os.fstat(fd).st_ino == inode:
                flushed.append(backup.exists())
            return real_fcntl(fd, command, *args)

        monkeypatch.setattr(fcntl, "fcntl", record)
        owner._setup(tmp_path)
        monkeypatch.undo()
        assert flushed == [True]
        assert not backup.exists()

    @pytest.mark.skipif(sys.platform != "darwin", reason="macOS F_FULLFSYNC")
    @pytest.mark.parametrize("code, raises", [(errno.ENOTSUP, False), (errno.EIO, True)])
    def test_rewrite_raises_only_real_full_fsync_errors(self, tmp_path, monkeypatch, code, raises):
        import fcntl

        owner = TestCodexNoModelInvocationOwnership()
        path = owner._seed(tmp_path)
        original = path.read_bytes()
        inode = path.stat().st_ino
        real_fcntl = fcntl.fcntl
        failed = []

        def fail(fd, command, *args):
            # Only the rewrite's flush; the restore that follows succeeds.
            if command == fcntl.F_FULLFSYNC and os.fstat(fd).st_ino == inode and not failed:
                failed.append(fd)
                raise OSError(code, os.strerror(code))
            return real_fcntl(fd, command, *args)

        monkeypatch.setattr(fcntl, "fcntl", fail)
        if raises:
            with pytest.raises(OSError):
                owner._setup(tmp_path)
        else:
            owner._setup(tmp_path)
        monkeypatch.undo()
        if raises:
            # The failed flush restores the previous bytes before propagating.
            assert path.read_bytes() == original
        else:
            assert owner._yaml(path)["policy"] == {"allow_implicit_invocation": False}
        assert not list(tmp_path.rglob("*.speckit-backup"))


class TestCodexManifestInternals:
    """Pins the manifest internals the Codex policy cleanup depends on.

    The public manifest API cannot record a prior hash without re-reading the
    file, and has no public path validator, so the Codex package uses
    ``IntegrationManifest._files`` and ``_validate_record_path``. A change to
    either should fail here rather than silently in cleanup.
    """

    REL = ".agents/skills/speckit-plan/agents/openai.yaml"

    def test_retained_entry_is_public_and_survives_save_and_load(self, tmp_path):
        codex = get_integration("codex")
        manifest = IntegrationManifest("codex", tmp_path)
        codex._retain(manifest, self.REL, "0" * 64, "partial")
        assert manifest.files == {self.REL: "0" * 64}
        assert manifest.ownership_modes == {self.REL: "partial"}

        manifest.save()
        loaded = IntegrationManifest.load("codex", tmp_path)
        assert loaded.files == {self.REL: "0" * 64}
        assert loaded.ownership_modes == {self.REL: "partial"}

    def test_uninstall_honours_retained_entries(self, tmp_path):
        import hashlib

        codex = get_integration("codex")
        kept = tmp_path / ".agents/skills/speckit-specify/agents/openai.yaml"
        removed = tmp_path / self.REL
        for path in (kept, removed):
            path.parent.mkdir(parents=True)
            path.write_bytes(b"policy:\n  allow_implicit_invocation: false\n")
        digest = hashlib.sha256(removed.read_bytes()).hexdigest()
        manifest = IntegrationManifest("codex", tmp_path)
        codex._retain(manifest, kept.relative_to(tmp_path).as_posix(), digest, "partial")
        codex._retain(manifest, self.REL, digest, "whole")

        manifest.uninstall(tmp_path, remove_manifest=False)
        assert kept.exists()
        assert not removed.exists()

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks are unavailable")
    def test_validate_record_path_accepts_missing_file_and_rejects_symlinked_ancestor(self, tmp_path):
        from specify_cli.integrations.manifest import _validate_record_path

        assert _validate_record_path(Path(self.REL), tmp_path) == tmp_path / self.REL

        real = tmp_path / "elsewhere"
        real.mkdir()
        (tmp_path / ".agents").symlink_to(real, target_is_directory=True)
        with pytest.raises(ValueError):
            _validate_record_path(Path(self.REL), tmp_path)


_COMMAND_STEP = (CommandStep, {"command": "speckit.plan", "input": {"args": "body"}})
_PROMPT_STEP = (PromptStep, {"type": "prompt", "prompt": "Summarise"})
# Captured agent output that passes the host's value pattern, so only Codex's
# own rule rejects it.
_SECRET_OUTPUT = "FAKEsecret0123456789"


class TestCodexDispatchSettings:
    """Per-step ``reasoning_effort`` and ``context_size`` (#4916)."""

    _CODEX_RULE = "positive integer token count (model_context_window)"

    @pytest.fixture
    def runs(self, monkeypatch):
        calls = []

        def fake_run(args, **kwargs):
            calls.append(list(args))
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        monkeypatch.setattr(subprocess, "run", fake_run)
        return calls

    @pytest.mark.parametrize("via", ["dispatch_command", "build_exec_args"])
    def test_build_exec_args_declares_both_settings(self, via):
        assert effective_dispatch_settings(
            get_integration("codex"), via=via
        ) == frozenset({"reasoning_effort", "context_size"})

    def test_settings_become_config_overrides_after_model(self):
        args = get_integration("codex").build_exec_args(
            "do it", model="gpt-5", reasoning_effort="high", context_size="200000"
        )
        assert args == [
            "codex", "exec", "do it",
            "--model", "gpt-5",
            "-c", 'model_reasoning_effort="high"',
            "-c", "model_context_window=200000",
            "--json",
        ]

    @pytest.mark.parametrize("value", ["high", "xhigh", "v2.max-ultra_1"])
    def test_reasoning_effort_is_embedded_as_a_toml_string(self, value):
        args = get_integration("codex").build_exec_args(
            "do it", reasoning_effort=value, output_json=False
        )
        assert args[-2] == "-c"
        assert tomllib.loads(args[-1]) == {"model_reasoning_effort": value}

    def test_reasoning_effort_values_are_left_to_codex(self):
        args = get_integration("codex").build_exec_args(
            "do it", reasoning_effort="bogus"
        )
        assert args[-3:] == ["-c", 'model_reasoning_effort="bogus"', "--json"]

    @pytest.mark.parametrize("value", ["1", "200000", "9223372036854775807"])
    def test_context_size_accepts_canonical_i64_token_counts(self, value):
        args = get_integration("codex").build_exec_args(
            "do it", context_size=value, output_json=False
        )
        assert args[-2:] == ["-c", f"model_context_window={value}"]
        assert tomllib.loads(args[-1]) == {"model_context_window": int(value)}

    @pytest.mark.parametrize(
        ("value", "reason"),
        [
            ("0", _CODEX_RULE),
            ("01", _CODEX_RULE),
            ("9223372036854775808", _CODEX_RULE),
            ("1e5", _CODEX_RULE),
            ("long_context", _CODEX_RULE),
            ("-5", "starting with a letter or digit"),
        ],
        ids=["zero", "leading-zero", "above-i64", "exponent", "tier-name", "negative"],
    )
    def test_context_size_rejects_other_values(self, value, reason):
        with pytest.raises(DispatchSettingsError) as excinfo:
            get_integration("codex").build_exec_args("do it", context_size=value)
        assert excinfo.value.setting == "context_size"
        assert reason in str(excinfo.value)

    def test_rejected_context_size_is_not_echoed(self):
        with pytest.raises(DispatchSettingsError) as excinfo:
            get_integration("codex").build_exec_args(
                "do it", context_size=_SECRET_OUTPUT
            )
        message = str(excinfo.value)
        assert _SECRET_OUTPUT not in message
        assert self._CODEX_RULE in message

    def test_unset_settings_leave_argv_unchanged(self):
        codex = get_integration("codex")
        baseline = ["codex", "exec", "do it", "--model", "gpt-5", "--json"]
        assert codex.build_exec_args("do it", model="gpt-5") == baseline
        assert codex.build_exec_args(
            "do it", model="gpt-5", reasoning_effort=None, context_size=None
        ) == baseline

    def test_dispatch_command_forwards_settings(self, runs):
        get_integration("codex").dispatch_command(
            "speckit.plan",
            "body",
            stream=False,
            reasoning_effort="low",
            context_size="128000",
        )
        (args,) = runs
        assert args[1:] == [
            "exec", "$speckit-plan body",
            "-c", 'model_reasoning_effort="low"',
            "-c", "model_context_window=128000",
            "--json",
        ]

    def test_overrides_follow_extra_args(self, monkeypatch, runs):
        monkeypatch.setenv(
            "SPECKIT_INTEGRATION_CODEX_EXTRA_ARGS", "--sandbox workspace-write"
        )
        codex = get_integration("codex")
        settings = {"reasoning_effort": "high", "context_size": "200000"}
        tail = [
            "--model", "gpt-5",
            "-c", 'model_reasoning_effort="high"',
            "-c", "model_context_window=200000",
            "--json",
        ]
        assert codex.build_exec_args("do it", model="gpt-5", **settings) == [
            "codex", "exec", "do it", "--sandbox", "workspace-write", *tail
        ]
        codex.dispatch_command(
            "speckit.plan", "body", model="gpt-5", stream=False, **settings
        )
        (args,) = runs
        assert args[1:] == [
            "exec", "$speckit-plan body", "--sandbox", "workspace-write", *tail
        ]

    def test_dispatch_command_rejects_before_the_cli_starts(self, runs):
        with pytest.raises(DispatchSettingsError) as excinfo:
            get_integration("codex").dispatch_command(
                "speckit.plan", stream=False, context_size="long_context"
            )
        assert excinfo.value.setting == "context_size"
        assert self._CODEX_RULE in str(excinfo.value)
        assert runs == []

    @staticmethod
    def _execute(monkeypatch, tmp_path, step, config, *, steps=None, **settings):
        monkeypatch.setattr(shutil, "which", lambda name, *a, **k: f"/bin/{name}")
        return step().execute(
            {"id": "ask", **config, **settings},
            StepContext(
                default_integration="codex",
                project_root=str(tmp_path),
                steps=steps or {},
            ),
        )

    @pytest.mark.parametrize(
        ("step", "config", "prompt"),
        [(*_COMMAND_STEP, "$speckit-plan body"), (*_PROMPT_STEP, "Summarise")],
        ids=["command", "prompt"],
    )
    def test_workflow_steps_dispatch_settings(
        self, monkeypatch, tmp_path, runs, step, config, prompt
    ):
        result = self._execute(
            monkeypatch,
            tmp_path,
            step,
            config,
            reasoning_effort="high",
            context_size="200000",
        )
        assert result.status == StepStatus.COMPLETED, result.error
        assert result.output["reasoning_effort"] == "high"
        assert result.output["context_size"] == "200000"
        (args,) = runs
        assert args[1:] == [
            "exec", prompt,
            "-c", 'model_reasoning_effort="high"',
            "-c", "model_context_window=200000",
        ]

    @pytest.mark.parametrize(
        ("step", "config"), [_COMMAND_STEP, _PROMPT_STEP], ids=["command", "prompt"]
    )
    def test_workflow_steps_reject_invalid_context_size(
        self, monkeypatch, tmp_path, runs, step, config
    ):
        result = self._execute(
            monkeypatch, tmp_path, step, config, context_size="long_context"
        )
        assert result.status == StepStatus.FAILED
        assert result.output["dispatched"] is False
        assert self._CODEX_RULE in result.error
        assert runs == []

    @pytest.mark.parametrize(
        ("step", "config"), [_COMMAND_STEP, _PROMPT_STEP], ids=["command", "prompt"]
    )
    def test_workflow_steps_do_not_echo_captured_output(
        self, monkeypatch, tmp_path, runs, step, config
    ):
        result = self._execute(
            monkeypatch,
            tmp_path,
            step,
            config,
            steps={"probe": {"output": {"stdout": _SECRET_OUTPUT}}},
            context_size="{{ steps.probe.output.stdout }}",
        )
        assert result.status == StepStatus.FAILED
        assert _SECRET_OUTPUT not in result.error
        assert self._CODEX_RULE in result.error
        assert result.error.endswith(" (set by step)")
        assert runs == []
