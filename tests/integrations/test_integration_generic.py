"""Tests for GenericIntegration."""

import json
import os
import shutil
import zipfile
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from specify_cli.integrations import get_integration
from specify_cli.integrations.base import MarkdownIntegration
from specify_cli.integrations.manifest import IntegrationManifest, _sha256
from specify_cli.integration_state import INTEGRATION_STATE_SCHEMA, write_integration_json
from specify_cli.extensions import ExtensionCatalog, ExtensionError, ExtensionManager, HookExecutor
from specify_cli import app, save_init_options
from typer.testing import CliRunner


@pytest.fixture
def generic_extension(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "extension.yml").write_text(yaml.safe_dump({
        "schema_version": "1.0",
        "extension": {
            "id": "sample", "name": "Sample", "version": "1.0.0",
            "description": "Sample commands", "author": "Test",
        },
        "requires": {"speckit_version": ">=0.1.0"},
        "provides": {"commands": [{
            "name": "speckit.sample.run",
            "file": "commands/run.md",
            "description": "Run sample",
        }]},
    }), encoding="utf-8")
    (source / "commands").mkdir()
    (source / "scripts").mkdir()
    (source / "scripts" / "run.sh").write_text("echo sample\n", encoding="utf-8")
    (source / "commands" / "run.md").write_text(
        "---\ndescription: Run sample\nscripts:\n  sh: scripts/run.sh\n---\n"
        "Execute {SCRIPT} with {ARGS}; see scripts/run.sh. "
        "Then __SPECKIT_COMMAND_TASKS__.\n",
        encoding="utf-8",
    )
    return source


def generic_project(tmp_path, *, skills=False, commands_dir=".custom/commands"):
    project = tmp_path / "project"
    project.mkdir()
    opts = {"commands_dir": commands_dir, "skills": skills}
    integration = get_integration("generic")
    manifest = IntegrationManifest("generic", project)
    integration.setup(project, manifest, parsed_options=opts)
    manifest.save()
    write_integration_json(
        project, version="1.0.0", integration_key="generic",
        settings={"generic": {"parsed_options": opts}},
    )
    save_init_options(project, {"ai": "generic", "ai_skills": skills, "script": "sh"})
    return project


def test_generic_skills_update_rolls_back_when_command_source_is_missing(
    tmp_path, generic_extension, monkeypatch,
):
    """Skills-mode updates retain source validation and restore old artifacts."""
    project = generic_project(tmp_path, skills=True)
    monkeypatch.chdir(project)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    artifact = project / ".custom/commands/speckit-sample-run/SKILL.md"
    original_artifact = artifact.read_bytes()
    original_registry = manager.registry.get("sample")

    updated_source = tmp_path / "updated-source"
    shutil.copytree(generic_extension, updated_source)
    manifest_path = updated_source / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["extension"]["version"] = "2.0.0"
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    (updated_source / "commands" / "run.md").unlink()
    archive_path = tmp_path / "sample-update.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        for path in updated_source.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(updated_source))

    with (
        patch.object(
            ExtensionCatalog,
            "get_extension_info",
            return_value={
                "id": "sample",
                "name": "Sample",
                "version": "2.0.0",
                "_install_allowed": True,
            },
        ),
        patch.object(
            ExtensionCatalog, "download_extension", return_value=archive_path
        ),
    ):
        result = CliRunner().invoke(
            app,
            ["extension", "update", "sample"],
            input="y\n",
            catch_exceptions=True,
        )

    assert result.exit_code == 1, result.output
    assert "missing source" in result.output.lower()
    assert ExtensionManager(project).registry.get("sample") == original_registry
    assert artifact.read_bytes() == original_artifact


@pytest.mark.parametrize("skills", [False, True])
def test_generic_extension_lifecycle(tmp_path, generic_extension, skills):
    project = generic_project(
        tmp_path, skills=skills,
        commands_dir=".custom/skills" if skills else ".custom/commands",
    )
    output_dir = project / ".custom" / ("skills" if skills else "commands")
    core = output_dir / ("speckit-tasks/SKILL.md" if skills else "speckit.tasks.md")
    core_content = core.read_bytes()
    unrelated = output_dir / ("user-skill/SKILL.md" if skills else "user.md")
    unrelated.parent.mkdir(parents=True, exist_ok=True)
    unrelated.write_text("user-owned", encoding="utf-8")
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    artifact = output_dir / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    assert artifact.is_file()
    content = artifact.read_text(encoding="utf-8")
    assert ".specify/extensions/sample/scripts/run.sh" in content
    assert "{SCRIPT}" not in content
    assert "$ARGUMENTS" in content
    assert ("/speckit-tasks" if skills else "/speckit.tasks") in content
    manager.register_enabled_extensions_for_agent("generic")
    assert artifact.read_text(encoding="utf-8") == content
    if skills:
        sibling = artifact.parent / "user-notes.md"
        sibling.write_text("keep this", encoding="utf-8")
    assert manager.remove("sample")
    assert not artifact.exists()
    if skills:
        assert sibling.read_text(encoding="utf-8") == "keep this"
    assert core.read_bytes() == core_content
    assert unrelated.read_text(encoding="utf-8") == "user-owned"


@pytest.mark.parametrize("skills", [False, True])
def test_generic_extension_preserves_modified_artifact(tmp_path, generic_extension, skills):
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    artifact = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    artifact.write_text(artifact.read_text(encoding="utf-8") + "\nuser edit\n", encoding="utf-8")
    assert manager.remove("sample")
    assert artifact.read_text(encoding="utf-8").endswith("user edit\n")


@pytest.mark.parametrize("skills", [False, True])
def test_generic_refresh_rejects_hard_linked_artifact(
    tmp_path, generic_extension, skills, capsys,
):
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    artifact = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    unrelated = project / "unrelated.md"
    try:
        os.link(artifact, unrelated)
    except OSError:
        pytest.skip("hard links are unavailable")
    original = artifact.read_bytes()
    metadata = manager.registry.get("sample")
    source = manager.extensions_dir / "sample/commands/run.md"
    source.write_text(source.read_text(encoding="utf-8") + "\nnew source\n", encoding="utf-8")

    manager.register_enabled_extensions_for_agent("generic", force=skills)

    warning = capsys.readouterr().out
    assert "Missing" in warning and "invocation artifacts" in warning
    assert artifact.read_bytes() == original
    assert unrelated.read_bytes() == original
    assert manager.registry.get("sample") == metadata

    unrelated.unlink()
    manager.register_enabled_extensions_for_agent("generic", force=skills)
    assert b"new source" in artifact.read_bytes()
    assert manager.remove("sample")


@pytest.mark.parametrize("operation", ["resync", "remove", "force"])
def test_generic_skill_symlinked_directory_is_not_owned(
    tmp_path, generic_extension, operation,
):
    project = generic_project(tmp_path, skills=True)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    skill_dir = project / ".custom/commands/speckit-sample-run"
    other_dir = project / "moved-skill"
    skill_dir.rename(other_dir)
    try:
        skill_dir.symlink_to(other_dir, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")
    other_skill = other_dir / "SKILL.md"
    original = other_skill.read_bytes()

    if operation == "resync":
        source = manager.extensions_dir / "sample/commands/run.md"
        source.write_text(source.read_text(encoding="utf-8") + "\nnew source\n", encoding="utf-8")
        manager.register_enabled_extensions_for_agent("generic", force=True)
        assert manager._generic_owned_names(
            manager.registry.get("sample"), ["speckit-sample-run"],
            skills=True, extension_id="sample",
        ) == []
    elif operation == "force":
        with pytest.raises(ExtensionError, match="cannot be replaced safely"):
            manager.install_from_directory(generic_extension, "1.0.0", force=True)
        assert manager.registry.is_installed("sample")

    if operation != "force":
        assert manager.remove("sample")
    assert skill_dir.is_symlink()
    assert other_skill.read_bytes() == original


@pytest.mark.parametrize("skills", [False, True])
def test_generic_extension_rejects_modified_artifact_on_disable(
    tmp_path, generic_extension, skills,
):
    from typer.testing import CliRunner
    from specify_cli import app

    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    artifact = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    artifact.write_text("user edit", encoding="utf-8")
    manager.register_enabled_extensions_for_agent("generic")
    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        result = CliRunner().invoke(app, ["extension", "disable", "sample"])
    finally:
        os.chdir(old_cwd)
    assert result.exit_code == 1
    assert "modified or is not owned" in result.output
    assert artifact.read_text(encoding="utf-8") == "user edit"
    assert manager.registry.get("sample")["enabled"] is True


@pytest.mark.parametrize("skills", [False, True])
def test_generic_extension_reports_missing_registration_options(
    tmp_path, generic_extension, skills,
):
    project = generic_project(tmp_path, skills=skills)
    (project / ".specify/integration.json").unlink()
    with pytest.raises(ExtensionError, match="generic"):
        ExtensionManager(project).install_from_directory(generic_extension, "1.0.0")
    assert not ExtensionManager(project).registry.is_installed("sample")


@pytest.mark.parametrize("skills", [False, True])
@pytest.mark.parametrize(
    "invalid_options",
    ["missing", "malformed", "missing_agent", "different_agent", "wrong_layout", "invalid_layout"],
)
def test_generic_command_install_rejects_inconsistent_init_options(
    tmp_path, generic_extension, skills, invalid_options,
):
    project = generic_project(tmp_path, skills=skills)
    options_path = project / ".specify/init-options.json"
    options = json.loads(options_path.read_text(encoding="utf-8"))
    if invalid_options == "missing":
        options_path.unlink()
    elif invalid_options == "malformed":
        options_path.write_text("{", encoding="utf-8")
    else:
        if invalid_options == "missing_agent":
            options.pop("ai")
        elif invalid_options == "different_agent":
            options["ai"] = "claude"
        elif invalid_options == "wrong_layout":
            options["ai_skills"] = not skills
        else:
            options["ai_skills"] = "true"
        options_path.write_text(json.dumps(options), encoding="utf-8")

    manager = ExtensionManager(project)
    with pytest.raises(ExtensionError, match="generic.*init options"):
        manager.install_from_directory(generic_extension, "1.0.0")

    assert not manager.registry.is_installed("sample")
    assert not (manager.extensions_dir / "sample").exists()
    assert not (project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )).exists()


@pytest.mark.parametrize("invalid_settings", ["malformed", "schema_too_new"])
def test_non_generic_command_install_keeps_legacy_integration_state_handling(
    tmp_path, generic_extension, invalid_settings,
):
    project = tmp_path / "project"
    skills_dir = project / ".claude/skills"
    skills_dir.mkdir(parents=True)
    save_init_options(project, {"ai": "claude", "ai_skills": False, "script": "sh"})
    state_file = project / ".specify/integration.json"
    if invalid_settings == "malformed":
        state_file.write_text("{", encoding="utf-8")
    else:
        state_file.write_text(
            json.dumps({"integration_state_schema": INTEGRATION_STATE_SCHEMA + 1}),
            encoding="utf-8",
        )

    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")

    assert manager.registry.is_installed("sample")
    assert "generic_artifact_hashes" not in manager.registry.get("sample")
    assert (skills_dir / "speckit-sample-run/SKILL.md").is_file()


@pytest.mark.parametrize("skills", [False, True])
@pytest.mark.parametrize("invalid_options", ["missing", "malformed"])
def test_generic_hook_only_install_accepts_missing_init_options(
    tmp_path, generic_extension, skills, invalid_options,
):
    manifest_path = generic_extension / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["provides"]["commands"] = []
    manifest["hooks"] = {"after_tasks": {"command": "echo sample"}}
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    project = generic_project(tmp_path, skills=skills)
    options_path = project / ".specify/init-options.json"
    if invalid_options == "missing":
        options_path.unlink()
    else:
        options_path.write_text("{", encoding="utf-8")

    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    assert manager.registry.get("sample")["enabled"] is True
    assert not manager.registry.get("sample").get("generic_artifact_hashes")
    hooks = HookExecutor(project).get_project_config()["hooks"]["after_tasks"]
    assert any(hook["extension"] == "sample" and hook["enabled"] is True for hook in hooks)


@pytest.mark.parametrize("invalid_settings", ["missing", "malformed", "schema_too_new"])
def test_generic_extension_update_reports_invalid_settings_without_crashing(
    tmp_path, generic_extension, invalid_settings,
):
    from typer.testing import CliRunner
    from specify_cli import app

    project = generic_project(tmp_path)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    artifact = project / ".custom/commands/speckit.sample.run.md"
    original = artifact.read_bytes()
    previous = manager.registry.get("sample")
    state_file = project / ".specify/integration.json"
    if invalid_settings == "missing":
        state_file.unlink()
    elif invalid_settings == "malformed":
        state_file.write_text("{", encoding="utf-8")
    else:
        state = json.loads(state_file.read_text(encoding="utf-8"))
        state["integration_state_schema"] = INTEGRATION_STATE_SCHEMA + 1
        state_file.write_text(json.dumps(state), encoding="utf-8")

    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        with (
            patch.object(ExtensionCatalog, "get_extension_info", return_value={
                "id": "sample", "name": "Sample", "version": "2.0.0",
                "_install_allowed": True,
            }),
        ):
            result = CliRunner().invoke(
                app, ["extension", "update", "sample"], input="y\n",
            )
    finally:
        os.chdir(old_cwd)

    assert result.exit_code == 1
    assert result.exception is not None
    assert "Error:" in result.output
    assert "extension update registration settings" in result.output
    assert isinstance(result.exception, SystemExit)
    assert artifact.read_bytes() == original
    assert ExtensionManager(project).registry.get("sample") == previous


@pytest.mark.parametrize("skills", [False, True])
def test_generic_extension_reports_newer_integration_schema(
    tmp_path, generic_extension, skills,
):
    project = generic_project(tmp_path, skills=skills)
    state_file = project / ".specify/integration.json"
    original_state = state_file.read_text(encoding="utf-8")
    state = json.loads(original_state)
    state["integration_state_schema"] = INTEGRATION_STATE_SCHEMA + 1
    state_file.write_text(json.dumps(state), encoding="utf-8")

    manager = ExtensionManager(project)
    with pytest.raises(ExtensionError, match="upgrade Spec Kit") as error:
        manager.install_from_directory(generic_extension, "1.0.0")
    assert str(state["integration_state_schema"]) in str(error.value)
    assert str(INTEGRATION_STATE_SCHEMA) in str(error.value)
    assert state_file.read_text(encoding="utf-8") == json.dumps(state)
    assert not manager.registry.is_installed("sample")
    assert not (manager.extensions_dir / "sample").exists()

    state_file.write_text(original_state, encoding="utf-8")
    manager.install_from_directory(generic_extension, "1.0.0")
    assert manager.remove("sample")


