"""Catalog details and installed metadata."""

from .helpers import write_package


def test_versions_list_current_first(function_cli, catalog_server):
    result = function_cli("info", "text", "--versions")
    assert result.exit_code == 0, result.output
    assert result.output.index("2.0.0 (current)") < result.output.index("1.0.0")
    assert "specify workflow function add text" in function_cli("info", "text").output
    assert function_cli("info", "missing").exit_code == 1


def test_installed_info_is_offline(function_cli, catalog_server, tmp_path):
    _, calls, _ = catalog_server
    src = write_package(tmp_path / "source", "text", version="3.0")
    assert function_cli("add", "text", "--dev", str(src)).exit_code == 0
    result = function_cli("info", "text")
    assert result.exit_code == 0 and "3.0" in result.output and "local" in result.output
    assert calls == []


def test_installed_catalog_metadata_is_offline(function_cli, catalog_server):
    _, calls, _ = catalog_server
    assert function_cli("add", "text").exit_code == 0
    calls.clear()
    result = function_cli("info", "text")
    assert result.exit_code == 0 and "env-override" in result.output
    assert "Installed" in result.output and not calls
