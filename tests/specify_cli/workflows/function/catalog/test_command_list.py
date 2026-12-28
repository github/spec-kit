"""Built-in function catalog sources."""

from pathlib import Path


def test_default_policy(function_cli, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    result = function_cli("catalog", "list")
    assert result.exit_code == 0, result.output
    assert "default" in result.output and "install allowed" in result.output
    assert "community" in result.output and "discovery only" in result.output


def test_malformed_permission_does_not_grant_installation(function_cli, project_dir):
    config = project_dir / ".specify/function-catalogs.yml"
    config.write_text("catalogs:\n  - url: https://example.test\n    install_allowed: [false]\n")
    result = function_cli("catalog", "list")
    assert result.exit_code == 1 and "install_allowed" in result.output