@pytest.mark.parametrize("invalid_settings", ["missing", "malformed"])
def test_generic_skills_remove_with_invalid_settings(
    tmp_path, generic_extension, invalid_settings,
):
    project = generic_project(tmp_path, skills=True)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    skill = project / ".custom/commands/speckit-sample-run/SKILL.md"
    other_root = project / ".github/skills/speckit-sample-run/SKILL.md"
    other_root.parent.mkdir(parents=True)
    other_root.write_bytes(skill.read_bytes())
    state_file = project / ".specify/integration.json"
    if invalid_settings == "missing":
        state_file.unlink()
    else:
        state_file.write_text("{", encoding="utf-8")

    assert manager.remove("sample")
    assert not skill.exists()
    assert not other_root.exists()
    assert not manager.registry.is_installed("sample")


@pytest.mark.parametrize("invalid_settings", ["missing", "malformed"])
@pytest.mark.parametrize("modified", [False, True])
def test_generic_commands_remove_with_invalid_settings(
    tmp_path, generic_extension, invalid_settings, modified,
):
    project = generic_project(tmp_path)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    command = project / ".custom/commands/speckit.sample.run.md"
    if modified:
        command.write_text("user edit", encoding="utf-8")
    state_file = project / ".specify/integration.json"
    if invalid_settings == "missing":
        state_file.unlink()
    else:
        state_file.write_text("{", encoding="utf-8")

    assert manager.remove("sample")
    assert command.exists() is modified
    if modified:
        assert command.read_text(encoding="utf-8") == "user edit"
    assert not (project / ".specify/extensions/sample").exists()
    assert not manager.registry.is_installed("sample")


@pytest.mark.parametrize("invalid_settings", ["missing", "malformed"])
def test_generic_commands_cli_remove_with_invalid_settings(
    tmp_path, generic_extension, invalid_settings,
):
    from typer.testing import CliRunner
    from specify_cli import app

    project = generic_project(tmp_path)
    ExtensionManager(project).install_from_directory(generic_extension, "1.0.0")
    command = project / ".custom/commands/speckit.sample.run.md"
    state_file = project / ".specify/integration.json"
    if invalid_settings == "missing":
        state_file.unlink()
    else:
        state_file.write_text("{", encoding="utf-8")

    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        result = CliRunner().invoke(app, ["extension", "remove", "sample", "--force"])
    finally:
        os.chdir(old_cwd)
    assert result.exit_code == 0, result.output
    if invalid_settings == "malformed":
        assert "event refresh failed" in result.output
        assert ".specify/integration.json" in result.output
    assert not command.exists()
    assert not ExtensionManager(project).registry.is_installed("sample")


@pytest.mark.parametrize("skills", [False, True])
def test_generic_extension_after_cli_init(tmp_path, generic_extension, skills):
    from typer.testing import CliRunner
    from specify_cli import app

    project = tmp_path / "initialized"
    project.mkdir()
    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        result = CliRunner().invoke(app, [
            "init", "--here", "--integration", "generic",
            "--integration-options=--commands-dir .myagent/commands" + (
                " --skills" if skills else ""
            ),
            "--script", "sh",
        ], catch_exceptions=False)
    finally:
        os.chdir(old_cwd)
    assert result.exit_code == 0, result.output
    runner = CliRunner()
    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        installed = runner.invoke(
            app, ["extension", "add", str(generic_extension), "--dev"]
        )
        assert installed.exit_code == 0, installed.output
    finally:
        os.chdir(old_cwd)
    output = project / ".myagent/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    assert output.is_file()
    try:
        os.chdir(project)
        removed = runner.invoke(app, ["extension", "remove", "sample", "--force"])
        assert removed.exit_code == 0, removed.output
    finally:
        os.chdir(old_cwd)
    assert not output.exists()


@pytest.mark.parametrize("skills", [False, True])
def test_generic_extension_remove_after_directory_upgrade(
    tmp_path, generic_extension, skills,
):
    from typer.testing import CliRunner
    from specify_cli import app

    project = tmp_path / "upgrade"
    project.mkdir()
    runner = CliRunner()
    suffix = " --skills" if skills else ""
    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        init = runner.invoke(app, [
            "init", "--here", "--integration", "generic",
            f"--integration-options=--commands-dir .old/output{suffix}",
            "--script", "sh",
        ], catch_exceptions=False)
        assert init.exit_code == 0, init.output
        manager = ExtensionManager(project)
        manager.install_from_directory(generic_extension, "1.0.0")
        name = "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
        old_output = project / ".old/output" / name
        assert old_output.is_file()
        upgrade = runner.invoke(app, [
            "integration", "upgrade", "generic", "--force",
            f"--integration-options=--commands-dir .new/output{suffix}",
        ], catch_exceptions=False)
        assert upgrade.exit_code == 0, upgrade.output
        new_output = project / ".new/output" / name
        assert new_output.is_file()
        manager = ExtensionManager(project)
        assert f".new/output/{name}" in manager.registry.get("sample")["generic_artifact_hashes"]
        assert manager.remove("sample")
        assert not old_output.exists()
        assert not new_output.exists()
    finally:
        os.chdir(old_cwd)


@pytest.mark.parametrize("replacement_content", [
    "replacement with different bytes",
    "---\nmetadata:\n  source: extension:sample\n---\nedited generated skill",
])
def test_generic_skills_upgrade_preserves_replaced_or_modified_skill(
    tmp_path, generic_extension, replacement_content,
):
    from typer.testing import CliRunner
    from specify_cli import app

    project = tmp_path / "upgrade-preserves-edited-skill"
    project.mkdir()
    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        runner = CliRunner()
        initialized = runner.invoke(app, [
            "init", "--here", "--integration", "generic",
            "--integration-options=--commands-dir .custom/skills --skills",
            "--script", "sh",
        ], catch_exceptions=False)
        assert initialized.exit_code == 0, initialized.output

        manager = ExtensionManager(project)
        manager.install_from_directory(generic_extension, "1.0.0")
        skill = project / ".custom/skills/speckit-sample-run/SKILL.md"
        assert skill.is_file()
        skill.write_text(replacement_content, encoding="utf-8")

        upgraded = runner.invoke(app, [
            "integration", "upgrade", "generic", "--force",
            "--integration-options=--commands-dir .custom/skills --skills",
        ], catch_exceptions=False)
        assert upgraded.exit_code == 0, upgraded.output
        assert skill.read_text(encoding="utf-8") == replacement_content
        assert "invocation artifacts" in upgraded.output
    finally:
        os.chdir(old_cwd)


def test_generic_skills_upgrade_refreshes_artifact_digest(
    tmp_path, generic_extension,
):
    from typer.testing import CliRunner
    from specify_cli import app

    project = generic_project(tmp_path, skills=True)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    skill = project / ".custom/commands/speckit-sample-run/SKILL.md"
    relative = skill.relative_to(project).as_posix()
    original_digest = manager.registry.get("sample")["generic_artifact_hashes"][relative]
    source = manager.extensions_dir / "sample/commands/run.md"
    source.write_text(source.read_text(encoding="utf-8") + "\nupdated source\n", encoding="utf-8")

    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        upgraded = CliRunner().invoke(app, [
            "integration", "upgrade", "generic", "--force",
            "--integration-options=--commands-dir .custom/commands --skills",
        ], catch_exceptions=False)
        assert upgraded.exit_code == 0, upgraded.output
    finally:
        os.chdir(old_cwd)

    assert "updated source" in skill.read_text(encoding="utf-8")
    manager = ExtensionManager(project)
    current_digest = manager.registry.get("sample")["generic_artifact_hashes"][relative]
    assert current_digest != original_digest
    assert current_digest == sha256(skill.read_bytes()).hexdigest()
    assert manager.remove("sample")
    assert not skill.exists()


@pytest.mark.parametrize("skills", [False, True])
def test_generic_upgrade_warns_and_rolls_back_partial_extension_refresh(
    tmp_path, generic_extension, skills,
):
    from typer.testing import CliRunner
    from specify_cli import app

    manifest_path = generic_extension / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["provides"]["commands"].append({
        "name": "speckit.sample.other",
        "file": "commands/other.md",
        "description": "Another command",
    })
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    (generic_extension / "commands/other.md").write_text(
        "---\ndescription: Another command\n---\ncontent\n", encoding="utf-8",
    )
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    output = project / ".custom/commands"
    first = output / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    second = output / (
        "speckit-sample-other/SKILL.md" if skills else "speckit.sample.other.md"
    )
    original = first.read_bytes()
    previous = manager.registry.get("sample")
    second.write_text("user-edited invocation", encoding="utf-8")
    source = manager.extensions_dir / "sample/commands/run.md"
    source.write_text(source.read_text(encoding="utf-8") + "\nupdated source\n", encoding="utf-8")

    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        upgraded = CliRunner().invoke(app, [
            "integration", "upgrade", "generic", "--force",
            f"--integration-options=--commands-dir .custom/commands{' --skills' if skills else ''}",
        ], catch_exceptions=False)
    finally:
        os.chdir(old_cwd)

    assert upgraded.exit_code == 0, upgraded.output
    assert "invocation artifacts" in upgraded.output
    assert first.read_bytes() == original
    assert second.read_text(encoding="utf-8") == "user-edited invocation"
    assert ExtensionManager(project).registry.get("sample") == previous


def test_generic_command_refreshes_owned_artifact_and_missing_alias(
    tmp_path, generic_extension,
):
    manifest_path = generic_extension / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["provides"]["commands"][0]["aliases"] = ["speckit.sample.alias"]
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    project = generic_project(tmp_path)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    output = project / ".custom/commands"
    primary = output / "speckit.sample.run.md"
    alias = output / "speckit.sample.alias.md"
    assert primary.is_file() and alias.is_file()
    alias.unlink()
    source = manager.extensions_dir / "sample/commands/run.md"
    source.write_text(source.read_text(encoding="utf-8") + "\nnew content\n", encoding="utf-8")

    manager.register_enabled_extensions_for_agent("generic")

    assert "new content" in primary.read_text(encoding="utf-8")
    assert "new content" in alias.read_text(encoding="utf-8")
    hashes = manager.registry.get("sample")["generic_artifact_hashes"]
    assert hashes[primary.relative_to(project).as_posix()] == sha256(primary.read_bytes()).hexdigest()
    assert hashes[alias.relative_to(project).as_posix()] == sha256(alias.read_bytes()).hexdigest()
    assert manager.remove("sample")
    assert not primary.exists() and not alias.exists()


@pytest.mark.parametrize("skills", [False, True])
@pytest.mark.parametrize("collision_owned", [False, True])
def test_generic_refresh_collision_rolls_back_and_warns(
    tmp_path, generic_extension, skills, collision_owned, capsys,
):
    manifest_path = generic_extension / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    if skills and collision_owned:
        manifest["provides"]["commands"].append({
            "name": "speckit.sample.other",
            "file": "commands/other.md",
            "description": "Another command",
        })
        (generic_extension / "commands/other.md").write_text(
            "---\ndescription: Another command\n---\ncontent\n", encoding="utf-8",
        )
    elif collision_owned:
        manifest["provides"]["commands"][0]["aliases"] = ["speckit.sample.alias"]
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    output = project / ".custom/commands"
    primary = output / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    collision = output / (
        "speckit-sample-other/SKILL.md" if skills else "speckit.sample.alias.md"
    )
    if not collision_owned:
        installed_manifest = manager.extensions_dir / "sample/extension.yml"
        installed = yaml.safe_load(installed_manifest.read_text(encoding="utf-8"))
        if skills:
            installed["provides"]["commands"].append({
                "name": "speckit.sample.other",
                "file": "commands/other.md",
                "description": "Another command",
            })
            (manager.extensions_dir / "sample/commands/other.md").write_text(
                "---\ndescription: Another command\n---\ncontent\n", encoding="utf-8",
            )
            collision.parent.mkdir()
        else:
            installed["provides"]["commands"][0]["aliases"] = ["speckit.sample.alias"]
        installed_manifest.write_text(yaml.safe_dump(installed), encoding="utf-8")
    original = primary.read_bytes()
    collision.write_text("user-edited invocation", encoding="utf-8")
    metadata = manager.registry.get("sample")
    source = manager.extensions_dir / "sample/commands/run.md"
    source.write_text(source.read_text(encoding="utf-8") + "\nupdated source\n", encoding="utf-8")

    manager.register_enabled_extensions_for_agent("generic", force=skills)

    warning = capsys.readouterr().out
    assert "Missing" in warning and "invocation artifacts" in warning
    assert primary.read_bytes() == original
    assert collision.read_text(encoding="utf-8") == "user-edited invocation"
    assert manager.registry.get("sample") == metadata
    assert manager.registry.get("sample")["enabled"] is True

    collision.unlink()
    if skills:
        collision.parent.rmdir()
    manager.register_enabled_extensions_for_agent("generic", force=skills)
    assert "updated source" in primary.read_text(encoding="utf-8")
    assert collision.is_file()
    assert manager.remove("sample")


@pytest.mark.parametrize("skills", [False, True])
@pytest.mark.parametrize("retained", [False, True])
def test_generic_refresh_missing_source_requires_output_or_prior_ownership(
    tmp_path, generic_extension, skills, retained, capsys,
):
    manifest_path = generic_extension / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["provides"]["commands"].append({
        "name": "speckit.sample.other",
        "file": "commands/other.md",
        "description": "Another command",
    })
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    second_source = generic_extension / "commands/other.md"
    second_source.write_text(
        "---\ndescription: Another command\n---\ncontent\n", encoding="utf-8",
    )
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    output = project / ".custom/commands"
    first = output / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    second = output / (
        "speckit-sample-other/SKILL.md" if skills else "speckit.sample.other.md"
    )
    original = first.read_bytes()
    metadata = manager.registry.get("sample")
    if not retained:
        second.unlink()
        if skills:
            second.parent.rmdir()
    (manager.extensions_dir / "sample/commands/other.md").unlink()
    source = manager.extensions_dir / "sample/commands/run.md"
    source.write_text(source.read_text(encoding="utf-8") + "\nupdated source\n", encoding="utf-8")

    manager.register_enabled_extensions_for_agent("generic", force=skills)

    warning = capsys.readouterr().out
    if retained:
        assert "Missing" not in warning
        assert "updated source" in first.read_text(encoding="utf-8")
        assert second.is_file()
        current = manager.registry.get("sample")
        assert second.relative_to(project).as_posix() in current["generic_artifact_hashes"]
        expected_name = "speckit-sample-other" if skills else "speckit.sample.other"
        tracked = (
            current["registered_skills"] if skills
            else current["registered_commands"]["generic"]
        )
        assert expected_name in tracked
    else:
        assert "Missing" in warning and "invocation artifacts" in warning
        assert first.read_bytes() == original
        assert not second.exists()
        assert manager.registry.get("sample") == metadata
        (manager.extensions_dir / "sample/commands/other.md").write_bytes(
            second_source.read_bytes()
        )
        manager.register_enabled_extensions_for_agent("generic", force=skills)
        assert "updated source" in first.read_text(encoding="utf-8")
        assert second.is_file()
    assert manager.remove("sample")


