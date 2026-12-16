"""Tests for mirrored integration CLI behavior in test_command_switch.py."""

from __future__ import annotations

import hashlib
import json  # noqa: F401
import os  # noqa: F401
import shutil  # noqa: F401
from pathlib import Path  # noqa: F401

import pytest  # noqa: F401

from specify_cli import app  # noqa: F401
from tests.conftest import strip_ansi  # noqa: F401
from tests.specify_cli.integrations._catalog_helpers import (
    IntegrationCatalogCliTestBase,
    _normalize_cli_output,
)
from tests.specify_cli.integrations._helpers import (
    _copy_project_template,  # noqa: F401
    _init_project,  # noqa: F401
    _integration_list_row_cells,  # noqa: F401
    _integration_mode_cases,
    _move_kilocode_install_to_legacy_layout,  # noqa: F401
    _run_in_project,  # noqa: F401
    _write_invalid_manifest,  # noqa: F401
    runner,  # noqa: F401
)
from tests.specify_cli.presets._skill_cleanup_helpers import (
    INTEGRATION_SWITCH,
    check_cleanup_preserves_swapped_link_target,
    check_cleanup_preserves_user_files,
    check_cleanup_rollback_preserves_directory_mode,
)


@pytest.fixture(scope="module")
def switch_copilot_commands_template(tmp_path_factory):
    return _init_project(
        tmp_path_factory.mktemp("switch-copilot-commands"), "copilot", "--commands"
    )


def _init_codex_switch_project(tmp_path, target_state, script="sh"):
    project = _init_project(tmp_path, "claude")
    if target_state != "new":
        result = _run_in_project(project, ["integration", "install", "codex", "--script", script])
        assert result.exit_code == 0, result.output
    if target_state == "default":
        result = _run_in_project(project, ["integration", "use", "codex"])
        assert result.exit_code == 0, result.output
    return project


def _project_file_state(project):
    return {
        path.relative_to(project): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in project.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(project).parts
    }


