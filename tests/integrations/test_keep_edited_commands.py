"""Reinstalling an integration must not overwrite command files the user edited."""

import os
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from specify_cli import app
from specify_cli.integrations.manifest import IntegrationManifest


def _run(project, *args):
    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        result = CliRunner().invoke(app, list(args), catch_exceptions=False)
    finally:
        os.chdir(old_cwd)
    assert result.exit_code == 0, result.output
    return result.output


@pytest.mark.parametrize(
    ("leave", "back"),
    [
        (("switch", "copilot"), ("switch", "claude")),
        (("uninstall", "claude"), ("install", "claude")),
    ],
    ids=["switch", "uninstall-install"],
)
def test_edited_command_file_survives_return(tmp_path, leave, back):
    _run(tmp_path, "init", "--here", "--force", "--integration", "claude",
         "--script", "sh", "--ignore-agent-tools")
    skill = tmp_path / ".claude" / "skills" / "speckit-plan" / "SKILL.md"
    edited = skill.read_bytes() + b"\nMY OWN RULE\n"
    skill.write_bytes(edited)

    _run(tmp_path, "integration", *leave)
    output = _run(tmp_path, "integration", *back)

    assert skill.read_bytes() == edited
    assert "speckit-plan/SKILL.md" in output

    # Still tracked as modified, so a later uninstall preserves it too.
    _run(tmp_path, "integration", "uninstall", "claude")
    assert skill.read_bytes() == edited


def test_unedited_install_reports_nothing_kept(tmp_path):
    _run(tmp_path, "init", "--here", "--force", "--integration", "claude",
         "--script", "sh", "--ignore-agent-tools")
    _run(tmp_path, "integration", "uninstall", "claude")
    output = _run(tmp_path, "integration", "install", "claude")

    assert "were kept" not in output


def _init(project):
    _run(project, "init", "--here", "--force", "--integration", "claude",
         "--script", "sh", "--ignore-agent-tools")


def _edit(path):
    edited = path.read_bytes() + b"\nMY OWN RULE\n"
    path.write_bytes(edited)
    return edited


@pytest.mark.parametrize(
    ("leave", "back"),
    [
        (("switch", "copilot"), ("switch", "claude")),
        (("uninstall", "claude"), ("install", "claude")),
    ],
    ids=["switch", "uninstall-install"],
)
def test_edited_command_file_survives_failed_return(tmp_path, monkeypatch, leave, back):
    _init(tmp_path)
    skill = tmp_path / ".claude" / "skills" / "speckit-plan" / "SKILL.md"
    edited = _edit(skill)
    _run(tmp_path, "integration", *leave)

    save = IntegrationManifest.save

    def fail_for_claude(manifest):
        if manifest.key == "claude":
            raise OSError("disk full")
        return save(manifest)

    monkeypatch.setattr(IntegrationManifest, "save", fail_for_claude)
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["integration", *back])

    assert result.exit_code == 1, result.output
    assert skill.read_bytes() == edited


def test_merged_rovodev_prompts_are_not_reverted(tmp_path):
    _init(tmp_path)
    prompts = tmp_path / ".rovodev" / "prompts.yml"
    prompts.parent.mkdir()
    prompts.write_text(
        "prompts:\n- name: mine\n  description: my own\n  content_file: mine.md\n",
        encoding="utf-8",
    )

    _run(tmp_path, "integration", "switch", "rovodev")

    names = [p["name"] for p in yaml.safe_load(prompts.read_text(encoding="utf-8"))["prompts"]]
    assert "mine" in names
    assert any(name.startswith("speckit") for name in names)


def test_preset_override_does_not_replace_kept_file_on_switch(tmp_path):
    _init(tmp_path)
    skill = tmp_path / ".claude" / "skills" / "speckit-specify" / "SKILL.md"
    edited = _edit(skill)
    _run(tmp_path, "integration", "uninstall", "claude")
    _run(tmp_path, "integration", "install", "copilot")
    preset = Path(__file__).parents[2] / "presets" / "lean"
    _run(tmp_path, "preset", "add", "--dev", str(preset))

    output = _run(tmp_path, "integration", "switch", "claude")

    assert skill.read_bytes() == edited
    assert "speckit-specify/SKILL.md" in output
