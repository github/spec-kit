"""Tests for ``specify extension catalog add``.

Mirrors ``specify_cli.extensions.catalog.command_add``.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from typer.testing import CliRunner

from specify_cli import app
from specify_cli.extensions import (
    ExtensionCatalog,
    ValidationError,
)
from tests.integrations.test_cli import _normalize_cli_output


class TestExtensionCatalogAddCLI:
    """CLI tests for ``specify extension catalog add``."""

    def test_catalog_add_is_idempotent_for_identical_entry(self, tmp_path):
        project_dir = tmp_path / "test-project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()
        args = [
            "extension",
            "catalog",
            "add",
            "https://example.com/catalog.json",
            "--name",
            "community",
        ]

        runner = CliRunner()
        with patch.object(Path, "cwd", return_value=project_dir):
            assert runner.invoke(app, args).exit_code == 0
            config_path = project_dir / ".specify" / "extension-catalogs.yml"
            config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            config["catalogs"][0]["metadata"] = "preserve me"
            config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
            original = config_path.read_bytes()
            assert runner.invoke(app, args).exit_code == 0
            assert config_path.read_bytes() == original
            assert runner.invoke(app, [*args, "--priority", "11"]).exit_code == 1

    def test_catalog_add_rejects_blank_name_without_creating_config(self, tmp_path):
        (tmp_path / ".specify").mkdir()
        with patch.object(Path, "cwd", return_value=tmp_path):
            result = CliRunner().invoke(
                app, ["extension", "catalog", "add", "https://example.com/catalog.json", "--name", "   "],
            )

        assert result.exit_code == 1
        assert "Catalog name must not be blank" in result.output
        assert not (tmp_path / ".specify" / "extension-catalogs.yml").exists()

    def test_catalog_add_compares_names_as_the_catalog_loader_displays_them(self, tmp_path):
        (tmp_path / ".specify").mkdir()
        config_path = tmp_path / ".specify" / "extension-catalogs.yml"
        runner = CliRunner()
        command = ["extension", "catalog", "add"]
        with patch.object(Path, "cwd", return_value=tmp_path):
            result = runner.invoke(app, [*command, "https://example.com/a.json", "--name", " team "])
            assert result.exit_code == 0, result.output
            config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            assert config["catalogs"][0]["name"] == "team"

            # Older versions could write the padded spelling to the config.
            config["catalogs"][0]["name"] = " team "
            config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
            original = config_path.read_bytes()
            identical = runner.invoke(app, [*command, "https://example.com/a.json", "--name", "team"])
            duplicate = runner.invoke(app, [*command, "https://example.com/b.json", "--name", "team"])

        assert identical.exit_code == 0, identical.output
        assert duplicate.exit_code == 1, duplicate.output
        assert config_path.read_bytes() == original

    def test_catalog_add_detects_legacy_blank_name_by_display_fallback(self, tmp_path):
        (tmp_path / ".specify").mkdir()
        config_path = tmp_path / ".specify" / "extension-catalogs.yml"
        config_path.write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        {
                            "name": "   ",
                            "url": "https://example.com/a.json",
                            "priority": 10,
                            "install_allowed": False,
                            "description": "",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        original = config_path.read_bytes()
        runner = CliRunner()
        command = ["extension", "catalog", "add"]
        with patch.object(Path, "cwd", return_value=tmp_path):
            identical = runner.invoke(
                app, [*command, "https://example.com/a.json", "--name", "catalog-1"]
            )
            conflict = runner.invoke(
                app, [*command, "https://example.com/b.json", "--name", "catalog-1"]
            )

        assert identical.exit_code == 0, identical.output
        assert conflict.exit_code == 1, conflict.output
        assert config_path.read_bytes() == original

    def test_catalog_add_escapes_url_markup(self, tmp_path):
        """Catalog add should render user-supplied URLs literally."""
        from specify_cli import app

        project_dir = tmp_path / "test-project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        url = "https://example.com/[red]catalog[/red].json"

        runner = CliRunner()
        with patch.object(Path, "cwd", return_value=project_dir):
            result = runner.invoke(
                app,
                [
                    "extension",
                    "catalog",
                    "add",
                    url,
                    "--name",
                    "community",
                ],
                catch_exceptions=True,
            )

        assert result.exit_code == 0, result.output
        assert f"URL: {url}" in result.output

    def test_catalog_add_escapes_config_saved_path_markup(self, tmp_path):
        """Catalog add's saved-path label should render literally under Rich."""
        from specify_cli import app

        project_dir = tmp_path / "test-project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        display_path = "project[red]/.specify/extension-catalogs.yml"

        runner = CliRunner()
        with patch.object(Path, "cwd", return_value=project_dir), \
             patch("specify_cli.extensions._commands._display_project_path", return_value=display_path):
            result = runner.invoke(
                app,
                [
                    "extension",
                    "catalog",
                    "add",
                    "https://example.com/catalog.json",
                    "--name",
                    "community",
                ],
                catch_exceptions=True,
            )

        assert result.exit_code == 0, result.output
        assert f"Config saved to {display_path}" in result.output

    def test_catalog_add_escapes_config_read_exception_markup(self, tmp_path):
        """Catalog config parse errors can include user-controlled file content."""
        from typer.testing import CliRunner
        from specify_cli import app

        project_dir = tmp_path / "test-project"
        project_dir.mkdir()
        specify_dir = project_dir / ".specify"
        specify_dir.mkdir()
        (specify_dir / "extension-catalogs.yml").write_text("[red]bad[/red]", encoding="utf-8")

        runner = CliRunner()
        with patch.object(Path, "cwd", return_value=project_dir), \
             patch(
                 "specify_cli.extensions._commands.yaml.safe_load",
                 side_effect=yaml.YAMLError("bad [red]catalog[/red] yaml"),
             ):
            result = runner.invoke(
                app,
                [
                    "extension",
                    "catalog",
                    "add",
                    "https://example.com/catalog.json",
                    "--name",
                    "community",
                ],
                catch_exceptions=True,
            )

        assert result.exit_code == 1, result.output
        assert "bad [red]catalog[/red]" in result.output
        assert "yaml" in result.output

    def test_catalog_add_escapes_url_validation_exception_markup(self, tmp_path):
        """URL validation errors may include user-controlled URL text."""
        from specify_cli import app

        project_dir = tmp_path / "test-project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        runner = CliRunner()
        with patch.object(Path, "cwd", return_value=project_dir), \
             patch.object(
                 ExtensionCatalog,
                 "_validate_catalog_url",
                 side_effect=ValidationError("bad [red]url[/red]"),
             ):
            result = runner.invoke(
                app,
                [
                    "extension",
                    "catalog",
                    "add",
                    "https://example.com/[red]catalog[/red].json",
                    "--name",
                    "community",
                ],
                catch_exceptions=True,
            )

        assert result.exit_code == 1, result.output
        assert "bad [red]url[/red]" in result.output