@pytest.mark.parametrize("skills", [False, True])
@pytest.mark.parametrize("first_present", [False, True])
@pytest.mark.parametrize("dev_symlink", [False, True])
@pytest.mark.parametrize("partial_second", [False, True])
def test_generic_refresh_write_error_restores_artifacts_and_registry(
    tmp_path, generic_extension, skills, first_present, dev_symlink,
    partial_second, monkeypatch,
):
    manifest_path = generic_extension / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["provides"]["commands"].append({
        "name": "speckit.sample.other",
        "file": "commands/other.md",
        "description": "Another command",
    })
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    (generic_extension / "commands/other.md").write_text(
        "---\ndescription: Another command\n---\ncontent\n", encoding="utf-8",
    )
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(
        generic_extension, "1.0.0", link_commands=dev_symlink,
    )
    output = project / ".custom/commands"
    first = output / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    second = output / (
        "speckit-sample-other/SKILL.md" if skills else "speckit.sample.other.md"
    )
    original = first.read_bytes()
    if dev_symlink and not first.is_symlink():
        pytest.skip("dev-mode symlinks are unavailable")
    metadata = manager.registry.get("sample")
    if not first_present:
        first.unlink()
        if skills:
            first.parent.rmdir()
    second.unlink()
    if skills:
        second.parent.rmdir()
    source = manager.extensions_dir / "sample/commands/run.md"
    source.write_text(source.read_text(encoding="utf-8") + "\nupdated source\n", encoding="utf-8")
    original_write = Path.write_text

    def fail_second_write(path, *args, **kwargs):
        if path == second:
            if partial_second:
                original_write(path, "partial generated output", encoding="utf-8")
            raise OSError("simulated refresh write error")
        return original_write(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_second_write)
    manager.register_enabled_extensions_for_agent("generic", force=skills)
    monkeypatch.undo()

    assert first.exists() is first_present
    if first_present:
        assert first.read_bytes() == original
        assert first.is_symlink() is dev_symlink
    assert not second.exists()
    assert manager.registry.get("sample") == metadata
    unrelated = output / "user-owned.md"
    unrelated.write_text("user content", encoding="utf-8")

    manager.register_enabled_extensions_for_agent("generic", force=skills)
    assert "updated source" in first.read_text(encoding="utf-8")
    assert second.is_file()
    assert manager.remove("sample")
    assert not first.exists() and not second.exists()
    assert unrelated.read_text(encoding="utf-8") == "user content"


@pytest.mark.parametrize("save_before_error", [False, True])
def test_generic_refresh_registry_write_error_restores_previous_state(
    tmp_path, generic_extension, save_before_error, monkeypatch,
):
    project = generic_project(tmp_path)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    output = project / ".custom/commands/speckit.sample.run.md"
    original = output.read_bytes()
    metadata = manager.registry.get("sample")
    source = manager.extensions_dir / "sample/commands/run.md"
    source.write_text(source.read_text(encoding="utf-8") + "\nupdated source\n", encoding="utf-8")
    original_save = manager.registry._save
    called = False

    def fail_once():
        nonlocal called
        called = True
        monkeypatch.setattr(manager.registry, "_save", original_save)
        if save_before_error:
            original_save()
        raise OSError("simulated refresh registry write error")

    monkeypatch.setattr(manager.registry, "_save", fail_once)
    manager.register_enabled_extensions_for_agent("generic")
    monkeypatch.undo()

    assert called
    assert output.read_bytes() == original
    assert manager.registry.get("sample") == metadata
    assert ExtensionManager(project).registry.get("sample") == metadata
    manager.register_enabled_extensions_for_agent("generic")
    assert "updated source" in output.read_text(encoding="utf-8")
    assert manager.remove("sample")


def test_generic_flat_refresh_ignores_unowned_skill_directory(
    tmp_path, generic_extension,
):
    project = generic_project(tmp_path)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    output = project / ".custom/commands"
    command = output / "speckit.sample.run.md"
    user_skill = project / "user-skill"
    user_skill.mkdir()
    (user_skill / "SKILL.md").write_text("user content", encoding="utf-8")
    skill_link = output / "speckit-sample-run"
    try:
        skill_link.symlink_to(user_skill, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")

    source = manager.extensions_dir / "sample/commands/run.md"
    source.write_text(source.read_text(encoding="utf-8") + "\nupdated source\n", encoding="utf-8")
    manager.register_enabled_extensions_for_agent("generic")

    assert "updated source" in command.read_text(encoding="utf-8")
    assert skill_link.is_symlink()
    assert (user_skill / "SKILL.md").read_text(encoding="utf-8") == "user content"
    assert manager.remove("sample")
    assert skill_link.is_symlink()


@pytest.mark.parametrize("skills", [False, True])
def test_generic_refresh_ignores_unrelated_other_layout_file(
    tmp_path, generic_extension, skills, monkeypatch,
):
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    output = project / ".custom/commands"
    current = output / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    other = output / (
        "speckit.sample.run.md" if skills else "speckit-sample-run/SKILL.md"
    )
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text("user content", encoding="utf-8")
    source = manager.extensions_dir / "sample/commands/run.md"
    source.write_text(source.read_text(encoding="utf-8") + "\nupdated source\n", encoding="utf-8")
    original_read = Path.read_bytes

    def reject_other_layout_read(path, *args, **kwargs):
        if path == other:
            raise OSError("unrelated file must not be read")
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", reject_other_layout_read)
    manager.register_enabled_extensions_for_agent("generic", force=skills)
    monkeypatch.undo()

    assert "updated source" in current.read_text(encoding="utf-8")
    assert other.read_text(encoding="utf-8") == "user content"
    assert manager.remove("sample")
    assert other.read_text(encoding="utf-8") == "user content"


@pytest.mark.parametrize("skills_before", [False, True])
def test_generic_layout_change_registry_error_restores_previous_artifacts(
    tmp_path, generic_extension, skills_before, monkeypatch,
):
    project = generic_project(tmp_path, skills=skills_before)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    output = project / ".custom/commands"
    skill = output / "speckit-sample-run/SKILL.md"
    command = output / "speckit.sample.run.md"
    old_path, new_path = (skill, command) if skills_before else (command, skill)
    original = old_path.read_bytes()
    metadata = manager.registry.get("sample")
    save_init_options(
        project, {"ai": "generic", "ai_skills": not skills_before, "script": "sh"},
    )
    original_save = manager.registry._save

    def fail_once():
        monkeypatch.setattr(manager.registry, "_save", original_save)
        raise OSError("simulated layout registry write error")

    monkeypatch.setattr(manager.registry, "_save", fail_once)
    manager.register_enabled_extensions_for_agent("generic")
    monkeypatch.undo()

    assert old_path.read_bytes() == original
    assert not new_path.exists()
    assert manager.registry.get("sample") == metadata
    assert ExtensionManager(project).registry.get("sample") == metadata
    manager.register_enabled_extensions_for_agent("generic")
    assert new_path.is_file()
    assert not old_path.exists()
    assert manager.remove("sample")


@pytest.mark.parametrize(
    ("skills", "register_commands"),
    [(False, True), (True, True), (True, False)],
)
@pytest.mark.parametrize("ignored_source", [False, True])
def test_generic_partial_registration_rolls_back_all_artifacts(
    tmp_path, generic_extension, skills, register_commands, ignored_source,
):
    manifest_path = generic_extension / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["provides"]["commands"].append({
        "name": "speckit.sample.missing",
        "file": "commands/missing.md",
        "description": "Missing source",
    })
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    if ignored_source:
        (generic_extension / "commands/missing.md").write_text(
            "---\ndescription: Missing source\n---\ncontent\n", encoding="utf-8",
        )
        (generic_extension / ".extensionignore").write_text(
            "commands/missing.md\n", encoding="utf-8",
        )
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)

    with pytest.raises(ExtensionError, match="missing"):
        manager.install_from_directory(
            generic_extension, "1.0.0", register_commands=register_commands,
        )

    output = project / ".custom/commands"
    assert not (output / ("speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md")).exists()
    assert not (manager.extensions_dir / "sample").exists()
    assert not manager.registry.is_installed("sample")
    (generic_extension / "commands/missing.md").write_text(
        "---\ndescription: Resolved source\n---\ncontent\n", encoding="utf-8",
    )
    (generic_extension / ".extensionignore").unlink(missing_ok=True)
    manager.install_from_directory(
        generic_extension, "1.0.0", register_commands=register_commands,
    )
    assert manager.registry.is_installed("sample")
    assert manager.remove("sample")


@pytest.mark.parametrize("skills", [False, True])
def test_generic_registration_write_error_rolls_back_partial_install(
    tmp_path, generic_extension, skills, monkeypatch,
):
    manifest_path = generic_extension / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["provides"]["commands"].append({
        "name": "speckit.sample.other",
        "file": "commands/other.md",
        "description": "Another command",
    })
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    (generic_extension / "commands/other.md").write_text(
        "---\ndescription: Another command\n---\ncontent\n", encoding="utf-8",
    )
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    output_dir = project / ".custom/commands"
    first = output_dir / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    second = output_dir / (
        "speckit-sample-other/SKILL.md" if skills else "speckit.sample.other.md"
    )
    original_write = Path.write_text

    def fail_second_write(path, *args, **kwargs):
        if path == second:
            raise OSError("simulated artifact write error")
        return original_write(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_second_write)
    with pytest.raises(OSError, match="simulated artifact write error"):
        manager.install_from_directory(generic_extension, "1.0.0")
    monkeypatch.undo()

    assert not first.exists()
    assert not second.exists()
    assert not (manager.extensions_dir / "sample").exists()
    assert not manager.registry.is_installed("sample")
    manager.install_from_directory(generic_extension, "1.0.0")
    assert first.is_file() and second.is_file()
    assert manager.remove("sample")


@pytest.mark.parametrize("skills", [False, True])
@pytest.mark.parametrize("failure", [
    "hooks-before", "hooks-after", "hooks-yaml", "registry-before", "registry-after",
])
def test_generic_install_commit_error_rolls_back(
    tmp_path, generic_extension, skills, failure, monkeypatch,
):
    manifest_path = generic_extension / "extension.yml"
    manifest_data = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest_data["hooks"] = {
        "after_tasks": {"command": "speckit.sample.run", "optional": True}
    }
    manifest_path.write_text(yaml.safe_dump(manifest_data), encoding="utf-8")
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    artifact = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    error_type = yaml.YAMLError if failure == "hooks-yaml" else OSError
    if failure.startswith("hooks"):
        original_register = HookExecutor.register_hooks

        def fail_register_hooks(executor, manifest):
            if failure == "hooks-after":
                original_register(executor, manifest)
            raise error_type("simulated hook write failure")

        monkeypatch.setattr(HookExecutor, "register_hooks", fail_register_hooks)
    else:
        original_save = manager.registry._save

        def fail_registry_save():
            monkeypatch.setattr(manager.registry, "_save", original_save)
            if failure == "registry-after":
                original_save()
            raise OSError("simulated registry write failure")

        monkeypatch.setattr(manager.registry, "_save", fail_registry_save)

    with pytest.raises(error_type, match="simulated .* write failure"):
        manager.install_from_directory(generic_extension, "1.0.0")
    monkeypatch.undo()

    assert not artifact.exists()
    assert not (manager.extensions_dir / "sample").exists()
    assert not manager.registry.is_installed("sample")
    assert not ExtensionManager(project).registry.is_installed("sample")
    config = HookExecutor(project).get_project_config()
    assert "sample" not in config["installed"]
    assert not config["hooks"]
    manager.install_from_directory(generic_extension, "1.0.0")
    assert artifact.is_file()
    assert manager.remove("sample")


@pytest.mark.parametrize("previous_install", ["kept-config", "forced"])
def test_generic_commit_error_preserves_user_config(
    tmp_path, generic_extension, previous_install, monkeypatch,
):
    (generic_extension / "sample-config.yml").write_text(
        "default: true\n", encoding="utf-8",
    )
    project = generic_project(tmp_path)
    manager = ExtensionManager(project)
    manager.install_from_directory(
        generic_extension, "1.0.0",
        register_commands=previous_install != "kept-config",
    )
    if previous_install == "kept-config":
        assert manager.remove("sample", keep_config=True)
    config = manager.extensions_dir / "sample/sample-config.yml"
    config.write_text("user: preserved\n", encoding="utf-8")

    def fail_register_hooks(executor, manifest):
        raise OSError("simulated hook write failure")

    monkeypatch.setattr(HookExecutor, "register_hooks", fail_register_hooks)
    with pytest.raises(OSError, match="simulated hook write failure"):
        manager.install_from_directory(
            generic_extension, "1.0.0", force=previous_install == "forced",
        )
    monkeypatch.undo()

    assert config.read_text(encoding="utf-8") == "user: preserved\n"
    assert (config.parent / ".keep-config").is_file()
    assert not (config.parent / "extension.yml").exists()
    assert not (project / ".custom/commands/speckit.sample.run.md").exists()
    assert not manager.registry.is_installed("sample")
    manager.install_from_directory(generic_extension, "1.0.0")
    assert config.read_text(encoding="utf-8") == "user: preserved\n"
    assert manager.remove("sample")


@pytest.mark.parametrize("edited", [False, True])
def test_generic_skills_to_commands_preserves_edited_skill(
    tmp_path, generic_extension, edited,
):
    project = generic_project(tmp_path, skills=True)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    output_dir = project / ".custom/commands"
    skill = output_dir / "speckit-sample-run/SKILL.md"
    original = skill.read_text(encoding="utf-8")
    if edited:
        skill.write_text(original + "\nuser edit\n", encoding="utf-8")

    save_init_options(project, {"ai": "generic", "ai_skills": False, "script": "sh"})
    manager.register_enabled_extensions_for_agent("generic")

    assert (output_dir / "speckit.sample.run.md").is_file()
    assert skill.exists() is edited
    if edited:
        assert skill.read_text(encoding="utf-8") == original + "\nuser edit\n"
    assert manager.remove("sample")
    assert not (output_dir / "speckit.sample.run.md").exists()
    assert skill.exists() is edited