class TestIntegrationSwitch(IntegrationCatalogCliTestBase):
    @pytest.mark.skipif(
        os.name == "nt", reason="POSIX execute bits are not meaningful on Windows"
    )
    @pytest.mark.parametrize(
        ("target_state", "flags"),
        [("new", []), ("installed", []), ("default", ["--force"]), ("default", ["--refresh-shared-infra"])],
    )
    def test_switch_keeps_shared_scripts_executable(
        self, tmp_path, target_state, flags, packaged_scripts_0644
    ):
        """Every switch path refreshes shared scripts; they must stay runnable."""
        if target_state == "default":
            project = _init_project(tmp_path, "codex")
        else:
            project = _init_codex_switch_project(tmp_path, target_state)
        scripts = sorted((project / ".specify" / "scripts" / "bash").glob("*.sh"))
        assert scripts and all(os.access(script, os.X_OK) for script in scripts)

        result = _run_in_project(project, ["integration", "switch", "codex", *flags])

        assert result.exit_code == 0, result.output
        not_executable = [script.name for script in scripts if not os.access(script, os.X_OK)]
        assert not not_executable, f"switch left shared scripts non-executable: {not_executable}"

    @pytest.mark.parametrize("target_state", ["new", "installed", "default"])
    @pytest.mark.parametrize(
        "flags", [[], ["--force"], ["--refresh-shared-infra"], ["--force", "--refresh-shared-infra"]],
        ids=["none", "force", "refresh", "both"],
    )
    def test_switch_shared_infra_refresh_flag_matrix(
        self, tmp_path, switch_copilot_commands_template, target_state, flags
    ):
        """Shared overwrite consent depends on installation state, not teardown consent."""
        if target_state == "default":
            project = _copy_project_template(tmp_path, switch_copilot_commands_template)
        else:
            project = _init_project(tmp_path, "claude")
            if target_state == "installed":
                result = _run_in_project(project, [
                    "integration", "install", "copilot", "--script", "sh",
                    "--integration-options", "--commands", "--force",
                ])
                assert result.exit_code == 0, result.output

        shared_rels = [
            ".specify/scripts/bash/check-prerequisites.sh",
            ".specify/templates/plan-template.md",
            ".specify/.gitignore",
        ]
        clean = {rel: (switch_copilot_commands_template / rel).read_bytes() for rel in shared_rels}
        assert b"/speckit.plan" in clean[shared_rels[0]]
        assert b"/speckit.plan" in clean[shared_rels[1]]
        shared_manifest = project / ".specify/integrations/speckit.manifest.json"
        prior_hashes = json.loads(shared_manifest.read_bytes())["files"]
        customized = {rel: (project / rel).read_bytes() + b"\n# user customization\n" for rel in shared_rels}
        for rel, content in customized.items():
            (project / rel).write_bytes(content)

        old_skill = project / ".claude/skills/speckit-plan/SKILL.md"
        if target_state != "default":
            old_skill.write_bytes(b"User-edited outgoing skill\n")
        target_skill = project / ".github/agents/speckit.plan.agent.md"
        if target_state != "new":
            target_skill.write_bytes(b"User-edited installed skill\n")
            target_manifest = project / ".specify/integrations/copilot.manifest.json"
            before_target_manifest = target_manifest.read_bytes()
        metadata_rels = [
            ".specify/integration.json", ".specify/init-options.json",
            ".specify/integrations/speckit.manifest.json",
        ]
        before_metadata = {rel: (project / rel).read_bytes() for rel in metadata_rels}

        args = ["integration", "switch", "copilot", *flags]
        if target_state == "new":
            args += ["--script", "sh", "--integration-options", "--commands"]
        result = _run_in_project(project, args)
        assert result.exit_code == 0, result.output

        overwrite = "--refresh-shared-infra" in flags or (target_state != "new" and "--force" in flags)
        actual = {rel: (project / rel).read_bytes() for rel in shared_rels}
        expected = clean if overwrite else customized
        retained = [rel for rel in shared_rels if actual[rel] == customized[rel]]
        assert actual == expected, f"{target_state=} {flags=}: customized shared files retained: {retained}"

        hashes = json.loads(shared_manifest.read_bytes())["files"]
        for rel in shared_rels:
            assert hashes[rel] == (hashlib.sha256(clean[rel]).hexdigest() if overwrite else prior_hashes[rel])
        state = json.loads((project / ".specify/integration.json").read_bytes())
        assert state["default_integration"] == state["integration"] == "copilot"
        assert set(state["installed_integrations"]) == (
            {"claude", "copilot"} if target_state == "installed" else {"copilot"}
        )
        options = json.loads((project / ".specify/init-options.json").read_bytes())
        assert options["integration"] == options["ai"] == "copilot"
        assert state["integration_settings"]["copilot"]["parsed_options"] == {"commands": True}
        if target_state == "new":
            assert old_skill.exists() == ("--force" not in flags)
            if old_skill.exists():
                assert old_skill.read_bytes() == b"User-edited outgoing skill\n"
        else:
            assert target_skill.read_bytes() == b"User-edited installed skill\n"
            assert target_manifest.read_bytes() == before_target_manifest
            if target_state == "installed":
                assert old_skill.read_bytes() == b"User-edited outgoing skill\n"
        if target_state == "default" and not flags:
            assert {rel: (project / rel).read_bytes() for rel in metadata_rels} == before_metadata
            assert "already the default integration" in result.output

    @pytest.mark.parametrize(
        ("installed", "refresh"), [(False, False), (True, False), (True, True)],
        ids=["new", "installed", "installed-refresh"],
    )
    def test_switch_syncs_manifest_hash_for_preset_override(
        self, tmp_path, tasks_preset_src, installed, refresh
    ):
        """Both switch paths must record the preset's final bytes (#5078)."""
        project = _init_project(tmp_path, "claude")
        if installed:
            result = _run_in_project(project, [
                "integration", "install", "codex", "--script", "sh",
            ])
            assert result.exit_code == 0, result.output
        result = _run_in_project(project, ["preset", "add", "--dev", str(tasks_preset_src)])
        assert result.exit_code == 0, result.output

        result = _run_in_project(project, [
            "integration", "switch", "codex", "--script", "sh",
            *(["--refresh-shared-infra"] if refresh else []),
        ])
        assert result.exit_code == 0, result.output

        rel = ".agents/skills/speckit-tasks/SKILL.md"
        content = (project / rel).read_bytes()
        assert b"Preset tasks body" in content
        manifest = json.loads((project / ".specify/integrations/codex.manifest.json").read_bytes())
        assert manifest["files"][rel] == hashlib.sha256(content).hexdigest(), (
            "manifest hash must match the preset-overridden skill (#5078)"
        )
        result = _run_in_project(project, ["integration", "upgrade", "codex", "--script", "sh"])
        assert result.exit_code == 0, result.output

    def test_switch_new_target_keeps_recovered_markers(self, tmp_path, monkeypatch):
        """The new-target resync must not re-record unchanged files (#5078).

        ``record_existing()`` clears a recovered marker, and ownership checks
        such as the events dispatcher cleanup rely on it.
        """
        from specify_cli.integrations.codex import CodexIntegration
        from specify_cli.integrations.manifest import IntegrationManifest

        rel = ".agents/skills/speckit-plan/SKILL.md"
        original_setup = CodexIntegration.setup

        def setup_with_recovered_file(self, project_root, manifest, *args, **kwargs):
            created = original_setup(self, project_root, manifest, *args, **kwargs)
            manifest.record_existing(rel, recovered=True)
            return created

        project = _init_project(tmp_path, "claude")
        monkeypatch.setattr(CodexIntegration, "setup", setup_with_recovered_file)

        result = _run_in_project(project, ["integration", "switch", "codex", "--script", "sh"])
        assert result.exit_code == 0, result.output
        assert IntegrationManifest.load("codex", project).is_recovered(rel)

    @pytest.mark.parametrize("state", ["missing", "corrupt"])
    def test_switch_installed_target_without_readable_manifest_skips_hash_refresh(
        self, tmp_path, tasks_preset_src, state
    ):
        """A missing or unreadable target manifest skips the hash refresh, nothing else (#5078)."""
        project = _init_project(tmp_path, "claude")
        result = _run_in_project(project, ["integration", "install", "codex", "--script", "sh"])
        assert result.exit_code == 0, result.output
        result = _run_in_project(project, ["preset", "add", "--dev", str(tasks_preset_src)])
        assert result.exit_code == 0, result.output
        manifest_path = project / ".specify/integrations/codex.manifest.json"
        if state == "missing":
            manifest_path.unlink()
        else:
            manifest_path.write_text("{invalid", encoding="utf-8")

        result = _run_in_project(project, ["integration", "switch", "codex"])

        assert result.exit_code == 0, result.output
        data = json.loads((project / ".specify/integration.json").read_text(encoding="utf-8"))
        assert data["integration"] == "codex"
        skill = project / ".agents/skills/speckit-tasks/SKILL.md"
        assert b"Preset tasks body" in skill.read_bytes(), "registration must still run"
        output = strip_ansi(result.output)
        if state == "missing":
            assert not manifest_path.exists(), "no manifest may be created"
            assert "Warning:" not in output
        else:
            assert manifest_path.read_text(encoding="utf-8") == "{invalid"
            assert "snapshot manifest hashes for integration 'codex'" in output

    @pytest.mark.parametrize("command", ["plan", "tasks"])
    @pytest.mark.parametrize("flags", [[], ["--refresh-shared-infra"]], ids=["normal", "refresh"])
    def test_switch_installed_target_preserves_modified_manifest_hash(
        self, tmp_path, tasks_preset_src, command, flags
    ):
        """Rescaffolding must not bless earlier user edits as pristine (#5078)."""
        from specify_cli.integrations.manifest import IntegrationManifest

        project = _init_project(tmp_path, "claude")
        result = _run_in_project(project, ["integration", "install", "codex", "--script", "sh"])
        assert result.exit_code == 0, result.output
        result = _run_in_project(project, ["preset", "add", "--dev", str(tasks_preset_src)])
        assert result.exit_code == 0, result.output
        rel = f".agents/skills/speckit-{command}/SKILL.md"
        before = IntegrationManifest.load("codex", project).files[rel]
        (project / rel).write_bytes(b"User-edited skill\n")

        result = _run_in_project(project, ["integration", "switch", "codex", *flags])
        assert result.exit_code == 0, result.output
        manifest = IntegrationManifest.load("codex", project)
        assert manifest.files[rel] == before, "pre-existing edits must not be recorded as pristine"
        assert rel in manifest.check_modified()
        result = _run_in_project(project, ["integration", "upgrade", "codex", "--script", "sh"])
        assert result.exit_code == 1, result.output
        assert "modified since installation" in result.output

    @pytest.mark.parametrize("command", ["install", "switch"])
    def test_invalid_incoming_manifest_does_not_block_rollback(self, tmp_path, monkeypatch, caplog, command):
        from specify_cli.integrations.copilot import CopilotIntegration

        project = _init_project(tmp_path, "claude", "--events false")
        stale_manifest = project / ".specify/integrations/copilot.manifest.json"
        stale_manifest.write_text("{invalid", encoding="utf-8")
        dispatcher = project / ".specify/events.py"
        dispatcher.write_text("# User-owned dispatcher\n", encoding="utf-8")
        setup = CopilotIntegration.setup
        generated = []

        def setup_then_fail(self, project_root, manifest, *args, **kwargs):
            generated.extend(setup(self, project_root, manifest, *args, **kwargs))
            raise OSError("injected setup failure")

        monkeypatch.setattr(CopilotIntegration, "setup", setup_then_fail)
        args = [
            "integration", command, "copilot", "--script", "sh",
            "--integration-options", "--events false",
        ]
        if command == "install":
            args.append("--force")

        result = _run_in_project(project, args)

        assert result.exit_code == 1, result.output
        assert not (project / ".github/skills/speckit-plan/SKILL.md").exists(), result.output
        assert generated
        assert all(not path.exists() for path in generated)
        assert not stale_manifest.exists()
        assert dispatcher.read_text(encoding="utf-8") == "# User-owned dispatcher\n"
        output = _normalize_cli_output(result.output)
        assert "injected setup failure" in output
        assert "Failed to rollback" not in output
        assert "prior dispatcher manifest" in caplog.text

    @pytest.mark.parametrize("command", ["install", "switch"])
    @pytest.mark.parametrize("force", [False, True])
    def test_incoming_copilot_preserves_unowned_dispatcher(self, tmp_path, command, force):
        project = _init_project(
            tmp_path, "claude", "--events false",
        )
        if command == "install":
            uninstall = _run_in_project(project, ["integration", "uninstall", "claude"])
            assert uninstall.exit_code == 0, uninstall.output
        dispatcher = project / ".specify" / "events.py"
        content = b"# User-owned dispatcher\n"
        dispatcher.write_bytes(content)

        args = [
            "integration", command, "copilot", "--script", "sh",
            "--integration-options", "--events false",
        ]
        if force:
            args.append("--force")
        result = _run_in_project(project, args)

        assert result.exit_code == 0, result.output
        assert dispatcher.read_bytes() == content
        manifest = json.loads(
            (project / ".specify/integrations/copilot.manifest.json").read_text(encoding="utf-8")
        )
        assert ".specify/events.py" not in manifest["files"]

    def test_switch_requires_speckit_project(self, tmp_path):
        old_cwd = os.getcwd()
        try:
            os.chdir(tmp_path)
            result = runner.invoke(app, ["integration", "switch", "claude"])
        finally:
            os.chdir(old_cwd)
        assert result.exit_code != 0
        assert "Not a Spec Kit project" in result.output

    def test_switch_unknown_target(self, tmp_path, monkeypatch):
        self._patch_catalog(monkeypatch, integrations=[])
        project = _init_project(tmp_path)
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = runner.invoke(app, ["integration", "switch", "nonexistent"])
        finally:
            os.chdir(old_cwd)
        assert result.exit_code != 0
        assert "Unknown integration" in result.output

    def test_switch_invalid_current_manifest_reports_cli_error(self, tmp_path):
        project = _init_project(tmp_path, "claude")
        _write_invalid_manifest(project, "claude")

        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = runner.invoke(app, [
                "integration", "switch", "codex",
                "--script", "sh",
            ])
        finally:
            os.chdir(old_cwd)
        assert result.exit_code != 0
        assert "Could not read integration manifest" in result.output

    def test_switch_same_noop(self, tmp_path):
        project = _init_project(tmp_path, "copilot")
        before = _project_file_state(project)
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = runner.invoke(app, ["integration", "switch", "copilot"])
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0
        assert "already the default integration" in result.output
        assert _project_file_state(project) == before

    @pytest.mark.parametrize(
        "flags", [["--force"], ["--refresh-shared-infra"], ["--force", "--refresh-shared-infra"]],
        ids=["force", "refresh", "both"],
    )
    def test_switch_same_force_refreshes_shared_templates(self, tmp_path, tasks_preset_src, monkeypatch, flags):
        import specify_cli
        from specify_cli.integrations import command_switch
        from specify_cli.integrations.claude import ClaudeIntegration

        project = _init_project(tmp_path, "claude")
        for args in (["extension", "add", "git"], ["preset", "add", "--dev", str(tasks_preset_src)]):
            result = _run_in_project(project, args)
            assert result.exit_code == 0, result.output
        agent_paths = [
            *list((project / ".claude").rglob("*")),
            project / ".specify/extensions/.registry",
            project / ".specify/presets/.registry",
            project / ".specify/integrations/claude.manifest.json",
        ]
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in agent_paths if path.is_file()}
        refreshes = []
        install_shared_infra = specify_cli._install_shared_infra

        def record_refresh(*args, **kwargs):
            refreshes.append(True)
            return install_shared_infra(*args, **kwargs)

        monkeypatch.setattr(specify_cli, "_install_shared_infra", record_refresh)

        def unexpected_lifecycle(*args, **kwargs):
            pytest.fail("same-default refresh must not set up, tear down, or re-register")

        monkeypatch.setattr(ClaudeIntegration, "setup", unexpected_lifecycle)
        monkeypatch.setattr(ClaudeIntegration, "teardown", unexpected_lifecycle)
        for name in (
            "_register_extensions_for_agent", "_register_presets_for_agent",
            "_unregister_extensions_for_agent", "_unregister_presets_for_agent",
        ):
            monkeypatch.setattr(command_switch, name, unexpected_lifecycle)
        template = project / ".specify" / "templates" / "plan-template.md"
        script = project / ".specify" / "scripts" / "bash" / "check-prerequisites.sh"
        template.write_text("# custom shared template\n", encoding="utf-8")
        script.write_text("# custom shared script\n", encoding="utf-8")

        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = runner.invoke(app, [
                "integration", "switch", "claude",
                *flags,
            ], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0, result.output
        assert "shared infrastructure refreshed" in result.output
        assert "managed shared infrastructure refreshed" not in result.output
        assert "/speckit-plan" in template.read_text(encoding="utf-8")
        assert "/speckit-plan" in script.read_text(encoding="utf-8")
        assert len(refreshes) == 1
        assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in before} == before

    @pytest.mark.parametrize("same_default", [False, True], ids=["installed", "default"])
    @pytest.mark.parametrize(
        "flags", [[], ["--force"], ["--refresh-shared-infra"], ["--force", "--refresh-shared-infra"]],
        ids=["none", "force", "refresh", "both"],
    )
    def test_switch_installed_target_rejects_integration_options(self, tmp_path, same_default, flags):
        project = _init_project(tmp_path, "claude")
        target = "claude" if same_default else "codex"
        if not same_default:
            install = _run_in_project(project, [
                "integration", "install", "codex",
                "--script", "sh",
            ])
            assert install.exit_code == 0, install.output
        before = _project_file_state(project)

        result = _run_in_project(project, [
            "integration", "switch", target, *flags,
            "--integration-options", "--bogus",
        ])
        assert result.exit_code != 0
        assert "--integration-options cannot be used" in result.output
        assert _project_file_state(project) == before

        data = json.loads((project / ".specify" / "integration.json").read_text(encoding="utf-8"))
        assert data["default_integration"] == "claude"

    @pytest.mark.parametrize("target_state", ["installed", "default"])
    def test_switch_refresh_failure_does_not_persist_default(self, tmp_path, target_state):
        """A real unsafe destination must fail before runtime metadata commits."""
        project = _init_codex_switch_project(tmp_path, target_state)
        templates = project / ".specify/templates"
        shutil.rmtree(templates)
        templates.write_bytes(b"blocking file, not a directory\n")
        before = _project_file_state(project)

        result = _run_in_project(project, ["integration", "switch", "codex", "--refresh-shared-infra"])

        assert result.exit_code == 1, result.output
        assert "Failed to refresh shared infrastructure" in result.output
        assert "shared infrastructure refreshed" not in result.output
        assert "Default integration set" not in result.output
        assert "Default integration remains" not in result.output
        assert _project_file_state(project) == before

    @pytest.mark.parametrize("target_state", ["installed", "default"])
    @pytest.mark.parametrize("script_type", ["ps", "py"])
    def test_switch_refresh_uses_stored_script_runtime(self, tmp_path, target_state, script_type):
        """Installed refresh uses target settings rather than the outgoing runtime."""
        project = _init_codex_switch_project(tmp_path, target_state, script_type)
        clean = tmp_path / "clean"
        clean.mkdir()
        result = _run_in_project(clean, [
            "init", "--here", "--integration", "codex", "--script", script_type,
            "--ignore-agent-tools",
        ])
        assert result.exit_code == 0, result.output
        selected = (["powershell"] if script_type == "ps" else [
            "python", "powershell" if os.name == "nt" else "bash",
        ])
        rels = [
            path.relative_to(clean) for path in (clean / ".specify/scripts").rglob("*")
            if path.is_file() and path.parent.name in selected
        ]
        assert rels
        rels += [Path(".specify/templates/plan-template.md"), Path(".specify/.gitignore")]
        expected = {rel: (clean / rel).read_bytes() for rel in rels}
        for rel in rels:
            (project / rel).write_bytes(b"# edited shared runtime\n")
        agent_manifest = project / ".specify/integrations/codex.manifest.json"
        before_agent_manifest = agent_manifest.read_bytes()
        unselected = project / ".specify/scripts/bash/check-prerequisites.sh"
        if script_type == "ps":
            unselected.write_bytes(b"# leave unselected bash alone\n")

        result = _run_in_project(project, ["integration", "switch", "codex", "--refresh-shared-infra"])

        assert result.exit_code == 0, result.output
        assert {rel: (project / rel).read_bytes() for rel in rels} == expected
        assert b"$speckit-plan" in (project / ".specify/templates/plan-template.md").read_bytes()
        state = json.loads((project / ".specify/integration.json").read_bytes())
        assert state["default_integration"] == "codex"
        assert state["integration_settings"]["codex"]["script"] == script_type
        options = json.loads((project / ".specify/init-options.json").read_bytes())
        assert options["script"] == script_type
        assert options["integration"] == options["ai"] == "codex"
        assert agent_manifest.read_bytes() == before_agent_manifest
        shared_manifest = json.loads((project / ".specify/integrations/speckit.manifest.json").read_bytes())
        for rel, content in expected.items():
            assert shared_manifest["files"][rel.as_posix()] == hashlib.sha256(content).hexdigest()
        if script_type == "ps":
            assert unselected.read_bytes() == b"# leave unselected bash alone\n"

    def test_switch_between_integrations(self, tmp_path):
        project = _init_project(tmp_path, "claude")
        # Verify claude files exist (claude uses skills)
        assert (project / ".claude" / "skills" / "speckit-plan" / "SKILL.md").exists()
        shared_script = project / ".specify" / "scripts" / "bash" / "check-prerequisites.sh"
        assert "/speckit-specify" in shared_script.read_text(encoding="utf-8")

        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = runner.invoke(app, [
                "integration", "switch", "copilot",
                "--script", "sh",
            ], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0, result.output
        assert "Switched to" in result.output

        # Old claude files removed
        assert not (project / ".claude" / "skills" / "speckit-plan" / "SKILL.md").exists()

        # New default Copilot skills created
        assert (
            project / ".github" / "skills" / "speckit-plan" / "SKILL.md"
        ).exists()
        assert "/speckit-specify" in shared_script.read_text(encoding="utf-8")
        assert "/speckit.specify" not in shared_script.read_text(encoding="utf-8")

        # integration.json updated
        data = json.loads((project / ".specify" / "integration.json").read_text(encoding="utf-8"))
        assert data["integration"] == "copilot"

    def test_switch_rejects_conflicting_copilot_modes_before_uninstall(
        self, tmp_path
    ):
        project = _init_project(tmp_path, "claude")
        claude_skill = (
            project / ".claude" / "skills" / "speckit-plan" / "SKILL.md"
        )
        before_state = json.loads(
            (project / ".specify" / "integration.json").read_text(
                encoding="utf-8"
            )
        )

        result = _run_in_project(
            project,
            [
                "integration",
                "switch",
                "copilot",
                "--integration-options",
                "--skills --commands",
                "--script",
                "sh",
            ],
        )

        assert result.exit_code == 1
        assert "--skills and --commands are mutually exclusive" in result.output
        assert claude_skill.exists()
        assert not (project / ".github" / "skills").exists()
        assert not (project / ".github" / "agents").exists()
        after_state = json.loads(
            (project / ".specify" / "integration.json").read_text(
                encoding="utf-8"
            )
        )
        assert after_state == before_state

    @pytest.mark.parametrize(
        "integration_options",
        [None, "--skills", "--commands-dir="],
        ids=["no-options", "options-without-commands-dir", "blank-commands-dir"],
    )
    def test_switch_rejects_missing_required_option_before_uninstall(
        self, tmp_path, integration_options
    ):
        project = _init_project(tmp_path, "claude")
        claude_skill = project / ".claude" / "skills" / "speckit-plan" / "SKILL.md"
        state_path = project / ".specify" / "integration.json"
        options_path = project / ".specify" / "init-options.json"
        before_state = state_path.read_text(encoding="utf-8")
        before_options = options_path.read_text(encoding="utf-8")

        args = ["integration", "switch", "generic", "--script", "sh"]
        if integration_options is not None:
            args += ["--integration-options", integration_options]
        result = _run_in_project(project, args)

        assert result.exit_code == 1, result.output
        assert claude_skill.exists(), "switch removed the current integration"
        assert state_path.read_text(encoding="utf-8") == before_state
        assert options_path.read_text(encoding="utf-8") == before_options
        assert "requires --commands-dir" in result.output

    def test_switch_to_generic_with_required_option(self, tmp_path):
        project = _init_project(tmp_path, "claude")

        result = _run_in_project(project, [
            "integration", "switch", "generic",
            "--script", "sh",
            "--integration-options", "--commands-dir .myagent/commands",
        ])

        assert result.exit_code == 0, result.output
        assert (project / ".myagent" / "commands" / "speckit.plan.md").exists()
        assert not (project / ".claude" / "skills" / "speckit-plan" / "SKILL.md").exists()
        data = json.loads((project / ".specify" / "integration.json").read_text(encoding="utf-8"))
        assert data["default_integration"] == "generic"
        assert data["installed_integrations"] == ["generic"]

    def test_switch_preserves_target_options_with_fallback_integration(
        self, tmp_path
    ):
        project = _init_project(tmp_path, "claude")
        install = _run_in_project(
            project,
            [
                "integration",
                "install",
                "opencode",
                "--script",
                "sh",
                "--force",
            ],
        )
        assert install.exit_code == 0, install.output

        result = _run_in_project(
            project,
            [
                "integration",
                "switch",
                "copilot",
                "--integration-options",
                "--commands",
                "--script",
                "sh",
            ],
        )

        assert result.exit_code == 0, result.output
        assert (
            project / ".github" / "agents" / "speckit.plan.agent.md"
        ).exists()
        assert not (project / ".github" / "skills").exists()
        state = json.loads(
            (project / ".specify" / "integration.json").read_text(
                encoding="utf-8"
            )
        )
        assert state["integration_settings"]["copilot"]["parsed_options"] == {
            "commands": True
        }

    def test_switch_migrates_extension_commands(self, tmp_path):
        """Switching should migrate extension commands to the new agent directory."""
        project = _init_project(tmp_path, "kimi")

        # Install the bundled git extension
        result = _run_in_project(project, ["extension", "add", "git"])
        assert result.exit_code == 0, f"extension add failed: {result.output}"

        # Verify git extension skills exist for kimi
        kimi_git_feature = project / ".kimi-code" / "skills" / "speckit-git-feature" / "SKILL.md"
        assert kimi_git_feature.exists(), "Git extension skill should exist for kimi"

        result = _run_in_project(project, [
            "integration", "switch", "opencode",
            "--script", "sh",
        ])
        assert result.exit_code == 0, result.output

        # Git extension commands should exist for opencode
        opencode_git_feature = project / ".opencode" / "commands" / "speckit.git.feature.md"
        assert opencode_git_feature.exists(), "Git extension command should exist for opencode"

        # Old kimi extension skills should be removed
        assert not kimi_git_feature.exists(), "Old kimi extension skill should be removed"

        # Extension registry should be updated
        registry = json.loads(
            (project / ".specify" / "extensions" / ".registry").read_text(encoding="utf-8")
        )
        registered_commands = registry["extensions"]["git"]["registered_commands"]
        assert "opencode" in registered_commands
        assert "kimi" not in registered_commands

        # Switch to claude
        result = _run_in_project(project, [
            "integration", "switch", "claude",
            "--script", "sh",
        ])
        assert result.exit_code == 0, result.output

        # Git extension skills should exist for claude
        claude_git_feature = project / ".claude" / "skills" / "speckit-git-feature" / "SKILL.md"
        assert claude_git_feature.exists(), "Git extension skill should exist for claude"

        # Old opencode extension commands should be removed
        assert not opencode_git_feature.exists(), "Old opencode extension command should be removed"

        # Extension registry should be updated
        registry = json.loads(
            (project / ".specify" / "extensions" / ".registry").read_text(encoding="utf-8")
        )
        registered_commands = registry["extensions"]["git"]["registered_commands"]
        assert "claude" in registered_commands
        assert "opencode" not in registered_commands

    @pytest.mark.parametrize("flags", [[], ["--refresh-shared-infra"]], ids=["normal", "refresh"])
    def test_switch_installed_target_backfills_extension_commands(self, tmp_path, flags):
        """Switching to an already-installed agent should register extensions."""
        project = _init_project(tmp_path, "claude")

        result = _run_in_project(project, ["extension", "add", "git"])
        assert result.exit_code == 0, f"extension add failed: {result.output}"

        registry_path = project / ".specify" / "extensions" / ".registry"
        registered = json.loads(registry_path.read_text(encoding="utf-8"))[
            "extensions"
        ]["git"]["registered_commands"]
        assert "claude" in registered
        assert "codex" not in registered, "precondition: codex not yet installed"

        result = _run_in_project(project, [
            "integration", "install", "codex",
            "--script", "sh",
        ])
        assert result.exit_code == 0, result.output

        codex_git_feature = (
            project / ".agents" / "skills" / "speckit-git-feature" / "SKILL.md"
        )
        assert not codex_git_feature.exists()

        result = _run_in_project(project, ["integration", "switch", "codex", *flags])
        assert result.exit_code == 0, result.output

        registered = json.loads(registry_path.read_text(encoding="utf-8"))[
            "extensions"
        ]["git"]["registered_commands"]
        assert "codex" in registered
        assert codex_git_feature.exists()
        manifest = json.loads((project / ".specify/integrations/codex.manifest.json").read_bytes())
        for rel, digest in manifest["files"].items():
            assert hashlib.sha256((project / rel).read_bytes()).hexdigest() == digest

    def test_switch_migrates_copilot_skills_extension_commands(self, tmp_path):
        """Copilot --skills should receive extension skills, not .agent.md files."""
        project = _init_project(tmp_path, "opencode")

        result = _run_in_project(project, ["extension", "add", "git"])
        assert result.exit_code == 0, f"extension add failed: {result.output}"

        result = _run_in_project(project, [
            "integration", "switch", "copilot",
            "--script", "sh",
            "--integration-options", "--skills",
        ])
        assert result.exit_code == 0, result.output

        copilot_git_feature = project / ".github" / "skills" / "speckit-git-feature" / "SKILL.md"
        copilot_agent_file = project / ".github" / "agents" / "speckit.git.feature.agent.md"
        assert copilot_git_feature.exists(), "Git extension skill should exist for Copilot skills mode"
        assert not copilot_agent_file.exists(), "Copilot skills mode should not create extension .agent.md files"

        # Verify Copilot skill frontmatter does NOT contain mode: — VS Code Copilot does not support it
        skill_content = copilot_git_feature.read_text(encoding="utf-8")
        assert "mode:" not in skill_content, (
            "Copilot skill frontmatter must not contain unsupported 'mode' field"
        )

        registry = json.loads(
            (project / ".specify" / "extensions" / ".registry").read_text(encoding="utf-8")
        )
        git_meta = registry["extensions"]["git"]
        assert "speckit-git-feature" in git_meta["registered_skills"]
        assert "copilot" not in git_meta["registered_commands"]

        result = _run_in_project(project, [
            "integration", "switch", "opencode",
            "--script", "sh",
        ])
        assert result.exit_code == 0, result.output

        opencode_git_feature = project / ".opencode" / "commands" / "speckit.git.feature.md"
        assert opencode_git_feature.exists(), "Git extension command should exist for opencode"
        assert not copilot_git_feature.exists(), "Old Copilot extension skill should be removed"

        registry = json.loads(
            (project / ".specify" / "extensions" / ".registry").read_text(encoding="utf-8")
        )
        git_meta = registry["extensions"]["git"]
        assert git_meta["registered_skills"] == []
        assert "opencode" in git_meta["registered_commands"]
        assert "copilot" not in git_meta["registered_commands"]

    def test_switch_to_not_yet_installed_unregisters_old_preset_artifacts(self, tmp_path):
        """Switching to a not-yet-installed integration must also clean up
        the old agent's preset command overrides, mirroring the existing
        extension cleanup on the same code path (#2948).

        Without this, a preset's command override -- including a custom
        preset command -- rendered for the previous agent lingers as an
        orphan once a different, not-yet-installed integration becomes the
        new active agent.
        """
        project = _init_project(tmp_path, "auggie")

        preset_src = tmp_path / "switch-cleanup-preset"
        (preset_src / "commands").mkdir(parents=True)
        (preset_src / "commands" / "speckit.specify.md").write_text(
            "---\ndescription: Custom preset command\n---\nOverridden content\n",
            encoding="utf-8",
        )
        manifest_data = {
            "schema_version": "1.0",
            "preset": {
                "id": "switch-cleanup-preset",
                "name": "Switch Cleanup Preset",
                "version": "1.0.0",
                "description": "Test preset with a custom command override",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "templates": [
                    {
                        "type": "command",
                        "name": "speckit.specify",
                        "file": "commands/speckit.specify.md",
                    }
                ]
            },
        }
        import yaml

        (preset_src / "preset.yml").write_text(yaml.dump(manifest_data), encoding="utf-8")

        result = _run_in_project(project, ["preset", "add", "--dev", str(preset_src)])
        assert result.exit_code == 0, f"preset add failed: {result.output}"

        auggie_cmd = project / ".augment" / "commands" / "speckit.specify.md"
        assert auggie_cmd.exists(), "sanity: preset command registered for auggie"

        registry_path = project / ".specify" / "presets" / ".registry"
        registered = json.loads(registry_path.read_text(encoding="utf-8"))[
            "presets"
        ]["switch-cleanup-preset"]["registered_commands"]
        assert "auggie" in registered, "sanity: auggie tracked before switch"

        # opencode is not yet installed in this project.
        result = _run_in_project(project, [
            "integration", "switch", "opencode",
            "--script", "sh",
        ])
        assert result.exit_code == 0, result.output

        assert not auggie_cmd.exists(), (
            "old agent's preset command override must be removed on switch "
            "to a not-yet-installed integration, mirroring the existing "
            "extension cleanup on this same code path (#2948)"
        )

        opencode_cmd = project / ".opencode" / "commands" / "speckit.specify.md"
        assert opencode_cmd.exists(), "preset command should be registered for the new agent"

        registered = json.loads(registry_path.read_text(encoding="utf-8"))[
            "presets"
        ]["switch-cleanup-preset"]["registered_commands"]
        assert "auggie" not in registered, (
            "old agent's tracking must be dropped after switch cleanup"
        )
        assert "opencode" in registered

    def test_switch_does_not_register_disabled_extensions(self, tmp_path):
        """Disabled extensions should stay disabled and should not migrate commands."""
        project = _init_project(tmp_path, "opencode")

        result = _run_in_project(project, ["extension", "add", "git"])
        assert result.exit_code == 0, f"extension add failed: {result.output}"
        result = _run_in_project(project, ["extension", "disable", "git"])
        assert result.exit_code == 0, result.output

        opencode_git_feature = project / ".opencode" / "commands" / "speckit.git.feature.md"
        assert opencode_git_feature.exists(), "Disabled extension command remains until integration switch"

        result = _run_in_project(project, [
            "integration", "switch", "claude",
            "--script", "sh",
        ])
        assert result.exit_code == 0, result.output

        claude_git_feature = project / ".claude" / "skills" / "speckit-git-feature" / "SKILL.md"
        assert not claude_git_feature.exists(), "Disabled extension should not be registered for new agent"
        assert not opencode_git_feature.exists(), "Old disabled extension command should be removed on switch"

        registry = json.loads(
            (project / ".specify" / "extensions" / ".registry").read_text(encoding="utf-8")
        )
        git_meta = registry["extensions"]["git"]
        assert git_meta["enabled"] is False
        assert "claude" not in git_meta["registered_commands"]
        assert "opencode" not in git_meta["registered_commands"]

    def test_switch_refreshes_managed_shared_script_refs(self, tmp_path):
        """Switching refreshes managed shared scripts to the target command style."""
        project = _init_project(tmp_path, "claude")
        shared_script = project / ".specify" / "scripts" / "bash" / "setup-tasks.sh"
        assert shared_script.exists()
        shared_content = shared_script.read_text(encoding="utf-8")
        assert "/speckit-plan" in shared_content

        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = runner.invoke(app, [
                "integration", "switch", "copilot",
                "--integration-options", "--commands",
                "--script", "sh",
            ], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0

        assert shared_script.exists()
        updated = shared_script.read_text(encoding="utf-8")
        assert "/speckit.plan" in updated
        assert "/speckit-plan" not in updated

    def test_switch_refreshes_stale_managed_shared_infra(self, tmp_path):
        """Regression for #2293: stale managed shared scripts get refreshed on switch."""
        import hashlib

        project = _init_project(tmp_path, "claude")
        shared_script = project / ".specify" / "scripts" / "bash" / "setup-tasks.sh"
        assert "/speckit-plan" in shared_script.read_text(encoding="utf-8")

        # Simulate a stale vendored script: write truncated content as bytes
        # (write_text would translate \n→\r\n on Windows and break the hash)
        # and update the speckit manifest hash so the stale copy is treated
        # as "managed" (installed by spec-kit, not a user customization).
        stale_bytes = b"#!/usr/bin/env bash\n# stale vendored copy\n"
        shared_script.write_bytes(stale_bytes)

        manifest_path = project / ".specify" / "integrations" / "speckit.manifest.json"
        manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest_data["files"][".specify/scripts/bash/setup-tasks.sh"] = (
            hashlib.sha256(stale_bytes).hexdigest()
        )
        manifest_path.write_text(json.dumps(manifest_data), encoding="utf-8")

        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = runner.invoke(app, [
                "integration", "switch", "copilot",
                "--integration-options", "--commands",
                "--script", "sh",
            ], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0

        # Stale managed file should be replaced by the target integration's rendered version.
        updated = shared_script.read_text(encoding="utf-8")
        assert "# stale vendored copy" not in updated
        assert "/speckit.plan" in updated
        assert "/speckit-plan" not in updated

    @pytest.mark.parametrize("target_state", ["new", "installed", "default"])
    @pytest.mark.parametrize(
        "flags", [[], ["--force"], ["--refresh-shared-infra"], ["--force", "--refresh-shared-infra"]],
        ids=["none", "force", "refresh", "both"],
    )
    def test_switch_preserves_recovered_files(self, tmp_path, target_state, flags):
        """Matching hashes never confer ownership on recovered files (#2918)."""
        from specify_cli.integrations.manifest import IntegrationManifest

        project = _init_codex_switch_project(tmp_path, target_state)
        rels = [
            ".specify/scripts/bash/setup-tasks.sh",
            ".specify/templates/plan-template.md",
            ".specify/.gitignore",
        ]
        custom_bytes = b"# team custom workflow\n"
        manifest = IntegrationManifest.load("speckit", project)
        for rel in rels:
            (project / rel).write_bytes(custom_bytes)
            manifest.record_existing(rel, recovered=True)
        # Stale recovered and edited scripts remain protected even with consent
        # to overwrite current bundle files.
        stale_recovered = ".specify/scripts/bash/retired-recovered.sh"
        (project / stale_recovered).write_bytes(custom_bytes)
        manifest.record_existing(stale_recovered, recovered=True)
        stale_edited = ".specify/scripts/bash/retired-edited.sh"
        (project / stale_edited).write_bytes(b"# old managed bytes\n")
        manifest.record_existing(stale_edited)
        (project / stale_edited).write_bytes(custom_bytes)
        manifest.save()

        result = _run_in_project(project, ["integration", "switch", "codex", *flags])
        assert result.exit_code == 0, result.output
        overwrite = "--refresh-shared-infra" in flags or (target_state != "new" and "--force" in flags)
        manifest = IntegrationManifest.load("speckit", project)
        for rel in rels:
            content = (project / rel).read_bytes()
            assert (content != custom_bytes) == overwrite
            assert manifest.is_recovered(rel) == (not overwrite)
            assert manifest.files[rel] == hashlib.sha256(content).hexdigest()
        for rel in (stale_recovered, stale_edited):
            assert (project / rel).read_bytes() == custom_bytes
            assert rel in manifest.files
        assert manifest.is_recovered(stale_recovered)
        assert stale_edited in manifest.check_modified()

    @pytest.mark.parametrize("target_state", ["new", "installed", "default"])
    @pytest.mark.parametrize("ancestor", [False, True], ids=["leaves", "ancestors"])
    @pytest.mark.parametrize(
        "flags", [[], ["--force"], ["--refresh-shared-infra"], ["--force", "--refresh-shared-infra"]],
        ids=["none", "force", "refresh", "both"],
    )
    def test_switch_skips_symlinked_parent_directory(self, tmp_path, target_state, ancestor, flags):
        """No flag permits writing through shared leaf or ancestor symlinks."""
        if os.name == "nt":
            pytest.skip("Symlink creation typically requires admin on Windows")
        project = _init_codex_switch_project(tmp_path, target_state)
        outside = tmp_path / "outside"
        outside.mkdir()
        rels = [".specify/.gitignore"]
        rels += ([".specify/scripts/bash", ".specify/templates"] if ancestor else [
            ".specify/scripts/bash/common.sh", ".specify/templates/plan-template.md",
        ])
        for index, rel in enumerate(rels):
            path = project / rel
            destination = outside / str(index)
            path.rename(destination)
            path.symlink_to(destination, target_is_directory=destination.is_dir())
        before = {path.relative_to(outside): path.read_bytes() for path in outside.rglob("*") if path.is_file()}

        result = _run_in_project(project, ["integration", "switch", "codex", *flags])
        assert result.exit_code == 0, result.output
        if target_state != "default" or flags:
            assert "symlink" in result.output.lower()
        assert all((project / rel).is_symlink() for rel in rels)
        assert {path.relative_to(outside): path.read_bytes() for path in outside.rglob("*") if path.is_file()} == before

    def test_switch_from_nothing(self, tmp_path):
        """Switch when no integration is installed should just install the target."""
        project = tmp_path / "bare"
        project.mkdir()
        (project / ".specify").mkdir()
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = runner.invoke(app, [
                "integration", "switch", "claude",
                "--script", "sh",
            ], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0
        assert "Switched to" in result.output

        data = json.loads((project / ".specify" / "integration.json").read_text(encoding="utf-8"))
        assert data["integration"] == "claude"

    def test_failed_switch_keeps_fallback_metadata_consistent(self, tmp_path):
        project = _init_project(tmp_path, "claude")
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            install = runner.invoke(app, [
                "integration", "install", "codex",
                "--script", "sh",
            ], catch_exceptions=False)
            assert install.exit_code == 0, install.output

            # setup() rejects a commands dir outside the project in Phase 2.
            result = runner.invoke(app, [
                "integration", "switch", "generic",
                "--script", "sh",
                "--integration-options", "--commands-dir ../outside",
            ], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)
        assert result.exit_code != 0

        data = json.loads((project / ".specify" / "integration.json").read_text(encoding="utf-8"))
        assert data["integration"] == "codex"
        assert data["installed_integrations"] == ["codex"]

        opts = json.loads((project / ".specify" / "init-options.json").read_text(encoding="utf-8"))
        assert opts["integration"] == "codex"
        assert opts["ai"] == "codex"

        template = project / ".specify" / "templates" / "plan-template.md"
        assert "$speckit-plan" in template.read_text(encoding="utf-8")

    @pytest.mark.parametrize("edited_command", [None, "plan", "tasks"])
    def test_failed_switch_syncs_fallback_manifest_without_blessing_user_edits(
        self, tmp_path, tasks_preset_src, monkeypatch, edited_command
    ):
        """Rollback refreshes preset hashes while retaining earlier edits (#5078)."""
        from specify_cli.integrations import get_integration
        from specify_cli.integrations.manifest import IntegrationManifest

        project = _init_project(tmp_path, "claude")
        result = _run_in_project(project, ["integration", "install", "codex", "--script", "sh"])
        assert result.exit_code == 0, result.output
        result = _run_in_project(project, ["preset", "add", "--dev", str(tasks_preset_src)])
        assert result.exit_code == 0, result.output
        if edited_command:
            edited_rel = f".agents/skills/speckit-{edited_command}/SKILL.md"
            before = IntegrationManifest.load("codex", project).files[edited_rel]
            (project / edited_rel).write_bytes(b"User-edited skill\n")

        def fail_setup(*args, **kwargs):
            raise OSError("injected setup failure")

        monkeypatch.setattr(type(get_integration("gemini")), "setup", fail_setup)
        result = _run_in_project(project, ["integration", "switch", "gemini", "--script", "sh"])
        assert result.exit_code == 1, result.output
        assert "injected setup failure" in " ".join(strip_ansi(result.output).split())
        data = json.loads((project / ".specify/integration.json").read_bytes())
        assert data["integration"] == "codex", "precondition: fallback restored"
        manifest = IntegrationManifest.load("codex", project)
        if edited_command:
            assert manifest.files[edited_rel] == before, "pre-existing edits must not be recorded as pristine"
            assert edited_rel in manifest.check_modified()
        else:
            rel = ".agents/skills/speckit-tasks/SKILL.md"
            content = (project / rel).read_bytes()
            assert b"Preset tasks body" in content
            assert manifest.files[rel] == hashlib.sha256(content).hexdigest(), (
                "manifest hash must match the preset-overridden skill (#5078)"
            )
        result = _run_in_project(project, ["integration", "status", "--json"])
        assert result.exit_code == 0, result.output
        report = json.loads(result.output)
        assert report["modified_managed_files"] == (1 if edited_command else 0)
        result = _run_in_project(project, ["integration", "upgrade", "codex", "--script", "sh"])
        assert result.exit_code == (1 if edited_command else 0), result.output
        if edited_command:
            assert "modified since installation" in result.output

    @pytest.mark.parametrize("state", ["missing", "corrupt", "save-error"])
    def test_failed_switch_manifest_refresh_is_best_effort(
        self, tmp_path, tasks_preset_src, monkeypatch, state
    ):
        """Manifest failures must retain registration and the switch error (#5078)."""
        from specify_cli.integrations import get_integration
        from specify_cli.integrations.manifest import IntegrationManifest

        project = _init_project(tmp_path, "claude")
        result = _run_in_project(project, ["integration", "install", "codex", "--script", "sh"])
        assert result.exit_code == 0, result.output
        result = _run_in_project(project, ["preset", "add", "--dev", str(tasks_preset_src)])
        assert result.exit_code == 0, result.output
        manifest_path = project / ".specify/integrations/codex.manifest.json"
        if state == "missing":
            manifest_path.unlink()
        elif state == "corrupt":
            manifest_path.write_bytes(b"{invalid")
        else:
            original_save = IntegrationManifest.save

            def fail_fallback_save(self):
                if self.key == "codex":
                    raise OSError("injected manifest save failure")
                return original_save(self)

            monkeypatch.setattr(IntegrationManifest, "save", fail_fallback_save)

        def fail_setup(*args, **kwargs):
            raise OSError("injected setup failure")

        monkeypatch.setattr(type(get_integration("gemini")), "setup", fail_setup)
        result = _run_in_project(project, ["integration", "switch", "gemini", "--script", "sh"])

        assert result.exit_code == 1, result.output
        output = " ".join(strip_ansi(result.output).split())
        assert "Error: Failed to install integration 'gemini' during switch: injected setup failure" in output
        assert b"Preset tasks body" in (project / ".agents/skills/speckit-tasks/SKILL.md").read_bytes()
        if state == "missing":
            assert not manifest_path.exists(), "no manifest may be created"
            assert "Warning:" not in output
        elif state == "corrupt":
            assert manifest_path.read_bytes() == b"{invalid"
            assert "snapshot manifest hashes for integration 'codex'" in output
            assert "resync manifest hashes" not in output
        else:
            assert "injected manifest save failure" in output
            assert "The switch was rolled back, but its manifest hashes may be stale." in output

    def test_failed_switch_rescaffolds_fallback_extensions(self, tmp_path):
        """Regression (review 3624184343).

        When Phase 2 of a switch fails, rollback selects another installed
        integration as the new default. Under active-only registration that
        fallback may never have received extension artifacts (it was
        installed while another integration was active), and Phase 1 already
        unregistered the outgoing agent's artifacts — so the restored default
        must be rescaffolded, not just written to metadata.
        """
        project = _init_project(tmp_path, "claude")
        result = _run_in_project(project, ["extension", "add", "git"])
        assert result.exit_code == 0, f"extension add failed: {result.output}"
        result = _run_in_project(project, [
            "integration", "install", "codex",
            "--script", "sh",
        ])
        assert result.exit_code == 0, result.output

        registry_path = project / ".specify" / "extensions" / ".registry"
        registered = json.loads(registry_path.read_text(encoding="utf-8"))[
            "extensions"
        ]["git"]["registered_commands"]
        assert "codex" not in registered, (
            "precondition: secondary install has no extension artifacts"
        )

        # setup() rejects a commands dir outside the project in Phase 2.
        result = _run_in_project(project, [
            "integration", "switch", "generic",
            "--script", "sh",
            "--integration-options", "--commands-dir ../outside",
        ])
        assert result.exit_code != 0

        data = json.loads(
            (project / ".specify" / "integration.json").read_text(encoding="utf-8")
        )
        assert data["integration"] == "codex", "precondition: fallback restored"

        registered = json.loads(registry_path.read_text(encoding="utf-8"))[
            "extensions"
        ]["git"]["registered_commands"]
        assert "codex" in registered, (
            "rollback must rescaffold extensions for the restored default"
        )
        assert (
            project / ".agents" / "skills" / "speckit-git-feature" / "SKILL.md"
        ).exists()


class TestSwitchClearsMetadataAfterTeardown:
    def test_metadata_cleared_between_phases(self, tmp_path):
        """After a successful switch, metadata should reference the new integration."""
        project = _init_project(tmp_path, "claude")

        # Verify initial state
        int_json = project / ".specify" / "integration.json"
        assert json.loads(int_json.read_text(encoding="utf-8"))["integration"] == "claude"

        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            # Switch to copilot — should succeed and update metadata
            result = runner.invoke(app, [
                "integration", "switch", "copilot",
                "--script", "sh",
            ], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0

        # integration.json should reference copilot, not claude
        data = json.loads(int_json.read_text(encoding="utf-8"))
        assert data["integration"] == "copilot"

        # init-options.json should reference copilot
        opts_json = project / ".specify" / "init-options.json"
        opts = json.loads(opts_json.read_text(encoding="utf-8"))
        assert opts.get("ai") == "copilot"


class TestIntegrationSwitchDiagnostics(IntegrationCatalogCliTestBase):
    def test_integration_switch_cleanup_warning_reports_phase_and_targets(
        self, tmp_path, monkeypatch
    ):
        from specify_cli.extensions import ExtensionManager

        project = self._make_project(tmp_path)
        (project / ".specify" / "integrations").mkdir(parents=True, exist_ok=True)
        (project / ".specify" / "integration.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "integration": "copilot",
                    "integrations": ["copilot"],
                    "integration_settings": {"copilot": {"script": "sh"}},
                }
            ),
            encoding="utf-8",
        )
        (project / ".specify" / "integrations" / "copilot.manifest.json").write_text(
            json.dumps(
                {
                    "integration": "copilot",
                    "version": "0.0.0",
                    "installed_at": "2026-05-16T00:00:00+00:00",
                    "files": {},
                }
            ),
            encoding="utf-8",
        )

        def fail_cleanup(self, integration_key, *, preserve_modified=False):
            raise OSError("cleanup exploded")

        monkeypatch.setattr(ExtensionManager, "unregister_agent_artifacts", fail_cleanup)

        result = self._invoke(["integration", "switch", "claude"], project)
        normalized = _normalize_cli_output(result.output)

        assert result.exit_code == 0, result.output
        assert "Failed to clean up extension artifacts for integration 'copilot'" in normalized
        assert "cleanup exploded" in normalized
        assert "Switched to integration" in normalized


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("ancestor", [False, True])
def test_switch_preset_skill_cleanup_preserves_swapped_link_target(tmp_path, monkeypatch, fallback, ancestor):
    check_cleanup_preserves_swapped_link_target(tmp_path, monkeypatch, INTEGRATION_SWITCH, fallback, ancestor)


@pytest.mark.parametrize(
    "user_reference,layout",
    [(False, "project"), (True, "project"), (False, "linked-parent")],
    ids=["empty", "user-files", "linked-parent"],
)
@pytest.mark.parametrize("fallback", [False, True])
def test_switch_preset_skill_cleanup_preserves_user_files(tmp_path, monkeypatch, user_reference, layout, fallback):
    check_cleanup_preserves_user_files(tmp_path, monkeypatch, INTEGRATION_SWITCH, user_reference, layout, fallback)


@pytest.mark.parametrize("user_reference", [False, True])
@pytest.mark.parametrize("fallback", [False, True])
def test_switch_preset_skill_cleanup_rollback_preserves_directory_mode(
    tmp_path, monkeypatch, capsys, user_reference, fallback,
):
    check_cleanup_rollback_preserves_directory_mode(
        tmp_path, monkeypatch, capsys, INTEGRATION_SWITCH, user_reference, fallback
    )


@pytest.mark.parametrize("installed", [False, True])
def test_switch_writes_skill_resources_for_new_target(tmp_path, installed):
    import yaml
    from specify_cli.extensions import ExtensionManager

    project = _init_project(tmp_path, "claude")
    if installed:
        result = _run_in_project(project, ["integration", "install", "codex", "--script", "sh"])
        assert result.exit_code == 0, result.output
    source = tmp_path / "resource-ext"
    (source / "commands").mkdir(parents=True)
    (source / "references").mkdir()
    (source / "references/r.md").write_text("reference")
    (source / "commands/run.md").write_text("Read references/r.md")
    (source / "extension.yml").write_text(yaml.safe_dump({
        "schema_version": "1.0",
        "extension": {"id": "resource-ext", "name": "Resource", "version": "1.0.0", "description": "test"},
        "requires": {"speckit_version": ">=0.1.0"},
        "provides": {"commands": [{"name": "speckit.resource-ext.run", "file": "commands/run.md", "resources": ["references/r.md"]}]},
    }))
    manager = ExtensionManager(project)
    manager.install_from_directory(source, "1.0.0")
    old_resource = project / ".claude/skills/speckit-resource-ext-run/references/r.md"
    assert old_resource.read_text() == "reference"
    resource = project / ".agents/skills/speckit-resource-ext-run/references/r.md"
    resource.parent.mkdir(parents=True, exist_ok=True)
    resource.write_text("unowned")
    result = _run_in_project(project, ["integration", "switch", "codex", "--script", "sh", "--force"])
    assert result.exit_code == 0, result.output
    assert resource.read_text() == "reference"
    hashes = ExtensionManager(project).registry.get("resource-ext")["skill_resource_hashes"]["project"]
    if not installed:
        assert not old_resource.exists()
        assert old_resource.relative_to(project).as_posix() not in hashes
    else:
        assert old_resource.read_text() == "reference"
        assert old_resource.relative_to(project).as_posix() in hashes
    assert resource.relative_to(project).as_posix() in hashes


@pytest.mark.parametrize("stale_supplemental", [False, True], ids=["native", "stale-supplemental"])
@pytest.mark.parametrize("force", [False, True])
def test_switch_preserves_edited_source_resources_unless_forced(
    tmp_path, monkeypatch, force, stale_supplemental
):
    """Unforced native-skill switches must retain edited resource copies (#5366).

    ``stale-supplemental`` also lists the native skill names in
    ``registered_skills``, as a project that used Copilot skills mode
    earlier can, so the supplemental cleanup sees the same copies.
    """
    import yaml
    from typer.testing import CliRunner
    from specify_cli.extensions import ExtensionManager

    project = _init_project(tmp_path, "claude")
    source = tmp_path / "resource-ext"
    (source / "commands").mkdir(parents=True)
    (source / "references").mkdir()
    (source / "references/r.md").write_text("package", encoding="utf-8")
    (source / "commands/run.md").write_text("Read references/r.md", encoding="utf-8")
    (source / "extension.yml").write_text(yaml.safe_dump({
        "schema_version": "1.0",
        "extension": {"id": "resource-ext", "name": "Resource", "version": "1.0.0", "description": "test"},
        "requires": {"speckit_version": ">=0.1.0"},
        "provides": {"commands": [{
            "name": "speckit.resource-ext.run", "file": "commands/run.md",
            "aliases": ["speckit.resource-ext.rv"], "resources": ["references/r.md"],
        }]},
    }), encoding="utf-8")
    manager = ExtensionManager(project)
    manager.install_from_directory(source, "1.0.0")
    if stale_supplemental:
        manager.registry.update(
            "resource-ext", {"registered_skills": ["speckit-resource-ext-run", "speckit-resource-ext-rv"]}
        )
    skills = project / ".claude/skills"
    resources = [skills / f"speckit-resource-ext-{name}/references/r.md" for name in ("run", "rv")]
    original = {p.relative_to(project).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in resources}
    for resource in resources:
        resource.write_text("user edit", encoding="utf-8")
    unowned = skills / "speckit-resource-ext-run/user.md"
    unowned.write_text("user file", encoding="utf-8")
    monkeypatch.chdir(project)
    args = ["integration", "switch", "codex"] + (["--force"] if force else [])
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert [p.exists() for p in resources] == [not force, not force]
    hashes = ExtensionManager(project).registry.get("resource-ext")["skill_resource_hashes"]["project"]
    for key, digest in original.items():
        assert (key in hashes) == (not force)
        if not force:
            assert hashes[key] == digest
    result = CliRunner().invoke(app, ["integration", "switch", "claude"])
    assert result.exit_code == 0, result.output
    assert all(p.read_text(encoding="utf-8") == ("package" if force else "user edit") for p in resources)
    assert unowned.read_text(encoding="utf-8") == "user file"


def test_unregister_agent_keeps_another_agents_resource_with_same_skill_name(tmp_path):
    import yaml
    from specify_cli.extensions import ExtensionManager

    project = _init_project(tmp_path, "claude")
    result = _run_in_project(project, ["integration", "install", "codex", "--script", "sh"])
    assert result.exit_code == 0, result.output
    source = tmp_path / "ext"
    (source / "commands").mkdir(parents=True)
    (source / "references").mkdir()
    (source / "references/r.md").write_text("reference")
    (source / "commands/run.md").write_text("Read references/r.md")
    (source / "extension.yml").write_text(yaml.safe_dump({
        "schema_version": "1.0", "extension": {"id": "res", "name": "Res", "version": "1.0.0", "description": "test"},
        "requires": {"speckit_version": ">=0.1.0"},
        "provides": {"commands": [{"name": "speckit.res.run", "file": "commands/run.md", "resources": ["references/r.md"]}]},
    }))
    ExtensionManager(project).install_from_directory(source, "1.0.0")
    result = _run_in_project(project, ["integration", "switch", "codex", "--script", "sh"])
    assert result.exit_code == 0, result.output
    old = project / ".claude/skills/speckit-res-run/references/r.md"
    active = project / ".agents/skills/speckit-res-run/references/r.md"
    assert old.read_text() == active.read_text() == "reference"
    manager = ExtensionManager(project)
    manager.unregister_agent_artifacts("codex")
    assert not active.exists()
    assert old.read_text() == "reference"
    hashes = manager.registry.get("res")["skill_resource_hashes"]["project"]
    assert old.relative_to(project).as_posix() in hashes


@pytest.mark.parametrize(
    ("source", "target"),
    [("agy", "codex"), ("docker-agent", "codex"), ("muse", "codex"),
     ("zed", "codex"), ("codex", "agy")],
)
@pytest.mark.parametrize("mode", ["modified", "force", "unmodified"])
def test_switch_shared_skills_requires_force_for_modified_files(tmp_path, source, target, mode):
    """The modified-file guarantee also applies when agents share .agents/skills."""
    project = _init_project(tmp_path, source)
    skill = project / ".agents/skills/speckit-plan/SKILL.md"
    if mode != "unmodified":
        skill.write_bytes(skill.read_bytes() + b"\nUser's planning instructions\n")
    before = _project_file_state(project)
    args = ["integration", "switch", target]
    if mode == "force":
        args.append("--force")

    result = _run_in_project(project, args)

    if mode == "modified":
        assert result.exit_code == 1, result.output
        assert "--force" in result.output
        assert ".agents/skills/speckit-plan/SKILL.md" in result.output
        assert _project_file_state(project) == before
    else:
        assert result.exit_code == 0, result.output
        assert b"User's planning instructions" not in skill.read_bytes()
        state = json.loads((project / ".specify/integration.json").read_text())
        assert state["default_integration"] == target
        assert not (project / f".specify/integrations/{source}.manifest.json").exists()


def test_switch_shared_agent_root_with_distinct_command_directories(tmp_path):
    """Amp commands and Codex skills can switch without overwriting one another."""
    project = _init_project(tmp_path, "amp")
    command = project / ".agents/commands/speckit.plan.md"
    content = command.read_bytes() + b"\nUser's planning instructions\n"
    command.write_bytes(content)

    result = _run_in_project(project, ["integration", "switch", "codex"])

    assert result.exit_code == 0, result.output
    assert command.read_bytes() == content
    assert (project / ".agents/skills/speckit-plan/SKILL.md").is_file()


@pytest.mark.parametrize("direction", ["codex-to-generic", "generic-to-codex"])
def test_switch_generic_sharing_skills_directory_requires_force(tmp_path, direction):
    """generic with --commands-dir .agents/skills --skills writes where Codex does."""
    generic_options = "--commands-dir .agents/skills --skills"
    if direction == "codex-to-generic":
        project = _init_project(tmp_path, "codex")
        args = [
            "integration", "switch", "generic",
            "--script", "sh", "--integration-options", generic_options,
        ]
    else:
        project = _init_project(tmp_path, "generic", generic_options)
        args = ["integration", "switch", "codex"]
    skill = project / ".agents/skills/speckit-plan/SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nUser's planning instructions\n")
    before = _project_file_state(project)

    result = _run_in_project(project, args)

    assert result.exit_code == 1, result.output
    assert ".agents/skills/speckit-plan/SKILL.md" in result.output
    assert _project_file_state(project) == before


def test_switch_ignores_modified_files_outside_target_directory(tmp_path):
    """An edited Codex event config does not block a switch to Antigravity."""
    project = tmp_path / "proj"
    (project / ".specify").mkdir(parents=True)
    (project / ".specify" / "integration-events.yml").write_text(
        "integrations:\n  codex:\n    events:\n      session_start:\n"
        "        command: speckit.plan\n",
        encoding="utf-8",
    )
    result = _run_in_project(project, [
        "init", "--here", "--force", "--integration", "codex",
        "--script", "sh", "--ignore-agent-tools",
    ])
    assert result.exit_code == 0, result.output
    manifest = json.loads(
        (project / ".specify/integrations/codex.manifest.json").read_text(encoding="utf-8")
    )
    assert ".codex/config.toml" in manifest["files"]
    config = project / ".codex" / "config.toml"
    config.write_text(
        config.read_text(encoding="utf-8") + '\n[profiles.mine]\nmodel = "my-model"\n',
        encoding="utf-8",
    )

    result = _run_in_project(project, ["integration", "switch", "agy"])

    assert result.exit_code == 0, result.output
    assert '[profiles.mine]\nmodel = "my-model"' in config.read_text(encoding="utf-8")
    state = json.loads((project / ".specify/integration.json").read_text(encoding="utf-8"))
    assert state["default_integration"] == "agy"


@pytest.mark.parametrize("alias", ["edited", "hardlinked-skill", "target-without-events"])
def test_switch_guard_sees_the_event_dispatcher_target_rewrites(tmp_path, alias):
    """Claude's setup rewrites .specify/events.py, so an edited dispatcher blocks the switch."""
    project = tmp_path / "proj"
    (project / ".specify").mkdir(parents=True)
    events = "integrations:\n  codex:\n    events:\n      session_start:\n        command: speckit.plan\n"
    if alias != "target-without-events":
        events += "  claude:\n    events:\n      session_start:\n        command: speckit.plan\n"
    (project / ".specify" / "integration-events.yml").write_text(events, encoding="utf-8")
    result = _run_in_project(project, [
        "init", "--here", "--force", "--integration", "codex",
        "--script", "sh", "--ignore-agent-tools",
    ])
    assert result.exit_code == 0, result.output
    dispatcher = project / ".specify/events.py"
    edited = dispatcher
    if alias == "hardlinked-skill":
        edited = project / ".agents/skills/speckit-plan/SKILL.md"
        edited.unlink()
        try:
            edited.hardlink_to(dispatcher)
        except OSError as exc:
            pytest.skip(f"hard links unavailable: {exc}")
    dispatcher.write_text(dispatcher.read_text(encoding="utf-8") + "\n# User's hook tweak\n", encoding="utf-8")
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "claude"])

    assert "# User's hook tweak" in edited.read_text(encoding="utf-8")
    if alias == "target-without-events":
        assert result.exit_code == 0, result.output
        return
    assert result.exit_code == 1, result.output
    assert ".specify/events.py" in result.output
    if alias == "hardlinked-skill":
        assert ".agents/skills/speckit-plan/SKILL.md" in result.output
    assert "No files were changed" in result.output
    assert _project_file_state(project) == before


