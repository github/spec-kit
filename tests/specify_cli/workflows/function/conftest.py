"""Fixtures for workflow function tests."""

from __future__ import annotations

import hashlib
import io
import json

import pytest
from typer.testing import CliRunner

from specify_cli import app

from .helpers import write_package, zip_package


@pytest.fixture(autouse=True)
def _reset_custom_functions(reset_custom_functions):
    """Every function test starts and ends with only built-in filters."""


@pytest.fixture
def function_cli(project_dir, monkeypatch):
    monkeypatch.chdir(project_dir)
    monkeypatch.delenv("SPECKIT_FUNCTION_CATALOG_URL", raising=False)
    runner = CliRunner()
    return lambda *args: runner.invoke(app, ["workflow", "function", *args])


@pytest.fixture
def catalog_server(tmp_path, monkeypatch):
    """Exercise the real cache, resolver and archive path with in-memory HTTPS responses."""
    catalog_url = "https://example.test/functions.json"
    monkeypatch.setenv("SPECKIT_FUNCTION_CATALOG_URL", catalog_url)
    calls = []
    responses = {}

    def archive(version):
        url = f"https://example.test/text-{version}.zip"
        data = zip_package(write_package(tmp_path / version, "text", version=version))
        responses[url] = data
        return {"download_url": url, "sha256": hashlib.sha256(data).hexdigest()}

    entry = {
        "name": "Text tools", "description": "Trim spaces",
        "version": "2.0.0", **archive("2.0.0"),
        "releases": {"1.0.0": archive("1.0.0")},
    }
    responses[catalog_url] = {"functions": {"text": entry}}

    def fetch(url, *, redirect_validator, **kwargs):
        calls.append(url)
        data = responses[url]
        if callable(data):
            data = data(redirect_validator)
        response = io.BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode())
        response.geturl = lambda: url
        return response

    monkeypatch.setattr("specify_cli.authentication.http.open_url", fetch)
    return entry, calls, responses
