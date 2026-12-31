"""Tests for ``specify extension catalog remove``.

Mirrors ``specify_cli.extensions.catalog.command_remove``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import typer
import yaml

from tests.integrations.test_cli import _normalize_cli_output


class TestExtensionCatalogRemoveValidation:
    """Reject malformed entries before changing the user's catalog config."""

    @pytest.mark.parametrize("invalid_entry", ["unfinished-entry", 0, False, None, []])
    @pytest.mark.parametrize("invalid_index", [0, 1])
    @pytest.mark.parametrize("target", ["keep", "does-not-exist"])
    def test_malformed_entries_preserve_config(
        self, tmp_path, monkeypatch, capsys, invalid_entry, invalid_index, target
    ):
        from specify_cli.extensions import _commands
        from specify_cli.extensions.catalog.command_remove import catalog_remove

        (tmp_path / ".specify").mkdir()
        config_path = tmp_path / ".specify" / "extension-catalogs.yml"
        entries = [{"name": "keep", "url": "https://example.com/team.json"}]
        entries.insert(invalid_index, invalid_entry)
        original = (
            "# Local settings: café\n"
            + yaml.safe_dump({"catalogs": entries, "metadata": "keep me"})
        ).replace("\n", "\r\n").encode("utf-8")
        config_path.write_bytes(original)
        monkeypatch.setattr(_commands, "_require_specify_project", lambda: tmp_path)

        with pytest.raises(typer.Exit) as exc_info:
            catalog_remove(target)

        assert exc_info.value.exit_code == 1
        assert config_path.read_bytes() == original
        output = _normalize_cli_output(capsys.readouterr().out)
        assert f"Invalid catalog entry at index {invalid_index}" in output
        assert f"expected a mapping, got {type(invalid_entry).__name__}" in output
        assert "Removed catalog" not in output