@pytest.mark.parametrize(
    "alias", ["hardlinked-skill", "target-without-events", "target-without-events-owned-hook"]
)
def test_switch_guard_sees_a_file_hard_linked_to_the_native_event_config(tmp_path, alias):
    """Codex's setup merges into .codex/config.toml in place, so a hard link there writes through.

    With no Codex events, setup still strips Spec Kit's own hooks from that
    file in place, so a linked file holding one blocks the switch too.
    """
    project = tmp_path / "proj"
    (project / ".specify").mkdir(parents=True)
    events = "integrations:\n  claude:\n    events:\n      session_start:\n        command: speckit.plan\n"
    if alias == "hardlinked-skill":
        events += "  codex:\n    events:\n      session_start:\n        command: speckit.plan\n"
    (project / ".specify" / "integration-events.yml").write_text(events, encoding="utf-8")
    result = _run_in_project(project, [
        "init", "--here", "--force", "--integration", "claude",
        "--script", "sh", "--ignore-agent-tools",
    ])
    assert result.exit_code == 0, result.output
    skill = project / ".claude/skills/speckit-plan/SKILL.md"
    content = skill.read_bytes() + b"\nUser's planning instructions\n"
    if alias == "target-without-events-owned-hook":
        content += (
            b'\n[[hooks.SessionStart]]\nmatcher = "*"\n\n[[hooks.SessionStart.hooks]]\n'
            b'type = "command"\ncommand = "old-hook"\nspeckit_marker = true\n\n'
            b"More of the user's notes\n"
        )
    skill.write_bytes(content)
    config = project / ".codex/config.toml"
    config.parent.mkdir()
    try:
        config.hardlink_to(skill)
    except OSError as exc:
        pytest.skip(f"hard links unavailable: {exc}")
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "codex"])

    assert skill.read_bytes() == content
    if alias == "target-without-events":
        assert result.exit_code == 0, result.output
        return
    assert result.exit_code == 1, result.output
    assert ".claude/skills/speckit-plan/SKILL.md" in result.output
    assert "No files were changed" in result.output
    assert _project_file_state(project) == before


