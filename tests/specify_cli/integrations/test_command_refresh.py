"""Tests for ``specify integration refresh`` (issue #5732)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

import pytest
import yaml

from specify_cli.extensions import ExtensionManager
from specify_cli.file_helper import FileHelper
from specify_cli.integrations._lifecycle import _journalled
from specify_cli.integrations.manifest import IntegrationManifest
from tests.conftest import strip_ansi
from tests.specify_cli.integrations._helpers import (
    _init_project,
    _run_in_project,
    _symlink_or_skip,
)


def _make_dev_extension(
    root: Path, ext_id: str = "my-ext", *, extra_commands: tuple[dict, ...] = ()
) -> Path:
    ext_dir = root / ext_id
    (ext_dir / "commands").mkdir(parents=True)
    (ext_dir / "commands" / "hello.md").write_text(
        "---\ndescription: Sample extension command\n---\nHello from extension\n",
        encoding="utf-8",
    )
    manifest = {
        "schema_version": "1.0",
        "extension": {
            "id": ext_id,
            "name": "My Extension",
            "version": "1.0.0",
            "description": "Test extension",
        },
        "requires": {"speckit_version": ">=0.1.0"},
        "provides": {
            "commands": [
                {
                    "name": f"speckit.{ext_id}.hello",
                    "file": "commands/hello.md",
                    "description": "Sample extension command",
                },
                *extra_commands,
            ]
        },
    }
    (ext_dir / "extension.yml").write_text(yaml.dump(manifest), encoding="utf-8")
    return ext_dir


class TestIntegrationRefresh:
    def test_refresh_registers_extension_for_non_default_codex_without_changing_default(
        self, tmp_path: Path
    ) -> None:
        project = _init_project(tmp_path, "claude")
        result = _run_in_project(project, ["integration", "install", "codex", "--script", "sh"])
        assert result.exit_code == 0, result.output

        ext_src = _make_dev_extension(tmp_path)
        result = _run_in_project(project, ["extension", "add", "--dev", str(ext_src)])
        assert result.exit_code == 0, result.output

        # Precondition: active claude has the skill, inactive codex does not.
        assert (project / ".claude" / "skills" / "speckit-my-ext-hello" / "SKILL.md").exists()
        codex_skill = project / ".agents" / "skills" / "speckit-my-ext-hello" / "SKILL.md"
        assert not codex_skill.exists()

        plan_template = project / ".specify" / "templates" / "plan-template.md"
        common_sh = project / ".specify" / "scripts" / "bash" / "common.sh"
        plan_before = plan_template.read_bytes()
        common_before = common_sh.read_bytes()
        integration_before = (project / ".specify" / "integration.json").read_text(encoding="utf-8")
        init_opts_before = (project / ".specify" / "init-options.json").read_text(encoding="utf-8")

        result = _run_in_project(project, ["integration", "refresh", "codex"])
        assert result.exit_code == 0, result.output
        assert "Refreshed extensions and presets for codex" in strip_ansi(result.output)

        assert codex_skill.exists()
        assert "Hello from extension" in codex_skill.read_text(encoding="utf-8")

        ext_reg = json.loads(
            (project / ".specify" / "extensions" / ".registry").read_text(encoding="utf-8")
        )
        registered = ext_reg["extensions"]["my-ext"]["registered_commands"]
        assert "claude" in registered
        assert "codex" in registered

        # Default integration, init-options, and shared templates/scripts must be untouched.
        assert (project / ".specify" / "integration.json").read_text(encoding="utf-8") == integration_before
        assert (project / ".specify" / "init-options.json").read_text(encoding="utf-8") == init_opts_before
        assert plan_template.read_bytes() == plan_before
        assert common_sh.read_bytes() == common_before

    def test_refresh_respects_skills_mode_on_non_default_command_backed_integration(
        self, tmp_path: Path
    ) -> None:
        project = _init_project(tmp_path, "claude")
        result = _run_in_project(
            project,
            [
                "integration",
                "install",
                "copilot",
                "--force",
                "--script",
                "sh",
                "--integration-options",
                "--skills",
            ],
        )
        assert result.exit_code == 0, result.output

        ext_src = _make_dev_extension(tmp_path)
        result = _run_in_project(project, ["extension", "add", "--dev", str(ext_src)])
        assert result.exit_code == 0, result.output

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 0, result.output

        assert (project / ".github" / "skills" / "speckit-my-ext-hello" / "SKILL.md").exists()
        assert not (project / ".github" / "agents" / "speckit.my-ext.hello.agent.md").exists()
        # Default stays claude.
        init_opts = json.loads((project / ".specify" / "init-options.json").read_text(encoding="utf-8"))
        assert init_opts["ai"] == "claude"

    def test_refresh_registers_command_mode_integration_when_skills_agent_is_default(
        self, tmp_path: Path
    ) -> None:
        project = _init_project(tmp_path, "codex")
        result = _run_in_project(
            project,
            [
                "integration",
                "install",
                "copilot",
                "--force",
                "--script",
                "sh",
                "--integration-options",
                "--commands",
            ],
        )
        assert result.exit_code == 0, result.output

        ext_src = _make_dev_extension(tmp_path)
        result = _run_in_project(project, ["extension", "add", "--dev", str(ext_src)])
        assert result.exit_code == 0, result.output

        copilot_cmd = project / ".github" / "agents" / "speckit.my-ext.hello.agent.md"
        assert not copilot_cmd.exists()

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 0, result.output

        assert copilot_cmd.exists()
        assert not (project / ".github" / "skills" / "speckit-my-ext-hello").exists()
        integration_data = json.loads(
            (project / ".specify" / "integration.json").read_text(encoding="utf-8")
        )
        assert integration_data["default_integration"] == "codex"

    @staticmethod
    def _codex_refresh_project(tmp_path: Path, allow_symlinks: bool) -> Path:
        project = _init_project(tmp_path, "claude")
        for args in (["integration", "install", "codex", "--script", "sh"],
                     ["extension", "add", "--dev", str(_make_dev_extension(tmp_path))]):
            result = _run_in_project(project, args)
            assert result.exit_code == 0, result.output
        opts = project / ".specify/init-options.json"
        opts.write_text(json.dumps({**json.loads(opts.read_bytes()), "allow_symlinks": allow_symlinks}),
                        encoding="utf-8")
        return project

    @pytest.mark.parametrize("agent", ["codex", "copilot"])
    @pytest.mark.parametrize("missing", [False, True])
    def test_refresh_reports_unreadable_source_and_registers_valid_command(self, tmp_path, missing, agent):
        project = _init_project(tmp_path, "claude")
        extension = _make_dev_extension(tmp_path, extra_commands=({
            "name": "speckit.my-ext.other", "file": "commands/other.md", "description": "Other",
        },))
        (extension / "commands/other.md").write_bytes(b"Valid command")
        install = ["integration", "install", agent, "--script", "sh"]
        if agent == "copilot":
            install.extend(["--force", "--integration-options", "--skills"])
        for args in (install,
                     ["extension", "add", "--dev", str(extension)]):
            result = _run_in_project(project, args)
            assert result.exit_code == 0, result.output
        source = project / ".specify/extensions/my-ext/commands/hello.md"
        if missing:
            source.unlink()
        else:
            source.write_bytes(b"\xff")

        result = _run_in_project(project, ["integration", "refresh", agent])
        assert result.exit_code == 1, result.output
        assert "hello.md" in strip_ansi(result.output)
        assert "Refreshed extensions" not in result.output
        skills = project / (".agents/skills" if agent == "codex" else ".github/skills")
        assert not (skills / "speckit-my-ext-hello/SKILL.md").exists()
        assert (skills / "speckit-my-ext-other/SKILL.md").is_file()

    @pytest.mark.parametrize("missing", [
        "presets/tasks-preset/commands/speckit.tasks.md",
        "presets/tasks-preset/preset.yml",
        "extensions/my-ext/extension.yml",
    ])
    def test_skills_refresh_reports_missing_enabled_sources(self, tmp_path, tasks_preset_src, missing):
        project = _init_project(tmp_path, "claude")
        for args in (
            ["integration", "install", "copilot", "--force", "--script", "sh",
             "--integration-options", "--skills"],
            ["preset", "add", "--dev", str(tasks_preset_src)],
            ["extension", "add", "--dev", str(_make_dev_extension(tmp_path))],
        ):
            result = _run_in_project(project, args)
            assert result.exit_code == 0, result.output
        (project / ".specify" / missing).unlink()
        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert Path(missing).name in strip_ansi(result.output)
        assert "Refreshed extensions" not in result.output

    @pytest.mark.parametrize("parent", [".agents", ".agents/skills"])
    @pytest.mark.parametrize("allow_symlinks", [False, True])
    def test_refresh_rejects_linked_parent_before_mkdir(self, tmp_path, parent, allow_symlinks):
        project = self._codex_refresh_project(tmp_path, allow_symlinks)
        outside = tmp_path / "outside"
        outside.mkdir()
        directory = project / parent
        directory.rename(tmp_path / "original")
        _symlink_or_skip(directory, outside, directory=True)

        result = _run_in_project(project, ["integration", "refresh", "codex"])
        assert list(outside.iterdir()) == []
        assert result.exit_code == 1, result.output

    @pytest.mark.parametrize(("link_kind", "allow_symlinks"), [
        ("directory", False), ("directory", True), ("hardlink", False), ("hardlink", True),
    ])
    def test_refresh_protects_edited_skill_through_link(self, tmp_path, link_kind, allow_symlinks):
        project = self._codex_refresh_project(tmp_path, allow_symlinks)
        rel = ".agents/skills/speckit-plan/SKILL.md"
        original_hash = IntegrationManifest.load("codex", project).files[rel]
        plan = project / rel
        plan.write_bytes(b"local plan edits")
        link = plan.parent.parent / "speckit-my-ext-hello"
        if link_kind == "hardlink":
            link.mkdir()
            try:
                (link / "SKILL.md").hardlink_to(plan)
            except OSError as exc:
                pytest.skip(f"Hard links unavailable: {exc}")
        else:
            _symlink_or_skip(link, plan.parent, directory=True)
        registry = project / ".specify/extensions/.registry"
        before = registry.read_bytes()

        result = _run_in_project(project, ["integration", "refresh", "codex"])
        assert plan.read_bytes() == b"local plan edits"
        assert result.exit_code == 1, result.output
        assert (link / "SKILL.md").samefile(plan)
        assert registry.read_bytes() == before
        assert IntegrationManifest.load("codex", project).files[rel] == original_hash

    def test_refresh_registers_presets_and_resyncs_manifest_preserving_edits(
        self, tmp_path: Path, tasks_preset_src: Path
    ) -> None:
        project = _init_project(tmp_path, "claude")
        result = _run_in_project(project, ["integration", "install", "codex", "--script", "sh"])
        assert result.exit_code == 0, result.output
        result = _run_in_project(project, ["preset", "add", "--dev", str(tasks_preset_src)])
        assert result.exit_code == 0, result.output

        edited_rel = ".agents/skills/speckit-plan/SKILL.md"
        before_plan_hash = IntegrationManifest.load("codex", project).files[edited_rel]
        (project / edited_rel).write_bytes(b"User-edited plan skill\n")
        tasks_rel = ".agents/skills/speckit-tasks/SKILL.md"
        before = {
            rel: (digest, (project / rel).read_bytes())
            for rel, digest in IntegrationManifest.load("codex", project).files.items()
            if rel != tasks_rel
        }

        result = _run_in_project(project, ["integration", "refresh", "codex"])
        assert result.exit_code == 0, result.output

        content = (project / tasks_rel).read_bytes()
        assert b"Preset tasks body" in content

        manifest = IntegrationManifest.load("codex", project)
        # Only the core command that the preset overrides is replaced.
        assert before == {
            rel: (digest, (project / rel).read_bytes())
            for rel, digest in manifest.files.items()
            if rel != tasks_rel
        }
        assert manifest.files[tasks_rel] == hashlib.sha256(content).hexdigest()
        assert manifest.files[edited_rel] == before_plan_hash
        assert edited_rel in manifest.check_modified()

    def test_edit_during_manifest_resync_is_not_recorded_as_generated(
        self, tmp_path, tasks_preset_src, monkeypatch
    ):
        from specify_cli.integrations import manifest as manifest_module

        project = _init_project(tmp_path, "claude")
        _run_ok(
            project, ["integration", "install", "codex", "--script", "sh"],
            ["preset", "add", "--dev", str(tasks_preset_src)],
        )
        rel = ".agents/skills/speckit-tasks/SKILL.md"
        tasks = project / rel
        sha256 = manifest_module._sha256
        generated = []

        def edit_after_hashing(path):
            result = sha256(path)
            if not generated and path.samefile(tasks) and b"Preset tasks body" in path.read_bytes():
                generated.append(result)
                path.write_bytes(b"local edits")
            return result

        monkeypatch.setattr(manifest_module, "_sha256", edit_after_hashing)
        _run_in_project(project, ["integration", "refresh", "codex"])
        monkeypatch.undo()
        assert tasks.read_bytes() == b"local edits"
        manifest = IntegrationManifest.load("codex", project)
        assert [manifest.files[rel]] == generated
        assert rel in manifest.check_modified()

    def test_script_edited_during_refresh_is_not_recorded_as_generated(
        self, tmp_path, monkeypatch
    ):
        from specify_cli.integrations import _helpers

        project = _init_project(tmp_path, "claude")
        _run_ok(project, ["integration", "install", "codex", "--script", "sh"])
        rel = ".specify/integrations/codex/scripts/update.sh"
        script = project / rel
        manifest = IntegrationManifest.load("codex", project)
        manifest.record_file(rel, b"generated")
        manifest.save()
        generated = manifest.files[rel]
        register = _helpers._register_presets_for_agent

        def edit_then_register(*args, **kwargs):
            script.write_bytes(b"local edits")
            return register(*args, **kwargs)

        monkeypatch.setattr(_helpers, "_register_presets_for_agent", edit_then_register)
        _run_ok(project, ["integration", "refresh", "codex"])
        manifest = IntegrationManifest.load("codex", project)
        assert manifest.files[rel] == generated
        assert manifest.check_modified() == [rel]

    def test_preset_add_and_remove_preserve_active_manifest(self, tmp_path, tasks_preset_src):
        project = _init_project(tmp_path, "codex")
        rel = ".agents/skills/speckit-tasks/SKILL.md"
        original_hash = IntegrationManifest.load("codex", project).files[rel]

        result = _run_in_project(project, ["preset", "add", "--dev", str(tasks_preset_src)])
        assert result.exit_code == 0, result.output
        tasks = project / rel
        assert b"Preset tasks body" in tasks.read_bytes()
        assert IntegrationManifest.load("codex", project).files[rel] == original_hash

        # Upgrade and refresh both keep treating the preset-modified active skill
        # as changed until the integration is explicitly upgraded with --force.
        upgrade = _run_in_project(project, ["integration", "upgrade", "codex"])
        assert upgrade.exit_code != 0
        assert "modified since installation" in upgrade.output

        preset_bytes = tasks.read_bytes()
        refresh = _run_in_project(project, ["integration", "refresh", "codex"])
        assert refresh.exit_code == 1, refresh.output
        assert tasks.read_bytes() == preset_bytes

        result = _run_in_project(project, ["preset", "remove", "tasks-preset"])
        assert result.exit_code == 0, result.output
        assert b"Preset tasks body" not in tasks.read_bytes()
        assert IntegrationManifest.load("codex", project).files[rel] == original_hash

    def test_refresh_tracks_partial_preset_batch(self, tmp_path, tasks_preset_src):
        project = _init_project(tmp_path, "claude")
        config = tasks_preset_src / "preset.yml"
        data = yaml.safe_load(config.read_bytes())
        data["provides"]["templates"].append(
            {"type": "command", "name": "speckit.plan", "file": "commands/speckit.plan.md"}
        )
        config.write_text(yaml.safe_dump(data), encoding="utf-8")
        (tasks_preset_src / "commands/speckit.plan.md").write_bytes(b"Preset plan body")
        for args in (["integration", "install", "codex", "--script", "sh"],
                     ["preset", "add", "--dev", str(tasks_preset_src)]):
            result = _run_in_project(project, args)
            assert result.exit_code == 0, result.output

        skills = project / ".agents/skills"
        plan = skills / "speckit-plan/SKILL.md"
        plan.write_bytes(b"local plan edits")
        result = _run_in_project(project, ["integration", "refresh", "codex"])
        assert result.exit_code == 1, result.output
        assert plan.read_bytes() == b"local plan edits"
        assert b"Preset tasks body" in (skills / "speckit-tasks/SKILL.md").read_bytes()
        registry = json.loads((project / ".specify/presets/.registry").read_bytes())
        commands = registry["presets"]["tasks-preset"]["registered_commands"]
        assert commands["codex"] == ["speckit.tasks"]

    def test_refresh_preserves_edited_preset_destination(self, tmp_path, tasks_preset_src):
        project = _init_project(tmp_path, "claude")
        for args in (["integration", "install", "codex", "--script", "sh"],
                     ["preset", "add", "--dev", str(tasks_preset_src)]):
            result = _run_in_project(project, args)
            assert result.exit_code == 0, result.output

        rel = ".agents/skills/speckit-tasks/SKILL.md"
        original_hash = IntegrationManifest.load("codex", project).files[rel]
        (project / rel).write_bytes(b"local tasks edits")

        result = _run_in_project(project, ["integration", "refresh", "codex"])
        assert (project / rel).read_bytes() == b"local tasks edits"
        assert IntegrationManifest.load("codex", project).files[rel] == original_hash
        assert result.exit_code == 1, result.output
        assert "local edits" in " ".join(strip_ansi(result.output).split())

    def test_edit_between_registration_phases_is_preserved(
        self, tmp_path, tasks_preset_src, monkeypatch,
    ):
        from specify_cli.integrations import _helpers

        project = _init_project(tmp_path, "claude")
        for args in (["integration", "install", "codex", "--script", "sh"],
                     ["preset", "add", "--dev", str(tasks_preset_src)]):
            result = _run_in_project(project, args)
            assert result.exit_code == 0, result.output

        # Untouched when refresh starts, so its manifest hash proves it then.
        rel = ".agents/skills/speckit-tasks/SKILL.md"
        original_hash = IntegrationManifest.load("codex", project).files[rel]
        register_presets = _helpers._register_presets_for_agent

        def edit_first(*args, **kwargs):
            (project / rel).write_bytes(b"local tasks edits")
            register_presets(*args, **kwargs)

        monkeypatch.setattr(_helpers, "_register_presets_for_agent", edit_first)
        result = _run_in_project(project, ["integration", "refresh", "codex"])
        assert (project / rel).read_bytes() == b"local tasks edits"
        assert IntegrationManifest.load("codex", project).files[rel] == original_hash
        assert result.exit_code == 1, result.output
        assert "local edits" in " ".join(strip_ansi(result.output).split())

    def test_refresh_tracks_partial_copilot_batch_and_continues(self, tmp_path, monkeypatch):
        from specify_cli.agents import CommandRegistrar

        project = self._init_claude_and_command_copilot_with_ext(
            tmp_path,
            extra_commands=({
                "name": "speckit.my-ext.later",
                "file": "commands/hello.md",
                "description": "Second command",
            },),
        )
        other = _make_dev_extension(tmp_path, "other-ext")
        result = _run_in_project(project, ["extension", "add", "--dev", str(other)])
        assert result.exit_code == 0, result.output
        original = CommandRegistrar._write_registered_output

        def fail_later(dest, *args, **kwargs):
            if dest.name == "speckit.my-ext.later.agent.md":
                raise OSError("simulated write failure")
            original(dest, *args, **kwargs)

        monkeypatch.setattr(CommandRegistrar, "_write_registered_output", staticmethod(fail_later))
        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        registry = json.loads((project / ".specify/extensions/.registry").read_bytes())["extensions"]
        assert registry["my-ext"]["registered_commands"]["copilot"] == ["speckit.my-ext.hello"]
        assert registry["other-ext"]["registered_commands"]["copilot"] == ["speckit.other-ext.hello"]
        assert result.exit_code == 1, result.output
        assert "simulated write failure" in " ".join(strip_ansi(result.output).split())
        assert "Refreshed extensions" not in result.output
        agent = project / ".github/agents/speckit.my-ext.hello.agent.md"
        prompt = project / ".github/prompts/speckit.my-ext.hello.prompt.md"
        assert agent.is_file() and prompt.is_file()
        result = _run_in_project(project, ["extension", "remove", "my-ext", "--force"])
        assert result.exit_code == 0, result.output
        assert not agent.exists() and not prompt.exists()

    def test_refresh_requires_installed_integration(self, tmp_path: Path) -> None:
        project = _init_project(tmp_path, "claude")
        result = _run_in_project(project, ["integration", "refresh", "codex"])
        assert result.exit_code == 1
        assert "not installed" in strip_ansi(result.output)

    @staticmethod
    def _init_claude_and_command_copilot_with_ext(
        tmp_path: Path, *, extra_commands: tuple[dict, ...] = ()
    ) -> Path:
        project = _init_project(tmp_path, "claude")
        result = _run_in_project(
            project,
            [
                "integration",
                "install",
                "copilot",
                "--force",
                "--script",
                "sh",
                "--integration-options",
                "--commands",
            ],
        )
        assert result.exit_code == 0, result.output

        ext_src = _make_dev_extension(tmp_path, extra_commands=extra_commands)
        result = _run_in_project(project, ["extension", "add", "--dev", str(ext_src)])
        assert result.exit_code == 0, result.output
        return project

    @pytest.mark.parametrize(
        ("blocked_name", "journalled"),
        [("goodbye", False), ("bye", False), ("bye", True)],
    )
    def test_refresh_preflights_all_copilot_prompts_before_registering_extension(
        self, tmp_path: Path, blocked_name: str, journalled: bool
    ) -> None:
        project = self._init_claude_and_command_copilot_with_ext(
            tmp_path,
            extra_commands=(
                {
                    "name": "speckit.my-ext.goodbye",
                    "file": "commands/hello.md",
                    "description": "Second extension command",
                    "aliases": ["speckit.my-ext.bye"],
                },
            ),
        )
        registry = project / ".specify" / "extensions" / ".registry"
        registry_before = registry.read_bytes()
        agents_dir = project / ".github" / "agents"
        prompts_dir = project / ".github" / "prompts"
        blocked_prompt = prompts_dir / f"speckit.my-ext.{blocked_name}.prompt.md"
        target_content = f"---\nagent: speckit.my-ext.{blocked_name}\n---\n"
        if journalled:
            opts_path = project / ".specify" / "init-options.json"
            opts = json.loads(opts_path.read_bytes())
            opts_path.write_text(json.dumps({**opts, "allow_symlinks": True}), encoding="utf-8")
            target = project / "existing-local-prompt.md"
            target.write_text(target_content, encoding="utf-8")
            _symlink_or_skip(blocked_prompt, target)
            journal = _journalled(project, [], [], {"retained": False})
            expected_warning = "Symlinked integration path"
            remove_blocker = blocked_prompt.unlink
        else:
            blocked_prompt.mkdir(parents=True)
            journal = nullcontext()
            expected_warning = "Expected a regular file"
            remove_blocker = blocked_prompt.rmdir
        existing_prompt = prompts_dir / "speckit.my-ext.hello.prompt.md"
        existing_prompt.write_text("keep existing prompt", encoding="utf-8")

        with journal:
            result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert expected_warning in " ".join(strip_ansi(result.output).split())
        assert registry.read_bytes() == registry_before
        assert list(agents_dir.glob("speckit.my-ext.*")) == []
        assert existing_prompt.read_text(encoding="utf-8") == "keep existing prompt"
        assert sorted(prompts_dir.glob("speckit.my-ext.*")) == sorted([existing_prompt, blocked_prompt])
        if journalled:
            assert blocked_prompt.is_symlink()
            assert target.read_text(encoding="utf-8") == target_content
        else:
            assert blocked_prompt.is_dir()

        remove_blocker()
        # The hand-written prompt is preserved and reported until it is removed.
        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert "Preserving local edits" in " ".join(strip_ansi(result.output).split())
        assert existing_prompt.read_text(encoding="utf-8") == "keep existing prompt"
        existing_prompt.unlink()
        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 0, result.output
        names = ["speckit.my-ext.hello", "speckit.my-ext.goodbye", "speckit.my-ext.bye"]
        registered = json.loads(registry.read_bytes())["extensions"]["my-ext"]["registered_commands"]
        assert registered["copilot"] == names
        for name in names:
            assert (agents_dir / f"{name}.agent.md").is_file()
            assert (prompts_dir / f"{name}.prompt.md").read_text(encoding="utf-8") == f"---\nagent: {name}\n---\n"

        result = _run_in_project(project, ["extension", "remove", "my-ext", "--force"])
        assert result.exit_code == 0, result.output
        assert list(agents_dir.glob("speckit.my-ext.*")) == []
        assert list(prompts_dir.glob("speckit.my-ext.*")) == []

    def test_refresh_refuses_symlinked_copilot_prompt_file_outside_project(
        self, tmp_path: Path
    ) -> None:
        project = self._init_claude_and_command_copilot_with_ext(tmp_path)
        prompts_dir = project / ".github" / "prompts"
        prompts_dir.mkdir(parents=True, exist_ok=True)
        outside = tmp_path / "outside.txt"
        outside.write_text("keep me\n", encoding="utf-8")
        _symlink_or_skip(prompts_dir / "speckit.my-ext.hello.prompt.md", outside)

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert outside.read_text(encoding="utf-8") == "keep me\n"
        normalized_output = " ".join(strip_ansi(result.output).split())
        assert "Refusing symlink" in normalized_output

    def test_refresh_refuses_symlinked_copilot_prompts_dir_outside_project(
        self, tmp_path: Path
    ) -> None:
        import shutil

        project = self._init_claude_and_command_copilot_with_ext(tmp_path)
        prompts_dir = project / ".github" / "prompts"
        if prompts_dir.exists():
            shutil.rmtree(prompts_dir)
        outside_dir = tmp_path / "outside-prompts"
        outside_dir.mkdir()
        _symlink_or_skip(prompts_dir, outside_dir, directory=True)

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert list(outside_dir.iterdir()) == []
        normalized_output = " ".join(strip_ansi(result.output).split())
        assert "Refusing symlink" in normalized_output

    @pytest.mark.parametrize(("owner", "rel"), [
        ("copilot", ".github/agents/speckit.plan.agent.md"),
        ("claude", ".claude/skills/speckit-plan/SKILL.md"),
    ])
    def test_refresh_preserves_edited_copilot_prompt_target(self, tmp_path: Path, owner: str, rel: str) -> None:
        project = self._init_claude_and_command_copilot_with_ext(tmp_path)
        opts_path = project / ".specify/init-options.json"
        options = json.loads(opts_path.read_bytes())
        options["allow_symlinks"] = True
        opts_path.write_text(json.dumps(options), encoding="utf-8")

        original_hash = IntegrationManifest.load(owner, project).files[rel]
        edited = project / rel
        edited.write_bytes(b"local plan edits")
        prompt = project / ".github/prompts/speckit.my-ext.hello.prompt.md"
        _symlink_or_skip(prompt, edited)
        registry = project / ".specify/extensions/.registry"
        before = registry.read_bytes()

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert edited.read_bytes() == b"local plan edits"
        assert result.exit_code == 1, result.output
        warning = "Preserving local edits" if owner == "copilot" else "tracked by claude"
        assert warning in " ".join(strip_ansi(result.output).split())
        assert prompt.is_symlink()
        assert not (project / ".github/agents/speckit.my-ext.hello.agent.md").exists()
        assert registry.read_bytes() == before
        assert IntegrationManifest.load(owner, project).files[rel] == original_hash

    @pytest.mark.parametrize(("rel", "expected_warning", "modify_target"), [
        (".specify/init-options.json", "project init options", False),
        (".specify/integration.json", "integration state", False),
        (".specify/templates/plan-template.md", "tracked by speckit", True),
        (".specify/templates/custom-local.md", "inside .specify", False),
    ])
    def test_refresh_blocks_copilot_prompt_redirect_to_project_state_or_shared_files(
        self, tmp_path: Path, rel: str, expected_warning: str, modify_target: bool
    ) -> None:
        project = self._init_claude_and_command_copilot_with_ext(tmp_path)
        opts_path = project / ".specify/init-options.json"
        options = json.loads(opts_path.read_bytes())
        options["allow_symlinks"] = True
        opts_path.write_text(json.dumps(options), encoding="utf-8")

        target = project / rel
        if rel == ".specify/templates/plan-template.md":
            assert rel in IntegrationManifest.load("speckit", project).files
            if modify_target:
                target.write_bytes(b"local template edits\n")
        elif rel == ".specify/templates/custom-local.md":
            target.write_bytes(b"custom template bytes\n")
        original_bytes = target.read_bytes()

        prompt = project / ".github/prompts/speckit.my-ext.hello.prompt.md"
        _symlink_or_skip(prompt, target)
        registry = project / ".specify/extensions/.registry"
        registry_before = registry.read_bytes()

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert expected_warning in " ".join(strip_ansi(result.output).split())
        assert target.read_bytes() == original_bytes
        assert prompt.is_symlink()
        assert not (project / ".github/agents/speckit.my-ext.hello.agent.md").exists()
        assert registry.read_bytes() == registry_before

    @pytest.mark.parametrize(("owner", "rel", "modified"), [
        ("copilot", ".github/agents/speckit.plan.agent.md", True),
        ("claude", ".claude/skills/speckit-plan/SKILL.md", False),
    ])
    def test_refresh_protects_shared_target_when_tracked_file_and_prompt_both_link_it(
        self, tmp_path: Path, owner: str, rel: str, modified: bool
    ) -> None:
        project = self._init_claude_and_command_copilot_with_ext(tmp_path)
        opts_path = project / ".specify/init-options.json"
        options = json.loads(opts_path.read_bytes())
        options["allow_symlinks"] = True
        opts_path.write_text(json.dumps(options), encoding="utf-8")

        shared = project / ".github/shared-plan.md"
        tracked = project / rel
        if modified:
            shared.write_bytes(b"local shared plan edits\n")
        else:
            shared.write_bytes(tracked.read_bytes())
        original_bytes = shared.read_bytes()
        original_hash = IntegrationManifest.load(owner, project).files[rel]

        tracked.unlink()
        _symlink_or_skip(tracked, shared)
        prompt = project / ".github/prompts/speckit.my-ext.hello.prompt.md"
        _symlink_or_skip(prompt, shared)
        registry = project / ".specify/extensions/.registry"
        registry_before = registry.read_bytes()

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert shared.read_bytes() == original_bytes
        warning = "Preserving local edits" if modified else f"tracked by {owner}"
        assert warning in " ".join(strip_ansi(result.output).split())
        assert tracked.is_symlink()
        assert prompt.is_symlink()
        assert not (project / ".github/agents/speckit.my-ext.hello.agent.md").exists()
        assert registry.read_bytes() == registry_before
        assert IntegrationManifest.load(owner, project).files[rel] == original_hash

    def test_refresh_with_allow_symlinks_blocks_escaping_copilot_prompt_and_allows_contained(
        self, tmp_path: Path
    ) -> None:
        project = _init_project(tmp_path, "claude")
        result = _run_in_project(
            project,
            [
                "integration",
                "install",
                "copilot",
                "--force",
                "--script",
                "sh",
                "--integration-options",
                "--commands",
            ],
        )
        assert result.exit_code == 0, result.output

        # Enable allow_symlinks in project init-options.json (mirrors `init --allow-symlinks`).
        opts_path = project / ".specify" / "init-options.json"
        opts = json.loads(opts_path.read_text(encoding="utf-8"))
        opts["allow_symlinks"] = True
        opts_path.write_text(json.dumps(opts, indent=2) + "\n", encoding="utf-8")

        ext_src = _make_dev_extension(tmp_path)
        result = _run_in_project(project, ["extension", "add", "--dev", str(ext_src)])
        assert result.exit_code == 0, result.output

        prompts_dir = project / ".github" / "prompts"
        prompts_dir.mkdir(parents=True, exist_ok=True)
        prompt_link = prompts_dir / "speckit.my-ext.hello.prompt.md"

        # A contained target is allowed, but content of unknown origin is kept.
        contained = project / ".github" / "contained.prompt.md"
        contained.write_text("mine\n", encoding="utf-8")
        _symlink_or_skip(prompt_link, contained)

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert "Preserving local edits" in " ".join(strip_ansi(result.output).split())
        assert contained.read_text(encoding="utf-8") == "mine\n"

        # Recorded output behind the link is updated.
        contained.write_bytes(b"stale\n")
        record = project / ".specify/integrations/registered-outputs.json"
        data = json.loads(record.read_bytes()) if record.exists() else {"version": 1, "outputs": {}}
        data["outputs"][prompt_link.relative_to(project).as_posix()] = hashlib.sha256(b"stale\n").hexdigest()
        record.write_text(json.dumps(data), encoding="utf-8")
        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 0, result.output
        assert contained.read_text(encoding="utf-8") == "---\nagent: speckit.my-ext.hello\n---\n"

        # Escaping symlink target outside the project must still be rejected.
        prompt_link.unlink()
        outside = tmp_path / "outside.txt"
        outside.write_text("keep me\n", encoding="utf-8")
        _symlink_or_skip(prompt_link, outside)

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert outside.read_text(encoding="utf-8") == "keep me\n"
        normalized_output = " ".join(strip_ansi(result.output).split())
        assert "outside root" in normalized_output

    def test_refresh_preset_refuses_symlinked_copilot_prompt_outside_project(
        self, tmp_path: Path, tasks_preset_src: Path
    ) -> None:
        project = _init_project(tmp_path, "claude")
        result = _run_in_project(
            project,
            [
                "integration",
                "install",
                "copilot",
                "--force",
                "--script",
                "sh",
                "--integration-options",
                "--commands",
            ],
        )
        assert result.exit_code == 0, result.output
        result = _run_in_project(project, ["preset", "add", "--dev", str(tasks_preset_src)])
        assert result.exit_code == 0, result.output

        prompts_dir = project / ".github" / "prompts"
        prompts_dir.mkdir(parents=True, exist_ok=True)
        prompt_link = prompts_dir / "speckit.tasks.prompt.md"
        prompt_link.unlink(missing_ok=True)
        outside = tmp_path / "outside-preset.txt"
        outside.write_text("keep preset safe\n", encoding="utf-8")
        _symlink_or_skip(prompt_link, outside)

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert outside.read_text(encoding="utf-8") == "keep preset safe\n"

    def test_refresh_preset_only_recreates_missing_copilot_agents_dir(
        self, tmp_path: Path, tasks_preset_src: Path
    ) -> None:
        import shutil

        project = _init_project(tmp_path, "claude")
        for args in (
            [
                "integration",
                "install",
                "copilot",
                "--force",
                "--script",
                "sh",
                "--integration-options",
                "--commands",
            ],
            ["preset", "add", "--dev", str(tasks_preset_src)],
        ):
            result = _run_in_project(project, args)
            assert result.exit_code == 0, result.output

        agents_dir = project / ".github" / "agents"
        assert agents_dir.is_dir()
        shutil.rmtree(agents_dir)
        assert not agents_dir.exists()

        integration_before = (project / ".specify" / "integration.json").read_text(encoding="utf-8")
        init_opts_before = (project / ".specify" / "init-options.json").read_text(encoding="utf-8")

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 0, result.output
        assert "Refreshed extensions and presets for copilot" in strip_ansi(result.output)

        agent_file = agents_dir / "speckit.tasks.agent.md"
        prompt_file = project / ".github" / "prompts" / "speckit.tasks.prompt.md"
        assert agent_file.is_file()
        assert prompt_file.is_file()
        assert "Preset tasks body" in agent_file.read_text(encoding="utf-8")

        preset_reg = json.loads(
            (project / ".specify" / "presets" / ".registry").read_text(encoding="utf-8")
        )
        assert "copilot" in preset_reg["presets"]["tasks-preset"]["registered_commands"]
        assert (project / ".specify" / "integration.json").read_text(encoding="utf-8") == integration_before
        assert (project / ".specify" / "init-options.json").read_text(encoding="utf-8") == init_opts_before

    def test_refresh_preset_only_reconciliation_recreates_missing_copilot_agents_dir(
        self, tmp_path: Path, tasks_preset_src: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import shutil

        from specify_cli.presets import PresetManager

        project = _init_project(tmp_path, "claude")
        for args in (
            [
                "integration",
                "install",
                "copilot",
                "--force",
                "--script",
                "sh",
                "--integration-options",
                "--commands",
            ],
            ["preset", "add", "--dev", str(tasks_preset_src)],
        ):
            result = _run_in_project(project, args)
            assert result.exit_code == 0, result.output

        # Add a project override and bypass _register_commands so only
        # reconciliation (register_commands_for_non_skill_agents) can recreate
        # the missing .github/agents directory.
        override = project / ".specify" / "templates" / "overrides" / "speckit.tasks.md"
        override.parent.mkdir(parents=True, exist_ok=True)
        override.write_text(
            "---\ndescription: Project override tasks\n---\nProject override body\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(PresetManager, "_register_commands", lambda self, manifest, preset_dir: {})

        agents_dir = project / ".github" / "agents"
        shutil.rmtree(agents_dir)
        assert not agents_dir.exists()

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 0, result.output
        assert "Refreshed extensions and presets for copilot" in strip_ansi(result.output)

        agent_file = agents_dir / "speckit.tasks.agent.md"
        prompt_file = project / ".github" / "prompts" / "speckit.tasks.prompt.md"
        assert agent_file.is_file()
        assert prompt_file.is_file()
        assert "Project override body" in agent_file.read_text(encoding="utf-8")

    def test_refresh_preset_only_rejects_missing_copilot_agents_under_linked_parent(
        self, tmp_path: Path, tasks_preset_src: Path
    ) -> None:
        import shutil

        project = _init_project(tmp_path, "claude")
        for args in (
            [
                "integration",
                "install",
                "copilot",
                "--force",
                "--script",
                "sh",
                "--integration-options",
                "--commands",
            ],
            ["preset", "add", "--dev", str(tasks_preset_src)],
        ):
            result = _run_in_project(project, args)
            assert result.exit_code == 0, result.output

        outside = tmp_path / "outside-github"
        outside.mkdir()
        github_dir = project / ".github"
        shutil.rmtree(github_dir)
        _symlink_or_skip(github_dir, outside, directory=True)

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert list(outside.iterdir()) == []


def _run_ok(project: Path, *commands: list[str]) -> None:
    for args in commands:
        result = _run_in_project(project, args)
        assert result.exit_code == 0, result.output


def _output(result) -> str:
    return " ".join(strip_ansi(result.output).split())


def _extension_entry(project: Path) -> dict:
    registry = json.loads((project / ".specify/extensions/.registry").read_bytes())
    return registry["extensions"]["my-ext"]


_COPILOT_SKILLS = ["integration", "install", "copilot", "--force", "--script", "sh",
                   "--integration-options", "--skills"]
_OTHER_COMMAND = {"name": "speckit.my-ext.other", "file": "commands/other.md", "description": "Other"}


def _extension_with_other(root: Path) -> Path:
    extension = _make_dev_extension(root, extra_commands=(_OTHER_COMMAND,))
    (extension / "commands/other.md").write_bytes(b"Other body")
    return extension


class TestRefreshSafety:
    def test_missing_manifest_stops_before_registration(self, tmp_path, tasks_preset_src):
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "codex", "--script", "sh"],
            ["preset", "add", "--dev", str(tasks_preset_src)],
            ["extension", "add", "--dev", str(_make_dev_extension(tmp_path))],
        )
        tasks = project / ".agents/skills/speckit-tasks/SKILL.md"
        tasks.write_bytes(b"local tasks edits")
        (project / ".specify/integrations/codex.manifest.json").unlink()

        result = _run_in_project(project, ["integration", "refresh", "codex"])
        assert result.exit_code == 1, result.output
        assert "manifest for 'codex' is missing" in _output(result)
        assert tasks.read_bytes() == b"local tasks edits"
        assert not (project / ".agents/skills/speckit-my-ext-hello").exists()

    @pytest.mark.parametrize("linked", [False, True])
    def test_hermes_skills_stay_inside_home(self, tmp_path, monkeypatch, linked):
        home, outside = tmp_path / "home", tmp_path / "outside"
        home.mkdir()
        outside.mkdir()
        monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "hermes", "--force", "--script", "sh"],
            ["extension", "add", "--dev", str(_make_dev_extension(tmp_path))],
        )
        skill = home / ".hermes/skills/speckit-my-ext-hello"
        if linked:
            _symlink_or_skip(skill, outside, directory=True)

        result = _run_in_project(project, ["integration", "refresh", "hermes"])
        assert result.exit_code == int(linked), result.output
        assert list(outside.iterdir()) == []
        assert (skill / "SKILL.md").is_file() is not linked

    @pytest.mark.parametrize("edited", [False, True])
    def test_generic_output_in_project_root(self, tmp_path, edited):
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "generic", "--force", "--script", "sh",
             "--integration-options", "--commands-dir ."],
            ["extension", "add", "--dev", str(_make_dev_extension(tmp_path))],
        )
        plan = project / "speckit.plan.md"
        if edited:
            plan.write_bytes(b"local plan edits")
        _run_ok(project, ["integration", "refresh", "generic"])
        assert "Hello from extension" in (project / "speckit.my-ext.hello.md").read_text(encoding="utf-8")
        if edited:
            assert plan.read_bytes() == b"local plan edits"

    def test_generic_reports_unsupported_presets_and_registers_extensions(
        self, tmp_path, tasks_preset_src
    ):
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "generic", "--force", "--script", "sh",
             "--integration-options", "--commands-dir .custom/commands"],
            ["extension", "add", "--dev", str(_make_dev_extension(tmp_path))],
            ["preset", "add", "--dev", str(tasks_preset_src)],
        )
        result = _run_in_project(project, ["integration", "refresh", "generic"])
        assert result.exit_code == 1, result.output
        assert "generic integration does not support" in _output(result)
        assert (project / ".custom/commands/speckit.my-ext.hello.md").is_file()

    @pytest.mark.parametrize("agent", ["copilot", "gemini"])
    def test_skipped_command_keeps_owning_its_output(self, tmp_path, agent):
        project = _init_project(tmp_path, "claude")
        install = ["integration", "install", agent, "--force", "--script", "sh"]
        if agent == "copilot":
            install += ["--integration-options", "--commands"]
        _run_ok(
            project, install,
            ["extension", "add", "--dev", str(_extension_with_other(tmp_path))],
            ["integration", "refresh", agent],
        )
        directory = project / (".github" if agent == "copilot" else ".gemini")
        outputs = sorted(directory.rglob("*my-ext*hello*"))
        assert len(outputs) == (2 if agent == "copilot" else 1)
        (project / ".specify/extensions/my-ext/commands/hello.md").unlink()

        result = _run_in_project(project, ["integration", "refresh", agent])
        assert result.exit_code == 1, result.output
        assert set(_extension_entry(project)["registered_commands"][agent]) == {
            "speckit.my-ext.hello", "speckit.my-ext.other",
        }
        _run_ok(project, ["extension", "remove", "my-ext", "--force"])
        assert not any(path.exists() for path in outputs)

    def test_failed_skill_keeps_completed_skills_and_can_be_retried(self, tmp_path, monkeypatch):
        from specify_cli.integrations import _file_changes

        project = _init_project(tmp_path, "claude")
        _run_ok(
            project, _COPILOT_SKILLS,
            ["extension", "add", "--dev", str(_extension_with_other(tmp_path))],
        )
        skills = project / ".github/skills"
        original = _file_changes.write_text

        def fail_later(path, content, **kwargs):
            if path.parent.name == "speckit-my-ext-other":
                original(path, "truncated", **kwargs)
                raise OSError("simulated write failure")
            return original(path, content, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(_file_changes, "write_text", fail_later)
            result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert "simulated write failure" in _output(result)
        assert _extension_entry(project)["registered_skills"] == ["speckit-my-ext-hello"]
        assert not (skills / "speckit-my-ext-other").exists()

        _run_ok(project, ["integration", "refresh", "copilot"])
        assert (skills / "speckit-my-ext-other/SKILL.md").is_file()
        _run_ok(project, ["extension", "remove", "my-ext", "--force"])
        assert list(skills.glob("speckit-my-ext-*")) == []

    @pytest.mark.parametrize("linked", [False, True])
    def test_failed_skill_update_restores_previous_output(self, tmp_path, monkeypatch, linked):
        from specify_cli.integrations import _file_changes

        project = _init_project(tmp_path, "copilot")
        _run_ok(project, ["extension", "add", "--dev", str(_make_dev_extension(tmp_path))])
        skill = project / ".github/skills/speckit-my-ext-hello/SKILL.md"
        if not linked:
            _run_ok(project, ["integration", "refresh", "copilot"])
        elif not skill.is_symlink():
            pytest.skip("Development symlinks unavailable")
        before = skill.read_bytes()
        original = _file_changes.write_text

        def fail(path, content, **kwargs):
            if path == skill:
                original(path, "truncated", **kwargs)
                raise OSError("simulated write failure")
            return original(path, content, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(_file_changes, "write_text", fail)
            result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert skill.is_symlink() is linked
        assert skill.read_bytes() == before
        _run_ok(project, ["integration", "refresh", "copilot"])

    @pytest.mark.parametrize("default", ["claude", "copilot"])
    @pytest.mark.parametrize("state", ["unmodified", "edited", "foreign"])
    def test_skills_mode_updates_only_unmodified_extension_skills(self, tmp_path, default, state):
        project = _init_project(tmp_path, default)
        _run_ok(
            project,
            *([_COPILOT_SKILLS] if default == "claude" else []),
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
            ["integration", "refresh", "copilot"],
        )
        skill = project / ".github/skills/speckit-my-ext-hello/SKILL.md"
        source = project / ".specify/extensions/my-ext/commands/hello.md"
        source.write_text("---\ndescription: New\n---\nUpdated body\n", encoding="utf-8")
        if state == "edited":
            skill.write_text(skill.read_text(encoding="utf-8") + "local note\n", encoding="utf-8")
        elif state == "foreign":
            skill.write_bytes(b"user skill")
        before = skill.read_bytes()

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        if state == "unmodified":
            assert result.exit_code == 0, result.output
            assert "Updated body" in skill.read_text(encoding="utf-8")
        else:
            assert result.exit_code == 1, result.output
            assert "Preserving local edits" in _output(result)
            assert skill.read_bytes() == before

    def test_refresh_after_preset_restores_an_extension_skill(self, tmp_path, tasks_preset_src):
        project = _init_project(tmp_path, "copilot")
        config = tasks_preset_src / "preset.yml"
        data = yaml.safe_load(config.read_bytes())
        data["provides"]["templates"] = [
            {"type": "command", "name": "speckit.my-ext.hello", "file": "commands/speckit.tasks.md"}
        ]
        config.write_text(yaml.safe_dump(data), encoding="utf-8")
        skill = project / ".github/skills/speckit-my-ext-hello/SKILL.md"
        _run_ok(
            project,
            ["extension", "add", "--dev", str(_make_dev_extension(tmp_path))],
            # Replaces the dev-mode symlink, which presets refuse to write through.
            ["integration", "refresh", "copilot"],
            ["preset", "add", "--dev", str(tasks_preset_src)],
            # The preset supplies the skill now; that is not a local edit.
            ["integration", "refresh", "copilot"],
        )
        assert "Preset tasks body" in skill.read_text(encoding="utf-8")
        _run_ok(project, ["preset", "remove", "tasks-preset"])
        source = project / ".specify/extensions/my-ext/commands/hello.md"
        source.write_text("---\ndescription: New\n---\nUpdated body\n", encoding="utf-8")
        _run_ok(project, ["integration", "refresh", "copilot"])
        assert "Updated body" in skill.read_text(encoding="utf-8")

    @pytest.mark.parametrize("command", ["use", "extension"])
    def test_prompt_policy_refusal_is_reported_outside_refresh(self, tmp_path, tasks_preset_src, command):
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "copilot", "--force", "--script", "sh",
             "--integration-options", "--commands"],
            ["preset", "add", "--dev", str(tasks_preset_src)],
        )
        name = "speckit.tasks"
        if command == "extension":
            _run_ok(project, ["integration", "use", "copilot"])
            name = "speckit.my-ext.hello"
        outside = tmp_path / "outside.txt"
        outside.write_bytes(b"keep")
        prompt = project / f".github/prompts/{name}.prompt.md"
        prompt.unlink(missing_ok=True)
        _symlink_or_skip(prompt, outside)

        args = (["integration", "use", "copilot"] if command == "use"
                else ["extension", "add", "--dev", str(_make_dev_extension(tmp_path))])
        result = _run_in_project(project, args)
        assert "Refusing symlink" in _output(result)
        assert outside.read_bytes() == b"keep"

    @pytest.mark.parametrize("mode", ["--commands", "--skills"])
    @pytest.mark.parametrize("strategy", ["wrap", "prepend", "append"])
    def test_uncomposable_preset_command_fails_refresh(self, tmp_path, tasks_preset_src, mode, strategy):
        project = _init_project(tmp_path, "claude")
        config = tasks_preset_src / "preset.yml"
        data = yaml.safe_load(config.read_bytes())
        data["provides"]["templates"].append({
            "type": "command", "name": "speckit.absent.run",
            "file": "commands/speckit.absent.run.md", "strategy": strategy,
        })
        config.write_text(yaml.safe_dump(data), encoding="utf-8")
        (tasks_preset_src / "commands/speckit.absent.run.md").write_bytes(b"Fragment {CORE_TEMPLATE}")
        install = [*_COPILOT_SKILLS[:-1], mode]
        _run_ok(project, install)
        with pytest.warns(UserWarning, match="no base"):
            _run_ok(project, ["preset", "add", "--dev", str(tasks_preset_src)])

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert "speckit.absent.run" in _output(result)
        assert "Refreshed extensions" not in result.output
        tasks = (".github/agents/speckit.tasks.agent.md" if mode == "--commands"
                 else ".github/skills/speckit-tasks/SKILL.md")
        assert "Preset tasks body" in (project / tasks).read_text(encoding="utf-8")

    @pytest.mark.parametrize("agent", ["copilot", "droid"])
    def test_stored_rendering_options_apply_to_preset_skills(self, tmp_path, tasks_preset_src, agent):
        from specify_cli.integrations import get_integration

        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", agent, "--force", "--script", "sh",
             "--integration-options", "--no-model-invocation"],
            ["preset", "add", "--dev", str(tasks_preset_src)],
        )
        # A new process starts from the default instead of setup()'s value.
        integration = get_integration(agent)
        integration._disable_model_invocation = False
        _run_ok(project, ["integration", "refresh", agent])
        root = ".github" if agent == "copilot" else ".factory"
        content = (project / root / "skills/speckit-tasks/SKILL.md").read_text(encoding="utf-8")
        assert "Preset tasks body" in content
        assert "disable-model-invocation: true" in content
        assert integration._disable_model_invocation is False


def _set_options(project: Path, **options) -> None:
    path = project / ".specify/init-options.json"
    path.write_text(json.dumps({**json.loads(path.read_bytes()), **options}), encoding="utf-8")


def _hello_preset(source: Path, body: bytes = b"Preset hello body") -> Path:
    config = source / "preset.yml"
    data = yaml.safe_load(config.read_bytes())
    data["provides"]["templates"] = [
        {"type": "command", "name": "speckit.my-ext.hello", "file": "commands/hello.md"}
    ]
    config.write_text(yaml.safe_dump(data), encoding="utf-8")
    (source / "commands/hello.md").write_bytes(body)
    return source


class TestRefreshOutputOwnership:
    @pytest.mark.parametrize(("agent", "output"), [
        ("claude", ".claude/skills/speckit-my-ext-hello/SKILL.md"),
        ("codex", ".agents/skills/speckit-my-ext-hello/SKILL.md"),
        ("gemini", ".gemini/commands/speckit.my-ext.hello.toml"),
    ])
    @pytest.mark.parametrize("edited", [False, True])
    def test_native_output_is_updated_unless_edited(self, tmp_path, agent, output, edited):
        project = _init_project(tmp_path, "copilot")
        _run_ok(
            project,
            ["integration", "install", agent, "--force", "--script", "sh"],
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
            ["integration", "refresh", agent],
        )
        path = project / output
        source = project / ".specify/extensions/my-ext/commands/hello.md"
        source.write_text("---\ndescription: New\n---\nUpdated body\n", encoding="utf-8")
        if edited:
            path.write_text(path.read_text(encoding="utf-8") + "# local note\n", encoding="utf-8")
        before = path.read_bytes()

        result = _run_in_project(project, ["integration", "refresh", agent])
        assert result.exit_code == int(edited), result.output
        if edited:
            assert "Preserving local edits" in _output(result)
            assert path.read_bytes() == before
            assert _extension_entry(project)["registered_commands"][agent] == ["speckit.my-ext.hello"]
            path.unlink()
            _run_ok(project, ["integration", "refresh", agent])
        assert "Updated body" in path.read_text(encoding="utf-8")

    @pytest.mark.parametrize("agent", ["copilot", "codex"])
    @pytest.mark.parametrize("edit", ["extension", "preset"])
    def test_preset_phase_keeps_edited_skills(self, tmp_path, tasks_preset_src, agent, edit):
        project = _init_project(tmp_path, "claude")
        install = (
            _COPILOT_SKILLS if agent == "copilot"
            else ["integration", "install", agent, "--force", "--script", "sh"]
        )
        add_preset = ["preset", "add", "--dev", str(_hello_preset(tasks_preset_src))]
        refresh = ["integration", "refresh", agent]
        _run_ok(project, install, ["extension", "add", "--dev", str(_make_dev_extension(tmp_path))])
        if edit == "preset":
            _run_ok(project, add_preset)
        _run_ok(project, refresh, refresh)
        root = ".github" if agent == "copilot" else ".agents"
        skill = project / root / "skills/speckit-my-ext-hello/SKILL.md"
        assert ("Preset hello body" in skill.read_text(encoding="utf-8")) is (edit == "preset")
        edited = skill.read_bytes() + b"local note\n"
        skill.write_bytes(edited)
        if edit == "extension":
            _run_ok(project, add_preset)

        result = _run_in_project(project, refresh)
        assert result.exit_code == 1, result.output
        assert _output(result).count("Preserving local edits") == 1
        assert skill.read_bytes() == edited

    def test_recovered_manifest_entry_is_not_proof_of_generated_content(self, tmp_path, tasks_preset_src):
        project = _init_project(tmp_path, "claude")
        _run_ok(project, ["integration", "install", "codex", "--script", "sh"])
        rel = ".agents/skills/speckit-tasks/SKILL.md"
        tasks = project / rel
        tasks.write_bytes(b"user-owned tasks")
        manifest = IntegrationManifest.load("codex", project)
        manifest.record_existing(rel, recovered=True)
        manifest.save()
        _run_ok(project, ["preset", "add", "--dev", str(tasks_preset_src)])

        result = _run_in_project(project, ["integration", "refresh", "codex"])
        assert result.exit_code == 1, result.output
        assert tasks.read_bytes() == b"user-owned tasks"
        assert IntegrationManifest.load("codex", project).is_recovered(rel)

    @pytest.mark.parametrize("recorded", [False, True])
    def test_prompt_cannot_redirect_into_another_integration(self, tmp_path, recorded):
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "copilot", "--force", "--script", "sh",
             "--integration-options", "--commands"],
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
            ["integration", "refresh", "claude"],
        )
        _set_options(project, allow_symlinks=True)
        if not recorded:
            (project / ".specify/integrations/registered-outputs.json").unlink()
        skill = project / ".claude/skills/speckit-my-ext-hello/SKILL.md"
        before = skill.read_bytes()
        prompt = project / ".github/prompts/speckit.my-ext.hello.prompt.md"
        prompt.unlink(missing_ok=True)
        _symlink_or_skip(prompt, skill)

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert "Refusing to redirect" in _output(result)
        assert skill.read_bytes() == before

    @pytest.mark.parametrize("existing", [False, True])
    def test_partial_command_write_is_undone(self, tmp_path, monkeypatch, existing):
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "gemini", "--force", "--script", "sh"],
            ["extension", "add", str(_extension_with_other(tmp_path)), "--dev"],
            *([["integration", "refresh", "gemini"]] if existing else []),
        )
        commands = project / ".gemini/commands"
        failing = commands / "speckit.my-ext.other.toml"
        before = failing.read_bytes() if existing else None
        original = Path.write_text

        def fail(path, content, *args, **kwargs):
            if path == failing:
                original(path, content[:9], *args, **kwargs)
                raise OSError("simulated write failure")
            return original(path, content, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "write_text", fail)
            result = _run_in_project(project, ["integration", "refresh", "gemini"])
        assert result.exit_code == 1, result.output
        assert "simulated write failure" in _output(result)
        assert (commands / "speckit.my-ext.hello.toml").is_file()
        assert (failing.read_bytes() if failing.exists() else None) == before
        _run_ok(
            project,
            ["integration", "refresh", "gemini"],
            ["extension", "remove", "my-ext", "--force"],
        )
        assert list(commands.glob("speckit.my-ext.*")) == []

    @pytest.mark.parametrize("strategy", ["wrap", "append"])
    def test_linked_preset_package_cannot_receive_composed_cache(
        self, tmp_path, tasks_preset_src, strategy
    ):
        config = tasks_preset_src / "preset.yml"
        data = yaml.safe_load(config.read_bytes())
        data["provides"]["templates"][0]["strategy"] = strategy
        config.write_text(yaml.safe_dump(data), encoding="utf-8")
        (tasks_preset_src / "commands/speckit.tasks.md").write_bytes(b"Fragment {CORE_TEMPLATE}")
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "gemini", "--force", "--script", "sh"],
            ["preset", "add", "--dev", str(tasks_preset_src)],
        )
        package = project / ".specify/presets/tasks-preset"
        shutil.rmtree(package / ".composed", ignore_errors=True)
        outside = tmp_path / "outside-preset"
        package.rename(outside)
        _symlink_or_skip(package, outside, directory=True)

        result = _run_in_project(project, ["integration", "refresh", "gemini"])
        assert result.exit_code == 1, result.output
        assert not (outside / ".composed").exists()

    def test_generic_refresh_accepts_hashes_from_older_registries(self, tmp_path):
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "generic", "--force", "--script", "sh",
             "--integration-options", "--commands-dir .custom/commands"],
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
            ["integration", "refresh", "generic"],
        )
        (project / ".specify/integrations/registered-outputs.json").unlink()
        source = project / ".specify/extensions/my-ext/commands/hello.md"
        source.write_text("---\ndescription: New\n---\nUpdated body\n", encoding="utf-8")
        _run_ok(project, ["integration", "refresh", "generic"])
        output = project / ".custom/commands/speckit.my-ext.hello.md"
        assert "Updated body" in output.read_text(encoding="utf-8")

    def test_rolled_back_extension_update_restores_the_output_record(self, tmp_path, monkeypatch):
        from specify_cli.extensions import ExtensionCatalog, ExtensionManager

        project = _init_project(tmp_path, "claude")
        source = _make_dev_extension(tmp_path)
        _run_ok(project, ["extension", "add", str(source), "--dev"], ["integration", "refresh", "claude"])
        record = project / ".specify/integrations/registered-outputs.json"
        skill = project / ".claude/skills/speckit-my-ext-hello/SKILL.md"
        before = record.read_bytes(), skill.read_bytes()

        manifest = source / "extension.yml"
        manifest.write_text(
            manifest.read_text(encoding="utf-8").replace("1.0.0", "1.1.0"), encoding="utf-8"
        )
        (source / "commands/hello.md").write_text(
            "---\ndescription: New\n---\nUpdated body\n", encoding="utf-8"
        )
        archive = Path(shutil.make_archive(str(tmp_path / "update"), "zip", source))
        monkeypatch.setattr(ExtensionCatalog, "get_extension_info", lambda self, ext_id: {
            "id": ext_id, "name": "My Extension", "version": "1.1.0",
            "download_url": "https://example.com/ext.zip",
        })
        monkeypatch.setattr(ExtensionCatalog, "download_extension", lambda self, ext_id: archive)
        monkeypatch.setattr("typer.confirm", lambda _: True)
        install = ExtensionManager.install_from_zip
        during = []

        def fail_after_install(self, *args, **kwargs):
            install(self, *args, **kwargs)
            during.append(record.read_bytes())
            raise OSError("simulated late failure")

        monkeypatch.setattr(ExtensionManager, "install_from_zip", fail_after_install)
        result = _run_in_project(project, ["extension", "update", "my-ext"])
        assert result.exit_code == 1, result.output
        assert "simulated late failure" in _output(result)
        assert during and during[0] != before[0]
        assert (record.read_bytes(), skill.read_bytes()) == before
        _run_ok(project, ["integration", "refresh", "claude"])


def _record(project: Path) -> dict:
    path = project / ".specify/integrations/registered-outputs.json"
    return json.loads(path.read_bytes())["outputs"]


class TestRefreshOwnershipEdgeCases:
    @pytest.mark.parametrize("edited", [False, True])
    def test_legacy_flat_commands_are_retired_only_if_generated(self, tmp_path, edited):
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "qodercli", "--force", "--script", "sh"],
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
        )
        legacy = project / ".qoder/commands/speckit.my-ext.hello.md"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_bytes(b"generated")
        record = project / ".specify/integrations/registered-outputs.json"
        data = json.loads(record.read_bytes())
        data["outputs"][legacy.relative_to(project).as_posix()] = hashlib.sha256(b"generated").hexdigest()
        record.write_text(json.dumps(data), encoding="utf-8")
        if edited:
            legacy.write_bytes(b"edited")

        result = _run_in_project(project, ["integration", "refresh", "qodercli"])
        assert result.exit_code == int(edited), result.output
        assert legacy.exists() is edited
        assert (project / ".qoder/skills/speckit-my-ext-hello/SKILL.md").is_file()
        if edited:
            assert "Preserving local edits" in _output(result)
            assert legacy.read_bytes() == b"edited"

    @pytest.mark.parametrize(("agent", "output"), [
        ("gemini", ".gemini/commands/speckit.my-ext.hello.toml"),
        ("claude", ".claude/skills/speckit-my-ext-hello/SKILL.md"),
        ("copilot", ".github/skills/speckit-my-ext-hello/SKILL.md"),
    ])
    @pytest.mark.parametrize("edited", [False, True])
    def test_edit_made_through_a_development_link_is_kept(self, tmp_path, agent, output, edited):
        project = _init_project(tmp_path, agent)
        _run_ok(project, ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"])
        path = project / output
        if not path.is_symlink():
            pytest.skip("Development links are unavailable")
        source = project / ".specify/extensions/my-ext/commands/hello.md"
        source.write_text("---\ndescription: New\n---\nUpdated body\n", encoding="utf-8")
        if edited:
            path.write_text(path.read_text(encoding="utf-8") + "# local note\n", encoding="utf-8")

        result = _run_in_project(project, ["integration", "refresh", agent])
        assert result.exit_code == int(edited), result.output
        content = path.read_text(encoding="utf-8")
        assert ("# local note" in content) is edited
        assert ("Updated body" in content) is not edited
        if edited:
            assert "Preserving local edits" in _output(result)
            path.unlink()
            _run_ok(project, ["integration", "refresh", agent])
            assert "Updated body" in path.read_text(encoding="utf-8")

    @pytest.mark.parametrize("recorded", [False, True])
    @pytest.mark.parametrize("directory", [".custom/commands", "."])
    def test_prompt_cannot_redirect_into_generic_commands(self, tmp_path, directory, recorded):
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "copilot", "--force", "--script", "sh",
             "--integration-options", "--commands"],
            ["integration", "install", "generic", "--force", "--script", "sh",
             "--integration-options", f"--commands-dir {directory}"],
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
            ["integration", "refresh", "generic"],
        )
        _set_options(project, allow_symlinks=True)
        if not recorded:
            (project / ".specify/integrations/registered-outputs.json").unlink()
        command = project / directory / "speckit.my-ext.hello.md"
        before = command.read_bytes()
        prompt = project / ".github/prompts/speckit.my-ext.hello.prompt.md"
        prompt.unlink(missing_ok=True)
        _symlink_or_skip(prompt, command)

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert "Refusing to redirect" in _output(result)
        assert command.read_bytes() == before

    def test_prompt_cannot_redirect_to_the_target_of_another_prompt(self, tmp_path):
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "copilot", "--force", "--script", "sh",
             "--integration-options", "--commands"],
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
            ["integration", "refresh", "copilot"],
        )
        _set_options(project, allow_symlinks=True)
        prompts = project / ".github/prompts"
        first = prompts / "speckit.my-ext.hello.prompt.md"
        shared = project / ".github/shared.prompt.md"
        first.rename(shared)
        _symlink_or_skip(first, shared)
        # One prompt may be a link, as long as it is the only one that uses it.
        _run_ok(project, ["integration", "refresh", "copilot"])
        before = shared.read_bytes()

        other = _make_dev_extension(tmp_path / "other", "other-ext")
        _run_ok(project, ["extension", "add", str(other), "--dev"])
        second = prompts / "speckit.other-ext.hello.prompt.md"
        second.symlink_to(shared)
        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert "Refusing to redirect" in _output(result)
        assert first.is_symlink() and second.is_symlink()
        assert shared.read_bytes() == before
        assert not (project / ".github/agents/speckit.other-ext.hello.agent.md").exists()

    @pytest.mark.parametrize("moment", ["checked", "staged"])
    @pytest.mark.parametrize("change", ["relinked", "edited"])
    def test_prompt_changed_after_its_check_is_kept(self, tmp_path, monkeypatch, moment, change):
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "copilot", "--force", "--script", "sh",
             "--integration-options", "--commands"],
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
            ["integration", "refresh", "copilot"],
        )
        _set_options(project, allow_symlinks=True)
        prompt = project / ".github/prompts/speckit.my-ext.hello.prompt.md"
        notes = project / "notes.md"
        notes.write_bytes(b"notes")
        _symlink_or_skip(tmp_path / "probe", notes)
        changed = []

        def change_prompt():
            if change == "relinked":
                prompt.unlink()
                prompt.symlink_to(notes)
            else:
                prompt.write_bytes(b"notes")
            changed.append(prompt)

        with monkeypatch.context() as patch:
            if moment == "checked":
                write_bytes = FileHelper.write_bytes

                def write(files, path, *args, **kwargs):
                    if not changed and Path(path).name == prompt.name:
                        change_prompt()
                    return write_bytes(files, path, *args, **kwargs)

                patch.setattr(FileHelper, "write_bytes", write)
            else:
                open_stage = FileHelper._open_atomic_stage

                def stage(files, destination, *args):
                    result = open_stage(files, destination, *args)
                    if not changed and destination.name == prompt.name:
                        change_prompt()
                    return result

                patch.setattr(FileHelper, "_open_atomic_stage", stage)
            result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert changed
        assert result.exit_code == 1, result.output
        assert prompt.read_bytes() == notes.read_bytes() == b"notes"
        assert prompt.is_symlink() is (change == "relinked")
        assert not list(prompt.parent.glob(".*.tmp"))

    @pytest.mark.parametrize("linked", ["skill", "root"])
    @pytest.mark.parametrize("source", ["extension", "preset"])
    def test_unneeded_skill_behind_a_link_is_reported_and_stays_owned(
        self, tmp_path, tasks_preset_src, linked, source
    ):
        project = _init_project(tmp_path, "claude")
        if source == "extension":
            name = "speckit-my-ext-hello"
            add = ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"]
        else:
            # Not a core command, whose linked skill the manifest already protects.
            name = "speckit-extra"
            add = ["preset", "add", "--dev", str(tasks_preset_src)]
            manifest = tasks_preset_src / "preset.yml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace("speckit.tasks", "speckit.extra"),
                encoding="utf-8",
            )
            (tasks_preset_src / "commands/speckit.tasks.md").rename(
                tasks_preset_src / "commands/speckit.extra.md"
            )
        _run_ok(
            project,
            ["integration", "install", "copilot", "--force", "--script", "sh",
             "--integration-options", "--skills"],
            add,
            ["integration", "refresh", "copilot"],
        )
        _set_options(project, allow_symlinks=True)
        directory = project / ".github/skills"
        if linked == "skill":
            directory /= name
        directory.rename(project / "moved")
        _symlink_or_skip(directory, project / "moved")
        state = project / ".specify/integration.json"
        data = json.loads(state.read_text(encoding="utf-8"))
        data["integration_settings"]["copilot"].update(
            raw_options="--commands", parsed_options={"commands": True}
        )
        state.write_text(json.dumps(data), encoding="utf-8")

        def owned():
            registry = json.loads(
                (project / f".specify/{source}s/.registry").read_text(encoding="utf-8")
            )
            (entry,) = registry[f"{source}s"].values()
            skills = entry["registered_skills"]
            return skills if source == "extension" else skills.get("copilot", [])

        skill = project / ".github/skills" / name / "SKILL.md"
        before = skill.read_bytes()
        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 1, result.output
        assert "reached through a link" in " ".join(_output(result).split())
        assert skill.read_bytes() == before
        assert owned() == [name]

        # Following the advice completes the refresh.
        skill.unlink()
        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert "reached through a link" not in " ".join(_output(result).split())
        assert owned() == []

    @pytest.mark.parametrize("edit", ["body", "whole-file"])
    @pytest.mark.parametrize("integration, skills_options, options, parsed, directory", [
        ("copilot", "--skills", "--commands", {"commands": True}, ".github/skills"),
        ("generic", "--commands-dir tools --skills", "--commands-dir tools",
         {"commands_dir": "tools"}, "tools"),
    ])
    def test_preserved_skill_stays_owned_when_others_are_retired(
        self, tmp_path, integration, skills_options, options, parsed, directory, edit
    ):
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", integration, "--force", "--script", "sh",
             "--integration-options", skills_options],
            ["extension", "add", str(_extension_with_other(tmp_path)), "--dev"],
            ["integration", "refresh", integration],
        )
        skills = project / directory
        edited = skills / "speckit-my-ext-hello/SKILL.md"
        # A rewritten file no longer has the marker that names its extension.
        content = (edited.read_bytes() if edit == "body" else b"") + b"local edits\n"
        edited.write_bytes(content)
        state = project / ".specify/integration.json"
        data = json.loads(state.read_text(encoding="utf-8"))
        data["integration_settings"][integration].update(
            raw_options=options, parsed_options=parsed
        )
        state.write_text(json.dumps(data), encoding="utf-8")

        for _ in range(2):
            result = _run_in_project(project, ["integration", "refresh", integration])
            assert result.exit_code == 1, result.output
            assert "Preserving local edits" in " ".join(_output(result).split())
            assert edited.read_bytes() == content
            assert not (skills / "speckit-my-ext-other").exists()
            registry = json.loads(
                (project / ".specify/extensions/.registry").read_text(encoding="utf-8")
            )
            assert registry["extensions"]["my-ext"]["registered_skills"] == ["speckit-my-ext-hello"]

        edited.unlink()
        _run_ok(project, ["integration", "refresh", integration])

    @pytest.mark.skipif(os.name == "nt", reason="Windows removes '..' before following links")
    @pytest.mark.parametrize("allowed", [True, False])
    def test_commands_dir_that_leaves_a_link_through_its_parent(self, tmp_path, allowed):
        project = _init_project(tmp_path, "claude")
        (project / "real/inner").mkdir(parents=True)
        _symlink_or_skip(project / "link", project / "real/inner")
        _set_options(project, allow_symlinks=allowed)
        _run_ok(
            project,
            ["integration", "install", "generic", "--force", "--script", "sh",
             "--integration-options", "--commands-dir link/../commands"],
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
        )
        assert (project / "real/commands/speckit.tasks.md").is_file()
        result = _run_in_project(project, ["integration", "refresh", "generic"])
        assert result.exit_code == (0 if allowed else 1), result.output
        command = project / "real/commands/speckit.my-ext.hello.md"
        assert command.is_file() is allowed
        assert not (project / "commands").exists()

    @pytest.mark.skipif(os.name == "nt", reason="Windows removes '..' before following links")
    @pytest.mark.parametrize("target", [".claude/inner", ".specify/inner", ".other/inner"])
    def test_commands_dir_cannot_reach_other_output_through_a_parent_reference(
        self, tmp_path, target
    ):
        project = _init_project(tmp_path, "claude")
        link = project / "link"
        (project / ".other/inner").mkdir(parents=True)
        _symlink_or_skip(link, project / ".other/inner")
        _set_options(project, allow_symlinks=True)
        _run_ok(
            project,
            ["integration", "install", "generic", "--force", "--script", "sh",
             "--integration-options", "--commands-dir link/../skills --skills"],
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
        )
        link.unlink()
        (project / target).mkdir(exist_ok=True)
        link.symlink_to(project / target)
        if target == ".claude/inner":
            shutil.rmtree(project / ".claude/skills/speckit-my-ext-hello")

        result = _run_in_project(project, ["integration", "refresh", "generic"])
        skill = (project / target).parent / "skills/speckit-my-ext-hello/SKILL.md"
        allowed = target == ".other/inner"
        assert result.exit_code == (0 if allowed else 1), result.output
        assert skill.is_file() is allowed
        if not allowed:
            assert "Refusing to redirect" in " ".join(_output(result).split())

    def test_commands_dir_with_a_parent_reference_and_no_link(self, tmp_path):
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "generic", "--force", "--script", "sh",
             "--integration-options", "--commands-dir other/../commands"],
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
            ["integration", "refresh", "generic"],
        )
        assert (project / "commands/speckit.my-ext.hello.md").is_file()

    @pytest.mark.parametrize("to_skills", [True, False])
    def test_preset_keeps_owning_preserved_outputs_of_the_other_layout(
        self, tmp_path, tasks_preset_src, to_skills
    ):
        project = _init_project(tmp_path, "claude")
        mode = "--commands" if to_skills else "--skills"
        _run_ok(
            project,
            ["integration", "install", "copilot", "--force", "--script", "sh",
             "--integration-options", mode],
            ["preset", "add", "--dev", str(tasks_preset_src)],
            ["integration", "refresh", "copilot"],
        )
        field, name, output = (
            ("registered_commands", "speckit.tasks", ".github/agents/speckit.tasks.agent.md")
            if to_skills else
            ("registered_skills", "speckit-tasks", ".github/skills/speckit-tasks/SKILL.md")
        )

        def owned() -> list[str]:
            registry = json.loads((project / ".specify/presets/.registry").read_bytes())
            return registry["presets"]["tasks-preset"].get(field, {}).get("copilot", [])

        assert owned() == [name]
        path = project / output
        path.write_bytes(path.read_bytes() + b"local note\n")
        edited = path.read_bytes()
        state = project / ".specify/integration.json"
        data = json.loads(state.read_bytes())
        settings = data["integration_settings"]["copilot"]
        settings["raw_options"] = "--skills" if to_skills else "--commands"
        settings["parsed_options"] = {"skills": True} if to_skills else {"commands": True}
        state.write_text(json.dumps(data), encoding="utf-8")

        for _ in range(2):
            result = _run_in_project(project, ["integration", "refresh", "copilot"])
            assert result.exit_code == 1, result.output
            assert "Preserving local edits" in _output(result)
            assert path.read_bytes() == edited
            assert owned() == [name]

    @pytest.mark.parametrize("kept", [None, "resource", "note", "both"])
    @pytest.mark.parametrize("integration", ["copilot", "generic"])
    def test_leaving_skills_layout_keeps_files_that_are_not_generated(
        self, tmp_path, integration, kept
    ):
        project = _init_project(tmp_path, "claude")
        source = _make_dev_extension(tmp_path)
        (source / "references").mkdir()
        (source / "references/guide.md").write_bytes(b"guide")
        (source / "references/other.md").write_bytes(b"other")
        config = source / "extension.yml"
        data = yaml.safe_load(config.read_bytes())
        data["provides"]["commands"][0]["resources"] = [
            "references/guide.md", "references/other.md",
        ]
        config.write_text(yaml.safe_dump(data), encoding="utf-8")
        install = _COPILOT_SKILLS if integration == "copilot" else [
            "integration", "install", "generic", "--force", "--script", "sh",
            "--integration-options", "--commands-dir .agent/skills --skills",
        ]
        _run_ok(
            project, install, ["extension", "add", str(source), "--dev"],
            ["integration", "refresh", integration],
        )
        skills = project / (".github/skills" if integration == "copilot" else ".agent/skills")
        skill = skills / "speckit-my-ext-hello"
        guide, other = skill / "references/guide.md", skill / "references/other.md"
        note = skill / "notes.md"
        assert guide.read_bytes() == b"guide" and other.read_bytes() == b"other"
        edited, noted = kept in ("resource", "both"), kept in ("note", "both")
        if edited:
            guide.write_bytes(b"my guide")
        if noted:
            note.write_bytes(b"mine")

        state = project / ".specify/integration.json"
        data = json.loads(state.read_bytes())
        settings = data["integration_settings"][integration]
        settings["raw_options"] = settings["raw_options"].replace("--skills", "").strip()
        settings["parsed_options"].pop("skills")
        if integration == "copilot":
            settings.update(raw_options="--commands", parsed_options={"commands": True})
        state.write_text(json.dumps(data), encoding="utf-8")

        result = _run_in_project(project, ["integration", "refresh", integration])
        # The user's own file was never an output, so keeping it is no conflict.
        assert result.exit_code == int(edited), result.output
        assert ("Preserved modified resource" in _output(result)) is edited
        assert not (skill / "SKILL.md").exists() and not other.exists()
        assert skill.exists() is (kept is not None)
        assert guide.exists() is edited and note.exists() is noted
        recorded = _extension_entry(project).get("skill_resource_hashes", {}).get("project", {})
        prefix = skill.relative_to(project).as_posix()
        assert [key for key in recorded if key.startswith(prefix)] == (
            [f"{prefix}/references/guide.md"] if edited else []
        )
        if edited:
            assert guide.read_bytes() == b"my guide"
        if noted:
            assert note.read_bytes() == b"mine"

    @pytest.mark.parametrize("proof", [True, False])
    def test_deleted_skill_is_recreated_only_in_a_generated_directory(self, tmp_path, proof):
        project = _init_project(tmp_path, "claude")
        other = _make_dev_extension(tmp_path / "other", "other-ext")
        _run_ok(
            project, _COPILOT_SKILLS,
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
            ["integration", "refresh", "copilot"],
        )
        skill = project / ".github/skills/speckit-my-ext-hello/SKILL.md"
        note = skill.with_name("notes.md")
        note.write_bytes(b"mine")
        skill.unlink()
        # Saving the record for other outputs must not drop the proof.
        _run_ok(project, ["extension", "add", str(other), "--dev"])
        key = skill.relative_to(project).as_posix()
        assert key in _record(project)
        if not proof:
            (project / ".specify/integrations/registered-outputs.json").unlink()

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == int(not proof), result.output
        assert skill.exists() is proof
        assert note.read_bytes() == b"mine"

    def test_rendering_options_do_not_reach_other_contexts(self, tmp_path):
        from specify_cli.integrations import get_integration

        integration = get_integration("claude")
        content = "---\nname: speckit-plan\n---\nBody\n"
        with (
            integration.scoped_rendering_options({"no_model_invocation": True}),
            ThreadPoolExecutor(1) as other_project,
        ):
            assert "disable-model-invocation: true" in integration.post_process_skill_content(content)
            rendered = other_project.submit(integration.post_process_skill_content, content).result()
            assert "disable-model-invocation: false" in rendered
            assert not get_integration("droid").model_invocation_disabled
        assert not integration.model_invocation_disabled

    @pytest.mark.parametrize(("target", "allowed", "accepted"), [
        (".specify/templates", False, False),
        (".specify/templates", True, False),
        (".claude/skills", True, False),
        ("shared", False, False),
        ("shared", True, True),
    ])
    def test_generic_directory_link_follows_project_policy(self, tmp_path, target, allowed, accepted):
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "generic", "--force", "--script", "sh",
             "--integration-options", "--commands-dir .custom/commands"],
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
        )
        _set_options(project, allow_symlinks=allowed)
        commands, destination = project / ".custom/commands", project / target
        destination.mkdir(parents=True, exist_ok=True)
        commands.rename(project / "moved")
        _symlink_or_skip(commands, destination, directory=True)
        before = sorted(destination.rglob("*"))

        result = _run_in_project(project, ["integration", "refresh", "generic"])
        # The manifest never tracks files below a link, so refresh reports those.
        assert result.exit_code == 1, result.output
        assert "Traceback" not in result.output
        assert ("Failed to snapshot manifest hash" in _output(result)) is accepted
        assert (sorted(destination.rglob("*")) == before) is not accepted
        assert (destination / "speckit.my-ext.hello.md").is_file() is accepted

    @pytest.mark.parametrize("state", ["current", "edited", "user-link"])
    def test_home_scoped_link_into_a_project_outside_home(self, tmp_path, monkeypatch, state):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
        project = _init_project(tmp_path, "hermes")
        _run_ok(project, ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"])
        skill = home / ".hermes/skills/speckit-my-ext-hello/SKILL.md"
        if not skill.is_symlink():
            pytest.skip("Development links are unavailable")
        source = project / ".specify/extensions/my-ext/commands/hello.md"
        source.write_text("---\ndescription: New\n---\nUpdated body\n", encoding="utf-8")
        if state == "edited":
            skill.write_bytes(skill.read_bytes() + b"local note\n")
        elif state == "user-link":
            mine = tmp_path / "mine.md"
            mine.write_bytes(b"mine")
            skill.unlink()
            skill.symlink_to(mine)
        before = skill.read_bytes()

        result = _run_in_project(project, ["integration", "refresh", "hermes"])
        assert result.exit_code == int(state != "current"), result.output
        if state == "current":
            assert "Updated body" in skill.read_text(encoding="utf-8")
        else:
            assert "Preserving" in _output(result)
            assert skill.is_symlink() and skill.read_bytes() == before

    @pytest.mark.parametrize(("second", "output"), [
        (["bob", "--integration-options", "--skills"], ".bob/skills/speckit-my-ext-hello/SKILL.md"),
        (["claude"], ".claude/skills/speckit-my-ext-hello/SKILL.md"),
        (["gemini"], ".gemini/commands/speckit.my-ext.hello.toml"),
    ])
    def test_refresh_never_writes_a_shared_development_cache(self, tmp_path, second, output):
        project = _init_project(tmp_path, "codex")
        _run_ok(
            project, _COPILOT_SKILLS, ["integration", "use", "copilot"],
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
            ["integration", "install", *second, "--force", "--script", "sh"],
        )
        linked = project / ".github/skills/speckit-my-ext-hello/SKILL.md"
        if not linked.is_symlink():
            pytest.skip("Development links are unavailable")
        # Edit the cache that skills of every agent would share.
        linked.write_bytes(b"local edits")
        cache = project / ".specify/extensions/my-ext/.specify-dev"
        before = {path: path.read_bytes() for path in cache.rglob("*") if path.is_file()}
        assert linked.resolve() in before

        _run_ok(project, ["integration", "refresh", second[0]])
        copy = project / output
        assert not copy.is_symlink() and "Hello from extension" in copy.read_text(encoding="utf-8")
        assert linked.is_symlink() and linked.read_bytes() == b"local edits"
        assert {path: path.read_bytes() for path in cache.rglob("*") if path.is_file()} == before

    def test_edit_behind_a_development_link_survives_a_refused_refresh(self, tmp_path, monkeypatch):
        from specify_cli import agents

        project = _init_project(tmp_path, "gemini")
        _run_ok(project, ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"])
        output = project / ".gemini/commands/speckit.my-ext.hello.toml"
        if not output.is_symlink():
            pytest.skip("Development links are unavailable")
        (project / ".specify/extensions/my-ext/commands/hello.md").write_text(
            "---\ndescription: New\n---\nUpdated body\n", encoding="utf-8"
        )
        write = agents.CommandRegistrar._write_registered_output

        def edit_before_writing(*args, **kwargs):
            output.write_bytes(b"local edits")
            return write(*args, **kwargs)

        monkeypatch.setattr(
            agents.CommandRegistrar, "_write_registered_output", staticmethod(edit_before_writing)
        )
        result = _run_in_project(project, ["integration", "refresh", "gemini"])
        assert result.exit_code == 1, result.output
        assert "Preserving local edits" in _output(result)
        assert output.is_symlink() and output.read_bytes() == b"local edits"

    @pytest.mark.parametrize("target", ["other output", "other agent"])
    def test_hermes_keeps_a_user_link_to_another_generated_file(self, tmp_path, monkeypatch, target):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
        project = _init_project(tmp_path, "hermes")
        _run_ok(project, ["extension", "add", str(_extension_with_other(tmp_path)), "--dev"])
        skills = home / ".hermes/skills"
        skill, other = (skills / f"speckit-my-ext-{name}/SKILL.md" for name in ("hello", "other"))
        if not skill.is_symlink():
            pytest.skip("Development links are unavailable")
        cache = other.resolve()
        if target == "other agent":
            # Recorded for another agent, so its content is known to be generated.
            _run_ok(
                project,
                ["integration", "install", "claude", "--force", "--script", "sh"],
                ["integration", "use", "claude"],
                ["extension", "remove", "my-ext", "--force"],
                ["extension", "add", str(tmp_path / "my-ext"), "--dev"],
            )
            cache = (project / ".claude/skills/speckit-my-ext-hello/SKILL.md").resolve()
            skill.parent.mkdir(parents=True, exist_ok=True)
        assert ".specify-dev" in cache.parts
        skill.unlink(missing_ok=True)
        skill.symlink_to(cache)

        result = _run_in_project(project, ["integration", "refresh", "hermes"])
        assert result.exit_code == 1, result.output
        assert "it is a link that Spec Kit did not create" in _output(result)
        assert skill.is_symlink() and skill.resolve() == cache

    @pytest.mark.parametrize("skills", [False, True])
    def test_generic_edit_during_refresh_is_not_recorded_as_owned(
        self, tmp_path, monkeypatch, skills
    ):
        project = _init_project(tmp_path, "claude")
        options = "--commands-dir tools" + (" --skills" if skills else "")
        _run_ok(
            project,
            ["integration", "install", "generic", "--force", "--script", "sh",
             "--integration-options", options],
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
        )
        rel = "tools/speckit-my-ext-hello/SKILL.md" if skills else "tools/speckit.my-ext.hello.md"
        output = project / rel
        collect = ExtensionManager._generic_artifact_hashes

        def edit_then_collect(*args, **kwargs):
            output.write_bytes(b"local edits")
            return collect(*args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(ExtensionManager, "_generic_artifact_hashes", edit_then_collect)
            _run_in_project(project, ["integration", "refresh", "generic"])
        metadata = ExtensionManager(project).registry.get("my-ext")
        edited = hashlib.sha256(b"local edits").hexdigest()
        assert edited not in (metadata.get("generic_artifact_hashes") or {}).values()
        _run_in_project(project, ["integration", "refresh", "generic"])
        assert output.read_bytes() == b"local edits"

    @pytest.mark.parametrize("edited", [False, True])
    def test_hermes_preset_replaces_an_unedited_core_skill(
        self, tmp_path, monkeypatch, tasks_preset_src, edited
    ):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "hermes", "--force", "--script", "sh"],
            ["preset", "add", "--dev", str(tasks_preset_src)],
        )
        # The manifest does not list skills in the home directory.
        skill = home / ".hermes/skills/speckit-tasks/SKILL.md"
        if edited:
            skill.write_bytes(b"local edits")
        result = _run_in_project(project, ["integration", "refresh", "hermes"])
        assert result.exit_code == int(edited), result.output
        content = skill.read_bytes()
        assert content == b"local edits" if edited else b"Preset tasks body" in content

    def test_hermes_uninstall_revokes_home_output_records(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "hermes", "--force", "--script", "sh"],
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
            ["integration", "refresh", "hermes"],
        )
        claude = {key for key in _record(project) if key.startswith(".claude/")}
        assert claude and "~/.hermes/skills/speckit-my-ext-hello/SKILL.md" in _record(project)

        _run_ok(project, ["integration", "uninstall", "hermes"])
        assert not list((home / ".hermes/skills").glob("speckit-*"))
        remaining = _record(project)
        assert claude <= set(remaining)
        assert not any(key.startswith("~/") for key in remaining)

    def test_unsaved_record_warns_and_keeps_completed_outputs(self, tmp_path):
        project = _init_project(tmp_path, "claude")
        _run_ok(project, ["integration", "install", "codex", "--script", "sh"])
        record = project / ".specify/integrations/registered-outputs.json"
        # A directory at the record's path makes saving fail on every platform.
        record.unlink(missing_ok=True)
        record.mkdir()

        result = _run_in_project(
            project, ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"]
        )
        assert result.exit_code == 0, result.output
        assert "Failed to record generated outputs" in _output(result)
        assert (project / ".claude/skills/speckit-my-ext-hello/SKILL.md").is_file()

        result = _run_in_project(project, ["integration", "refresh", "codex"])
        assert result.exit_code == 1, result.output
        assert "Failed to record generated outputs" in _output(result)
        assert "Refresh incomplete" in _output(result)
        assert (project / ".agents/skills/speckit-my-ext-hello/SKILL.md").is_file()

        # Up-to-date outputs are adopted, so a retry repairs the record.
        record.rmdir()
        _run_ok(project, ["integration", "refresh", "codex"])
        assert ".agents/skills/speckit-my-ext-hello/SKILL.md" in _record(project)

    @pytest.mark.parametrize("kind", ["extension", "preset", "integration"])
    def test_removal_revokes_output_records(self, tmp_path, tasks_preset_src, kind):
        project = _init_project(tmp_path, "claude")
        _run_ok(
            project,
            ["integration", "install", "gemini", "--force", "--script", "sh"],
            ["extension", "add", str(_make_dev_extension(tmp_path)), "--dev"],
            ["preset", "add", "--dev", str(_hello_preset(tasks_preset_src))],
            ["integration", "refresh", "gemini"],
        )
        key = ".gemini/commands/speckit.my-ext.hello.toml"
        assert key in _record(project)
        _run_ok(project, *{
            "extension": [["preset", "remove", "tasks-preset"], ["extension", "remove", "my-ext", "--force"]],
            "preset": [["preset", "remove", "tasks-preset"]],
            "integration": [["integration", "uninstall", "gemini"]],
        }[kind])
        record = _record(project)
        if kind == "preset":
            # The extension's own command is back, so its record must match.
            assert record[key] == hashlib.sha256((project / key).read_bytes()).hexdigest()
            return
        assert not (project / key).exists()
        assert not [item for item in record if item.startswith(".gemini/")]
        if kind == "extension":
            assert not [item for item in record if "my-ext" in item]