def test_generic_failed_registration_preserves_reinstall_config(
    tmp_path, generic_extension,
):
    (generic_extension / "sample-config.yml").write_text(
        "default: true\n", encoding="utf-8",
    )
    project = generic_project(tmp_path)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0", register_commands=False)
    assert manager.remove("sample", keep_config=True)
    config = manager.extensions_dir / "sample/sample-config.yml"
    config.write_text("user: preserved\n", encoding="utf-8")

    manifest_path = generic_extension / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["provides"]["commands"].append({
        "name": "speckit.sample.other",
        "file": "commands/other.md",
        "description": "Another command",
    })
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    (generic_extension / "commands/other.md").write_text(
        "---\ndescription: Another command\n---\ncontent\n", encoding="utf-8",
    )
    (generic_extension / ".extensionignore").write_text(
        "commands/other.md\n", encoding="utf-8",
    )
    with pytest.raises(
        ExtensionError, match="ignored source|missing invocation artifacts"
    ):
        manager.install_from_directory(generic_extension, "1.0.0")

    assert config.read_text(encoding="utf-8") == "user: preserved\n"
    assert (config.parent / ".keep-config").exists()
    assert not (config.parent / "extension.yml").exists()
    assert not (project / ".custom/commands/speckit.sample.run.md").exists()
    (generic_extension / ".extensionignore").unlink()
    manager.install_from_directory(generic_extension, "1.0.0")
    assert config.read_text(encoding="utf-8") == "user: preserved\n"
    assert manager.remove("sample")


def test_skills_only_reinstall_preflights_ignored_command_symlink(tmp_path, generic_extension):
    project = generic_project(tmp_path, skills=True)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0", register_commands=False)
    skill = project / ".custom/commands/speckit-sample-run/SKILL.md"
    original = skill.read_bytes()
    command = generic_extension / "commands/run.md"
    target = command.with_name("target.md")
    command.rename(target)
    try:
        command.symlink_to(target.name)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")
    (generic_extension / ".extensionignore").write_text("commands/run.md\n", encoding="utf-8")

    with pytest.raises(ExtensionError, match="ignored source"):
        manager.install_from_directory(
            generic_extension, "1.0.0", register_commands=False, force=True
        )

    assert manager.registry.is_installed("sample")
    assert skill.read_bytes() == original


def test_skills_only_install_rolls_back_after_hook_failure(tmp_path, generic_extension, monkeypatch):
    project = generic_project(tmp_path, skills=True)
    manager = ExtensionManager(project)
    skill = project / ".custom/commands/speckit-sample-run/SKILL.md"

    def fail_hook(*args, **kwargs):
        assert skill.is_file()
        raise OSError("simulated hook failure")

    monkeypatch.setattr(HookExecutor, "register_hooks", fail_hook)
    with pytest.raises(OSError, match="simulated hook failure"):
        manager.install_from_directory(generic_extension, "1.0.0", register_commands=False)

    assert not skill.exists()
    assert not (manager.extensions_dir / "sample").exists()
    assert not manager.registry.is_installed("sample")