@pytest.mark.parametrize("link", ["hardlink", "symlink", "none", "hardlink-skills-mode"])
def test_switch_guard_sees_a_file_linked_to_the_copilot_vscode_settings(tmp_path, link):
    """Copilot's commands mode merges into an existing .vscode/settings.json in place.

    Skills mode does not touch that file, so a link there doesn't block it.
    """
    project = _init_project(tmp_path, "claude")
    skill = project / ".claude/skills/speckit-plan/SKILL.md"
    content = b'{"notes": "User\'s planning instructions"}\n'
    skill.write_bytes(content)
    settings = project / ".vscode/settings.json"
    settings.parent.mkdir()
    try:
        if link.startswith("hardlink"):
            settings.hardlink_to(skill)
        elif link == "symlink":
            settings.symlink_to(skill)
        else:
            settings.write_bytes(content)
    except OSError as exc:
        pytest.skip(f"links unavailable: {exc}")
    before = _project_file_state(project)

    args = ["integration", "switch", "copilot"]
    if link != "hardlink-skills-mode":
        args += ["--integration-options", "--commands"]

    result = _run_in_project(project, args)

    assert skill.read_bytes() == content
    if link == "none":
        assert result.exit_code == 0, result.output
        assert "chat.promptFilesRecommendations" in settings.read_text(encoding="utf-8")
        return
    if link == "hardlink-skills-mode":
        assert result.exit_code == 0, result.output
        assert (project / ".github/skills/speckit-plan/SKILL.md").is_file()
        return
    assert result.exit_code == 1, result.output
    assert ".claude/skills/speckit-plan/SKILL.md" in result.output
    assert "No files were changed" in result.output
    assert _project_file_state(project) == before


