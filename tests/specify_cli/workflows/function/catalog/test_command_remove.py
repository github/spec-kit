"""Removal uses the priority order printed by list."""

import yaml


def test_remove_by_display_index(function_cli, project_dir, monkeypatch):
    config = project_dir / ".specify/function-catalogs.yml"
    config.write_text("""catalogs:
  - {name: late, url: https://late.test, priority: 5}
  - {name: early, url: https://early.test, priority: 1}
""")
    monkeypatch.setenv("SPECKIT_FUNCTION_CATALOG_URL", "https://env.test")
    assert function_cli("catalog", "remove", "0").exit_code == 1
    monkeypatch.delenv("SPECKIT_FUNCTION_CATALOG_URL")
    result = function_cli("catalog", "remove", "0")
    assert result.exit_code == 0 and "early" in result.output
    assert [s["name"] for s in yaml.safe_load(config.read_text())["catalogs"]] == ["late"]
    assert function_cli("catalog", "remove", "2").exit_code == 1
