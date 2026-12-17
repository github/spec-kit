"""CLI adapter tests for milestone tracking."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from specify_cli.extensions._commands import extension_app
from specify_cli.extensions import _github_milestone_tracking as tracking
from specify_cli.extensions import command_github_milestones  # registers the command


@pytest.fixture
def project(tmp_path, monkeypatch):
    directory = tmp_path / '.specify/extensions'
    directory.mkdir(parents=True)
    (directory / '.registry').write_text(json.dumps({'extensions': {'github': {'enabled': True}}}))
    monkeypatch.setenv('SPECIFY_INIT_DIR', str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("value", ["", "confirmed-token"])
def test_forwards_apply_and_uses_project(project, monkeypatch, value):
    seen = []
    def run(root, apply, files):
        seen.append((root, apply, files.root))
        return {'result': 'ok'}
    monkeypatch.setattr(tracking, 'run', run)
    result = CliRunner().invoke(extension_app, ['github-milestones', '--apply', value])
    assert result.exit_code == 0, result.output
    assert seen == [(project.resolve(), value, project.resolve())]


def test_disabled_extension_does_not_run(project, monkeypatch):
    (project / '.specify/extensions/.registry').write_text(json.dumps({'extensions': {'github': {'enabled': False}}}))
    monkeypatch.setattr(tracking, 'run', lambda *args: pytest.fail('must not execute'))
    result = CliRunner().invoke(extension_app, ['github-milestones'])
    assert result.exit_code != 0
    assert 'disabled' in result.output


def test_fails_closed_for_invalid_registry(project, monkeypatch):
    (project / '.specify/extensions/.registry').write_text('{')
    monkeypatch.setattr(tracking, 'run', lambda *args: pytest.fail('must not execute'))
    result = CliRunner().invoke(extension_app, ['github-milestones'])
    assert result.exit_code != 0
    assert 'Error:' in result.output


def test_inventory_marks_tool_unavailable():
    from specify_cli.extensions._mcp import EXTENSION_TOOLS
    record = next(tool for tool in EXTENSION_TOOLS if tool.operation_id == 'extension.github-milestones')
    assert record.disposition == 'unavailable'
    assert record.contract_version is None
    assert record.network_access == 'required'


def test_tracker_error_is_rendered_and_interpreter_state_unchanged(project, monkeypatch):
    import sys
    original_path, original_argv = sys.path[:], sys.argv[:]
    def fail(*args):
        raise ValueError('bad tracking map')
    monkeypatch.setattr(tracking, 'run', fail)
    result = CliRunner().invoke(extension_app, ['github-milestones'])
    assert result.exit_code == 1
    assert 'bad tracking map' in result.output
    assert 'Traceback' not in result.output
    assert sys.path == original_path and sys.argv == original_argv


def test_missing_project_reports_error_without_traceback(tmp_path, monkeypatch):
    monkeypatch.setenv('SPECIFY_INIT_DIR', str(tmp_path))
    result = CliRunner().invoke(extension_app, ['github-milestones'])
    assert result.exit_code == 1
    assert 'Error' in result.output
    assert 'Traceback' not in result.output


def test_inventory_matches_registered_cli_tree():
    from typer.main import get_command
    from specify_cli import app
    from specify_cli.extensions._mcp import EXTENSION_TOOLS

    def leaves(group, prefix):
        for name, command in group.commands.items():
            path = prefix + ' ' + name
            if hasattr(command, 'commands'):
                yield from leaves(command, path)
            else:
                yield path

    actual = set(leaves(get_command(app).commands['extension'], 'specify extension'))
    inventory = [item.cli_path for item in EXTENSION_TOOLS]
    assert len(inventory) == len(set(inventory))
    assert set(inventory) == actual
    assert all(item.disposition_reason for item in EXTENSION_TOOLS)


def test_success_preserves_interpreter_state(project, monkeypatch):
    import sys
    original_path, original_argv = sys.path[:], sys.argv[:]
    monkeypatch.setattr(tracking, 'run', lambda *args: {'ok': True})
    result = CliRunner().invoke(extension_app, ['github-milestones', '--apply', 'token'])
    assert result.exit_code == 0
    assert sys.path == original_path and sys.argv == original_argv
