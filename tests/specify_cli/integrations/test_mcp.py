"""MCP inventory dispositions for the ``specify integration`` hierarchy."""

import asyncio

import pytest

from specify_cli.integrations import _commands, _mcp
from specify_cli.integrations.catalog import catalog_app
from specify_cli.mcp_server.server import create_server


def _cli_paths(app=None, prefix="specify integration") -> list[str]:
    app = app or _commands.integration_app
    paths = [f"{prefix} {command.name}" for command in app.registered_commands]
    for group in app.registered_groups:
        paths += _cli_paths(group.typer_instance, f"{prefix} {group.name}")
    return paths


def _assert_inventory(records, paths) -> None:
    recorded = [item.cli_path for item in records]
    assert len(recorded) == len(set(recorded)), "Duplicate CLI paths"
    assert set(recorded) == set(paths), "Inventory does not match the CLI"


def test_every_cli_leaf_has_exactly_one_record():
    _assert_inventory(_mcp.INTEGRATION_TOOLS, _cli_paths())
    assert "specify integration catalog add" in _cli_paths()


def test_records_are_consistent_and_not_registered(tmp_path):
    server = create_server(launch_directory=tmp_path)
    tools = {tool.name for tool in asyncio.run(server.list_tools())}
    for item in _mcp.INTEGRATION_TOOLS:
        name = item.cli_path.removeprefix("specify ")
        assert item.operation_id == name.replace(" ", ".")
        assert item.mcp_tool_name == f"specify_{name.replace(' ', '_')}"
        assert item.mcp_tool_name not in tools
        assert item.disposition == "unavailable"
        assert item.disposition_reason and item.contract_version is None
        assert "local-read" in item.capabilities


def test_refresh_declares_writes_and_adapter_execution():
    record = next(i for i in _mcp.INTEGRATION_TOOLS if i.operation_id == "integration.refresh")
    assert record.capabilities == {"local-read", "project-write", "execution"}
    assert record.network_access == "none"


@pytest.mark.parametrize("app", [_commands.integration_app, catalog_app], ids=["root", "catalog"])
def test_new_cli_leaf_requires_a_record(monkeypatch, app):
    monkeypatch.setattr(app, "registered_commands", list(app.registered_commands))
    app.command("inventory-probe")(lambda: None)
    with pytest.raises(AssertionError, match="does not match"):
        _assert_inventory(_mcp.INTEGRATION_TOOLS, _cli_paths())


def test_missing_and_duplicate_records_are_rejected():
    with pytest.raises(AssertionError, match="does not match"):
        _assert_inventory(_mcp.INTEGRATION_TOOLS[1:], _cli_paths())
    with pytest.raises(AssertionError, match="Duplicate"):
        _assert_inventory((*_mcp.INTEGRATION_TOOLS, _mcp.INTEGRATION_TOOLS[0]), _cli_paths())