@pytest.mark.parametrize(("target", "skills_dir"), [("copilot", ".github/skills"), ("bob", ".bob/skills")])
def test_switch_guard_follows_target_skills_directory(tmp_path, target, skills_dir):
    """Copilot and Bob write skills outside their registrar directory."""
    project = _init_project(tmp_path, "generic", f"--commands-dir {skills_dir} --skills")
    skill = project / skills_dir / "speckit-plan" / "SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nUser's planning instructions\n")
    before = _project_file_state(project)

    result = _run_in_project(
        project, ["integration", "switch", target, "--integration-options", "--skills"]
    )

    assert result.exit_code == 1, result.output
    assert f"{skills_dir}/speckit-plan/SKILL.md" in result.output
    assert _project_file_state(project) == before


def test_switch_keeps_flat_generic_command_in_codex_skills_directory(tmp_path):
    """Codex writes speckit-<name>/SKILL.md, never generic's flat command files."""
    project = _init_project(tmp_path, "generic", "--commands-dir .agents/skills")
    command = project / ".agents/skills/speckit.plan.md"
    content = command.read_bytes() + b"\nUser's planning instructions\n"
    command.write_bytes(content)

    result = _run_in_project(project, ["integration", "switch", "codex"])

    assert result.exit_code == 0, result.output
    assert command.read_bytes() == content
    assert (project / ".agents/skills/speckit-plan/SKILL.md").is_file()


