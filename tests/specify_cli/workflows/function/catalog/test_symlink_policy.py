"""Project link policy applies to every function catalog configuration command."""

import pytest
import yaml


@pytest.mark.parametrize("command", [("list",), ("add", "https://new.test"), ("remove", "0")])
@pytest.mark.parametrize("case", ["denied", "dangling", "contained", "external"])
def test_config_link_policy(function_cli, project_dir, tmp_path, case, command):
    config = project_dir / ".specify/function-catalogs.yml"
    target = (tmp_path if case == "external" else project_dir) / "sources.yml"
    if case != "denied":
        (project_dir / ".specify/init-options.json").write_text('{"allow_symlinks": true}')
    original = b"catalogs:\n  - {name: first, url: https://first.test}\n"
    if case != "dangling":
        target.write_bytes(original)
    try:
        config.symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege required")
        raise

    result = function_cli("catalog", *command)
    assert config.is_symlink()
    if case == "contained":
        assert result.exit_code == 0, result.output
        urls = [item["url"] for item in yaml.safe_load(target.read_text())["catalogs"]]
        if command[0] == "list":
            assert "first" in result.output and target.read_bytes() == original
        elif command[0] == "add":
            assert urls == ["https://first.test", "https://new.test"]
        else:
            assert urls == []
    else:
        assert result.exit_code == 1 and "Error" in result.output
        if case == "dangling":
            assert not target.exists()
        else:
            assert target.read_bytes() == original
