"""Catalog details and installed metadata."""

import shlex
from types import SimpleNamespace

import pytest

from specify_cli.workflows.function import FunctionRegistry, command_info

from .helpers import write_package


def test_versions_list_current_first(function_cli, catalog_server):
    result = function_cli("info", "text", "--versions")
    assert result.exit_code == 0, result.output
    assert result.output.index("2.0.0 (current)") < result.output.index("1.0.0")
    assert "specify workflow function add text" in function_cli("info", "text").output
    assert function_cli("info", "missing").exit_code == 1


def test_installed_info_is_offline(function_cli, catalog_server, tmp_path):
    _, calls, _ = catalog_server
    src = write_package(tmp_path / "source", "text", version="3.0")
    assert function_cli("add", "text", "--dev", str(src)).exit_code == 0
    result = function_cli("info", "text")
    assert result.exit_code == 0 and "3.0" in result.output and "local" in result.output
    assert calls == []


def test_installed_catalog_metadata_is_offline(function_cli, catalog_server):
    _, calls, _ = catalog_server
    assert function_cli("add", "text").exit_code == 0
    calls.clear()
    result = function_cli("info", "text")
    assert result.exit_code == 0 and "env-override" in result.output
    assert "Installed" in result.output and not calls


@pytest.mark.parametrize("record", ["broken", [], None])
def test_invalid_registry_entry_is_reported_offline(function_cli, project_dir, catalog_server, record):
    _, calls, _ = catalog_server
    registry = FunctionRegistry(project_dir)
    registry.data["functions"]["text"] = record
    registry.save()
    result = function_cli("info", "text")
    assert result.exit_code == 1 and "Invalid registry entry" in result.output
    assert not calls


@pytest.mark.parametrize("platform", ["posix", "nt"])
@pytest.mark.parametrize("fid", ["two words", "-option", "-two words", "it's text", "@tools", "@two words", "@it's"])
def test_install_hint_passes_one_literal_id(function_cli, catalog_server, monkeypatch, platform, fid):
    # Exercise both renderers without changing os.name for pathlib or pytest.
    monkeypatch.setattr(command_info, "os", SimpleNamespace(name=platform))
    entry, _, responses = catalog_server
    responses["https://example.test/functions.json"] = {"functions": {fid: entry}}
    result = function_cli("info", "--", fid)
    assert result.exit_code == 0, result.output
    command = result.output.split("Install with: ", 1)[1]
    if platform == "nt" and "'" in fid:
        expected = {"it's text": "'it''s text'", "@it's": "'@it''s'"}
        assert command.strip() == f"specify workflow function add {expected[fid]}"
        return
    if fid.startswith("@"):
        # A bare @name splats a PowerShell variable even though shlex accepts it.
        assert not command.removeprefix("specify workflow function add ").startswith("@")
    args = shlex.split(command)
    assert args[:4] == ["specify", "workflow", "function", "add"]
    assert args[4:] == (["--", fid] if fid.startswith("-") else [fid])