@pytest.mark.parametrize(("key", "options"), _integration_mode_cases())
def test_setup_output_matcher_matches_every_command_file(tmp_path, monkeypatch, key, options):
    """The switch guard recognises each command file setup() writes, and no other file.

    A file setup() merges into in place (Copilot's ``.vscode/settings.json``)
    matches too: it is the same file.
    """
    from specify_cli.integrations import get_integration
    from specify_cli.integrations.command_switch import _setup_output_matcher

    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    project = _init_project(tmp_path, key, options)
    state = json.loads((project / ".specify/integration.json").read_text(encoding="utf-8"))
    setting = state.get("integration_settings", {}).get(key, {})
    manifest = json.loads(
        (project / f".specify/integrations/{key}.manifest.json").read_text(encoding="utf-8")
    )
    writes = _setup_output_matcher(
        get_integration(key), project, setting.get("parsed_options"), setting.get("raw_options")
    )
    commands = {
        rel for rel in manifest["files"]
        if ("speckit" in rel and not rel.startswith(".specify/")) or rel == ".rovodev/prompts.yml"
    }
    merges = {
        (project / item).relative_to(project).as_posix()
        for item in get_integration(key).planned_setup_merge_outputs(
            project,
            parsed_options=setting.get("parsed_options"),
            raw_options=setting.get("raw_options"),
        )
    }

    # Hermes writes its skills under the home directory, so no project file.
    assert commands or key == "hermes"
    assert {rel for rel in manifest["files"] if writes(rel)} == commands | merges


@pytest.mark.parametrize(("key", "options"), _integration_mode_cases())
def test_setup_output_matcher_matches_every_existing_file_setup_changes(tmp_path, monkeypatch, key, options):
    """Each existing project file setup() changes is planned, in full or as a merge."""
    from specify_cli.integrations import get_integration
    from specify_cli.integrations.command_switch import _setup_output_matcher
    from specify_cli.integrations.manifest import IntegrationManifest

    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    project = _init_project(tmp_path, key, options)
    state = json.loads((project / ".specify/integration.json").read_text(encoding="utf-8"))
    setting = state.get("integration_settings", {}).get(key, {})
    files = [
        path for path in project.rglob("*")
        if path.is_file() and not path.relative_to(project).as_posix().startswith(".specify/")
    ]
    # An empty JSON object: setup rewrites command files and merges its keys
    # into JSON settings, so both show up as changed.
    for path in files:
        path.write_bytes(b"{}\n")
    writes = _setup_output_matcher(
        get_integration(key), project, setting.get("parsed_options"),
        setting.get("raw_options"), script_type="sh",
    )

    type(get_integration(key))().setup(
        project, IntegrationManifest(key, project),
        parsed_options=setting.get("parsed_options"),
        raw_options=setting.get("raw_options"), script_type="sh",
    )

    changed = {
        path.relative_to(project).as_posix() for path in files
        if not path.exists() or path.read_bytes() != b"{}\n"
    }
    # Hermes writes its skills under the home directory, so no project file.
    assert changed or key == "hermes"
    assert {rel for rel in changed if not writes(rel)} == set()


def test_switch_to_hermes_keeps_project_local_generic_skill(tmp_path, monkeypatch):
    """Hermes writes under the home directory, not the project's .hermes/skills."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    project = _init_project(tmp_path, "generic", "--commands-dir .hermes/skills --skills")
    skill = project / ".hermes/skills/speckit-plan/SKILL.md"
    content = skill.read_bytes() + b"\nUser's planning instructions\n"
    skill.write_bytes(content)

    result = _run_in_project(project, ["integration", "switch", "hermes"])

    assert result.exit_code == 0, result.output
    assert skill.read_bytes() == content
    assert (tmp_path / "home/.hermes/skills/speckit-plan/SKILL.md").is_file()


@pytest.mark.parametrize(
    ("target", "directory", "written"),
    [("cline", ".clinerules/workflows", "speckit-plan.md"), ("junie", ".junie/commands", "speckit-plan.md")],
)
def test_switch_keeps_generic_command_the_target_names_differently(tmp_path, target, directory, written):
    """Cline and Junie name commands speckit-<name>.md, not generic's speckit.<name>.md."""
    project = _init_project(tmp_path, "generic", f"--commands-dir {directory}")
    command = project / directory / "speckit.plan.md"
    content = command.read_bytes() + b"\nUser's planning instructions\n"
    command.write_bytes(content)

    result = _run_in_project(project, ["integration", "switch", target])

    assert result.exit_code == 0, result.output
    assert command.read_bytes() == content
    assert (project / directory / written).is_file()


@pytest.mark.skipif(os.name == "nt", reason="directory symlinks need extra privileges on Windows")
def test_switch_guard_sees_skills_through_a_symlinked_agent_directory(tmp_path):
    """setup() writes through a symlinked .agents, so the guard compares resolved paths."""
    project = _init_project(tmp_path, "generic", "--commands-dir .shared/skills --skills")
    (project / ".agents").symlink_to(".shared", target_is_directory=True)
    skill = project / ".shared/skills/speckit-plan/SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nUser's planning instructions\n")
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "codex"])

    assert result.exit_code == 1, result.output
    assert ".shared/skills/speckit-plan/SKILL.md" in result.output
    assert _project_file_state(project) == before


def test_setup_output_matcher_uses_skills_dest_of_a_custom_skills_integration(tmp_path):
    """An adapter's commands_subdir moves its skills; the guard follows skills_dest()."""
    from specify_cli.integrations.base import SkillsIntegration
    from specify_cli.integrations.command_switch import _setup_output_matcher
    from specify_cli.integrations.manifest import IntegrationManifest

    class AbilitiesIntegration(SkillsIntegration):
        key = "abilities-test"
        config = {"name": "Abilities", "folder": ".abilities/", "commands_subdir": "abilities"}
        registrar_config = {
            "dir": ".abilities/abilities", "format": "markdown",
            "args": "$ARGUMENTS", "extension": "/SKILL.md",
        }

    integration = AbilitiesIntegration()
    manifest = IntegrationManifest(integration.key, tmp_path, version="0")
    integration.setup(tmp_path, manifest, parsed_options=None, script_type="sh")
    writes = _setup_output_matcher(integration, tmp_path, None, None)

    assert manifest.files
    assert all(rel.startswith(".abilities/abilities/") and writes(rel) for rel in manifest.files)
    assert not writes(".abilities/skills/speckit-plan/SKILL.md")


@pytest.mark.skipif(os.name == "nt", reason="symlinks need extra privileges on Windows")
def test_switch_guard_sees_a_symlinked_target_skill_file(tmp_path):
    """A target SKILL.md that links to an edited tracked file is written through."""
    project = _init_project(tmp_path, "codex")
    skill = project / ".agents/skills/speckit-plan/SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nUser's planning instructions\n")
    link = project / ".myagent/skills/speckit-plan/SKILL.md"
    link.parent.mkdir(parents=True)
    link.symlink_to(Path("../../../.agents/skills/speckit-plan/SKILL.md"))
    before = _project_file_state(project)

    result = _run_in_project(project, [
        "integration", "switch", "generic",
        "--script", "sh", "--integration-options", "--commands-dir .myagent/skills --skills",
    ])

    assert result.exit_code == 1, result.output
    assert ".agents/skills/speckit-plan/SKILL.md" in result.output
    assert _project_file_state(project) == before


@pytest.mark.skipif(os.name == "nt", reason="symlinks need extra privileges on Windows")
@pytest.mark.parametrize(
    ("target", "options", "companion"),
    [
        ("copilot", "--commands", ".github/prompts/speckit.plan.prompt.md"),
        ("rovodev", None, ".rovodev/prompts/speckit-plan.prompt.md"),
        ("rovodev", None, ".rovodev/prompts.yml"),
    ],
)
def test_switch_guard_sees_symlinked_companion_output(tmp_path, target, options, companion):
    """Companion prompts write through leaf links just like core command files."""
    project = _init_project(tmp_path, "codex")
    skill = project / ".agents/skills/speckit-plan/SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nUser's planning instructions\n")
    link = project / companion
    link.parent.mkdir(parents=True)
    link.symlink_to(skill)
    before = _project_file_state(project)
    args = ["integration", "switch", target]
    if options:
        args += ["--integration-options", options]

    result = _run_in_project(project, args)

    assert result.exit_code == 1, result.output
    assert "No files were changed" in result.output
    assert ".agents/skills/speckit-plan/SKILL.md" in result.output
    assert _project_file_state(project) == before


@pytest.mark.skipif(os.name == "nt", reason="symlinks need extra privileges on Windows")
def test_switch_guard_sees_home_scoped_output_linked_into_project(tmp_path, monkeypatch):
    """Hermes's global directory can contain an individual link into the project."""
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    project = _init_project(tmp_path, "codex")
    skill = project / ".agents/skills/speckit-plan/SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nUser's planning instructions\n")
    link = home / ".hermes/skills/speckit-plan/SKILL.md"
    link.parent.mkdir(parents=True)
    link.symlink_to(skill)
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "hermes"])

    assert result.exit_code == 1, result.output
    assert "No files were changed" in result.output
    assert _project_file_state(project) == before
    assert link.is_symlink()


@pytest.mark.parametrize("mode", ["collision", "force", "disjoint"])
def test_switch_unknown_manifest_preserves_modified_outputs(tmp_path, mode):
    """Manifest-only uninstall needs the same collision guard as a known source."""
    directory = ".local/skills" if mode == "disjoint" else ".agents/skills"
    project = _init_project(tmp_path, "generic", f"--commands-dir {directory} --skills")
    skill = project / directory / "speckit-plan/SKILL.md"
    content = skill.read_bytes() + b"\nUser's planning instructions\n"
    skill.write_bytes(content)
    manifest_path = project / ".specify/integrations/generic.manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["integration"] = "retired"
    manifest_path.with_name("retired.manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    manifest_path.unlink()
    state_path = project / ".specify/integration.json"
    state = json.loads(state_path.read_bytes())
    state.update(integration="retired", default_integration="retired", integrations=["retired"])
    state["integration_settings"] = {"retired": state["integration_settings"]["generic"]}
    state_path.write_text(json.dumps(state), encoding="utf-8")
    options_path = project / ".specify/init-options.json"
    options = json.loads(options_path.read_bytes())
    options.update(ai="retired", integration="retired")
    options_path.write_text(json.dumps(options), encoding="utf-8")
    before = _project_file_state(project)

    args = ["integration", "switch", "codex"] + (["--force"] if mode == "force" else [])
    result = _run_in_project(project, args)

    if mode == "collision":
        assert result.exit_code == 1, result.output
        assert "No files were changed" in result.output
        assert _project_file_state(project) == before
    else:
        assert result.exit_code == 0, result.output
        assert (skill.read_bytes() == content) == (mode == "disjoint")


@pytest.mark.parametrize("linked", [True, False], ids=["hardlink", "independent-copy"])
def test_switch_guard_matches_hardlinked_outputs_by_identity(tmp_path, linked):
    """An alias to the same file collides; a separate file with equal bytes does not."""
    project = _init_project(tmp_path, "codex")
    skill = project / ".agents/skills/speckit-plan/SKILL.md"
    content = skill.read_bytes() + b"\nUser's planning instructions\n"
    skill.write_bytes(content)
    target = project / ".agents/commands/speckit.plan.md"
    target.parent.mkdir(parents=True)
    if linked:
        try:
            target.hardlink_to(skill)
        except OSError as exc:
            pytest.skip(f"hard links unavailable: {exc}")
    else:
        target.write_bytes(content)
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "amp"])

    assert skill.read_bytes() == content
    if linked:
        assert result.exit_code == 1, result.output
        assert "No files were changed" in result.output
        assert _project_file_state(project) == before
    else:
        assert result.exit_code == 0, result.output


