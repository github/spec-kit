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


    def test_remove_legacy_padded_and_blank_names_by_displayed_name(self, tmp_path):
        """Legacy padded or blank entries can be removed using the name shown by catalog list."""
        project = self._make_project(tmp_path)
        config_path = project / ".specify" / "extension-catalogs.yml"
        config_path.write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        {"name": "   ", "url": "https://example.com/first.json"},
                        {"name": " team ", "url": "https://example.com/team.json"},
                        {"name": "keep", "url": "https://example.com/keep.json"},
                    ]
                }
            ),
            encoding="utf-8",
        )

        remove_blank = self._invoke(["extension", "catalog", "remove", "catalog-1"], project)
        assert remove_blank.exit_code == 0, remove_blank.output
        remaining = yaml.safe_load(config_path.read_text(encoding="utf-8"))["catalogs"]
        assert [entry["url"] for entry in remaining] == [
            "https://example.com/team.json",
            "https://example.com/keep.json",
        ]

        remove_padded = self._invoke(["extension", "catalog", "remove", "team"], project)
        assert remove_padded.exit_code == 0, remove_padded.output
        remaining = yaml.safe_load(config_path.read_text(encoding="utf-8"))["catalogs"]
        assert [entry["url"] for entry in remaining] == ["https://example.com/keep.json"]

    def test_remove_last_usable_entry_preserves_remaining_blank_url_rows(
        self, tmp_path, monkeypatch
    ):
        """Removing the last usable catalog preserves remaining blank-URL rows and metadata."""
        project = self._make_project(tmp_path)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.delenv("SPECKIT_CATALOG_URL", raising=False)

        config_path = project / ".specify" / "extension-catalogs.yml"
        config_path.write_text(
            yaml.safe_dump(
                {
                    "metadata": {"owner": "platform"},
                    "catalogs": [
                        {"name": "legacy", "url": "   "},
                        {"name": "team", "url": "https://example.com/team.json"},
                    ],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        remove = self._invoke(["extension", "catalog", "remove", "team"], project)
        assert remove.exit_code == 0, remove.output
        assert config_path.exists()
        assert "Project catalog override removed" not in _normalize_cli_output(
            remove.output
        )
        saved = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert saved == {
            "metadata": {"owner": "platform"},
            "catalogs": [{"name": "legacy", "url": "   "}],
        }

    @pytest.mark.parametrize(
        ("field", "target"),
        [
            ("name", "team"),
            ("url", "does-not-exist"),
        ],
    )
    def test_remove_rejects_collection_valued_fields_without_expanding_yaml_aliases(
        self, tmp_path, field, target
    ):
        """Collection-valued names/URLs (including YAML alias bombs) are rejected before str()."""
        project = self._make_project(tmp_path)
        config_path = project / ".specify" / "extension-catalogs.yml"
        alias_lines = ["aliases:", "  a0: &a0 [x, x]"]
        for i in range(1, 22):
            alias_lines.append(f"  a{i}: &a{i} [*a{i - 1}, *a{i - 1}]")
        entry_lines = (
            ["catalogs:", "  - name: *a21", "    url: https://example.com/team.json"]
            if field == "name"
            else ["catalogs:", "  - name: team", "    url: *a21"]
        )
        original = ("\n".join(alias_lines + entry_lines) + "\n").encode("utf-8")
        config_path.write_bytes(original)

        result = self._invoke(["extension", "catalog", "remove", target], project)

        assert result.exit_code == 1, result.output
        assert config_path.read_bytes() == original
        output = _normalize_cli_output(result.output)
        assert f"Invalid catalog entry at index 0: '{field}' must be a scalar value, got list" in output
        assert "Removed catalog" not in output

    def test_remove_deletes_unique_exact_name_row_with_malformed_url_without_stringifying(
        self, tmp_path
    ):
        """A uniquely named row with a collection-valued URL can be deleted by exact name."""
        project = self._make_project(tmp_path)
        config_path = project / ".specify" / "extension-catalogs.yml"
        alias_lines = ["aliases:", "  a0: &a0 [x, x]"]
        for i in range(1, 22):
            alias_lines.append(f"  a{i}: &a{i} [*a{i - 1}, *a{i - 1}]")
        alias_lines.extend(["catalogs:", "  - name: broken", "    url: *a21"])
        config_path.write_text("\n".join(alias_lines) + "\n", encoding="utf-8")

        removed_bomb = self._invoke(["extension", "catalog", "remove", "broken"], project)
        assert removed_bomb.exit_code == 0, removed_bomb.output
        assert not config_path.exists()
        assert "Removed catalog 'broken'" in _normalize_cli_output(removed_bomb.output)

        config_path.write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        {"name": "team", "url": ["https://bad.example.com"]},
                        {"name": " team ", "url": "https://example.com/padded.json"},
                    ]
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        removed_exact = self._invoke(["extension", "catalog", "remove", "team"], project)
        assert removed_exact.exit_code == 0, removed_exact.output
        assert yaml.safe_load(config_path.read_text(encoding="utf-8"))["catalogs"] == [
            {"name": " team ", "url": "https://example.com/padded.json"}
        ]

    @pytest.mark.parametrize(
        ("entries", "target", "expected_index"),
        [
            ([{"name": " broken ", "url": ["https://bad.example.com"]}], "broken", 0),
            (
                [
                    {"name": "broken", "url": ["https://bad-1.example.com"]},
                    {"name": "broken", "url": ["https://bad-2.example.com"]},
                ],
                "broken",
                0,
            ),
            (
                [
                    {"name": "team", "url": ["https://bad.example.com"]},
                    {"name": "team", "url": "https://example.com/team.json"},
                ],
                "team",
                0,
            ),
            (
                [
                    {"name": "team", "url": "https://example.com/team.json"},
                    {"name": "team", "url": ["https://bad.example.com"]},
                ],
                "team",
                1,
            ),
            (
                [
                    {"name": "team", "url": "   "},
                    {"name": "team", "url": ["https://bad.example.com"]},
                ],
                "team",
                1,
            ),
        ],
    )
    def test_remove_rejects_malformed_url_when_not_uniquely_matched_by_exact_name(
        self, tmp_path, entries, target, expected_index
    ):
        """Padded-only or duplicate (including mixed-validity) exact-name rows with malformed URLs remain rejected."""
        project = self._make_project(tmp_path)
        config_path = project / ".specify" / "extension-catalogs.yml"
        original = yaml.safe_dump({"catalogs": entries}, sort_keys=False).encode("utf-8")
        config_path.write_bytes(original)

        result = self._invoke(["extension", "catalog", "remove", target], project)

        assert result.exit_code == 1, result.output
        assert config_path.read_bytes() == original
        output = _normalize_cli_output(result.output)
        assert (
            f"Invalid catalog entry at index {expected_index}: 'url' must be a scalar value, got list"
            in output
        )
        assert "Removed catalog" not in output

    def test_remove_prefers_exact_raw_name_over_padded_collision(self, tmp_path):
        """Removing ' team ' or 'team' removes only the exact stored name when both exist."""
        project = self._make_project(tmp_path)
        config_path = project / ".specify" / "extension-catalogs.yml"
        config_path.write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        {"name": "team", "url": "https://example.com/exact.json"},
                        {"name": " team ", "url": "https://example.com/padded.json"},
                    ]
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        remove_padded = self._invoke(["extension", "catalog", "remove", " team "], project)
        assert remove_padded.exit_code == 0, remove_padded.output
        assert config_path.exists()
        remaining = yaml.safe_load(config_path.read_text(encoding="utf-8"))["catalogs"]
        assert remaining == [{"name": "team", "url": "https://example.com/exact.json"}]

        config_path.write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        {"name": "team", "url": "https://example.com/exact.json"},
                        {"name": " team ", "url": "https://example.com/padded.json"},
                    ]
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        remove_exact = self._invoke(["extension", "catalog", "remove", "team"], project)
        assert remove_exact.exit_code == 0, remove_exact.output
        assert config_path.exists()
        remaining = yaml.safe_load(config_path.read_text(encoding="utf-8"))["catalogs"]
        assert remaining == [{"name": " team ", "url": "https://example.com/padded.json"}]

    def test_remove_prefers_exact_raw_name_over_blank_fallback_collision(self, tmp_path):
        """Removing 'catalog-1' does not also delete a blank-name entry that falls back to catalog-1."""
        project = self._make_project(tmp_path)
        config_path = project / ".specify" / "extension-catalogs.yml"
        config_path.write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        {"name": "   ", "url": "https://example.com/blank.json"},
                        {"name": "catalog-1", "url": "https://example.com/explicit.json"},
                    ]
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        result = self._invoke(["extension", "catalog", "remove", "catalog-1"], project)
        assert result.exit_code == 0, result.output
        assert config_path.exists()
        remaining = yaml.safe_load(config_path.read_text(encoding="utf-8"))["catalogs"]
        assert remaining == [{"name": "   ", "url": "https://example.com/blank.json"}]

    @pytest.mark.parametrize(
        ("entries", "target"),
        [
            (
                [
                    {"name": " team", "url": "https://example.com/leading.json"},
                    {"name": "team ", "url": "https://example.com/trailing.json"},
                ],
                "team",
            ),
            (
                [
                    {"name": "   ", "url": "https://example.com/blank.json"},
                    {"name": " catalog-1 ", "url": "https://example.com/padded-explicit.json"},
                ],
                "catalog-1",
            ),
        ],
    )
    def test_remove_rejects_ambiguous_displayed_name_matches(
        self, tmp_path, entries, target
    ):
        """Ambiguous displayed-name matches fail without modifying or pruning config."""
        project = self._make_project(tmp_path)
        config_path = project / ".specify" / "extension-catalogs.yml"
        original = yaml.safe_dump({"catalogs": entries}, sort_keys=False).encode("utf-8")
        config_path.write_bytes(original)

        result = self._invoke(["extension", "catalog", "remove", target], project)

        assert result.exit_code == 1, result.output
        assert config_path.read_bytes() == original
        output = _normalize_cli_output(result.output)
        assert f"Multiple catalog entries match '{target}'" in output
        assert "Removed catalog" not in output

    def test_remove_ignores_blank_url_entry_with_collection_name(self, tmp_path):
        """Blank-URL entries with collection-valued names do not block removing valid catalogs."""
        project = self._make_project(tmp_path)
        config_path = project / ".specify" / "extension-catalogs.yml"
        config_path.write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        {"name": ["legacy"], "url": "   "},
                        {"name": "team", "url": "https://example.com/team.json"},
                    ]
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        result = self._invoke(["extension", "catalog", "remove", "team"], project)

        assert result.exit_code == 0, result.output
        assert config_path.exists()
        remaining = yaml.safe_load(config_path.read_text(encoding="utf-8"))["catalogs"]
        assert remaining == [{"name": ["legacy"], "url": "   "}]
        output = _normalize_cli_output(result.output)
        assert "Removed catalog 'team'" in output

    def test_remove_prefers_listed_entry_over_hidden_blank_url_exact_name(
        self, tmp_path
    ):
        """A listed entry matching by displayed name takes precedence over a hidden blank-URL row."""
        project = self._make_project(tmp_path)
        config_path = project / ".specify" / "extension-catalogs.yml"
        config_path.write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        {"name": "team", "url": "   "},
                        {"name": " team ", "url": "https://example.com/team.json"},
                    ]
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        result = self._invoke(["extension", "catalog", "remove", "team"], project)

        assert result.exit_code == 0, result.output
        assert config_path.exists()
        remaining = yaml.safe_load(config_path.read_text(encoding="utf-8"))["catalogs"]
        assert remaining == [{"name": "team", "url": "   "}]
        output = _normalize_cli_output(result.output)
        assert "Removed catalog 'team'" in output

    def test_remove_succeeds_when_unrelated_valid_url_row_has_collection_name(
        self, tmp_path
    ):
        """A valid-URL entry with a collection-valued name does not block removing an unrelated entry."""
        project = self._make_project(tmp_path)
        config_path = project / ".specify" / "extension-catalogs.yml"
        config_path.write_text(
            yaml.safe_dump(
                {
                    "catalogs": [
                        {"name": ["legacy"], "url": "https://example.com/legacy.json"},
                        {"name": "team", "url": "https://example.com/team.json"},
                    ]
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        result = self._invoke(["extension", "catalog", "remove", "team"], project)

        assert result.exit_code == 0, result.output
        assert config_path.exists()
        remaining = yaml.safe_load(config_path.read_text(encoding="utf-8"))["catalogs"]
        assert remaining == [
            {"name": ["legacy"], "url": "https://example.com/legacy.json"}
        ]
        output = _normalize_cli_output(result.output)
        assert "Removed catalog 'team'" in output
