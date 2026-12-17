"""In-memory tests for MCP tool registration and dispatch."""

import asyncio
from unittest.mock import patch

import jsonschema
import pytest

from specify_cli._operation_version import VersionResult as OperationVersionResult
from specify_cli.mcp_server.catalog import CommandAdapterError, VersionResult
from specify_cli.mcp_server.server import TOOL_ERROR_SCHEMA, create_server

VERSION_PAYLOAD = {
    "cli_version": "1.2.3",
    "runtime": {"python": "3.13.1", "openssl": None},
    "system": {
        "platform": "ExampleOS",
        "architecture": "example64",
        "os_version": "ExampleOS 4.5",
    },
    "features": {"workflow_catalog": True},
}


def _run(coro):
    return asyncio.run(coro)


def test_tool_discovery_exposes_first_class_and_transitional_tools(tmp_path):
    tools = _run(create_server(launch_directory=tmp_path).list_tools())

    assert [tool.name for tool in tools] == [
        "specify_list_commands",
        "specify_describe_command",
        "specify_run_command",
        "specify_version",
        "specify_artifact_list",
        "specify_artifact_info",
        "specify_workflow_list",
    ]
    schemas = {tool.name: tool.input_schema for tool in tools}
    assert schemas["specify_list_commands"]["properties"] == {}
    assert schemas["specify_version"]["properties"] == {}
    assert schemas["specify_version"]["additionalProperties"] is False
    assert schemas["specify_artifact_list"]["additionalProperties"] is False
    assert set(schemas["specify_artifact_list"]["properties"]) == {
        "project_directory",
        "limit",
        "cursor",
    }
    assert schemas["specify_artifact_info"]["additionalProperties"] is False
    assert set(schemas["specify_artifact_info"]["properties"]) == {
        "identifier",
        "kind",
        "project_directory",
    }
    assert schemas["specify_artifact_info"]["required"] == ["identifier"]
    for name in ("specify_describe_command", "specify_run_command"):
        assert schemas[name]["required"] == ["command"]
        assert schemas[name]["properties"]["command"]["type"] == "string"


def test_list_and_describe_tools_return_version_inventory():
    server = create_server()

    listed = _run(server.call_tool("specify_list_commands", {}))
    described = _run(
        server.call_tool("specify_describe_command", {"command": "version"})
    )

    assert listed.structured_content["commands"][0]["command"] == "version"
    assert described.structured_content["command"] == "version"


def test_run_tool_returns_direct_version_payload():
    server = create_server(
        command_runner=lambda command: VersionResult.model_validate(VERSION_PAYLOAD)
    )

    result = _run(server.call_tool("specify_run_command", {"command": "version"}))

    assert result.structured_content == VERSION_PAYLOAD
    assert "ok" not in result.structured_content
    assert "result" not in result.structured_content
    assert "schema_version" not in result.structured_content


@pytest.mark.parametrize(
    ("tool", "command", "message"),
    [
        (
            "specify_describe_command",
            "artifact.list",
            (
                "Command 'artifact.list' is not available through the "
                "experimental Spec Kit MCP server."
            ),
        ),
        ("specify_run_command", "check", "Unavailable."),
    ],
)
def test_tools_reject_unavailable_commands_with_structured_error(
    tool,
    command,
    message,
):
    def unavailable(_: str) -> VersionResult:
        raise CommandAdapterError(
            "unavailable_command",
            "Unavailable.",
            {"command": command, "available_commands": ["version"]},
        )

    server = create_server(command_runner=unavailable)
    result = _run(server.call_tool(tool, {"command": command}))

    assert result.is_error is True
    assert result.structured_content == {
        "error": {
            "code": "unavailable_command",
            "message": message,
            "details": {
                "command": command,
                "available_commands": ["version"],
            },
        }
    }
    assert result.content[0].text == f"unavailable_command: {message}"


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("specify_describe_command", {"command": "check"}),
        ("specify_run_command", {"command": "check"}),
        ("specify_artifact_list", {}),
        ("specify_artifact_info", {"identifier": "command:speckit.plan"}),
        ("specify_workflow_list", {}),
    ],
)
def test_tool_errors_match_the_published_output_schema(tmp_path, tool, arguments):
    # Clients such as the TypeScript SDK 1.x validate structured content
    # against outputSchema even when isError is true.
    def unavailable(_: str) -> VersionResult:
        raise CommandAdapterError("unavailable_command", "Unavailable.", {})

    server = create_server(command_runner=unavailable, launch_directory=tmp_path)
    schemas = {t.name: t.output_schema for t in _run(server.list_tools())}
    result = _run(server.call_tool(tool, arguments))

    assert result.is_error is True
    jsonschema.validate(result.structured_content, schemas[tool])


def test_version_tool_error_matches_the_published_output_schema():
    server = create_server()
    schemas = {t.name: t.output_schema for t in _run(server.list_tools())}
    invalid = OperationVersionResult(
        cli_version="1.2.3", runtime=None, system=None, features={}
    )
    with patch(
        "specify_cli.mcp_version.collect_version_result", return_value=invalid
    ):
        result = _run(server.call_tool("specify_version", {}))

    assert result.is_error is True
    assert result.structured_content["error"]["code"] == "invalid_operation_result"
    jsonschema.validate(result.structured_content, schemas["specify_version"])


def test_published_output_schema_is_result_or_error_envelope():
    server = create_server()
    tools = {t.name: t for t in _run(server.list_tools())}
    schema = tools["specify_artifact_info"].output_schema

    assert schema["type"] == "object"
    assert set(schema) == {"type", "anyOf", "$defs"}
    assert schema["anyOf"][1] == TOOL_ERROR_SCHEMA
    assert "$defs" not in schema["anyOf"][0]
    assert tools["specify_list_commands"].output_schema["anyOf"][1] == TOOL_ERROR_SCHEMA


def test_tool_results_still_match_the_published_output_schema():
    server = create_server(command_runner=lambda _: VersionResult(**VERSION_PAYLOAD))
    schemas = {t.name: t.output_schema for t in _run(server.list_tools())}
    result = _run(server.call_tool("specify_run_command", {"command": "version"}))

    assert result.is_error is not True
    jsonschema.validate(result.structured_content, schemas["specify_run_command"])
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"unexpected": True}, schemas["specify_run_command"])
