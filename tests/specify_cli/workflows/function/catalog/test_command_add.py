"""Project function catalog configuration."""

import yaml


def test_add_is_idempotent(function_cli, project_dir):
    url = "https://example.test/team.json"
    for _ in range(2):
        result = function_cli("catalog", "add", url, "--name", "team")
        assert result.exit_code == 0, result.output
    config = project_dir / ".specify/function-catalogs.yml"
    sources = yaml.safe_load(config.read_text())["catalogs"]
    assert len(sources) == 1
    assert sources[0]["name"] == "team"
    assert sources[0]["install_allowed"] is True
    assert not (project_dir / ".specify/step-catalogs.yml").exists()


def test_rejects_http_without_writing(function_cli, project_dir):
    result = function_cli("catalog", "add", "http://localhost/a.json")
    assert result.exit_code == 1 and "HTTPS" in result.output
    assert not (project_dir / ".specify/function-catalogs.yml").exists()