class TestExtensionCatalogAddIntegrationCLI:
    """Integration coverage for the extension catalog command."""

    def _make_project(self, tmp_path):
        project = tmp_path / "proj"
        project.mkdir()
        (project / ".specify").mkdir()
        return project

    def _invoke(self, argv, cwd):

        runner = CliRunner()
        old = os.getcwd()
        try:
            os.chdir(cwd)
            return runner.invoke(app, argv, catch_exceptions=False)
        finally:
            os.chdir(old)

    def test_extension_catalog_add_rejects_non_mapping_config_root(self, tmp_path):
        project = self._make_project(tmp_path)
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        cfg_path.write_text("- not\n- a\n- mapping\n", encoding="utf-8")

        result = self._invoke([
            "extension", "catalog", "add",
            "https://example.com/extension-catalog.yml",
            "--name", "demo-extensions",
        ], project)

        assert result.exit_code == 1, result.output
        output = _normalize_cli_output(result.output)
        assert "Invalid catalog config .specify/extension-catalogs.yml" in output
        assert "expected a YAML mapping at the root" in output
        assert "AttributeError" not in output

    def test_extension_catalog_add_escapes_catalog_name_markup(self, tmp_path):
        project = self._make_project(tmp_path)
        catalog_name = "[red]demo[/red]"

        result = self._invoke([
            "extension", "catalog", "add",
            "https://example.com/extension-catalog.yml",
            "--name", catalog_name,
        ], project)

        assert result.exit_code == 0, result.output
        output = _normalize_cli_output(result.output)
        assert f"Added catalog '{catalog_name}'" in output

    def test_catalog_add_ignores_legacy_entry_without_url(self, tmp_path):
        project = self._make_project(tmp_path)
        config_path = project / ".specify" / "extension-catalogs.yml"
        config_path.write_text(
            yaml.safe_dump({"catalogs": [{"name": " team ", "url": "   "}]}),
            encoding="utf-8",
        )

        result = self._invoke([
            "extension", "catalog", "add",
            "https://example.com/extension-catalog.yml",
            "--name", "team",
        ], project)

        assert result.exit_code == 0, result.output
        saved = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert [c["url"] for c in saved["catalogs"]] == [
            "   ",
            "https://example.com/extension-catalog.yml",
        ]

    def test_catalog_add_allows_unrelated_entry_with_collection_name(self, tmp_path):
        """An unrelated HTTPS entry with YAML name `[legacy]` accepted by list does not block add."""
        project = self._make_project(tmp_path)
        config_path = project / ".specify" / "extension-catalogs.yml"
        config_path.write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        {
                            "name": ["legacy"],
                            "url": "https://example.com/legacy.json",
                        }
                    ]
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        result = self._invoke([
            "extension", "catalog", "add",
            "https://example.com/extension-catalog.yml",
            "--name", "team",
        ], project)

        assert result.exit_code == 0, result.output
        saved = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert saved["catalogs"] == [
            {"name": ["legacy"], "url": "https://example.com/legacy.json"},
            {
                "name": "team",
                "url": "https://example.com/extension-catalog.yml",
                "priority": 10,
                "install_allowed": False,
                "description": "",
            },
        ]
        listing = self._invoke(["extension", "catalog", "list"], project)
        assert listing.exit_code == 0, listing.output
        assert "team (priority 10)" in _normalize_cli_output(listing.output)

    def test_catalog_add_preserves_explicit_null_url_as_existing_entry(self, tmp_path):
        """Explicit YAML `url: null` is not skipped by the loader and still blocks duplicate adds."""
        project = self._make_project(tmp_path)
        config_path = project / ".specify" / "extension-catalogs.yml"
        original = yaml.safe_dump(
            {"catalogs": [{"name": "team", "url": None}]},
            sort_keys=False,
        ).encode("utf-8")
        config_path.write_bytes(original)

        result = self._invoke([
            "extension", "catalog", "add",
            "https://example.com/extension-catalog.yml",
            "--name", "team",
        ], project)

        assert result.exit_code == 1, result.output
        assert config_path.read_bytes() == original
        output = _normalize_cli_output(result.output)
        assert "A catalog named 'team' already exists." in output

    def test_catalog_add_ignores_blank_url_entry_with_collection_name(self, tmp_path):
        """Blank-URL entries skipped by the loader do not block adding valid catalogs."""
        project = self._make_project(tmp_path)
        config_path = project / ".specify" / "extension-catalogs.yml"
        config_path.write_text(
            yaml.safe_dump(
                {"catalogs": [{"name": ["legacy"], "url": "   "}]},
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        result = self._invoke([
            "extension", "catalog", "add",
            "https://example.com/extension-catalog.yml",
            "--name", "team",
        ], project)

        assert result.exit_code == 0, result.output
        saved = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert saved["catalogs"] == [
            {"name": ["legacy"], "url": "   "},
            {
                "name": "team",
                "url": "https://example.com/extension-catalog.yml",
                "priority": 10,
                "install_allowed": False,
                "description": "",
            },
        ]

    @pytest.mark.parametrize("padded_first", [False, True])
    def test_catalog_add_prefers_exact_stored_name_over_padded_collision_in_either_order(
        self, tmp_path, padded_first
    ):
        """Re-adding identical `team` is a no-op regardless of whether ` team ` appears first."""
        project = self._make_project(tmp_path)
        config_path = project / ".specify" / "extension-catalogs.yml"
        exact_entry = {
            "name": "team",
            "url": "https://example.com/team.json",
            "priority": 10,
            "install_allowed": False,
            "description": "",
        }
        padded_entry = {
            "name": " team ",
            "url": "https://example.com/padded.json",
            "priority": 10,
            "install_allowed": False,
            "description": "",
        }
        entries = [padded_entry, exact_entry] if padded_first else [exact_entry, padded_entry]
        original = yaml.safe_dump({"catalogs": entries}, sort_keys=False).encode("utf-8")
        config_path.write_bytes(original)

        identical = self._invoke(
            [
                "extension",
                "catalog",
                "add",
                "https://example.com/team.json",
                "--name",
                "team",
            ],
            project,
        )
        assert identical.exit_code == 0, identical.output
        assert config_path.read_bytes() == original

        conflict = self._invoke(
            [
                "extension",
                "catalog",
                "add",
                "https://example.com/other.json",
                "--name",
                "team",
            ],
            project,
        )
        assert conflict.exit_code == 1, conflict.output
        assert config_path.read_bytes() == original
        assert "A catalog named 'team' already exists." in _normalize_cli_output(
            conflict.output
        )
