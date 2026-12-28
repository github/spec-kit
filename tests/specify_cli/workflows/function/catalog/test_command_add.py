"""Project function catalog configuration."""

import pytest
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


@pytest.mark.parametrize("value", ["2", "0.5", "null", "maybe", "[false]", "{enabled: false}"])
@pytest.mark.parametrize("url", ["https://new.test", "https://first.test"])
def test_add_rejects_invalid_existing_permission_without_rewriting(function_cli, project_dir, value, url):
    config = project_dir / ".specify/function-catalogs.yml"
    config.write_text(f"""# Preserve comments and formatting on failure.
catalogs:
  - url: https://first.test
  - url: https://second.test
    install_allowed: {value}
""")
    original = config.read_bytes()
    result = function_cli("catalog", "add", url)
    assert result.exit_code == 1 and "install_allowed" in result.output
    assert config.read_bytes() == original


@pytest.mark.parametrize("source, message", [
    ("{url: https://old.test, priority: invalid}", "priority"),
    ("{url: http://old.test}", "HTTPS"),
    ("{install_allowed: 2}", "install_allowed"),
])
def test_add_validates_project_config_even_with_override(
    function_cli, project_dir, monkeypatch, source, message,
):
    monkeypatch.setenv("SPECKIT_FUNCTION_CATALOG_URL", "https://override.test")
    config = project_dir / ".specify/function-catalogs.yml"
    config.write_text(f"catalogs:\n  - {source}\n")
    original = config.read_bytes()
    result = function_cli("catalog", "add", "https://new.test")
    assert result.exit_code == 1 and message in result.output
    assert config.read_bytes() == original


def test_add_preserves_discovery_only_sources(function_cli, project_dir):
    config = project_dir / ".specify/function-catalogs.yml"
    config.write_text("""catalogs:
  - {url: https://first.test, install_allowed: "no"}
  - {url: https://second.test}
""")
    assert function_cli("catalog", "add", "https://new.test").exit_code == 0
    sources = yaml.safe_load(config.read_text())["catalogs"]
    assert sources[0]["install_allowed"] == "no"
    assert "install_allowed" not in sources[1]
    assert sources[2]["install_allowed"] is True
    result = function_cli("catalog", "list")
    assert result.exit_code == 0, result.output
    assert result.output.count("discovery only") == 2
