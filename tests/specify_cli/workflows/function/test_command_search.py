"""Catalog search reaches the selected source and caches its response."""

import pytest


@pytest.mark.parametrize("query", ["text", "TOOLS", "spaces"])
def test_search_and_cache(function_cli, catalog_server, project_dir, query):
    _, calls, _ = catalog_server
    result = function_cli("search", query)
    assert result.exit_code == 0 and "Text tools" in result.output
    assert "No function packages" in function_cli("search", "unknown").output
    assert len(calls) == 1
    assert (project_dir / ".specify/workflows/functions/.cache").is_dir()


def test_catalog_rejects_duplicate_ids(function_cli, catalog_server):
    entry, _, responses = catalog_server
    responses["https://example.test/functions.json"] = {"functions": [dict(entry, id="text")] * 2}
    result = function_cli("search")
    assert result.exit_code == 1 and "Duplicate function ID" in result.output