@pytest.mark.skipif(os.name == "nt", reason="symlinks need extra privileges on Windows")
@pytest.mark.parametrize("legacy_resolve", [False, True], ids=["native-resolve", "pre-3.13-resolve"])
def test_switch_keeps_unrelated_looping_source_link(tmp_path, monkeypatch, legacy_resolve):
    """A looping source link cannot collide with an unrelated output directory."""
    project = _init_project(tmp_path, "codex")
    skill = project / ".agents/skills/speckit-plan/SKILL.md"
    skill.unlink()
    skill.symlink_to("SKILL.md")
    if legacy_resolve:
        original_resolve = Path.resolve

        def resolve(path, *args, **kwargs):
            if path == skill:
                raise RuntimeError(f"Symlink loop from {path}")
            return original_resolve(path, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", resolve)

    result = _run_in_project(project, ["integration", "switch", "claude"])

    assert result.exit_code == 0, result.output
    assert skill.is_symlink()
    assert skill.readlink() == Path("SKILL.md")
    assert (project / ".claude/skills/speckit-plan/SKILL.md").is_file()


def test_switch_ignores_preset_overrides_the_old_agent_removes(tmp_path):
    """A preset's overrides differ from the core hashes but are removed, not overwritten."""
    project = _init_project(tmp_path, "codex")
    added = _run_in_project(project, ["preset", "add", "--dev", str(Path(__file__).resolve().parents[3] / "presets" / "lean")])
    assert added.exit_code == 0, added.output

    result = _run_in_project(project, ["integration", "switch", "agy"])

    assert result.exit_code == 0, result.output
    assert (project / ".agents/skills/speckit-plan/SKILL.md").is_file()


def test_switch_with_preset_still_refuses_an_edited_core_skill(tmp_path):
    """Commands no preset overrides keep the guard."""
    project = _init_project(tmp_path, "codex")
    added = _run_in_project(project, ["preset", "add", "--dev", str(Path(__file__).resolve().parents[3] / "presets" / "lean")])
    assert added.exit_code == 0, added.output
    skill = project / ".agents/skills/speckit-clarify/SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nUser's clarify instructions\n")
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "agy"])

    assert result.exit_code == 1, result.output
    assert ".agents/skills/speckit-clarify/SKILL.md" in result.output
    assert ".agents/skills/speckit-plan/SKILL.md" not in result.output
    assert _project_file_state(project) == before


@pytest.mark.parametrize("alias", ["hardlink", "symlink", "none"])
def test_switch_guard_sees_preset_command_the_target_registers(tmp_path, alias):
    """Preset registration after setup writes the target's custom preset commands too.

    It replaces a symlink at the target instead of writing through it.
    """
    from tests.specify_cli.presets._helpers import PresetArtifactTestHelpers

    project = _init_project(tmp_path, "codex")
    preset_dir = PresetArtifactTestHelpers()._create_multi_command_preset(
        tmp_path, "team-preset", ["speckit.team-review"]
    )
    added = _run_in_project(project, ["preset", "add", "--dev", str(preset_dir)])
    assert added.exit_code == 0, added.output
    skill = project / ".agents/skills/speckit-plan/SKILL.md"
    content = skill.read_bytes() + b"\nUser's planning instructions\n"
    skill.write_bytes(content)
    target = project / ".claude/skills/speckit-team-review/SKILL.md"
    target.parent.mkdir(parents=True)
    try:
        if alias == "hardlink":
            target.hardlink_to(skill)
        elif alias == "symlink":
            target.symlink_to(skill)
    except OSError as exc:
        pytest.skip(f"{alias} unavailable: {exc}")
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "claude"])

    assert skill.read_bytes() == content
    if alias != "hardlink":
        assert result.exit_code == 0, result.output
        assert not target.is_symlink()
        assert b"speckit.team-review body" in target.read_bytes()
    else:
        assert result.exit_code == 1, result.output
        assert ".agents/skills/speckit-plan/SKILL.md" in result.output
        assert _project_file_state(project) == before


def _edited_codex_plan_skill(project):
    skill = project / ".agents/skills/speckit-plan/SKILL.md"
    content = skill.read_bytes() + b"\nUser's planning instructions\n"
    skill.write_bytes(content)
    return skill, content


def _hardlink_or_skip(target, source):
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        target.hardlink_to(source)
    except OSError as exc:
        pytest.skip(f"hard links unavailable: {exc}")


def _assert_switch_to_claude_guarded(project, skill, content, linked, written, body):
    """Switch codex -> claude: refused when *written* is linked to the edited skill."""
    if linked:
        _hardlink_or_skip(written, skill)
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "claude"])

    assert skill.read_bytes() == content
    if linked:
        assert result.exit_code == 1, result.output
        assert ".agents/skills/speckit-plan/SKILL.md" in result.output
        assert _project_file_state(project) == before
    else:
        assert result.exit_code == 0, result.output
        assert body in written.read_bytes()


@pytest.mark.parametrize("linked", [True, False], ids=["hardlink", "none"])
def test_switch_guard_sees_extension_command_the_target_registers(tmp_path, linked):
    """Extension registration after setup rewrites the target's extension command files."""
    project = _init_project(tmp_path, "codex")
    added = _run_in_project(project, ["extension", "add", "git"])
    assert added.exit_code == 0, added.output
    skill, content = _edited_codex_plan_skill(project)

    _assert_switch_to_claude_guarded(
        project, skill, content, linked,
        project / ".claude/skills/speckit-git-commit/SKILL.md",
        b"speckit-git-commit",
    )


def test_switch_replaces_extension_command_symlink_without_overwriting_edit(tmp_path):
    """Extension registration replaces a symlink at its target, so the edited skill it links to is safe."""
    project = _init_project(tmp_path, "codex")
    added = _run_in_project(project, ["extension", "add", "git"])
    assert added.exit_code == 0, added.output
    skill, content = _edited_codex_plan_skill(project)
    target = project / ".claude/skills/speckit-git-commit/SKILL.md"
    target.parent.mkdir(parents=True)
    try:
        target.symlink_to(skill)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")

    _assert_switch_to_claude_guarded(project, skill, content, False, target, b"speckit-git-commit")
    assert not target.is_symlink()


@pytest.mark.parametrize("linked", [True, False], ids=["hardlink", "none"])
def test_switch_guard_sees_preset_alias_the_target_registers(tmp_path, linked):
    """Preset registration writes each command's aliases for the target too."""
    from tests.specify_cli.presets._helpers import PresetArtifactTestHelpers

    project = _init_project(tmp_path, "codex")
    preset_dir = PresetArtifactTestHelpers()._create_multi_command_preset_with_aliases(
        tmp_path, "team-preset", [("speckit.team-review", ["speckit.team-check"])]
    )
    added = _run_in_project(project, ["preset", "add", "--dev", str(preset_dir)])
    assert added.exit_code == 0, added.output
    skill, content = _edited_codex_plan_skill(project)

    _assert_switch_to_claude_guarded(
        project, skill, content, linked,
        project / ".claude/skills/speckit-team-check/SKILL.md",
        b"speckit.team-review body",
    )


@pytest.mark.parametrize("alias", ["hardlink", "symlink", "none"])
def test_switch_guard_sees_composed_preset_command_file(tmp_path, alias):
    """Preset registration rewrites a wrapped command's .composed file in place."""
    project = _init_project(tmp_path, "codex")
    added = _run_in_project(project, ["preset", "add", "--dev", str(Path(__file__).resolve().parents[3] / "presets" / "constitution-sync")])
    assert added.exit_code == 0, added.output
    composed = project / ".specify/presets/constitution-sync/.composed/speckit.constitution.md"
    assert composed.is_file()
    skill, content = _edited_codex_plan_skill(project)
    if alias != "none":
        composed.unlink()
        try:
            if alias == "hardlink":
                composed.hardlink_to(skill)
            else:
                composed.symlink_to(skill)
        except OSError as exc:
            pytest.skip(f"{alias} unavailable: {exc}")
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "claude"])

    assert skill.read_bytes() == content
    if alias == "none":
        assert result.exit_code == 0, result.output
        assert b"## Constitution Template Sync" in composed.read_bytes()
    else:
        assert result.exit_code == 1, result.output
        assert ".agents/skills/speckit-plan/SKILL.md" in result.output
        assert _project_file_state(project) == before


@pytest.mark.parametrize("alias", ["hardlink", "symlink"])
def test_switch_guard_ignores_stale_composed_file_of_replace_command(tmp_path, alias):
    """A replace-only preset command is never composed, so its stale .composed file doesn't block a switch."""
    from tests.specify_cli.presets._helpers import PresetArtifactTestHelpers

    project = _init_project(tmp_path, "codex")
    preset_dir = PresetArtifactTestHelpers()._create_multi_command_preset(
        tmp_path, "plan-preset", ["speckit.plan"]
    )
    added = _run_in_project(project, ["preset", "add", "--dev", str(preset_dir)])
    assert added.exit_code == 0, added.output
    skill = project / ".agents/skills/speckit-clarify/SKILL.md"
    content = skill.read_bytes() + b"\nUser's clarify instructions\n"
    skill.write_bytes(content)
    stale = project / ".specify/presets/plan-preset/.composed/speckit.plan.md"
    stale.parent.mkdir()
    try:
        if alias == "hardlink":
            stale.hardlink_to(skill)
        else:
            stale.symlink_to(skill)
    except OSError as exc:
        pytest.skip(f"{alias} unavailable: {exc}")

    result = _run_in_project(project, ["integration", "switch", "claude"])

    assert result.exit_code == 0, result.output
    assert skill.read_bytes() == content


def test_switch_guard_ignores_stale_composed_file_without_base(tmp_path):
    """A command with no base layer is not composed, so its stale .composed file is not rewritten."""
    from specify_cli.presets import PresetManager
    from tests.specify_cli.presets._helpers import install_self_test_preset

    project = _init_project(tmp_path, "codex")
    manager = PresetManager(project)
    install_self_test_preset(manager)
    skill, content = _edited_codex_plan_skill(project)
    stale = manager.presets_dir / "self-test/.composed/speckit.wrap-test.md"
    _hardlink_or_skip(stale, skill)

    result = _run_in_project(project, ["integration", "switch", "claude"])

    assert result.exit_code == 0, result.output
    assert skill.read_bytes() == content


@pytest.mark.parametrize("edited", [True, False], ids=["edited", "unedited"])
def test_switch_guard_sees_existing_legacy_preset_skill_directory(tmp_path, edited):
    """Preset skill registration also rewrites an existing legacy speckit.<command> skill."""
    from specify_cli.integrations.manifest import IntegrationManifest
    from tests.specify_cli.presets._helpers import PresetArtifactTestHelpers

    project = _init_project(tmp_path, "codex")
    preset_dir = PresetArtifactTestHelpers()._create_multi_command_preset(
        tmp_path, "specify-preset", ["speckit.specify"]
    )
    added = _run_in_project(project, ["preset", "add", "--dev", str(preset_dir)])
    assert added.exit_code == 0, added.output
    # A dotted skill directory left by an older layout, tracked by codex.
    rel = ".agents/skills/speckit.specify/SKILL.md"
    manifest = IntegrationManifest.load("codex", project)
    manifest.record_file(rel, b"---\nname: speckit.specify\n---\n\nOld dotted skill\n")
    manifest.save()
    legacy = project / rel
    content = legacy.read_bytes() + (b"\nUser's specify instructions\n" if edited else b"")
    legacy.write_bytes(content)
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "agy"])

    if edited:
        assert result.exit_code == 1, result.output
        assert rel in result.output
        assert _project_file_state(project) == before
    else:
        assert result.exit_code == 0, result.output
        assert not legacy.exists() or b"speckit.specify body" in legacy.read_bytes()


@pytest.mark.skipif(os.name == "nt", reason="directory symlinks need extra privileges on Windows")
@pytest.mark.parametrize("force", [False, True], ids=["unforced", "force"])
def test_switch_to_kimi_refuses_a_symlinked_skills_directory_before_teardown(tmp_path, force):
    """Kimi never writes through a symlinked .kimi-code, so the switch stops before removing files."""
    project = _init_project(tmp_path, "generic", "--commands-dir .shared/skills --skills")
    (project / ".kimi-code").symlink_to(".shared", target_is_directory=True)
    skill = project / ".shared/skills/speckit-plan/SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nUser's planning instructions\n")
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "kimi"] + (["--force"] if force else []))

    assert result.exit_code == 1, result.output
    assert "symlinked" in result.output
    assert "No files were changed" in result.output
    assert _project_file_state(project) == before


def test_setup_output_matcher_uses_commands_dest_of_a_command_integration(tmp_path):
    """An integration that overrides commands_dest() is matched where setup() writes."""
    from specify_cli.integrations.base import MarkdownIntegration
    from specify_cli.integrations.command_switch import _setup_output_matcher
    from specify_cli.integrations.manifest import IntegrationManifest

    class CustomDestIntegration(MarkdownIntegration):
        key = "custom-dest-test"
        config = {"name": "Custom", "folder": ".custom/", "commands_subdir": "commands"}
        registrar_config = {"dir": ".custom/commands", "format": "markdown", "args": "$ARGUMENTS", "extension": ".md"}

        def commands_dest(self, project_root):
            return project_root / ".custom" / "workflows"

    integration = CustomDestIntegration()
    manifest = IntegrationManifest(integration.key, tmp_path, version="0")
    integration.setup(tmp_path, manifest, parsed_options=None, script_type="sh")
    writes = _setup_output_matcher(integration, tmp_path, None, None)

    assert manifest.files
    assert all(rel.startswith(".custom/workflows/") and writes(rel) for rel in manifest.files)
    assert not writes(".custom/commands/speckit.plan.md")


