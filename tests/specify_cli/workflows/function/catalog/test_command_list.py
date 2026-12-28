"""Built-in function catalog sources."""

from pathlib import Path

import pytest


def test_default_policy(function_cli, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    result = function_cli("catalog", "list")
    assert result.exit_code == 0, result.output
    assert "default" in result.output and "install allowed" in result.output
    assert "community" in result.output and "discovery only" in result.output


@pytest.mark.parametrize("value", ["[false]", "{enabled: false}", "2", "0.5", "1", "null", "maybe"])
def test_malformed_permission_does_not_grant_installation(function_cli, project_dir, value):
    config = project_dir / ".specify/function-catalogs.yml"
    config.write_text(f"catalogs:\n  - url: https://example.test\n    install_allowed: {value}\n")
    result = function_cli("catalog", "list")
    assert result.exit_code == 1 and "install_allowed" in result.output