class TestExtensionCatalogRemoveCLI:
    """Integration coverage for the extension catalog command."""

    def _make_project(self, tmp_path):
        project = tmp_path / "proj"
        project.mkdir()
        (project / ".specify").mkdir()
        return project

    def _invoke(self, argv, cwd):
        from typer.testing import CliRunner
        from specify_cli import app

        runner = CliRunner()
        old = os.getcwd()
        try:
            os.chdir(cwd)
            return runner.invoke(app, argv, catch_exceptions=False)
        finally:
            os.chdir(old)

    @pytest.mark.parametrize("target", ["keep", "does-not-exist"])
    def test_remove_malformed_config_in_initialized_project(
        self, tmp_path, target
    ):
        """A real initialized project keeps all config bytes on rejection."""
        project = tmp_path / "initialized"
        project.mkdir()
        initialized = self._invoke(
            [
                "init", "--here", "--integration", "codex",
                "--ignore-agent-tools", "--non-interactive", "--script", "py",
            ],
            project,
        )
        assert initialized.exit_code == 0, initialized.output
        config_path = project / ".specify" / "extension-catalogs.yml"
        original = (
            "# Local settings: café\r\n"
            "catalogs:\r\n"
            "  - name: keep\r\n"
            "    url: https://example.com/team.json\r\n"
            "  - https://example.com/private.json\r\n"
            "metadata: keep me\r\n"
        ).encode("utf-8")
        config_path.write_bytes(original)

        result = self._invoke(["extension", "catalog", "remove", target], project)

        assert result.exit_code == 1, result.output
        assert config_path.read_bytes() == original
        output = _normalize_cli_output(result.output)
        assert "Invalid catalog entry at index 1: expected a mapping, got str" in output
        assert "Removed catalog" not in output

    def test_extension_catalog_remove_rejects_non_mapping_config_root(self, tmp_path):
        project = self._make_project(tmp_path)
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        cfg_path.write_text("- not\n- a\n- mapping\n", encoding="utf-8")

        result = self._invoke(["extension", "catalog", "remove", "demo"], project)

        assert result.exit_code == 1, result.output
        output = _normalize_cli_output(result.output)
        assert "Invalid catalog config .specify/extension-catalogs.yml" in output
        assert "expected a YAML mapping at the root" in output
        assert "AttributeError" not in output

    def test_extension_catalog_remove_escapes_catalog_name_markup(self, tmp_path):
        project = self._make_project(tmp_path)
        catalog_name = "[red]demo[/red]"
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        cfg_path.write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        {
                            "name": catalog_name,
                            "url": "https://example.com/extension-catalog.yml",
                            "priority": 10,
                            "install_allowed": False,
                            "description": "",
                        }
                    ]
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        result = self._invoke(["extension", "catalog", "remove", catalog_name], project)

        assert result.exit_code == 0, result.output
        output = _normalize_cli_output(result.output)
        assert f"Removed catalog '{catalog_name}'" in output

    def test_extension_catalog_remove_final_entry_restores_defaults(
        self, tmp_path, monkeypatch
    ):
        """The loader rejects an empty ``catalogs`` list, so removing the last
        entry must not leave one behind for follow-up commands to trip on."""
        project = self._make_project(tmp_path)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.delenv("SPECKIT_CATALOG_URL", raising=False)

        add = self._invoke(
            [
                "extension",
                "catalog",
                "add",
                "https://only.example.com/catalog.json",
                "--name",
                "only",
            ],
            project,
        )
        assert add.exit_code == 0, add.output

        remove = self._invoke(["extension", "catalog", "remove", "only"], project)
        assert remove.exit_code == 0, remove.output
        assert (
            "Project catalog override removed; user configuration or built-in "
            "defaults will be used." in _normalize_cli_output(remove.output)
        )

        listing = self._invoke(["extension", "catalog", "list"], project)
        assert listing.exit_code == 0, listing.output
        output = _normalize_cli_output(listing.output)
        assert "default (priority 1)" in output
        assert "community (priority 2)" in output
        assert "Using built-in default catalog stack" in output
        assert not (project / ".specify" / "extension-catalogs.yml").exists()

    def test_extension_catalog_remove_final_entry_falls_back_to_user_config(
        self, tmp_path, monkeypatch
    ):
        project = self._make_project(tmp_path)
        home = tmp_path / "home"
        (home / ".specify").mkdir(parents=True)
        (home / ".specify" / "extension-catalogs.yml").write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        {
                            "name": "user-catalog",
                            "url": "https://user.example.com/catalog.json",
                            "priority": 5,
                            "install_allowed": True,
                            "description": "",
                        }
                    ]
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        monkeypatch.delenv("SPECKIT_CATALOG_URL", raising=False)

        add = self._invoke(
            [
                "extension",
                "catalog",
                "add",
                "https://only.example.com/catalog.json",
                "--name",
                "only",
            ],
            project,
        )
        assert add.exit_code == 0, add.output

        remove = self._invoke(["extension", "catalog", "remove", "only"], project)
        assert remove.exit_code == 0, remove.output

        listing = self._invoke(["extension", "catalog", "list"], project)
        assert listing.exit_code == 0, listing.output
        output = _normalize_cli_output(listing.output)
        assert "user-catalog (priority 5)" in output
        assert "Config: ~/.specify/extension-catalogs.yml" in output
        assert "only (priority" not in output
        assert "default (priority 1)" not in output

    def test_extension_catalog_remove_final_entry_notes_env_catalog_precedence(
        self, tmp_path, monkeypatch
    ):
        project = self._make_project(tmp_path)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.setenv("SPECKIT_CATALOG_URL", "https://env.example.com/catalog.json")

        add = self._invoke(
            [
                "extension",
                "catalog",
                "add",
                "https://only.example.com/catalog.json",
                "--name",
                "only",
            ],
            project,
        )
        assert add.exit_code == 0, add.output

        remove = self._invoke(["extension", "catalog", "remove", "only"], project)
        assert remove.exit_code == 0, remove.output
        output = _normalize_cli_output(remove.output)
        assert (
            "Project catalog override removed; the SPECKIT_CATALOG_URL environment "
            "variable still takes precedence." in output
        )
        assert "built-in defaults will be used" not in output

        listing = self._invoke(["extension", "catalog", "list"], project)
        assert listing.exit_code == 0, listing.output
        output = _normalize_cli_output(listing.output)
        assert "https://env.example.com/catalog.json" in output
        assert "Catalog configured via SPECKIT_CATALOG_URL environment variable." in output

    def test_extension_catalog_remove_final_entry_reports_unlink_failure(
        self, tmp_path, monkeypatch
    ):
        project = self._make_project(tmp_path)
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        cfg_path.write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        {
                            "name": "only",
                            "url": "https://only.example.com/catalog.json",
                            "priority": 10,
                            "install_allowed": False,
                            "description": "",
                        }
                    ]
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        before = cfg_path.read_text(encoding="utf-8")

        def fail_unlink(self, *args, **kwargs):
            raise OSError("simulated unlink failure")

        monkeypatch.setattr(Path, "unlink", fail_unlink)
        result = self._invoke(["extension", "catalog", "remove", "only"], project)

        assert result.exit_code == 1, result.output
        output = _normalize_cli_output(result.output)
        assert (
            "Failed to delete .specify/extension-catalogs.yml: simulated unlink failure"
            in output
        )
        assert "Removed catalog" not in output
        assert cfg_path.read_text(encoding="utf-8") == before

    def test_extension_catalog_remove_keeps_config_with_remaining_entries(
        self, tmp_path
    ):
        project = self._make_project(tmp_path)
        keep = {
            "name": "keep",
            "url": "https://keep.example.com/catalog.json",
            "priority": 20,
            "install_allowed": False,
            "description": "",
        }
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        cfg_path.write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        {
                            "name": "drop",
                            "url": "https://drop.example.com/catalog.json",
                            "priority": 10,
                            "install_allowed": False,
                            "description": "",
                        },
                        keep,
                    ]
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        result = self._invoke(["extension", "catalog", "remove", "drop"], project)

        assert result.exit_code == 0, result.output
        assert "Project catalog override removed" not in _normalize_cli_output(
            result.output
        )
        assert yaml.safe_load(cfg_path.read_text(encoding="utf-8")) == {
            "catalogs": [keep]
        }

    def test_extension_catalog_remove_uses_generated_name_from_list(
        self, tmp_path, monkeypatch
    ):
        """Unnamed entries shown as ``catalog-N`` in list can be removed by that name."""
        project = self._make_project(tmp_path)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.delenv("SPECKIT_CATALOG_URL", raising=False)

        team = {
            "name": "team",
            "url": "https://example.com/team.json",
            "priority": 9,
        }
        extra = {
            "url": "https://example.com/extra.json",
            "priority": 1,
        }
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        cfg_path.write_text(
            yaml.safe_dump({"catalogs": [team, extra]}, sort_keys=False),
            encoding="utf-8",
        )

        listing = self._invoke(["extension", "catalog", "list"], project)
        assert listing.exit_code == 0, listing.output
        assert "catalog-2 (priority 1)" in _normalize_cli_output(listing.output)

        remove = self._invoke(["extension", "catalog", "remove", "catalog-2"], project)
        assert remove.exit_code == 0, remove.output
        assert "Removed catalog 'catalog-2'" in _normalize_cli_output(remove.output)
        assert yaml.safe_load(cfg_path.read_text(encoding="utf-8")) == {
            "catalogs": [team]
        }

    def test_extension_catalog_remove_generated_name_skips_empty_url_entries(
        self, tmp_path
    ):
        """Empty-URL entries do not shift generated ``catalog-N`` numbering."""
        project = self._make_project(tmp_path)
        team = {"name": "team", "url": "https://example.com/team.json"}
        no_url = {"name": "placeholder", "url": ""}
        extra = {"url": "https://example.com/extra.json"}
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        cfg_path.write_text(
            yaml.safe_dump({"catalogs": [team, no_url, extra]}, sort_keys=False),
            encoding="utf-8",
        )

        remove = self._invoke(["extension", "catalog", "remove", "catalog-2"], project)
        assert remove.exit_code == 0, remove.output
        assert yaml.safe_load(cfg_path.read_text(encoding="utf-8")) == {
            "catalogs": [team, no_url]
        }

    def test_extension_catalog_remove_rejects_explicit_and_generated_collision(
        self, tmp_path
    ):
        """Ambiguous explicit vs generated ``catalog-N`` names fail without mutating config."""
        project = self._make_project(tmp_path)
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        original = yaml.safe_dump(
            {
                "catalogs": [
                    {"name": "catalog-2", "url": "https://example.com/first.json"},
                    {"url": "https://example.com/second.json"},
                ]
            },
            sort_keys=False,
        ).encode("utf-8")
        cfg_path.write_bytes(original)

        remove = self._invoke(["extension", "catalog", "remove", "catalog-2"], project)
        assert remove.exit_code == 1, remove.output
        output = _normalize_cli_output(remove.output)
        assert "ambiguous" in output
        assert "Removed catalog" not in output
        assert cfg_path.read_bytes() == original

    def test_extension_catalog_remove_empty_name_does_not_match_unnamed_empty_url(
        self, tmp_path
    ):
        """Passing an empty target name must not delete an unnamed empty-URL entry."""
        project = self._make_project(tmp_path)
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        original = yaml.safe_dump(
            {"catalogs": [{"url": ""}]},
            sort_keys=False,
        ).encode("utf-8")
        cfg_path.write_bytes(original)

        remove = self._invoke(["extension", "catalog", "remove", ""], project)
        assert remove.exit_code == 1, remove.output
        assert "Catalog '' not found." in _normalize_cli_output(remove.output)
        assert cfg_path.read_bytes() == original

    @pytest.mark.parametrize(
        ("invalid_url", "expected_type"),
        [
            (["https://example.com/a.json"], "list"),
            ({"nested": "value"}, "dict"),
        ],
    )
    def test_extension_catalog_remove_rejects_collection_url_without_mutation(
        self, tmp_path, invalid_url, expected_type
    ):
        """Collection-valued URLs are rejected before str() expansion."""
        project = self._make_project(tmp_path)
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        original = yaml.safe_dump(
            {
                "catalogs": [
                    {"name": "keep", "url": invalid_url},
                ]
            },
            sort_keys=False,
        ).encode("utf-8")
        cfg_path.write_bytes(original)

        remove = self._invoke(["extension", "catalog", "remove", "keep"], project)
        assert remove.exit_code == 1, remove.output
        output = _normalize_cli_output(remove.output)
        assert (
            f"Invalid catalog entry at index 0: expected a scalar URL, got {expected_type}"
            in output
        )
        assert "Removed catalog" not in output
        assert cfg_path.read_bytes() == original

    @pytest.mark.parametrize(
        ("invalid_name", "expected_type"),
        [
            (["team"], "list"),
            ({"nested": "team"}, "dict"),
        ],
    )
    @pytest.mark.parametrize("url_value", ["https://example.com/a.json", ""])
    def test_extension_catalog_remove_rejects_collection_name_without_mutation(
        self, tmp_path, invalid_name, expected_type, url_value
    ):
        """Collection-valued names are rejected before str() expansion."""
        project = self._make_project(tmp_path)
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        original = yaml.safe_dump(
            {
                "catalogs": [
                    {"name": invalid_name, "url": url_value},
                    {"name": "keep", "url": "https://example.com/keep.json"},
                ]
            },
            sort_keys=False,
        ).encode("utf-8")
        cfg_path.write_bytes(original)

        remove = self._invoke(["extension", "catalog", "remove", "keep"], project)
        assert remove.exit_code == 1, remove.output
        output = _normalize_cli_output(remove.output)
        assert (
            f"Invalid catalog entry at index 0: expected a scalar name, got {expected_type}"
            in output
        )
        assert "Removed catalog" not in output
        assert cfg_path.read_bytes() == original

    def test_extension_catalog_remove_rejects_distinct_names_normalizing_identically(
        self, tmp_path
    ):
        """Distinct explicit names that normalize to the same value fail safely."""
        project = self._make_project(tmp_path)
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        original = yaml.safe_dump(
            {
                "catalogs": [
                    {"name": "team", "url": "https://example.com/a.json"},
                    {"name": " team ", "url": "https://example.com/b.json"},
                ]
            },
            sort_keys=False,
        ).encode("utf-8")
        cfg_path.write_bytes(original)

        remove = self._invoke(["extension", "catalog", "remove", "team"], project)
        assert remove.exit_code == 1, remove.output
        output = _normalize_cli_output(remove.output)
        assert "ambiguous" in output
        assert "Removed catalog" not in output
        assert cfg_path.read_bytes() == original

    def test_extension_catalog_remove_rejects_new_surviving_generated_collision(
        self, tmp_path
    ):
        """Removing an earlier catalog must not renumber a survivor into an explicit name."""
        project = self._make_project(tmp_path)
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        original = yaml.safe_dump(
            {
                "catalogs": [
                    {"url": "https://example.com/a.json"},
                    {"name": "catalog-2", "url": "https://example.com/b.json"},
                    {"url": "https://example.com/c.json"},
                ]
            },
            sort_keys=False,
        ).encode("utf-8")
        cfg_path.write_bytes(original)

        remove = self._invoke(["extension", "catalog", "remove", "catalog-1"], project)
        assert remove.exit_code == 1, remove.output
        output = _normalize_cli_output(remove.output)
        assert "Removing catalog 'catalog-1' would make surviving catalog names ambiguous" in output
        assert "'catalog-2'" in output
        assert "Give unnamed entries distinct explicit 'name' values" in output
        assert "rename the conflicting explicit entry" in output
        assert "remove the conflicting explicit entry" not in output
        assert "Removed catalog" not in output
        assert cfg_path.read_bytes() == original

    def test_extension_catalog_remove_allows_removing_explicit_conflicting_entry(
        self, tmp_path
    ):
        """Removing explicit ``catalog-2`` succeeds when survivors stay uniquely named."""
        project = self._make_project(tmp_path)
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        first = {"url": "https://example.com/a.json"}
        third = {"url": "https://example.com/c.json"}
        cfg_path.write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        first,
                        {"name": "catalog-2", "url": "https://example.com/b.json"},
                        third,
                    ]
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        remove = self._invoke(["extension", "catalog", "remove", "catalog-2"], project)
        assert remove.exit_code == 0, remove.output
        assert "Removed catalog 'catalog-2'" in _normalize_cli_output(remove.output)
        assert yaml.safe_load(cfg_path.read_text(encoding="utf-8")) == {
            "catalogs": [first, third]
        }

    def test_extension_catalog_remove_rejects_new_collision_with_empty_url_entry(
        self, tmp_path
    ):
        """Shifting an unnamed active entry into an empty-URL entry's explicit name fails safely."""
        project = self._make_project(tmp_path)
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        original = yaml.safe_dump(
            {
                "catalogs": [
                    {"name": "first", "url": "https://example.com/a.json"},
                    {"name": "catalog-1", "url": ""},
                    {"url": "https://example.com/b.json"},
                ]
            },
            sort_keys=False,
        ).encode("utf-8")
        cfg_path.write_bytes(original)

        remove = self._invoke(["extension", "catalog", "remove", "first"], project)
        assert remove.exit_code == 1, remove.output
        output = _normalize_cli_output(remove.output)
        assert "'catalog-1'" in output
        assert "ambiguous" in output
        assert "Give unnamed entries distinct explicit 'name' values" in output
        assert "remove the conflicting explicit entry" not in output
        assert "Removed catalog" not in output
        assert cfg_path.read_bytes() == original

    def test_extension_catalog_remove_allows_unrelated_removal_with_existing_collision(
        self, tmp_path
    ):
        """A pre-existing unrelated generated collision does not block removing another entry."""
        project = self._make_project(tmp_path)
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        first = {"url": "https://example.com/a.json"}
        second = {"name": "catalog-1", "url": "https://example.com/b.json"}
        cfg_path.write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        first,
                        second,
                        {"name": "drop", "url": "https://example.com/drop.json"},
                    ]
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        remove = self._invoke(["extension", "catalog", "remove", "drop"], project)
        assert remove.exit_code == 0, remove.output
        assert "Removed catalog 'drop'" in _normalize_cli_output(remove.output)
        assert yaml.safe_load(cfg_path.read_text(encoding="utf-8")) == {
            "catalogs": [first, second]
        }

    def test_extension_catalog_remove_rejects_new_generated_collision_with_duplicate_explicit_names(
        self, tmp_path
    ):
        """Even if explicit ``catalog-2`` was already duplicated, shifting an unnamed entry into it fails."""
        project = self._make_project(tmp_path)
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        original = yaml.safe_dump(
            {
                "catalogs": [
                    {"url": "https://example.com/a.json"},
                    {"name": "catalog-2", "url": "https://example.com/b.json"},
                    {"url": "https://example.com/c.json"},
                    {"name": "catalog-2", "url": "https://example.com/d.json"},
                ]
            },
            sort_keys=False,
        ).encode("utf-8")
        cfg_path.write_bytes(original)

        remove = self._invoke(["extension", "catalog", "remove", "catalog-1"], project)
        assert remove.exit_code == 1, remove.output
        output = _normalize_cli_output(remove.output)
        assert "'catalog-2'" in output
        assert "ambiguous" in output
        assert "Give unnamed entries distinct explicit 'name' values" in output
        assert "remove the conflicting explicit entry" not in output
        assert "Removed catalog" not in output
        assert cfg_path.read_bytes() == original

    def test_extension_catalog_remove_rejects_unique_survivor_joining_existing_collision(
        self, tmp_path
    ):
        """A previously unique survivor shifting into an already-colliding name fails safely."""
        project = self._make_project(tmp_path)
        cfg_path = project / ".specify" / "extension-catalogs.yml"
        original = yaml.safe_dump(
            {
                "catalogs": [
                    {"url": "https://example.com/a.json"},
                    {"url": "https://example.com/b.json"},
                    {"url": "https://example.com/d.json"},
                    {"name": "catalog-2", "url": "https://example.com/c.json"},
                ]
            },
            sort_keys=False,
        ).encode("utf-8")
        cfg_path.write_bytes(original)

        remove = self._invoke(["extension", "catalog", "remove", "catalog-1"], project)
        assert remove.exit_code == 1, remove.output
        output = _normalize_cli_output(remove.output)
        assert "'catalog-2'" in output
        assert "ambiguous" in output
        assert "Give unnamed entries distinct explicit 'name' values" in output
        assert "remove the conflicting explicit entry" not in output
        assert "Removed catalog" not in output
        assert cfg_path.read_bytes() == original
