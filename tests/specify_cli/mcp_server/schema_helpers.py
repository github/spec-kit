"""Exact output schema assertions across supported MCP SDK versions."""

from typing import Any

from pydantic import BaseModel
from pydantic.json_schema import GenerateJsonSchema


class _WithoutGeneratedFieldTitles(GenerateJsonSchema):
    def field_title_should_be_set(self, schema: Any) -> bool:
        # Keep model titles and explicit Field(title=...) annotations.
        return False


def assert_mcp_output_schema(
    actual: dict[str, Any] | None,
    model: type[BaseModel],
    *,
    snapshot: dict[str, Any] | None = None,
) -> None:
    with_titles = model.model_json_schema()
    if snapshot is not None:
        assert with_titles == snapshot

    # MCP 2.4 stopped emitting field titles that Pydantic derives automatically.
    if actual != with_titles:
        assert actual == model.model_json_schema(schema_generator=_WithoutGeneratedFieldTitles)
