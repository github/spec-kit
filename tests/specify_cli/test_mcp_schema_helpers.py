"""Tests for the MCP schema comparison helper used by tool contract tests."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from tests.specify_cli.mcp_schema_helpers import (
    UntitledFieldsJsonSchema,
    as_published_by_current_sdk,
)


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


def _expected() -> dict:
    return _Outer.model_json_schema(schema_generator=UntitledFieldsJsonSchema)


def test_expected_form_keeps_model_titles_and_explicit_titles_only():
    expected = _expected()

    assert expected["title"] == "_Outer"
    assert expected["description"] == "Outer result."
    assert expected["$defs"]["_Inner"]["title"] == "_Inner"
    assert expected["$defs"]["_Inner"]["additionalProperties"] is False
    assert expected["$defs"]["_Inner"]["properties"] == {
        "os_version": {"type": "string"},
        "label": {"title": "Custom label", "type": "string"},
    }
    assert expected["properties"]["cli_version"] == {"type": "string"}


def test_current_sdk_schemas_are_compared_exactly():
    titled = _Outer.model_json_schema()

    assert (
        as_published_by_current_sdk(titled, sdk_adds_generated_titles=False) is titled
    )
    assert (
        as_published_by_current_sdk(titled, sdk_adds_generated_titles=False)
        != _expected()
    )
    assert (
        as_published_by_current_sdk(_expected(), sdk_adds_generated_titles=False)
        == _expected()
    )


def test_old_sdk_schemas_drop_only_generated_titles():
    titled = _Outer.model_json_schema()
    published = as_published_by_current_sdk(titled, sdk_adds_generated_titles=True)

    assert published == _expected()

    without_custom_title = _expected()
    del without_custom_title["$defs"]["_Inner"]["properties"]["label"]["title"]
    assert published != without_custom_title

    other_custom_title = _expected()
    other_custom_title["$defs"]["_Inner"]["properties"]["label"]["title"] = "Label"
    assert published != other_custom_title


def test_old_sdk_schemas_still_fail_on_a_renamed_model():
    renamed = {**_Outer.model_json_schema(), "title": "OtherResult"}

    assert (
        as_published_by_current_sdk(renamed, sdk_adds_generated_titles=True)
        != _expected()
    )


def test_old_sdk_keeps_properties_named_like_schema_keywords():
    schema = {
        "properties": {
            "title": {"title": "Title", "type": "string"},
            "properties": {"title": "Properties", "type": "object"},
        },
        "type": "object",
    }

    assert as_published_by_current_sdk(schema, sdk_adds_generated_titles=True) == {
        "properties": {
            "title": {"type": "string"},
            "properties": {"type": "object"},
        },
        "type": "object",
    }


def test_old_sdk_keeps_titles_inside_literal_values():
    literal = {"properties": {"id": {"title": "Id"}}}
    schema = {
        "properties": {
            "config": {
                "title": "Config",
                "type": "object",
                "default": literal,
                "const": literal,
                "enum": [literal],
                "examples": [literal],
            }
        },
        "type": "object",
    }
    published = as_published_by_current_sdk(schema, sdk_adds_generated_titles=True)

    assert published == {
        "properties": {
            "config": {
                "type": "object",
                "default": literal,
                "const": literal,
                "enum": [literal],
                "examples": [literal],
            }
        },
        "type": "object",
    }
    other_default = {"properties": {"id": {}}}
    assert published["properties"]["config"]["default"] != other_default
