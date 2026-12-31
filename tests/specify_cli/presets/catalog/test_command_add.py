from __future__ import annotations

from pathlib import Path

import pytest
import yaml


class TestPresetCatalogAdd:
    """Test multi-catalog support in PresetCatalog."""

    @pytest.mark.parametrize("name", ["", "   ", "\t"], ids=["empty", "spaces", "tab"])
    @pytest.mark.parametrize("existing_config", [False, True], ids=["absent", "unrelated"])
    def test_catalog_add_rejects_new_blank_name(
        self, project_dir, monkeypatch, name, existing_config
    ):
        from typer.testing import CliRunner

        from specify_cli import app

        config_path = project_dir / ".specify" / "preset-catalogs.yml"
        original = (
            b"# Keep this comment\nmetadata: preserve me\ncatalogs:\n"
            b"  - name: community\n    url: https://example.com/existing.json\n"
            b"    metadata: keep this too\n"
        )
        if existing_config:
            config_path.write_bytes(original)

        with monkeypatch.context() as mp:
            mp.chdir(project_dir)
            result = CliRunner().invoke(
                app,
                ["preset", "catalog", "add", "https://example.com/catalog.json", "--name", name],
            )

        assert result.exit_code == 1, result.output
        assert "Catalog name must not be blank." in result.output
        if existing_config:
            assert config_path.read_bytes() == original
        else:
            assert not config_path.exists()

    @pytest.mark.parametrize("name", ["", "   ", "\t"], ids=["empty", "spaces", "tab"])
    def test_catalog_add_preserves_legacy_blank_noop_and_conflict(
        self, project_dir, monkeypatch, name
    ):
        from typer.testing import CliRunner

        from specify_cli import app

        config_path = project_dir / ".specify" / "preset-catalogs.yml"
        url = "https://example.com/legacy.json"
        config = {
            "metadata": "preserve root metadata",
            "catalogs": [{
                "name": name,
                "url": url,
                "priority": 7,
                "install_allowed": True,
                "description": "Legacy catalog",
                "metadata": "preserve entry metadata",
            }],
        }
        original = ("# Keep legacy formatting\n" + yaml.safe_dump(config, sort_keys=False)).encode()
        config_path.write_bytes(original)
        args = [
            "preset", "catalog", "add", url, "--name", name,
            "--priority", "7", "--install-allowed", "--description", "Legacy catalog",
        ]
        runner = CliRunner()

        with monkeypatch.context() as mp:
            mp.chdir(project_dir)
            result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        assert config_path.read_bytes() == original

        with monkeypatch.context() as mp:
            mp.chdir(project_dir)
            conflict = runner.invoke(app, [*args, "--priority", "8"])
        assert conflict.exit_code == 1, conflict.output
        assert "Warning: A catalog named '" in conflict.output
        assert "' already exists." in conflict.output
        assert "Use 'specify preset catalog remove' first" in conflict.output
        assert "Catalog name must not be blank." not in conflict.output
        assert config_path.read_bytes() == original

    @pytest.mark.parametrize(
        "name", ["community", "  community  ", "[/red]community", "  [/red]community  "],
        ids=["ordinary", "padded", "markup", "padded-markup"],
    )
    def test_catalog_add_preserves_literal_nonblank_name_and_defaults(
        self, project_dir, monkeypatch, name
    ):
        from typer.testing import CliRunner

        from specify_cli import app

        url = "https://example.com/catalog.json"
        with monkeypatch.context() as mp:
            mp.chdir(project_dir)
            result = CliRunner().invoke(
                app, ["preset", "catalog", "add", url, "--name", name]
            )

        assert result.exit_code == 0, result.output
        assert "discovery only" in result.output
        config_path = project_dir / ".specify" / "preset-catalogs.yml"
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert config["catalogs"] == [{
            "name": name, "url": url, "priority": 10,
            "install_allowed": False, "description": "",
        }]

    @pytest.mark.parametrize(
        "url,original,diagnostic",
        [
            ("http://example.com/catalog.json", b"catalogs: [\n", "must use HTTPS"),
            ("https://example.com/catalog.json", b"catalogs: [\n", "Failed to read"),
            ("https://example.com/catalog.json", b"[]\n", "expected a mapping"),
            ("https://example.com/catalog.json", b"catalogs: {}\n", "'catalogs' must be a list"),
        ],
        ids=["invalid-url-before-config", "malformed-yaml", "non-mapping-root", "non-list-catalogs"],
    )
    def test_catalog_add_blank_name_preserves_validation_precedence(
        self, project_dir, monkeypatch, url, original, diagnostic
    ):
        from typer.testing import CliRunner

        from specify_cli import app

        config_path = project_dir / ".specify" / "preset-catalogs.yml"
        config_path.write_bytes(original)
        with monkeypatch.context() as mp:
            mp.chdir(project_dir)
            result = CliRunner().invoke(
                app, ["preset", "catalog", "add", url, "--name", ""]
            )

        assert result.exit_code == 1, result.output
        assert diagnostic in result.output
        assert "Catalog name must not be blank." not in result.output
        assert config_path.read_bytes() == original

    def test_catalog_add_is_idempotent_for_identical_entry(self, project_dir):
        from unittest.mock import patch

        from typer.testing import CliRunner

        from specify_cli import app

        args = [
            "preset",
            "catalog",
            "add",
            "https://example.com/catalog.json",
            "--name",
            "community",
        ]
        runner = CliRunner()
        with patch.object(Path, "cwd", return_value=project_dir):
            assert runner.invoke(app, args).exit_code == 0
            config_path = project_dir / ".specify" / "preset-catalogs.yml"
            config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            config["catalogs"][0]["metadata"] = "preserve me"
            config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
            original = config_path.read_bytes()
            assert runner.invoke(app, args).exit_code == 0
            assert config_path.read_bytes() == original
            assert runner.invoke(app, [*args, "--priority", "11"]).exit_code == 1

    def test_catalog_add_escapes_rich_markup(self, project_dir):
        """`preset catalog add` must not parse the name/url as Rich markup.

        An unbalanced closing tag raised MarkupError *after* the entry was
        already written to preset-catalogs.yml, so the user saw a traceback
        and no confirmation for a catalog that had in fact been added.
        """
        from unittest.mock import patch

        from typer.testing import CliRunner

        from specify_cli import app

        name = "[/red]my-catalog"
        url = "https://example.com/[bold]c.json"
        runner = CliRunner()
        with patch.object(Path, "cwd", return_value=project_dir):
            result = runner.invoke(
                app, ["preset", "catalog", "add", url, "--name", name]
            )
        assert result.exit_code == 0, result.output
        # Rendered verbatim, not swallowed as markup.
        assert name in result.output
        assert url in result.output
        # Only rendering is escaped: the raw values still round-trip to disk.
        config = yaml.safe_load(
            (project_dir / ".specify" / "preset-catalogs.yml").read_text(
                encoding="utf-8"
            )
        )
        assert config["catalogs"][0]["name"] == name
        assert config["catalogs"][0]["url"] == url

    @pytest.mark.parametrize(
        "args",
        [
            [
                "preset",
                "catalog",
                "add",
                "https://example.com/catalog.json",
                "--name",
                "example",
            ],
            ["preset", "catalog", "remove", "example"],
        ],
    )
    def test_catalog_mutation_rejects_non_mapping_config_root(self, project_dir, args):
        from unittest.mock import patch

        from typer.testing import CliRunner

        from specify_cli import app

        config_path = project_dir / ".specify" / "preset-catalogs.yml"
        original = "[]\n"
        config_path.write_text(original, encoding="utf-8")

        with patch.object(Path, "cwd", return_value=project_dir):
            result = CliRunner().invoke(app, args)

        assert result.exit_code == 1
        assert "expected a mapping" in result.output
        assert config_path.read_text(encoding="utf-8") == original
