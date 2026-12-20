"""Tests for the MCP schema comparison helper used by tool contract tests."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import GenerateJsonSchema

from tests.specify_cli.mcp_schema_helpers import without_generated_titles


class _UntitledFields(GenerateJsonSchema):
    """Generate schemas the way MCP SDK 2.4 publishes them."""

    def field_title_should_be_set(self, schema) -> bool:
        return False


class _Inner(BaseModel):
    model_config = ConfigDict(extra="forbid")

    os_version: str
    label: str = Field(title="Custom label")


class _Outer(BaseModel):
    """Outer result."""

    cli_version: str
    inner: _Inner
    items: list[_Inner]
    note: str | None = None


def test_matches_schemas_published_without_generated_titles():
    titled = _Outer.model_json_schema()
    untitled = _Outer.model_json_schema(schema_generator=_UntitledFields)

    assert titled != untitled
    assert without_generated_titles(titled) == untitled
    assert without_generated_titles(untitled) == untitled


def test_keeps_model_titles_explicit_titles_and_other_keywords():
    normalized = without_generated_titles(_Outer.model_json_schema())

    assert normalized["title"] == "_Outer"
    assert normalized["description"] == "Outer result."
    assert normalized["$defs"]["_Inner"]["title"] == "_Inner"
    assert normalized["$defs"]["_Inner"]["additionalProperties"] is False
    assert normalized["$defs"]["_Inner"]["properties"]["label"] == {
        "title": "Custom label",
        "type": "string",
    }
    assert normalized["properties"]["cli_version"] == {"type": "string"}
    assert normalized["properties"]["note"] == {
        "anyOf": [{"type": "string"}, {"type": "null"}],
        "default": None,
    }


def test_title_differences_that_are_not_generated_still_fail_comparison():
    expected = {
        "properties": {"name": {"title": "Name", "type": "string"}},
        "title": "Result",
        "type": "object",
    }
    renamed_model = {**expected, "title": "OtherResult"}
    custom_field_title = {
        **expected,
        "properties": {"name": {"title": "Display name", "type": "string"}},
    }

    assert without_generated_titles(renamed_model) != without_generated_titles(expected)
    assert without_generated_titles(custom_field_title) != without_generated_titles(
        expected
    )


def test_property_names_matching_schema_keywords_are_kept():
    schema = {
        "properties": {
            "title": {"title": "Title", "type": "string"},
            "properties": {"title": "Properties", "type": "object"},
        },
        "type": "object",
    }

    assert without_generated_titles(schema) == {
        "properties": {
            "title": {"type": "string"},
            "properties": {"type": "object"},
        },
        "type": "object",
    }
