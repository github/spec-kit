"""Verify that SDK compatibility does not hide output contract changes."""

import pytest
from pydantic import BaseModel, Field

from tests.specify_cli.mcp_server.schema_helpers import assert_mcp_output_schema


class _Result(BaseModel):
    value: int
    label: str = Field(title="Explicit label")


@pytest.mark.parametrize("with_generated_title", [True, False])
def test_output_schema_accepts_both_sdk_formats(with_generated_title):
    schema = _Result.model_json_schema()
    if not with_generated_title:
        del schema["properties"]["value"]["title"]

    assert_mcp_output_schema(schema, _Result)


@pytest.mark.parametrize("changed", ["type", "explicit_title"])
def test_output_schema_rejects_other_changes(changed):
    schema = _Result.model_json_schema()
    del schema["properties"]["value"]["title"]
    if changed == "type":
        schema["properties"]["value"]["type"] = "string"
    else:
        del schema["properties"]["label"]["title"]

    with pytest.raises(AssertionError):
        assert_mcp_output_schema(schema, _Result)