def test_generic_extension_skills_accepts_project_alias(tmp_path, generic_extension):
    project = generic_project(tmp_path, skills=True)
    alias = tmp_path / "project-alias"
    try:
        alias.symlink_to(project, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")

    manager = ExtensionManager(alias)
    manager.install_from_directory(generic_extension, "1.0.0")
    skill = alias / ".custom/commands/speckit-sample-run/SKILL.md"
    assert skill.is_file()
    assert manager.remove("sample")
    assert not skill.exists()


@pytest.mark.parametrize("skills", [False, True])
def test_generic_extension_does_not_overwrite_existing_command_or_skill(
    tmp_path, generic_extension, skills,
):
    project = generic_project(tmp_path, skills=skills)
    output = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("<!-- Extension: sample -->\nmy own command", encoding="utf-8")
    with pytest.raises(ExtensionError, match="cannot be replaced safely"):
        ExtensionManager(project).install_from_directory(generic_extension, "1.0.0")
    assert output.read_text(encoding="utf-8") == "<!-- Extension: sample -->\nmy own command"
    manager = ExtensionManager(project)
    assert not manager.registry.is_installed("sample")
    assert not (manager.extensions_dir / "sample").exists()
    output.unlink()
    if skills:
        output.parent.rmdir()
    manager.install_from_directory(generic_extension, "1.0.0")
    assert manager.registry.is_installed("sample")
    assert manager.remove("sample")


@pytest.mark.parametrize("skills", [False, True])
@pytest.mark.parametrize("dev_symlink", [False, True])
def test_generic_extension_force_reinstall_only_replaces_owned_artifacts(
    tmp_path, generic_extension, skills, dev_symlink,
):
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0", link_commands=dev_symlink)
    artifact = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    if dev_symlink and not artifact.is_symlink():
        pytest.skip("dev-mode symlinks are unavailable")
    manager.install_from_directory(
        generic_extension, "1.0.0", force=True, link_commands=dev_symlink,
    )
    assert artifact.is_file()
    assert artifact.is_symlink() is dev_symlink
    if dev_symlink:
        assert artifact.resolve().is_relative_to((manager.extensions_dir / "sample").resolve())
    assert manager.remove("sample")
    assert not artifact.exists()


@pytest.mark.parametrize("skills", [False, True])
def test_generic_extension_force_reinstall_preserves_edited_artifacts(
    tmp_path, generic_extension, skills,
):
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    artifact = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    artifact.write_text("edited output", encoding="utf-8")
    with pytest.raises(ExtensionError, match="cannot be replaced safely"):
        manager.install_from_directory(generic_extension, "1.0.0", force=True)
    assert artifact.read_text(encoding="utf-8") == "edited output"
    assert manager.registry.is_installed("sample")
    assert (manager.extensions_dir / "sample/extension.yml").is_file()


@pytest.mark.parametrize("skills", [False, True])
@pytest.mark.parametrize("fail_install", [False, True])
@pytest.mark.parametrize("disabled", [False, True])
def test_generic_extension_update_uses_project_registrar(
    tmp_path, generic_extension, skills, fail_install, disabled,
):
    from typer.testing import CliRunner
    from specify_cli import app

    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    artifact = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    original = artifact.read_bytes()
    if disabled:
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = CliRunner().invoke(app, ["extension", "disable", "sample"])
            assert result.exit_code == 0, result.output
        finally:
            os.chdir(old_cwd)
        assert not artifact.exists()
    updated_source = tmp_path / "updated-source"
    shutil.copytree(generic_extension, updated_source)
    manifest_path = updated_source / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["extension"]["version"] = "2.0.0"
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    command_file = updated_source / "commands/run.md"
    command_file.write_text(
        command_file.read_text(encoding="utf-8") + "\nupdated command\n",
        encoding="utf-8",
    )
    archive = tmp_path / "sample-update.zip"
    with zipfile.ZipFile(archive, "w") as zip_file:
        for file in updated_source.rglob("*"):
            if file.is_file():
                zip_file.write(file, file.relative_to(updated_source))

    def install_update(
        self, _zip_path, speckit_version, *, catalog_name=None, register_commands=True
    ):
        if fail_install:
            raise RuntimeError("simulated update failure")
        return self.install_from_directory(
            updated_source,
            speckit_version,
            catalog_name=catalog_name,
            register_commands=register_commands,
        )

    with (
        patch.object(Path, "cwd", return_value=project),
        patch.object(ExtensionCatalog, "get_extension_info", return_value={
            "id": "sample",
            "name": "Sample",
            "version": "2.0.0",
            "_install_allowed": True,
        }),
        patch.object(ExtensionCatalog, "download_extension", return_value=archive),
        patch.object(ExtensionManager, "install_from_zip", install_update),
    ):
        result = CliRunner().invoke(
            app, ["extension", "update", "sample"], input="y\n",
        )

    manager = ExtensionManager(project)
    if fail_install:
        assert result.exit_code == 1
        assert "simulated update failure" in result.output
        assert manager.registry.get("sample")["version"] == "1.0.0"
        if disabled:
            assert not artifact.exists()
        else:
            assert artifact.read_bytes() == original
    else:
        assert result.exit_code == 0, result.output
        assert manager.registry.get("sample")["version"] == "2.0.0"
        if disabled:
            assert not artifact.exists()
            old_cwd = os.getcwd()
            try:
                os.chdir(project)
                enabled = CliRunner().invoke(app, ["extension", "enable", "sample"])
                assert enabled.exit_code == 0, enabled.output
            finally:
                os.chdir(old_cwd)
            assert "updated command" in artifact.read_text(encoding="utf-8")
        else:
            assert artifact.read_bytes() != original
            assert "updated command" in artifact.read_text(encoding="utf-8")
    assert ExtensionManager(project).registry.get("sample")["enabled"] is (
        not (disabled and fail_install)
    )
    manager = ExtensionManager(project)
    assert manager.remove("sample")
    assert not artifact.exists()


def test_generic_update_rollback_preserves_cross_extension_skill_link(
    tmp_path, generic_extension, monkeypatch,
):
    from typer.testing import CliRunner
    from specify_cli import app

    project = generic_project(tmp_path, skills=True)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0", link_commands=True)
    artifact = project / ".custom/commands/speckit-sample-run/SKILL.md"
    if not artifact.is_symlink():
        pytest.skip("dev-mode symlinks are unavailable")
    other_file = manager.extensions_dir / "other/file.md"
    other_file.parent.mkdir()
    original = artifact.read_bytes()
    other_file.write_bytes(original)
    artifact.unlink()
    artifact.symlink_to(os.path.relpath(other_file, artifact.parent))
    metadata = manager.registry.get("sample")

    updated_source = tmp_path / "updated-source"
    shutil.copytree(generic_extension, updated_source)
    manifest_path = updated_source / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["extension"]["version"] = "2.0.0"
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    archive = tmp_path / "sample-update.zip"
    with zipfile.ZipFile(archive, "w") as zip_file:
        for file in updated_source.rglob("*"):
            if file.is_file():
                zip_file.write(file, file.relative_to(updated_source))

    original_unlink = Path.unlink
    removed_user_link = []

    def track_unlink(path, *args, **kwargs):
        if path == artifact:
            removed_user_link.append(path)
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", track_unlink)
    with (
        patch.object(Path, "cwd", return_value=project),
        patch.object(ExtensionCatalog, "get_extension_info", return_value={
            "id": "sample",
            "name": "Sample",
            "version": "2.0.0",
            "_install_allowed": True,
        }),
        patch.object(ExtensionCatalog, "download_extension", return_value=archive),
        patch.object(ExtensionManager, "install_from_zip", side_effect=RuntimeError("update failed")),
    ):
        result = CliRunner().invoke(
            app, ["extension", "update", "sample"], input="y\n",
        )

    assert result.exit_code == 1
    assert "update failed" in result.output
    assert not removed_user_link
    assert artifact.is_symlink()
    assert artifact.resolve() == other_file.resolve()
    assert other_file.read_bytes() == original
    assert ExtensionManager(project).registry.get("sample") == metadata


@pytest.mark.parametrize("skills", [False, True])
@pytest.mark.parametrize("collision", [False, True])
@pytest.mark.parametrize("multiple_prior_dirs", [False, True])
@pytest.mark.parametrize("inactive_generic", [False, True])
def test_generic_update_rollback_restores_previous_output_directory(
    tmp_path, generic_extension, skills, collision, multiple_prior_dirs,
    inactive_generic,
):
    from typer.testing import CliRunner
    from specify_cli import app

    if not skills:
        manifest_path = generic_extension / "extension.yml"
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        manifest["provides"]["commands"][0]["aliases"] = ["speckit.sample.alias"]
        manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    name = "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    old_file = project / ".custom/commands" / name
    original_files = {
        old_file: old_file.read_bytes(),
    }
    if not skills:
        alias = project / ".custom/commands/speckit.sample.alias.md"
        original_files[alias] = alias.read_bytes()
    if multiple_prior_dirs:
        write_integration_json(
            project, version="1.0.0", integration_key="generic",
            settings={"generic": {"parsed_options": {
                "commands_dir": ".middle/commands", "skills": skills,
            }}},
        )
        (project / ".middle/commands").mkdir(parents=True)
        manager.register_enabled_extensions_for_agent("generic", force=skills)
        middle_file = project / ".middle/commands" / name
        original_files[middle_file] = middle_file.read_bytes()
        if not skills:
            middle_alias = project / ".middle/commands/speckit.sample.alias.md"
            original_files[middle_alias] = middle_alias.read_bytes()
    previous = manager.registry.get("sample")
    new_dir = project / ".new/commands"
    new_dir.mkdir(parents=True)
    new_file = new_dir / name
    if collision:
        new_file.parent.mkdir(parents=True, exist_ok=True)
        new_file.write_text("unrelated new output", encoding="utf-8")
    write_integration_json(
        project, version="1.0.0", integration_key="generic",
        settings={"generic": {"parsed_options": {
            "commands_dir": ".new/commands", "skills": skills,
        }}},
    )
    if inactive_generic:
        save_init_options(project, {"ai": "claude", "ai_skills": False, "script": "sh"})

    updated_source = tmp_path / "updated-source"
    shutil.copytree(generic_extension, updated_source)
    manifest_path = updated_source / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["extension"]["version"] = "2.0.0"
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    updated_command = updated_source / "commands/run.md"
    updated_command.write_text(
        updated_command.read_text(encoding="utf-8") + "\nupdated command\n",
        encoding="utf-8",
    )
    archive = tmp_path / "sample-update.zip"
    with zipfile.ZipFile(archive, "w") as zip_file:
        for file in updated_source.rglob("*"):
            if file.is_file():
                zip_file.write(file, file.relative_to(updated_source))

    def install_update(
        self, _zip_path, speckit_version, *, catalog_name=None, register_commands=True
    ):
        if fail_install:
            raise RuntimeError("simulated update failure")
        return self.install_from_directory(
            updated_source,
            speckit_version,
            catalog_name=catalog_name,
            register_commands=register_commands,
        )

    fail_install = True
    with (
        patch.object(Path, "cwd", return_value=project),
        patch.object(ExtensionCatalog, "get_extension_info", return_value={
            "id": "sample", "name": "Sample", "version": "2.0.0",
            "_install_allowed": True,
        }),
        patch.object(ExtensionCatalog, "download_extension", return_value=archive),
        patch.object(ExtensionManager, "install_from_zip", install_update),
    ):
        failed = CliRunner().invoke(
            app, ["extension", "update", "sample"], input="y\n",
        )
        assert failed.exit_code == 1
        assert "simulated update failure" in failed.output
        assert {path: path.read_bytes() for path in original_files} == original_files
        if collision:
            assert new_file.read_text(encoding="utf-8") == "unrelated new output"
        else:
            assert not new_file.exists()
        assert ExtensionManager(project).registry.get("sample") == previous

        if inactive_generic:
            return
        if collision:
            new_file.unlink()
            if skills:
                new_file.parent.rmdir()
        fail_install = False
        with zipfile.ZipFile(archive, "w") as zip_file:
            for file in updated_source.rglob("*"):
                if file.is_file():
                    zip_file.write(file, file.relative_to(updated_source))
        retried = CliRunner().invoke(
            app, ["extension", "update", "sample"], input="y\n",
        )

    assert retried.exit_code == 0, retried.output
    assert all(not path.exists() for path in original_files)
    assert "updated command" in new_file.read_text(encoding="utf-8")
    if not skills:
        assert (new_dir / "speckit.sample.alias.md").is_file()
    assert ExtensionManager(project).registry.get("sample")["version"] == "2.0.0"


@pytest.mark.parametrize("skills", [False, True])
@pytest.mark.parametrize("modified_old", [False, True])
def test_generic_disable_after_move_ignores_unrelated_new_output(
    tmp_path, generic_extension, skills, modified_old,
):
    from typer.testing import CliRunner
    from specify_cli import app

    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    name = "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    old_file = project / ".custom/commands" / name
    if modified_old:
        old_file.write_text("user-edited old output", encoding="utf-8")
    new_file = project / ".new/commands" / name
    new_file.parent.mkdir(parents=True)
    new_file.write_text("unrelated new output", encoding="utf-8")
    write_integration_json(
        project, version="1.0.0", integration_key="generic",
        settings={"generic": {"parsed_options": {
            "commands_dir": ".new/commands", "skills": skills,
        }}},
    )

    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        result = CliRunner().invoke(app, ["extension", "disable", "sample"])
    finally:
        os.chdir(old_cwd)

    assert new_file.read_text(encoding="utf-8") == "unrelated new output"
    state = ExtensionManager(project).registry.get("sample")
    if modified_old:
        assert result.exit_code == 1
        assert old_file.read_text(encoding="utf-8") == "user-edited old output"
        assert state["enabled"] is True
    else:
        assert result.exit_code == 0, result.output
        assert not old_file.exists()
        assert state["enabled"] is False
        assert not state["generic_artifact_hashes"]


@pytest.mark.parametrize("skills", [False, True])
def test_generic_disable_refuses_untracked_current_output(
    tmp_path, generic_extension, skills,
):
    from typer.testing import CliRunner
    from specify_cli import app

    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    artifact = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    original = artifact.read_bytes()
    manager.registry.update("sample", {"generic_artifact_hashes": {}})

    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        result = CliRunner().invoke(app, ["extension", "disable", "sample"])
    finally:
        os.chdir(old_cwd)

    assert result.exit_code == 1
    assert "not owned" in result.output
    assert artifact.read_bytes() == original
    assert ExtensionManager(project).registry.get("sample")["enabled"] is True


@pytest.mark.parametrize("skills", [False, True])
def test_generic_disable_rejects_retargeted_old_symlink_after_move(
    tmp_path, generic_extension, skills,
):
    from typer.testing import CliRunner
    from specify_cli import app

    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    artifact = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    user_file = project / "user-output.md"
    user_file.write_bytes(artifact.read_bytes())
    artifact.unlink()
    try:
        artifact.symlink_to(user_file)
    except OSError:
        pytest.skip("file symlinks are unavailable")
    write_integration_json(
        project, version="1.0.0", integration_key="generic",
        settings={"generic": {"parsed_options": {
            "commands_dir": ".new/commands", "skills": skills,
        }}},
    )

    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        result = CliRunner().invoke(app, ["extension", "disable", "sample"])
    finally:
        os.chdir(old_cwd)

    assert result.exit_code == 1
    assert "not owned" in result.output
    assert artifact.is_symlink()
    assert user_file.read_bytes() == artifact.read_bytes()
    assert ExtensionManager(project).registry.get("sample")["enabled"] is True


@pytest.mark.parametrize("skills", [False, True])
def test_generic_extension_rejects_escaping_directory(
    tmp_path, generic_extension, skills,
):
    project = generic_project(tmp_path, skills=skills)
    write_integration_json(
        project, version="1.0.0", integration_key="generic",
        settings={"generic": {"parsed_options": {"commands_dir": "../outside", "skills": skills}}},
    )
    with pytest.raises(ExtensionError, match="escapes project root"):
        ExtensionManager(project).install_from_directory(generic_extension, "1.0.0")
    assert not (tmp_path / "outside").exists()
    assert not ExtensionManager(project).registry.is_installed("sample")


@pytest.mark.parametrize("skills", [False, True])
def test_generic_dev_extension_removes_links(tmp_path, generic_extension, skills):
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0", link_commands=True)
    artifact = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    assert artifact.is_file()
    assert manager.remove("sample")
    assert not artifact.exists()
    assert not artifact.is_symlink()


@pytest.mark.parametrize("skills", [False, True])
@pytest.mark.parametrize("operation", ["refresh", "force", "remove"])
def test_generic_retargeted_cross_extension_link_is_not_owned(
    tmp_path, generic_extension, skills, operation, capsys,
):
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0", link_commands=True)
    artifact = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    if not artifact.is_symlink():
        pytest.skip("dev-mode symlinks are unavailable")
    other_file = manager.extensions_dir / "other" / "file.md"
    other_file.parent.mkdir()
    original = artifact.read_bytes()
    other_file.write_bytes(original)
    artifact.unlink()
    artifact.symlink_to(os.path.relpath(other_file, artifact.parent))
    metadata = manager.registry.get("sample")

    if operation == "refresh":
        source = manager.extensions_dir / "sample/commands/run.md"
        source.write_text(source.read_text(encoding="utf-8") + "\nnew source\n", encoding="utf-8")
        manager.register_enabled_extensions_for_agent("generic", force=skills)
        warning = capsys.readouterr().out
        assert "Missing" in warning and "invocation artifacts" in warning
        assert manager.registry.get("sample") == metadata
    elif operation == "force":
        with pytest.raises(ExtensionError, match="cannot be replaced safely"):
            manager.install_from_directory(generic_extension, "1.0.0", force=True)
        assert manager.registry.get("sample") == metadata
    else:
        assert manager.remove("sample")

    assert artifact.is_symlink()
    assert artifact.resolve() == other_file.resolve()
    assert other_file.read_bytes() == original


@pytest.mark.parametrize("skills", [False, True])
def test_generic_dev_extension_preserves_edited_link(tmp_path, generic_extension, skills):
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0", link_commands=True)
    artifact = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    if not artifact.is_symlink():
        pytest.skip("symlink creation is unavailable")
    artifact.write_text("user edit", encoding="utf-8")
    assert manager.remove("sample")
    assert not artifact.is_symlink()
    assert artifact.read_text(encoding="utf-8") == "user edit"


@pytest.mark.parametrize("skills", [False, True])
def test_generic_extension_disable_and_enable(tmp_path, generic_extension, skills):
    from typer.testing import CliRunner
    from specify_cli import app

    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    output = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        runner = CliRunner()
        disabled = runner.invoke(app, ["extension", "disable", "sample"])
        assert disabled.exit_code == 0, disabled.output
        assert not output.exists()
        assert (project / ".specify/extensions/sample/extension.yml").exists()
        enabled = runner.invoke(app, ["extension", "enable", "sample"])
        assert enabled.exit_code == 0, enabled.output
        assert output.is_file()
    finally:
        os.chdir(old_cwd)


@pytest.mark.parametrize("skills", [False, True])
def test_generic_extension_enable_reports_colliding_user_file(
    tmp_path, generic_extension, skills,
):
    from typer.testing import CliRunner
    from specify_cli import app

    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    artifact = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        runner = CliRunner()
        disabled = runner.invoke(app, ["extension", "disable", "sample"])
        assert disabled.exit_code == 0, disabled.output
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text("user-owned", encoding="utf-8")
        enabled = runner.invoke(app, ["extension", "enable", "sample"])
    finally:
        os.chdir(old_cwd)
    assert enabled.exit_code == 1
    assert "Could not register generic invocations" in enabled.output
    assert artifact.read_text(encoding="utf-8") == "user-owned"
    assert ExtensionManager(project).registry.get("sample")["enabled"] is False


@pytest.mark.parametrize("skills", [False, True])
def test_generic_extension_enable_rejects_partial_registration(
    tmp_path, generic_extension, skills,
):
    from typer.testing import CliRunner
    from specify_cli import app

    manifest_path = generic_extension / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["provides"]["commands"].append({
        "name": "speckit.sample.other",
        "file": "commands/other.md",
        "description": "Another command",
    })
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    (generic_extension / "commands/other.md").write_text(
        "---\ndescription: Another command\n---\ncontent\n", encoding="utf-8",
    )
    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    output = project / ".custom/commands"
    collision = output / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    other = output / (
        "speckit-sample-other/SKILL.md" if skills else "speckit.sample.other.md"
    )
    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        runner = CliRunner()
        assert runner.invoke(app, ["extension", "disable", "sample"]).exit_code == 0
        collision.parent.mkdir(parents=True, exist_ok=True)
        collision.write_text("edited replacement", encoding="utf-8")
        enabled = runner.invoke(app, ["extension", "enable", "sample"])
        assert enabled.exit_code == 1
        assert "Could not register generic invocations" in enabled.output
        assert collision.read_text(encoding="utf-8") == "edited replacement"
        assert not other.exists()
        assert ExtensionManager(project).registry.get("sample")["enabled"] is False
        collision.unlink()
        if skills:
            collision.parent.rmdir()
        enabled = runner.invoke(app, ["extension", "enable", "sample"])
        assert enabled.exit_code == 0, enabled.output
    finally:
        os.chdir(old_cwd)
    assert collision.is_file() and other.is_file()


@pytest.mark.parametrize("invalid_settings", ["missing", "malformed", "schema_too_new"])
def test_generic_extension_enable_failure_restores_disabled_state(
    tmp_path, generic_extension, invalid_settings,
):
    from typer.testing import CliRunner
    from specify_cli import app

    project = generic_project(tmp_path)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    output = project / ".custom/commands/speckit.sample.run.md"
    state_file = project / ".specify/integration.json"
    original_state = state_file.read_bytes()
    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        runner = CliRunner()
        assert runner.invoke(app, ["extension", "disable", "sample"]).exit_code == 0
        if invalid_settings == "missing":
            state_file.unlink()
        elif invalid_settings == "schema_too_new":
            state = json.loads(original_state)
            state["integration_state_schema"] = INTEGRATION_STATE_SCHEMA + 1
            state_file.write_text(json.dumps(state), encoding="utf-8")
        else:
            state_file.write_text("{", encoding="utf-8")
        result = runner.invoke(app, ["extension", "enable", "sample"])
        assert result.exit_code == 1
        assert "Could not register generic invocations" in result.output
        if invalid_settings == "schema_too_new":
            assert "upgrade Spec Kit" in result.output
        assert not output.exists()
        assert ExtensionManager(project).registry.get("sample")["enabled"] is False
        state_file.write_bytes(original_state)
        assert runner.invoke(app, ["extension", "enable", "sample"]).exit_code == 0
        assert output.is_file()
    finally:
        os.chdir(old_cwd)


@pytest.mark.parametrize("invalid_settings", ["missing", "malformed", "schema_too_new"])
def test_generic_commandless_extension_disables_without_output_settings(
    tmp_path, generic_extension, invalid_settings,
):
    from typer.testing import CliRunner
    from specify_cli import app

    manifest_path = generic_extension / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["provides"]["commands"] = []
    manifest["hooks"] = {"after_tasks": {"command": "echo sample"}}
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    project = generic_project(tmp_path)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    installed_hooks = HookExecutor(project).get_project_config()["hooks"]["after_tasks"]
    assert any(
        hook["extension"] == "sample" and hook["enabled"] is True
        for hook in installed_hooks
    )
    state_file = project / ".specify/integration.json"
    if invalid_settings == "missing":
        state_file.unlink()
    elif invalid_settings == "schema_too_new":
        state = json.loads(state_file.read_text(encoding="utf-8"))
        state["integration_state_schema"] = INTEGRATION_STATE_SCHEMA + 1
        state_file.write_text(json.dumps(state), encoding="utf-8")
    else:
        state_file.write_text("{", encoding="utf-8")

    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        result = CliRunner().invoke(app, ["extension", "disable", "sample"])
    finally:
        os.chdir(old_cwd)

    assert result.exit_code == 0, result.output
    updated = ExtensionManager(project).registry.get("sample")
    assert updated["enabled"] is False
    assert not updated["generic_artifact_hashes"]
    hooks = HookExecutor(project).get_project_config()["hooks"]["after_tasks"]
    assert any(hook["extension"] == "sample" and hook["enabled"] is False for hook in hooks)


@pytest.mark.parametrize("skills", [False, True])
@pytest.mark.parametrize("invalid_settings", ["missing", "malformed", "schema_too_new"])
def test_generic_commandless_install_and_enable_ignore_output_settings(
    tmp_path, generic_extension, invalid_settings, skills,
):
    from typer.testing import CliRunner
    from specify_cli import app

    manifest_path = generic_extension / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["provides"]["commands"] = []
    manifest["hooks"] = {"after_tasks": {"command": "echo sample"}}
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    project = generic_project(tmp_path, skills=skills)
    state_file = project / ".specify/integration.json"
    if invalid_settings == "missing":
        state_file.unlink()
    elif invalid_settings == "malformed":
        state_file.write_text("{", encoding="utf-8")
    else:
        state = json.loads(state_file.read_text(encoding="utf-8"))
        state["integration_state_schema"] = INTEGRATION_STATE_SCHEMA + 1
        state_file.write_text(json.dumps(state), encoding="utf-8")

    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    assert manager.registry.get("sample")["enabled"] is True
    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        runner = CliRunner()
        disabled = runner.invoke(app, ["extension", "disable", "sample"])
        assert disabled.exit_code == 0, disabled.output
        enabled = runner.invoke(app, ["extension", "enable", "sample"])
    finally:
        os.chdir(old_cwd)

    assert enabled.exit_code == 0, enabled.output
    assert ExtensionManager(project).registry.get("sample")["enabled"] is True
    hooks = HookExecutor(project).get_project_config()["hooks"]["after_tasks"]
    assert any(hook["extension"] == "sample" and hook["enabled"] is True for hook in hooks)


@pytest.mark.parametrize("skills", [False, True])
@pytest.mark.parametrize("after_write", [False, True])
@pytest.mark.parametrize("moved", [False, True])
def test_generic_disable_registry_failure_restores_artifacts_and_metadata(
    tmp_path, generic_extension, monkeypatch, skills, after_write, moved,
):
    from typer.testing import CliRunner
    from specify_cli import app

    project = generic_project(tmp_path, skills=skills)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    artifact = project / ".custom/commands" / (
        "speckit-sample-run/SKILL.md" if skills else "speckit.sample.run.md"
    )
    original_content = artifact.read_bytes()
    original_metadata = manager.registry.get("sample")
    if moved:
        write_integration_json(
            project, version="1.0.0", integration_key="generic",
            settings={"generic": {"parsed_options": {
                "commands_dir": ".new/commands", "skills": skills,
            }}},
        )
    original_save = manager.registry.__class__._save
    failed = False

    def fail_disable_save(registry):
        nonlocal failed
        entry = registry.data["extensions"]["sample"]
        if entry.get("enabled") is False and not failed:
            failed = True
            if after_write:
                original_save(registry)
            raise OSError("simulated disable registry failure")
        return original_save(registry)

    monkeypatch.setattr(manager.registry.__class__, "_save", fail_disable_save)
    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        runner = CliRunner()
        disabled = runner.invoke(app, ["extension", "disable", "sample"])
    finally:
        os.chdir(old_cwd)
        monkeypatch.undo()

    assert disabled.exit_code != 0
    assert "simulated disable registry failure" in disabled.output
    assert artifact.read_bytes() == original_content
    assert ExtensionManager(project).registry.get("sample") == original_metadata
    assert manager.registry.get("sample")["enabled"] is True

    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        retried = runner.invoke(app, ["extension", "disable", "sample"])
    finally:
        os.chdir(old_cwd)
    assert retried.exit_code == 0, retried.output
    assert not artifact.exists()
    assert ExtensionManager(project).registry.get("sample")["enabled"] is False


@pytest.mark.parametrize("skills", [False, True])
def test_generic_preset_registration_remains_outside_extension_scope(
    tmp_path, skills,
):
    from specify_cli.presets import PresetManager
    from tests.specify_cli.presets._helpers import install_self_test_preset

    project = generic_project(tmp_path, skills=skills)
    core = project / ".custom/commands" / (
        "speckit-specify/SKILL.md" if skills else "speckit.specify.md"
    )
    original = core.read_bytes()
    manager = PresetManager(project)
    install_self_test_preset(manager)

    assert core.read_bytes() == original
    metadata = manager.registry.get("self-test")
    assert not metadata.get("registered_commands", {}).get("generic")
    assert not metadata.get("registered_skills", {}).get("generic")


class TestGenericIntegration:
    """Tests for GenericIntegration — requires --commands-dir option."""

    # -- Registration -----------------------------------------------------

    def test_registered(self):
        from specify_cli.integrations import INTEGRATION_REGISTRY
        assert "generic" in INTEGRATION_REGISTRY

    def test_is_markdown_integration(self):
        assert isinstance(get_integration("generic"), MarkdownIntegration)

    # -- Config -----------------------------------------------------------

    def test_config_folder_is_none(self):
        i = get_integration("generic")
        assert i.config["folder"] is None

    def test_config_requires_cli_false(self):
        i = get_integration("generic")
        assert i.config["requires_cli"] is False

    # -- Options ----------------------------------------------------------

    def test_options_include_commands_dir(self):
        i = get_integration("generic")
        opts = i.options()
        assert len(opts) == 2
        assert opts[0].name == "--commands-dir"
        assert opts[0].required is True
        assert opts[0].is_flag is False

    def test_options_include_skills_flag(self):
        i = get_integration("generic")
        opts = i.options()
        skills_opt = next(o for o in opts if o.name == "--skills")
        assert skills_opt.is_flag is True
        assert skills_opt.required is False
        assert skills_opt.default is False

    # -- Setup / teardown -------------------------------------------------

    def test_setup_requires_commands_dir(self, tmp_path):
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        with pytest.raises(ValueError, match="--commands-dir is required"):
            i.setup(tmp_path, m, parsed_options={})

    def test_setup_requires_nonempty_commands_dir(self, tmp_path):
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        with pytest.raises(ValueError, match="--commands-dir is required"):
            i.setup(tmp_path, m, parsed_options={"commands_dir": ""})

    @pytest.mark.parametrize("blank", ["  ", "\t"])
    def test_resolve_commands_dir_rejects_blank_parsed_value(self, blank):
        """A whitespace-only value must raise too: it resolves to a directory
        literally named " ", scattering command files just like the empty case."""
        from specify_cli.integrations.generic import GenericIntegration

        with pytest.raises(ValueError, match="--commands-dir is required"):
            GenericIntegration._resolve_commands_dir({"commands_dir": blank}, {})

    @pytest.mark.parametrize(
        "raw", ["--commands-dir ' '", "--commands-dir='  '", "--commands-dir '\t'"]
    )
    def test_resolve_commands_dir_rejects_blank_raw_value(self, raw):
        """Same rule on the raw_options branch, so the two cannot drift apart."""
        from specify_cli.integrations.generic import GenericIntegration

        with pytest.raises(ValueError, match="--commands-dir is required"):
            GenericIntegration._resolve_commands_dir({}, {"raw_options": raw})

    @pytest.mark.parametrize("padded", ["  .myagent/cmds  ", "\t.myagent/cmds"])
    def test_resolve_commands_dir_returns_padded_value_verbatim(self, padded):
        """A padded but non-blank value is accepted and returned UNCHANGED: the
        blankness test uses strip(), but rewriting the value would silently
        retarget a directory the user asked for by name."""
        from specify_cli.integrations.generic import GenericIntegration

        assert GenericIntegration._resolve_commands_dir(
            {"commands_dir": padded}, {}
        ) == padded
        # Quoted in raw_options, since shlex.split() would otherwise consume the
        # surrounding whitespace before this code ever sees it.
        assert GenericIntegration._resolve_commands_dir(
            {}, {"raw_options": f"--commands-dir='{padded}'"}
        ) == padded

    @pytest.mark.parametrize("raw", ["--commands-dir=", "--commands-dir ''", '--commands-dir ""'])
    def test_resolve_commands_dir_rejects_empty_raw_value(self, raw):
        """An empty --commands-dir in raw_options must raise the same "required"
        error as the parsed-options path — not return "" (which resolves to the
        project root and writes command files there). Mirrors the parsed branch."""
        from specify_cli.integrations.generic import GenericIntegration

        with pytest.raises(ValueError, match="--commands-dir is required"):
            GenericIntegration._resolve_commands_dir({}, {"raw_options": raw})

    def test_resolve_commands_dir_accepts_nonempty_raw_value(self):
        """A non-empty raw --commands-dir still resolves unchanged."""
        from specify_cli.integrations.generic import GenericIntegration

        assert GenericIntegration._resolve_commands_dir(
            {}, {"raw_options": "--commands-dir .myagent/commands"}
        ) == ".myagent/commands"
        assert GenericIntegration._resolve_commands_dir(
            {}, {"raw_options": "--commands-dir=.myagent/commands"}
        ) == ".myagent/commands"

    def test_setup_writes_to_correct_directory(self, tmp_path):
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        created = i.setup(
            tmp_path, m,
            parsed_options={"commands_dir": ".myagent/commands"},
        )
        expected_dir = tmp_path / ".myagent" / "commands"
        assert expected_dir.exists(), f"Expected directory {expected_dir} was not created"
        cmd_files = [f for f in created if "scripts" not in f.parts]
        assert len(cmd_files) > 0, "No command files were created"
        for f in cmd_files:
            assert f.resolve().parent == expected_dir.resolve(), (
                f"{f} is not under {expected_dir}"
            )

    def test_setup_creates_md_files(self, tmp_path):
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        created = i.setup(
            tmp_path, m,
            parsed_options={"commands_dir": ".custom/cmds"},
        )
        cmd_files = [f for f in created if "scripts" not in f.parts]
        assert len(cmd_files) > 0
        for f in cmd_files:
            assert f.name.startswith("speckit.")
            assert f.name.endswith(".md")

    def test_templates_are_processed(self, tmp_path):
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        created = i.setup(
            tmp_path, m,
            parsed_options={"commands_dir": ".custom/cmds"},
        )
        cmd_files = [f for f in created if "scripts" not in f.parts]
        for f in cmd_files:
            content = f.read_text(encoding="utf-8")
            assert "{SCRIPT}" not in content, f"{f.name} has unprocessed {{SCRIPT}}"
            assert "__AGENT__" not in content, f"{f.name} has unprocessed __AGENT__"
            assert "{ARGS}" not in content, f"{f.name} has unprocessed {{ARGS}}"
            assert "__SPECKIT_COMMAND_" not in content, f"{f.name} has unprocessed __SPECKIT_COMMAND_*__"

    def test_all_files_tracked_in_manifest(self, tmp_path):
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        created = i.setup(
            tmp_path, m,
            parsed_options={"commands_dir": ".custom/cmds"},
        )
        for f in created:
            rel = f.resolve().relative_to(tmp_path.resolve()).as_posix()
            assert rel in m.files, f"{rel} not tracked in manifest"

    def test_install_uninstall_roundtrip(self, tmp_path):
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        created = i.install(
            tmp_path, m,
            parsed_options={"commands_dir": ".custom/cmds"},
        )
        assert len(created) > 0
        m.save()
        for f in created:
            assert f.exists()
        removed, skipped = i.uninstall(tmp_path, m)
        assert len(removed) == len(created)
        assert skipped == []

    def test_modified_file_survives_uninstall(self, tmp_path):
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        created = i.install(
            tmp_path, m,
            parsed_options={"commands_dir": ".custom/cmds"},
        )
        m.save()
        modified = created[0]
        modified.write_text("user modified this", encoding="utf-8")
        removed, skipped = i.uninstall(tmp_path, m)
        assert modified.exists()
        assert modified in skipped

    def test_different_commands_dirs(self, tmp_path):
        """Generic should work with various user-specified paths."""
        for path in [".agent/commands", "tools/ai-cmds", ".custom/prompts"]:
            project = tmp_path / path.replace("/", "-")
            project.mkdir()
            i = get_integration("generic")
            m = IntegrationManifest("generic", project)
            created = i.setup(
                project, m,
                parsed_options={"commands_dir": path},
            )
            expected = project / path
            assert expected.is_dir(), f"Dir {expected} not created for {path}"
            cmd_files = [f for f in created if "scripts" not in f.parts]
            assert len(cmd_files) > 0

    # -- Skills mode --------------------------------------------------------

    def test_setup_writes_skill_md_when_skills_flag_set(self, tmp_path):
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        created = i.setup(
            tmp_path, m,
            parsed_options={"commands_dir": ".myagent/skills", "skills": True},
        )
        skill_files = [f for f in created if "scripts" not in f.parts]
        assert len(skill_files) > 0
        for f in skill_files:
            assert f.name == "SKILL.md"
            assert f.parent.name.startswith("speckit-")
            assert f.parent.parent == tmp_path / ".myagent" / "skills"

    def test_skill_content_has_expected_frontmatter(self, tmp_path):
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        i.setup(
            tmp_path, m,
            parsed_options={"commands_dir": ".myagent/skills", "skills": True},
        )
        plan_skill = tmp_path / ".myagent" / "skills" / "speckit-plan" / "SKILL.md"
        assert plan_skill.exists()
        content = plan_skill.read_text(encoding="utf-8")
        assert content.startswith("---\n")
        assert 'name: "speckit-plan"' in content
        assert "description:" in content
        assert "compatibility:" in content
        assert "{SCRIPT}" not in content
        assert "__AGENT__" not in content
        assert "__SPECKIT_COMMAND_" not in content

    def test_skill_content_has_hook_command_note(self, tmp_path):
        """SKILL.md bodies get the shared dot-to-hyphen hook invocation
        note, matching what SkillsIntegration.setup() produces for other
        skills-format agents (e.g. Claude)."""
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        i.setup(
            tmp_path, m,
            parsed_options={"commands_dir": ".myagent/skills", "skills": True},
        )
        constitution_skill = (
            tmp_path / ".myagent" / "skills" / "speckit-constitution" / "SKILL.md"
        )
        assert constitution_skill.exists()
        content = constitution_skill.read_text(encoding="utf-8")
        assert (
            "replace dots (`.`) with hyphens (`-`)" in content
        ), "generic --skills output is missing the hook-invocation note"
        assert "`speckit.git.commit` → `/speckit-git-commit`" in content

    def test_skills_flag_false_keeps_flat_markdown(self, tmp_path):
        """Without --skills, behavior is unchanged: flat speckit.<name>.md files."""
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        created = i.setup(
            tmp_path, m,
            parsed_options={"commands_dir": ".myagent/commands", "skills": False},
        )
        cmd_files = [f for f in created if "scripts" not in f.parts]
        assert len(cmd_files) > 0
        for f in cmd_files:
            assert f.name.endswith(".md")
            assert f.name.startswith("speckit.")
            assert f.parent == tmp_path / ".myagent" / "commands"

    def test_skill_files_tracked_in_manifest(self, tmp_path):
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        created = i.setup(
            tmp_path, m,
            parsed_options={"commands_dir": ".myagent/skills", "skills": True},
        )
        for f in created:
            rel = f.resolve().relative_to(tmp_path.resolve()).as_posix()
            assert rel in m.files, f"{rel} not tracked in manifest"

    def test_skills_install_uninstall_roundtrip(self, tmp_path):
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        created = i.install(
            tmp_path, m,
            parsed_options={"commands_dir": ".myagent/skills", "skills": True},
        )
        assert len(created) > 0
        m.save()
        for f in created:
            assert f.exists()
        removed, skipped = i.uninstall(tmp_path, m)
        assert len(removed) == len(created)
        assert skipped == []

    # -- Context section ---------------------------------------------------

    def test_setup_does_not_write_context_section(self, tmp_path):
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        i.setup(tmp_path, m, parsed_options={"commands_dir": ".custom/cmds"})
        for path in tmp_path.rglob("*"):
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="ignore")
                assert "<!-- SPECKIT START -->" not in text

    def test_plan_command_has_no_context_placeholder(self, tmp_path):
        """The core plan command must not carry a context-file placeholder —
        agent context files are owned by the opt-in agent-context extension."""
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        i.setup(tmp_path, m, parsed_options={"commands_dir": ".custom/cmds"})
        plan_file = tmp_path / ".custom" / "cmds" / "speckit.plan.md"
        assert plan_file.exists()
        content = plan_file.read_text(encoding="utf-8")
        assert "__CONTEXT_FILE__" not in content

    def test_plan_defines_quickstart_as_validation_guide(self, tmp_path):
        """The generated plan command should keep quickstart.md out of implementation scope."""
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        i.setup(tmp_path, m, parsed_options={"commands_dir": ".custom/cmds"})
        plan_file = tmp_path / ".custom" / "cmds" / "speckit.plan.md"
        assert plan_file.exists()
        content = plan_file.read_text(encoding="utf-8")

        assert "Create quickstart validation guide" in content
        assert "runnable validation scenarios" in content
        assert "Do not include full implementation code" in content
        assert "implementation details belong in `tasks.md` and the implementation phase" in content

    def test_implement_loads_constitution_context(self, tmp_path):
        """The generated implement command should load constitution governance context."""
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        i.setup(tmp_path, m, parsed_options={"commands_dir": ".custom/cmds"})
        implement_file = tmp_path / ".custom" / "cmds" / "speckit.implement.md"
        assert implement_file.exists()
        content = implement_file.read_text(encoding="utf-8")
        assert ".specify/memory/constitution.md" in content

    @pytest.mark.parametrize(
        "command_stem",
        [
            "analyze",
            "clarify",
            "converge",
            "implement",
            "plan",
            "checklist",
            "specify",
            "tasks",
        ],
    )
    def test_command_loads_constitution_context(self, tmp_path, command_stem):
        """Every command except constitution must reference constitution.md."""
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        i.setup(tmp_path, m, parsed_options={"commands_dir": ".custom/cmds"})
        cmd_file = tmp_path / ".custom" / "cmds" / f"speckit.{command_stem}.md"
        assert cmd_file.exists(), f"Command file missing: {cmd_file.name}"
        content = cmd_file.read_text(encoding="utf-8")
        assert "constitution.md" in content, (
            f"speckit.{command_stem}.md must reference constitution.md"
        )

    def test_constitution_command_exists(self, tmp_path):
        """The constitution command itself must exist but is not required to load itself."""
        i = get_integration("generic")
        m = IntegrationManifest("generic", tmp_path)
        i.setup(tmp_path, m, parsed_options={"commands_dir": ".custom/cmds"})
        cmd_file = tmp_path / ".custom" / "cmds" / "speckit.constitution.md"
        assert cmd_file.exists()

    # -- CLI --------------------------------------------------------------

    def test_cli_generic_without_commands_dir_fails(self, tmp_path):
        """--integration generic without --integration-options should fail."""
        from typer.testing import CliRunner
        from specify_cli import app
        runner = CliRunner()
        result = runner.invoke(app, [
            "init", str(tmp_path / "test-generic"), "--integration", "generic",
        ])
        # Generic requires --commands-dir via --integration-options
        assert result.exit_code != 0


    def test_complete_file_inventory_sh(self, tmp_path):
        """Every file produced by specify init --integration generic --integration-options=--commands-dir ... --script sh."""
        from typer.testing import CliRunner
        from specify_cli import app

        project = tmp_path / "inventory-generic-sh"
        project.mkdir()
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = CliRunner().invoke(app, [
                "init", "--here", "--integration", "generic",
                "--integration-options=--commands-dir .myagent/commands",
                "--script", "sh",
            ], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0, f"init failed: {result.output}"
        actual = sorted(
            p.relative_to(project).as_posix()
            for p in project.rglob("*") if p.is_file() and ".git" not in p.parts
        )
        expected = sorted([
            ".myagent/commands/speckit.analyze.md",
            ".myagent/commands/speckit.checklist.md",
            ".myagent/commands/speckit.clarify.md",
            ".myagent/commands/speckit.constitution.md",
            ".myagent/commands/speckit.converge.md",
            ".myagent/commands/speckit.implement.md",
            ".myagent/commands/speckit.plan.md",
            ".myagent/commands/speckit.specify.md",
            ".myagent/commands/speckit.tasks.md",
            ".specify/init-options.json",
            ".specify/integration.json",
            ".specify/integrations/generic.manifest.json",
            ".specify/integrations/speckit.manifest.json",
            ".specify/.gitignore",
            ".specify/memory/.constitution-template.json",
            ".specify/memory/constitution.md",
            ".specify/scripts/bash/check-prerequisites.sh",
            ".specify/scripts/bash/common.sh",
            ".specify/scripts/bash/create-new-feature.sh",
            ".specify/scripts/bash/markdown_sections.py",
            ".specify/scripts/bash/resolve-template.sh",
            ".specify/scripts/bash/setup-plan.sh",
            ".specify/scripts/bash/setup-tasks.sh",
            ".specify/templates/checklist-template.md",
            ".specify/templates/constitution-template.md",
            ".specify/templates/plan-template.md",
            ".specify/templates/spec-template.md",
            ".specify/templates/tasks-template.md",
            ".specify/workflows/speckit/workflow.yml",
            ".specify/workflows/workflow-registry.json",
        ])
        assert actual == expected, (
            f"Missing: {sorted(set(expected) - set(actual))}\n"
            f"Extra: {sorted(set(actual) - set(expected))}"
        )

    # -- Skills-mode alignment (separator, next-steps, add-on registration) --

    def test_effective_invoke_separator_tracks_skills_flag(self, tmp_path):
        """The separator used to render shared templates and next-step
        guidance must match the layout ``setup()`` actually writes."""
        i = get_integration("generic")
        assert i.effective_invoke_separator({"skills": True}, tmp_path) == "-"
        assert i.effective_invoke_separator({"skills": False}, tmp_path) == "."
        assert i.effective_invoke_separator(None, tmp_path) == "."

    def test_shared_template_and_next_steps_use_hyphen_in_skills_mode(self, tmp_path):
        """End-to-end: with --skills, shared templates and the printed next
        steps must reference /speckit-plan (the layout actually generated),
        not the nonexistent flat /speckit.plan."""
        from typer.testing import CliRunner
        from specify_cli import app

        project = tmp_path / "generic-skills-e2e"
        project.mkdir()
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = CliRunner().invoke(app, [
                "init", "--here", "--integration", "generic",
                "--integration-options=--commands-dir .myagent/skills --skills",
                "--script", "sh",
            ], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0, f"init failed: {result.output}"

        plan_template = project / ".specify" / "templates" / "plan-template.md"
        content = plan_template.read_text(encoding="utf-8")
        assert "__SPECKIT_COMMAND_PLAN__" not in content
        assert "/speckit-plan" in content
        assert "/speckit.plan" not in content

        assert "/speckit-plan" in result.output
        assert "/speckit.plan" not in result.output

    def test_shared_template_and_next_steps_use_dot_without_skills_flag(
        self, tmp_path
    ):
        """Regression guard: default flat-mode generic is unchanged — shared
        templates and next steps still reference the flat /speckit.plan."""
        from typer.testing import CliRunner
        from specify_cli import app

        project = tmp_path / "generic-flat-e2e"
        project.mkdir()
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = CliRunner().invoke(app, [
                "init", "--here", "--integration", "generic",
                "--integration-options=--commands-dir .myagent/commands",
                "--script", "sh",
            ], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0, f"init failed: {result.output}"

        plan_template = project / ".specify" / "templates" / "plan-template.md"
        content = plan_template.read_text(encoding="utf-8")
        assert "/speckit.plan" in content
        assert "/speckit-plan" not in content

        assert "/speckit.plan" in result.output
        assert "/speckit-plan" not in result.output

    def test_generic_skills_mode_resolves_configured_dir_not_default(
        self, tmp_path
    ):
        """Skills register under the persisted generic directory, never .agents/skills."""
        from specify_cli import resolve_active_skills_dir
        from specify_cli._init_options import save_init_options

        write_integration_json(
            tmp_path, version="1.0.0", integration_key="generic",
            settings={"generic": {"parsed_options": {
                "commands_dir": ".myagent/skills", "skills": True,
            }}},
        )
        save_init_options(
            tmp_path, {"ai": "generic", "ai_skills": True}
        )
        assert resolve_active_skills_dir(tmp_path) == tmp_path / ".myagent/skills"
        assert not (tmp_path / ".agents" / "skills").exists()

    def test_complete_file_inventory_ps(self, tmp_path):
        """Every file produced by specify init --integration generic --integration-options=--commands-dir ... --script ps."""
        from typer.testing import CliRunner
        from specify_cli import app

        project = tmp_path / "inventory-generic-ps"
        project.mkdir()
        old_cwd = os.getcwd()
        try:
            os.chdir(project)
            result = CliRunner().invoke(app, [
                "init", "--here", "--integration", "generic",
                "--integration-options=--commands-dir .myagent/commands",
                "--script", "ps",
            ], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)
        assert result.exit_code == 0, f"init failed: {result.output}"
        actual = sorted(
            p.relative_to(project).as_posix()
            for p in project.rglob("*") if p.is_file() and ".git" not in p.parts
        )
        expected = sorted([
            ".myagent/commands/speckit.analyze.md",
            ".myagent/commands/speckit.checklist.md",
            ".myagent/commands/speckit.clarify.md",
            ".myagent/commands/speckit.constitution.md",
            ".myagent/commands/speckit.converge.md",
            ".myagent/commands/speckit.implement.md",
            ".myagent/commands/speckit.plan.md",
            ".myagent/commands/speckit.specify.md",
            ".myagent/commands/speckit.tasks.md",
            ".specify/init-options.json",
            ".specify/integration.json",
            ".specify/integrations/generic.manifest.json",
            ".specify/integrations/speckit.manifest.json",
            ".specify/.gitignore",
            ".specify/memory/.constitution-template.json",
            ".specify/memory/constitution.md",
            ".specify/scripts/powershell/check-prerequisites.ps1",
            ".specify/scripts/powershell/common.ps1",
            ".specify/scripts/powershell/create-new-feature.ps1",
            ".specify/scripts/powershell/markdown_sections.py",
            ".specify/scripts/powershell/resolve-template.ps1",
            ".specify/scripts/powershell/setup-plan.ps1",
            ".specify/scripts/powershell/setup-tasks.ps1",
            ".specify/templates/checklist-template.md",
            ".specify/templates/constitution-template.md",
            ".specify/templates/plan-template.md",
            ".specify/templates/spec-template.md",
            ".specify/templates/tasks-template.md",
            ".specify/workflows/speckit/workflow.yml",
            ".specify/workflows/workflow-registry.json",
        ])
        assert actual == expected, (
            f"Missing: {sorted(set(expected) - set(actual))}\n"
            f"Extra: {sorted(set(actual) - set(expected))}"
        )


def test_generic_force_reinstall_with_owned_skill_resources(tmp_path, generic_extension):
    project = generic_project(tmp_path, skills=True, commands_dir=".custom/skills")
    path = generic_extension / "extension.yml"
    data = yaml.safe_load(path.read_text())
    data["provides"]["commands"][0]["resources"] = ["scripts/run.sh"]
    path.write_text(yaml.safe_dump(data))
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    skill = project / ".custom/skills/speckit-sample-run"
    resource = skill / "scripts/run.sh"
    resource.write_text("user edit")
    manager.install_from_directory(generic_extension, "1.0.0", force=True)
    assert resource.read_text() == "echo sample\n"
    assert (skill / "SKILL.md").is_file()
    assert resource.relative_to(project).as_posix() in manager.registry.get("sample")["skill_resource_hashes"]["project"]
    (skill / "unrelated").write_text("keep")
    with pytest.raises(ExtensionError, match="cannot be replaced safely"):
        manager.install_from_directory(generic_extension, "1.0.0", force=True)
    assert (skill / "unrelated").read_text() == "keep"


def test_generic_force_reinstall_rejects_orphaned_resource_dir_and_remove_prunes_it(
    tmp_path, generic_extension,
):
    project = generic_project(tmp_path, skills=True, commands_dir=".custom/skills")
    path = generic_extension / "extension.yml"
    data = yaml.safe_load(path.read_text())
    data["provides"]["commands"][0]["resources"] = ["scripts/run.sh"]
    path.write_text(yaml.safe_dump(data))
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    skill = project / ".custom/skills/speckit-sample-run"
    resource = skill / "scripts/run.sh"
    resource.unlink()
    assert resource.parent.is_dir()

    with pytest.raises(ExtensionError, match="cannot be replaced safely"):
        manager.install_from_directory(generic_extension, "1.0.0", force=True)
    assert manager.registry.is_installed("sample")
    assert (skill / "SKILL.md").is_file()
    assert (manager.extensions_dir / "sample/extension.yml").is_file()

    assert manager.remove("sample")
    assert not skill.exists()
    manager.install_from_directory(generic_extension, "1.0.0")
    assert resource.is_file()


def test_generic_force_reinstall_rejects_unowned_file_at_newly_declared_resource_path(
    tmp_path, generic_extension,
):
    project = generic_project(tmp_path, skills=True, commands_dir=".custom/skills")
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    skill = project / ".custom/skills/speckit-sample-run"
    unowned = skill / "scripts/run.sh"
    unowned.parent.mkdir(parents=True)
    unowned.write_text("user file", encoding="utf-8")

    path = generic_extension / "extension.yml"
    data = yaml.safe_load(path.read_text())
    data["provides"]["commands"][0]["resources"] = ["scripts/run.sh"]
    path.write_text(yaml.safe_dump(data))

    with pytest.raises(ExtensionError, match="cannot be replaced safely"):
        manager.install_from_directory(generic_extension, "1.0.0", force=True)
    assert unowned.read_text(encoding="utf-8") == "user file"
    assert (skill / "SKILL.md").is_file()
    assert manager.registry.is_installed("sample")


def test_generic_extension_add_force_overwrites_skill_resource(tmp_path, generic_extension, monkeypatch):
    from typer.testing import CliRunner
    from specify_cli import app

    project = generic_project(tmp_path, skills=True, commands_dir=".custom/skills")
    path = generic_extension / "extension.yml"
    data = yaml.safe_load(path.read_text())
    data["provides"]["commands"][0]["resources"] = ["scripts/run.sh"]
    path.write_text(yaml.safe_dump(data))
    monkeypatch.chdir(project)
    runner = CliRunner()
    result = runner.invoke(app, ["extension", "add", "--dev", str(generic_extension)])
    assert result.exit_code == 0, result.output
    resource = project / ".custom/skills/speckit-sample-run/scripts/run.sh"
    resource.write_text("edited")
    result = runner.invoke(app, ["extension", "add", "--dev", str(generic_extension), "--force"])
    assert result.exit_code == 0, result.output
    assert resource.read_text() == "echo sample\n"


def test_generic_remove_recorded_resource_preserves_user_file(tmp_path, generic_extension):
    project = generic_project(tmp_path, skills=True, commands_dir=".custom/skills")
    manifest_path = generic_extension / "extension.yml"
    data = yaml.safe_load(manifest_path.read_text())
    data["provides"]["commands"][0]["resources"] = ["scripts/run.sh"]
    manifest_path.write_text(yaml.safe_dump(data))
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    skill = project / ".custom/skills/speckit-sample-run"
    resource = skill / "scripts/run.sh"
    resource.write_text("modified")
    (skill / "user.txt").write_text("keep")
    manager.remove("sample")
    assert not resource.exists()
    assert not (skill / "SKILL.md").exists()
    assert (skill / "user.txt").read_text() == "keep"


def test_generic_extension_remove_recorded_resource_after_directory_move(tmp_path, generic_extension):
    project = generic_project(tmp_path, skills=True, commands_dir=".custom/skills")
    manifest_path = generic_extension / "extension.yml"
    data = yaml.safe_load(manifest_path.read_text())
    data["provides"]["commands"][0]["resources"] = ["scripts/run.sh"]
    manifest_path.write_text(yaml.safe_dump(data))
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    resource = project / ".custom/skills/speckit-sample-run/scripts/run.sh"
    assert resource.exists()
    write_integration_json(
        project, version="1.0.0", integration_key="generic",
        settings={"generic": {"parsed_options": {"commands_dir": ".moved/skills", "skills": True}}},
    )
    manager.remove("sample")
    assert not resource.exists()


def test_generic_disable_retires_resource_after_directory_move(tmp_path, generic_extension):
    _declare_run_skill_resource(generic_extension)
    project = generic_project(tmp_path, skills=True, commands_dir=".custom/skills")
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    resource = project / ".custom/skills/speckit-sample-run/scripts/run.sh"
    assert resource.exists()
    write_integration_json(
        project, version="1.0.0", integration_key="generic",
        settings={"generic": {"parsed_options": {"commands_dir": ".moved/skills", "skills": True}}},
    )

    manager.disable_generic_extension_artifacts("sample")

    assert not resource.exists()
    assert not manager.registry.get("sample").get("skill_resource_hashes")


def test_generic_disable_retires_resource_through_a_symlinked_project_root(tmp_path, generic_extension):
    _declare_run_skill_resource(generic_extension)
    real = generic_project(tmp_path, skills=True)
    project = tmp_path / "link"
    try:
        project.symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    resource = real / ".custom/commands/speckit-sample-run/scripts/run.sh"
    assert resource.exists()

    manager.disable_generic_extension_artifacts("sample")

    assert not resource.exists()
    assert not manager.registry.get("sample").get("skill_resource_hashes")


def _declare_run_skill_resource(source):
    path = source / "extension.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["provides"]["commands"][0]["resources"] = ["scripts/run.sh"]
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_generic_restore_recreates_private_resource_with_its_mode_from_the_start(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    resource = project / "skills/speckit-sample-run/scripts/run.sh"
    resource.parent.mkdir(parents=True)
    snapshot = {resource: (b"secret", None, resource.parent, 0o600)}
    seen = []
    original = os.replace

    def spy(src, dst):
        seen.append(os.stat(src).st_mode & 0o777)
        return original(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    previous = os.umask(0)  # a umask that would otherwise publish 0666
    try:
        ExtensionManager(project)._restore_generic_refresh_artifacts(snapshot, "sample")
    finally:
        os.umask(previous)
    assert seen == [0o600]  # never on disk under a wider mode
    assert resource.read_bytes() == b"secret"
    assert resource.stat().st_mode & 0o777 == 0o600


def test_generic_restore_recreates_a_resource_with_a_long_file_name(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    resource = project / "skills/speckit-sample-run" / ("a" * 250)
    resource.parent.mkdir(parents=True)
    snapshot = {resource: (b"edited by the user", None, resource.parent, 0o644)}
    ExtensionManager(project)._restore_generic_refresh_artifacts(snapshot, "sample")
    assert resource.read_bytes() == b"edited by the user"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_generic_restore_resets_the_mode_when_the_bytes_are_unchanged(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    resource = project / "skills/speckit-sample-run/scripts/run.sh"
    resource.parent.mkdir(parents=True)
    resource.write_bytes(b"echo sample\n")
    resource.chmod(0o755)  # what the failed attempt left behind
    snapshot = {resource: (b"echo sample\n", None, resource.parent, 0o600)}
    ExtensionManager(project)._restore_generic_refresh_artifacts(snapshot, "sample")
    assert resource.read_bytes() == b"echo sample\n"
    assert resource.stat().st_mode & 0o777 == 0o600


def test_generic_disable_registry_failure_restores_skill_resource(tmp_path, generic_extension, monkeypatch):
    from typer.testing import CliRunner
    from specify_cli import app

    _declare_run_skill_resource(generic_extension)
    (generic_extension / "scripts/run.sh").write_text("#!/bin/sh\necho sample\n", encoding="utf-8")
    project = generic_project(tmp_path, skills=True)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    skill = project / ".custom/commands/speckit-sample-run"
    resource = skill / "scripts/run.sh"
    original = resource.read_bytes()
    original_mode = resource.stat().st_mode & 0o777
    assert os.name == "nt" or original_mode & 0o111
    metadata = manager.registry.get("sample")
    original_save = manager.registry.__class__._save
    failed = False

    def fail_save(registry):
        nonlocal failed
        if not failed and registry.data["extensions"]["sample"].get("enabled") is False:
            failed = True
            original_save(registry)
            raise OSError("simulated disable registry failure")
        return original_save(registry)

    monkeypatch.setattr(manager.registry.__class__, "_save", fail_save)
    monkeypatch.chdir(project)
    runner = CliRunner()
    result = runner.invoke(app, ["extension", "disable", "sample"])
    assert result.exit_code != 0 and "simulated disable registry failure" in result.output
    assert resource.read_bytes() == original
    assert resource.stat().st_mode & 0o777 == original_mode
    assert ExtensionManager(project).registry.get("sample") == metadata
    retry = runner.invoke(app, ["extension", "disable", "sample"])
    assert retry.exit_code == 0, retry.output
    assert not resource.exists()
    assert ExtensionManager(project).registry.get("sample")["enabled"] is False


def test_generic_refresh_failure_removes_new_resource_destinations_and_allows_retry(
    tmp_path, generic_extension, monkeypatch,
):
    from specify_cli.extensions import ExtensionRegistry

    _declare_run_skill_resource(generic_extension)
    project = generic_project(tmp_path, skills=False)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    skill = project / ".custom/commands/speckit-sample-run"
    assert not skill.exists()
    # Enabling skills mode makes the refresh write SKILL.md and the resource.
    save_init_options(project, {"ai": "generic", "ai_skills": True, "script": "sh"})
    original_update = ExtensionRegistry.update

    def fail_update(self, ext_id, updates):
        raise OSError("simulated registry failure")

    monkeypatch.setattr(ExtensionRegistry, "update", fail_update)
    manager = ExtensionManager(project)
    manager.register_enabled_extensions_for_agent("generic")
    assert not skill.exists()

    monkeypatch.setattr(ExtensionRegistry, "update", original_update)
    manager.register_enabled_extensions_for_agent("generic")
    resource = skill / "scripts/run.sh"
    assert (skill / "SKILL.md").is_file() and resource.read_text() == "echo sample\n"
    recorded = manager.registry.get("sample")["skill_resource_hashes"]["project"]
    assert recorded == {resource.relative_to(project).as_posix(): _sha256(resource)}


def test_generic_refresh_failure_removes_new_nested_resource_directories(
    tmp_path, generic_extension, monkeypatch,
):
    from specify_cli.extensions import ExtensionRegistry

    nested = generic_extension / "scripts/bash"
    nested.mkdir(parents=True)
    (nested / "run.sh").write_text("echo nested\n")
    path = generic_extension / "extension.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["provides"]["commands"][0]["resources"] = ["scripts/bash/run.sh"]
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    project = generic_project(tmp_path, skills=False)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    commands = project / ".custom/commands"
    skill = commands / "speckit-sample-run"
    save_init_options(project, {"ai": "generic", "ai_skills": True, "script": "sh"})
    original_update = ExtensionRegistry.update

    def fail_update(self, ext_id, updates):
        raise OSError("simulated registry failure")

    monkeypatch.setattr(ExtensionRegistry, "update", fail_update)
    ExtensionManager(project).register_enabled_extensions_for_agent("generic")
    # Every directory the refresh created is gone; the pre-existing one stays.
    assert not skill.exists()
    assert commands.is_dir()

    monkeypatch.setattr(ExtensionRegistry, "update", original_update)
    manager = ExtensionManager(project)
    manager.register_enabled_extensions_for_agent("generic")
    assert (skill / "SKILL.md").is_file()
    assert (skill / "scripts/bash/run.sh").read_text() == "echo nested\n"


def test_generic_update_rollback_restores_resource_at_moved_recorded_location(tmp_path, generic_extension):
    from typer.testing import CliRunner
    from specify_cli import app

    _declare_run_skill_resource(generic_extension)
    project = generic_project(tmp_path, skills=True)
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    resource = project / ".custom/commands/speckit-sample-run/scripts/run.sh"
    resource.write_bytes(b"modified but still recorded\n")
    original = resource.read_bytes()
    metadata = manager.registry.get("sample")
    write_integration_json(project, version="1.0.0", integration_key="generic", settings={
        "generic": {"parsed_options": {"commands_dir": ".moved/skills", "skills": True}}
    })
    archive = tmp_path / "sample-update.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        data = yaml.safe_load((generic_extension / "extension.yml").read_text())
        data["extension"]["version"] = "2.0.0"
        zf.writestr("extension.yml", yaml.safe_dump(data))
        for file in generic_extension.rglob("*"):
            if file.is_file() and file.name != "extension.yml":
                zf.write(file, file.relative_to(generic_extension))

    def fail_install(*args, **kwargs):
        raise RuntimeError("simulated update failure")

    with (
        patch.object(Path, "cwd", return_value=project),
        patch.object(ExtensionCatalog, "get_extension_info", return_value={
            "id": "sample", "name": "Sample", "version": "2.0.0", "_install_allowed": True,
        }),
        patch.object(ExtensionCatalog, "download_extension", return_value=archive),
        patch.object(ExtensionManager, "install_from_zip", fail_install),
    ):
        result = CliRunner().invoke(app, ["extension", "update", "sample"], input="y\n")
    assert result.exit_code == 1 and "simulated update failure" in result.output
    assert resource.read_bytes() == original
    assert ExtensionManager(project).registry.get("sample") == metadata


@pytest.mark.parametrize("agent", ["generic", "claude"])
def test_install_hook_failure_retires_attempt_skill_resource(tmp_path, generic_extension, monkeypatch, agent):
    _declare_run_skill_resource(generic_extension)
    if agent == "generic":
        project = generic_project(tmp_path, skills=True)
        skill = project / ".custom/commands/speckit-sample-run"
    else:
        project = tmp_path / "project"
        project.mkdir()
        (project / ".claude/skills").mkdir(parents=True)
        save_init_options(project, {"ai": "claude", "ai_skills": False, "script": "sh"})
        skill = project / ".claude/skills/speckit-sample-run"
        path = generic_extension / "extension.yml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data["provides"]["commands"][0]["aliases"] = ["speckit.sample.alias"]
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
    manager = ExtensionManager(project)
    resource = skill / "scripts/run.sh"
    alias_resource = project / ".claude/skills/speckit-sample-alias/scripts/run.sh"
    original_register = HookExecutor.register_hooks

    def fail_hook(*args, **kwargs):
        raise OSError("simulated hook failure")

    monkeypatch.setattr(HookExecutor, "register_hooks", fail_hook)
    with pytest.raises(OSError, match="simulated hook failure"):
        manager.install_from_directory(generic_extension, "1.0.0")
    assert not resource.exists()
    assert not alias_resource.exists()
    assert not manager.registry.is_installed("sample")
    monkeypatch.setattr(HookExecutor, "register_hooks", original_register)
    manager.install_from_directory(generic_extension, "1.0.0")
    assert resource.read_bytes() == (generic_extension / "scripts/run.sh").read_bytes()
    hashes = manager.registry.get("sample")["skill_resource_hashes"]["project"]
    assert hashes[resource.relative_to(project).as_posix()] == sha256(resource.read_bytes()).hexdigest()
    if agent == "claude":
        assert alias_resource.read_bytes() == (generic_extension / "scripts/run.sh").read_bytes()
        assert hashes[alias_resource.relative_to(project).as_posix()] == sha256(alias_resource.read_bytes()).hexdigest()


@pytest.mark.parametrize("agent", ["generic", "claude"])
def test_failed_force_reinstall_retires_unchanged_attempt_resource(tmp_path, generic_extension, monkeypatch, agent):
    _declare_run_skill_resource(generic_extension)
    if agent == "generic":
        project = generic_project(tmp_path, skills=True)
        skill = project / ".custom/commands/speckit-sample-run"
    else:
        project = tmp_path / "project"
        project.mkdir()
        (project / ".claude/skills").mkdir(parents=True)
        save_init_options(project, {"ai": "claude", "ai_skills": False, "script": "sh"})
        skill = project / ".claude/skills/speckit-sample-run"
    manager = ExtensionManager(project)
    manager.install_from_directory(generic_extension, "1.0.0")
    resource = skill / "scripts/run.sh"
    assert resource.is_file()

    original_register = HookExecutor.register_hooks
    monkeypatch.setattr(
        HookExecutor, "register_hooks",
        lambda *a, **kw: (_ for _ in ()).throw(OSError("simulated hook failure")),
    )
    with pytest.raises(OSError, match="simulated hook failure"):
        manager.install_from_directory(generic_extension, "1.0.0", force=True)
    # The old install was removed and the new one failed: no owner is left.
    assert not manager.registry.is_installed("sample")
    assert not resource.exists()

    monkeypatch.setattr(HookExecutor, "register_hooks", original_register)
    manager.install_from_directory(generic_extension, "1.0.0")
    assert resource.read_bytes() == (generic_extension / "scripts/run.sh").read_bytes()
    recorded = manager.registry.get("sample")["skill_resource_hashes"]["project"]
    assert resource.relative_to(project).as_posix() in recorded


def test_install_failure_preserves_previously_recorded_unwritten_resource(tmp_path, generic_extension, monkeypatch):
    from specify_cli.extensions import _skill_resources

    _declare_run_skill_resource(generic_extension)
    project = tmp_path / "project"
    project.mkdir()
    skill = project / ".claude/skills/speckit-sample-run"
    skill.mkdir(parents=True)
    retained = skill / "old.txt"
    retained.write_text("previously recorded")
    save_init_options(project, {"ai": "claude", "ai_skills": False, "script": "sh"})
    previous = {"project": {retained.relative_to(project).as_posix(): sha256(retained.read_bytes()).hexdigest()}}
    monkeypatch.setattr(_skill_resources, "recorded_resource_hashes", lambda metadata: previous)
    monkeypatch.setattr(HookExecutor, "register_hooks", lambda *a, **kw: (_ for _ in ()).throw(OSError("hook failure")))
    with pytest.raises(OSError, match="hook failure"):
        ExtensionManager(project).install_from_directory(generic_extension, "1.0.0")
    assert retained.read_text() == "previously recorded"
    assert not (skill / "scripts/run.sh").exists()


def test_generic_snapshot_resources_includes_all_safe_recorded_locations(tmp_path):
    project = generic_project(tmp_path, skills=True)
    manager = ExtensionManager(project)
    old = project / ".old/skills/speckit-sample-run/scripts/run.sh"
    middle = project / ".middle/skills/speckit-sample-run/scripts/run.sh"
    for path in (old, middle):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"modified")
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    records = {path.relative_to(project).as_posix(): "old-hash" for path in (old, middle)}
    records.update({str(outside): "hash", "../outside": "hash", 123: "hash"})
    snapshot = manager._snapshot_generic_refresh_artifacts(
        "sample", None, {"skill_resource_hashes": {"project": records}},
        skills_mode_active=True, include_current_candidates=False,
    )
    assert set(snapshot) == {old, middle}
    assert all(snapshot[path][0] == b"modified" for path in (old, middle))
    assert outside.read_bytes() == b"outside"