def test_switch_respects_custom_planned_setup_outputs_override(tmp_path, monkeypatch):
    """An integration overriding planned_setup_outputs() protects extra setup() writes."""
    from specify_cli.integrations import INTEGRATION_REGISTRY
    from specify_cli.integrations.base import MarkdownIntegration
    from specify_cli.integrations.command_switch import _setup_output_matcher

    extra_rel = ".agents/skills/speckit-plan/SKILL.md"

    class ExtraOutputBase(MarkdownIntegration):
        key = "extra-output-test"
        config = {
            "name": "Extra Output",
            "folder": ".extra/",
            "commands_subdir": "commands",
            "install_url": None,
            "requires_cli": False,
        }
        registrar_config = {
            "dir": ".extra/commands",
            "format": "markdown",
            "args": "$ARGUMENTS",
            "extension": ".md",
        }

        def setup(self, project_root, manifest, parsed_options=None, **opts):
            created = super().setup(project_root, manifest, parsed_options, **opts)
            created.append(
                self.write_file_and_record(
                    "custom extra output\n",
                    project_root / extra_rel,
                    project_root,
                    manifest,
                )
            )
            return created

    class ExtraOutputWithPlan(ExtraOutputBase):
        def planned_setup_outputs(self, project_root, parsed_options=None, **opts):
            return [
                *super().planned_setup_outputs(project_root, parsed_options, **opts),
                project_root / extra_rel,
            ]

    project = _init_project(tmp_path, "codex")
    skill = project / extra_rel
    skill.write_bytes(skill.read_bytes() + b"\nUser's planning instructions\n")

    # The default planner does not see files written outside commands_dest().
    default_writes = _setup_output_matcher(ExtraOutputBase(), project, None, None)
    assert not default_writes(extra_rel)

    monkeypatch.setitem(INTEGRATION_REGISTRY, ExtraOutputWithPlan.key, ExtraOutputWithPlan())
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", ExtraOutputWithPlan.key])

    assert result.exit_code == 1, result.output
    assert extra_rel in result.output
    assert "No files were changed" in result.output
    assert _project_file_state(project) == before


@pytest.mark.parametrize("exc", [ValueError("bad layout"), OSError("unreadable")], ids=["value-error", "os-error"])
@pytest.mark.parametrize("force", [False, True], ids=["unforced", "force"])
def test_switch_aborts_when_planned_setup_outputs_fails_unless_forced(tmp_path, monkeypatch, exc, force):
    """A failing planned_setup_outputs() aborts before teardown unless --force skips the check."""
    from specify_cli.integrations import INTEGRATION_REGISTRY
    from specify_cli.integrations.base import MarkdownIntegration

    class BrokenPlanIntegration(MarkdownIntegration):
        key = "broken-plan-test"
        config = {
            "name": "Broken Plan",
            "folder": ".broken/",
            "commands_subdir": "commands",
            "install_url": None,
            "requires_cli": False,
        }
        registrar_config = {
            "dir": ".broken/commands",
            "format": "markdown",
            "args": "$ARGUMENTS",
            "extension": ".md",
        }

        def planned_setup_outputs(self, project_root, parsed_options=None, **opts):
            raise exc

    project = _init_project(tmp_path, "codex")
    skill = project / ".agents/skills/speckit-plan/SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nUser's planning instructions\n")
    monkeypatch.setitem(INTEGRATION_REGISTRY, BrokenPlanIntegration.key, BrokenPlanIntegration())
    before = _project_file_state(project)

    args = ["integration", "switch", BrokenPlanIntegration.key] + (["--force"] if force else [])
    result = _run_in_project(project, args)

    if not force:
        assert result.exit_code == 1, result.output
        assert BrokenPlanIntegration.key in result.output
        assert str(exc) in result.output
        assert "--force" in result.output
        assert "No files were changed" in result.output
        assert _project_file_state(project) == before
    else:
        assert result.exit_code == 0, result.output
        state = json.loads((project / ".specify/integration.json").read_text(encoding="utf-8"))
        assert state["default_integration"] == BrokenPlanIntegration.key
        assert (project / ".broken/commands/speckit.plan.md").is_file()


@pytest.mark.skipif(os.name == "nt", reason="directory symlinks need extra privileges on Windows")
def test_switch_guard_sees_symlinked_alias_with_missing_parent_traversal(tmp_path):
    """A symlinked alias traversed via a missing .. segment resolves to the same target."""
    project = _init_project(tmp_path, "codex")
    skill = project / ".agents/skills/speckit-plan/SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nUser's planning instructions\n")
    (project / ".alias").symlink_to(".agents", target_is_directory=True)
    assert not (project / ".agents/not-created").exists()
    before = _project_file_state(project)

    result = _run_in_project(
        project,
        [
            "integration", "switch", "generic",
            "--script", "sh",
            "--integration-options", "--commands-dir .alias/not-created/../skills --skills",
        ],
    )

    assert result.exit_code == 1, result.output
    assert ".agents/skills/speckit-plan/SKILL.md" in result.output
    assert "No files were changed" in result.output
    assert _project_file_state(project) == before


def test_switch_guard_sees_hardlinked_output_with_missing_parent_traversal(tmp_path):
    """Identity matching resolves missing .. segments like setup(), catching hard-linked edits."""
    project = _init_project(tmp_path, "codex")
    skill = project / ".agents/skills/speckit-plan/SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nUser's planning instructions\n")
    target = project / ".other/commands/speckit.plan.md"
    target.parent.mkdir(parents=True)
    try:
        target.hardlink_to(skill)
    except OSError as exc:
        pytest.skip(f"hard links unavailable: {exc}")
    assert not (project / ".other/not-created").exists()
    before = _project_file_state(project)

    result = _run_in_project(
        project,
        [
            "integration", "switch", "generic",
            "--script", "sh",
            "--integration-options", "--commands-dir .other/not-created/../commands",
        ],
    )

    assert result.exit_code == 1, result.output
    assert ".agents/skills/speckit-plan/SKILL.md" in result.output
    assert "No files were changed" in result.output
    assert _project_file_state(project) == before


def test_switch_refuses_overwriting_retained_preset_skill_replaced_by_user(tmp_path):
    """A preset skill replaced by personal content is kept by cleanup, so switch must refuse."""
    project = _init_project(tmp_path, "copilot")
    added = _run_in_project(
        project,
        ["preset", "add", "--dev", str(Path(__file__).resolve().parents[3] / "presets" / "lean")],
    )
    assert added.exit_code == 0, added.output
    plan = project / ".github/skills/speckit-plan/SKILL.md"
    plan.write_text("# Personal planning skill\nDo not overwrite.\n", encoding="utf-8")
    before = _project_file_state(project)

    result = _run_in_project(
        project,
        [
            "integration", "switch", "generic",
            "--script", "sh", "--integration-options", "--commands-dir .github/skills --skills",
        ],
    )

    assert result.exit_code == 1, result.output
    assert ".github/skills/speckit-plan/SKILL.md" in result.output
    assert ".github/skills/speckit-tasks/SKILL.md" not in result.output
    assert "No files were changed" in result.output
    assert _project_file_state(project) == before


@pytest.mark.parametrize("replacement", ["personal-text", "own-frontmatter"])
@pytest.mark.parametrize("force", [False, True], ids=["unforced", "force"])
def test_switch_refuses_deleting_native_preset_skill_replaced_by_user(tmp_path, replacement, force):
    """Preset cleanup unlinks native preset skills unread, so a user's replacement keeps the guard."""
    project = _init_project(tmp_path, "codex")
    added = _run_in_project(
        project,
        ["preset", "add", "--dev", str(Path(__file__).resolve().parents[3] / "presets" / "lean")],
    )
    assert added.exit_code == 0, added.output
    plan = project / ".agents/skills/speckit-plan/SKILL.md"
    personal = "# Personal planning skill\nDo not delete.\n"
    if replacement == "own-frontmatter":
        personal = "---\nname: speckit-plan\ndescription: My plan\n---\n" + personal
    plan.write_text(personal, encoding="utf-8")
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "agy"] + (["--force"] if force else []))

    if force:
        assert result.exit_code == 0, result.output
        assert "Personal planning skill" not in plan.read_text(encoding="utf-8")
        return
    assert result.exit_code == 1, result.output
    assert ".agents/skills/speckit-plan/SKILL.md" in result.output
    assert ".agents/skills/speckit-tasks/SKILL.md" not in result.output
    assert "No files were changed" in result.output
    assert _project_file_state(project) == before


def test_switch_preset_exemption_does_not_match_hardlinked_edited_skill(tmp_path):
    """An edited skill hard-linked to a preset path stays protected: cleanup unlinks only its own path."""
    project = _init_project(tmp_path, "codex")
    added = _run_in_project(
        project,
        ["preset", "add", "--dev", str(Path(__file__).resolve().parents[3] / "presets" / "lean")],
    )
    assert added.exit_code == 0, added.output
    clarify = project / ".agents/skills/speckit-clarify/SKILL.md"
    clarify.write_bytes(clarify.read_bytes() + b"\nUser's clarify instructions\n")
    plan = project / ".agents/skills/speckit-plan/SKILL.md"
    plan.unlink()
    try:
        plan.hardlink_to(clarify)
    except OSError as exc:
        pytest.skip(f"hard links unavailable: {exc}")
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "agy"])

    assert result.exit_code == 1, result.output
    assert ".agents/skills/speckit-clarify/SKILL.md" in result.output
    assert "No files were changed" in result.output
    assert _project_file_state(project) == before


@pytest.mark.parametrize("replaced", [False, True], ids=["unedited", "replaced-by-user"])
def test_switch_legacy_flat_list_preset_skills(tmp_path, replaced):
    """Legacy flat-list registered_skills infers ownership without mutating disk during refusal."""
    project = _init_project(tmp_path, "copilot")
    added = _run_in_project(
        project,
        ["preset", "add", "--dev", str(Path(__file__).resolve().parents[3] / "presets" / "lean")],
    )
    assert added.exit_code == 0, added.output
    registry_path = project / ".specify/presets/.registry"
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    registry["presets"]["lean"]["registered_skills"] = list(
        registry["presets"]["lean"]["registered_skills"]["copilot"]
    )
    registry_path.write_text(json.dumps(registry, indent=2), encoding="utf-8")
    plan = project / ".github/skills/speckit-plan/SKILL.md"
    if replaced:
        plan.write_text("# Personal planning skill\nDo not overwrite.\n", encoding="utf-8")
    before = _project_file_state(project)

    result = _run_in_project(
        project,
        [
            "integration", "switch", "generic",
            "--script", "sh", "--integration-options", "--commands-dir .github/skills --skills",
        ],
    )

    if replaced:
        assert result.exit_code == 1, result.output
        assert ".github/skills/speckit-plan/SKILL.md" in result.output
        assert ".github/skills/speckit-tasks/SKILL.md" not in result.output
        assert "No files were changed" in result.output
        assert _project_file_state(project) == before
        after_registry = json.loads(registry_path.read_text(encoding="utf-8"))
        assert isinstance(after_registry["presets"]["lean"]["registered_skills"], list)
    else:
        assert result.exit_code == 0, result.output
        assert plan.is_file()
        state = json.loads((project / ".specify/integration.json").read_text(encoding="utf-8"))
        assert state["default_integration"] == "generic"


def test_switch_refuses_when_preset_keeps_shared_native_skill_for_other_agent(tmp_path):
    """When cleanup keeps a shared native skill for another agent, switch must not exempt it."""
    project = _init_project(tmp_path, "codex")
    added = _run_in_project(
        project,
        ["preset", "add", "--dev", str(Path(__file__).resolve().parents[3] / "presets" / "lean")],
    )
    assert added.exit_code == 0, added.output
    registry_path = project / ".specify/presets/.registry"
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    registry["presets"]["lean"]["registered_commands"]["agy"] = list(
        registry["presets"]["lean"]["registered_commands"]["codex"]
    )
    registry_path.write_text(json.dumps(registry, indent=2), encoding="utf-8")
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "zed"])

    assert result.exit_code == 1, result.output
    assert ".agents/skills/speckit-plan/SKILL.md" in result.output
    assert "No files were changed" in result.output
    assert _project_file_state(project) == before


@pytest.mark.skipif(os.name == "nt", reason="directory symlinks need extra privileges on Windows")
@pytest.mark.parametrize("edited_clarify", [False, True], ids=["unedited", "edited-clarify"])
def test_switch_preset_exemption_matches_through_symlinked_ancestor(tmp_path, edited_clarify):
    """Preset cleanup unlinks through a symlinked ancestor, so unedited preset files don't block switch."""
    project = tmp_path / "proj"
    project.mkdir()
    (project / ".shared").mkdir()
    (project / ".agents").symlink_to(".shared", target_is_directory=True)
    init = _run_in_project(
        project,
        [
            "init", "--here", "--force",
            "--integration", "codex",
            "--script", "sh",
            "--ignore-agent-tools",
        ],
    )
    assert init.exit_code == 0, init.output
    added = _run_in_project(
        project,
        ["preset", "add", "--dev", str(Path(__file__).resolve().parents[3] / "presets" / "lean")],
    )
    assert added.exit_code == 0, added.output
    if edited_clarify:
        clarify = project / ".shared/skills/speckit-clarify/SKILL.md"
        clarify.write_bytes(clarify.read_bytes() + b"\nUser's clarify instructions\n")
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "agy"])

    if edited_clarify:
        assert result.exit_code == 1, result.output
        assert ".shared/skills/speckit-clarify/SKILL.md" in result.output
        assert ".shared/skills/speckit-plan/SKILL.md" not in result.output
        assert "No files were changed" in result.output
        assert _project_file_state(project) == before
    else:
        assert result.exit_code == 0, result.output
        assert (project / ".shared/skills/speckit-plan/SKILL.md").is_file()
        state = json.loads((project / ".specify/integration.json").read_text(encoding="utf-8"))
        assert state["default_integration"] == "agy"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need extra privileges on Windows")
def test_switch_preset_exemption_does_not_follow_leaf_symlink(tmp_path):
    """Unlinking a leaf symlink removes only the link, so the edited target stays protected."""
    project = _init_project(tmp_path, "codex")
    added = _run_in_project(
        project,
        ["preset", "add", "--dev", str(Path(__file__).resolve().parents[3] / "presets" / "lean")],
    )
    assert added.exit_code == 0, added.output
    clarify = project / ".agents/skills/speckit-clarify/SKILL.md"
    clarify.write_bytes(clarify.read_bytes() + b"\nUser's clarify instructions\n")
    plan = project / ".agents/skills/speckit-plan/SKILL.md"
    plan.unlink()
    plan.symlink_to("../speckit-clarify/SKILL.md")
    before = _project_file_state(project)

    result = _run_in_project(project, ["integration", "switch", "agy"])

    assert result.exit_code == 1, result.output
    assert ".agents/skills/speckit-clarify/SKILL.md" in result.output
    assert ".agents/skills/speckit-plan/SKILL.md" not in result.output
    assert "No files were changed" in result.output
    assert _project_file_state(project) == before
