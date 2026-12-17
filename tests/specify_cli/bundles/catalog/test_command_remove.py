from __future__ import annotations

import io  # noqa: F401
import json  # noqa: F401
from pathlib import Path
from unittest.mock import patch  # noqa: F401

import yaml  # noqa: F401
from typer.testing import CliRunner

from specify_cli import app
from specify_cli.bundles.packager import build_bundle  # noqa: F401
from tests.conftest import strip_ansi  # noqa: F401

runner = CliRunner()


def test_catalog_remove_builtin_is_refused(project: Path):
    result = runner.invoke(app, ["bundle", "catalog", "remove", "default"])
    assert result.exit_code == 1
    assert "built-in" in result.output


def test_catalog_remove_rejects_ambiguous_id_and_url(project: Path):
    target = "https://example.com/private-catalog.json"
    first = runner.invoke(
        app,
        ["bundle", "catalog", "add", "https://example.com/other.json",
         "--id", target, "--priority", "0"],
    )
    second = runner.invoke(
        app, ["bundle", "catalog", "add", target, "--id", "second"]
    )
    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    config = project / ".specify" / "bundle-catalogs.yml"
    original = config.read_bytes()
    assert len(yaml.safe_load(original)["catalogs"]) == 2

    result = runner.invoke(app, ["bundle", "catalog", "remove", target])

    assert result.exit_code == 1, result.output
    assert "Ambiguous" in result.output
    assert "Removed catalog source" not in result.output
    assert target not in result.output
    assert config.read_bytes() == original
