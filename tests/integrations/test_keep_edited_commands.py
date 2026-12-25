"""Reinstalling an integration must not overwrite command files the user edited."""

import os

import pytest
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
