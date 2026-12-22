from tests.specify_cli.mcp_schema_helpers import without_titles


def test_without_titles_preserves_title_properties_and_non_schema_data():
    schema = {
        "title": "Generated schema title",
        "type": "object",
        "properties": {
            "title": {"title": "Generated property title", "type": "string"},
        },
        "examples": [{"title": "Example data"}],
    }

    assert without_titles(schema) == {
        "type": "object",
        "properties": {"title": {"type": "string"}},
        "examples": [{"title": "Example data"}],
    }


def test_without_titles_preserves_title_property_contract():
    string_schema = {
        "properties": {"title": {"title": "Title", "type": "string"}}
    }
    integer_schema = {
        "properties": {"title": {"title": "Title", "type": "integer"}}
    }

    assert without_titles(string_schema) != without_titles(integer_schema)


def test_without_titles_preserves_title_property_in_array_item_schema():
    string_schema = {
        "items": {
            "type": "object",
            "properties": {"title": {"title": "Title", "type": "string"}},
        }
    }
    integer_schema = {
        "items": {
            "type": "object",
            "properties": {"title": {"title": "Title", "type": "integer"}},
        }
    }

    assert without_titles(string_schema) != without_titles(integer_schema)


def test_without_titles_preserves_title_property_in_additional_properties_schema():
    string_schema = {
        "additionalProperties": {
            "type": "object",
            "properties": {"title": {"title": "Title", "type": "string"}},
        }
    }
    integer_schema = {
        "additionalProperties": {
            "type": "object",
            "properties": {"title": {"title": "Title", "type": "integer"}},
        }
    }

    assert without_titles(string_schema) != without_titles(integer_schema)
