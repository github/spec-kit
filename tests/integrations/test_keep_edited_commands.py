"""Preserving edited command files alongside merged config and presets."""

import os
from pathlib import Path

import yaml
from typer.testing import CliRunner

from specify_cli import app


def _run(project, *args):
    old_cwd = os.getcwd()
    try:
        os.chdir(project)
        result = CliRunner().invoke(app, list(args), catch_exceptions=False)
    finally:
        os.chdir(old_cwd)
    assert result.exit_code == 0, result.output
    return result.output


def _init(project):
    _run(project, "init", "--here", "--force", "--integration", "claude",
         "--script", "sh", "--ignore-agent-tools")


def _edit(path):
    edited = path.read_bytes() + b"\nMY OWN RULE\n"
    path.write_bytes(edited)
    return edited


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


def test_preset_override_applies_over_an_unedited_command_file(tmp_path):
    _init(tmp_path)
    skill = tmp_path / ".claude" / "skills" / "speckit-specify" / "SKILL.md"
    stock = skill.read_bytes()
    _run(tmp_path, "integration", "uninstall", "claude")
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_bytes(stock)
    _run(tmp_path, "integration", "install", "copilot")
    preset = Path(__file__).parents[2] / "presets" / "lean"
    _run(tmp_path, "preset", "add", "--dev", str(preset))

    output = _run(tmp_path, "integration", "switch", "claude")

    assert b"preset:lean" in skill.read_bytes()
    assert "were preserved" not in output
