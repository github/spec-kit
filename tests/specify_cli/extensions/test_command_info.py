"""Tests for ``specify extension info``.

Mirrors ``specify_cli.extensions.command_info``.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from specify_cli import app
from specify_cli.extensions import (
    ExtensionManager,
)
from tests.specify_cli.extensions._helpers import (
    LISTED_COMMAND_NAME_CASES,
    write_listing_project_options,
)


class TestExtensionInfoRendering:
    """Rendering tests for ``specify extension info``."""

    @pytest.mark.parametrize(("installed_version", "compare"), [("1.0", True), ("0.8", False)])
    def test_installed_manifest_uses_its_own_release(self, tmp_path, installed_version, compare):
        from specify_cli.extensions import _commands, command_info

        entry = {
            "id": "example", "name": "Example", "version": "2.0",
            "_catalog_name": "community", "requires": {"speckit_version": ">=9,<10"},
            "releases": {"1.0.0": {
                "requires": {"speckit_version": ">=1,<2"},
                "download_url": "https://example.com/ext.zip", "sha256": "a" * 64,
            }},
        }
        manager = MagicMock()
        manager.list_installed.return_value = [{
            "id": "example", "name": "Example", "version": installed_version,
            "_json_source": {"kind": "catalog", "catalog": "community"},
        }]
        manifest = manager.get_extension.return_value
        manifest.version = installed_version
        manifest.requires_speckit_version = ">=1"
        with (
            patch.object(_commands, "_require_specify_project", return_value=tmp_path),
            patch("specify_cli.extensions.ExtensionManager", return_value=manager),
            patch.object(_commands, "_resolve_catalog_extension", return_value=(entry, None)),
            patch.object(command_info, "_print_extension_info"),
        ):
            result = CliRunner().invoke(app, ["extension", "info", "example"])
        assert result.exit_code == 0, result.output
        output = " ".join(result.output.split())
        assert "manifest has no upper bound" in output
        assert ("catalog and manifest differ" in output) is compare
        assert ">=9,<10" not in output

    @pytest.mark.parametrize(
        ("downloads", "stars", "expected"),
        [(0, 0, False), (12, 3, True)],
    )
    def test_info_omits_unmeasured_statistics(
        self, capsys, downloads, stars, expected
    ):
        from specify_cli.extensions._commands import _print_extension_info

        manager = MagicMock()
        manager.registry.is_installed.return_value = False
        ext_info = {
            "id": "example", "name": "Example", "version": "1.0.0",
            "description": "Example extension", "_catalog_name": "community",
            "downloads": downloads, "stars": stars,
        }
        _print_extension_info(ext_info, manager)
        output = capsys.readouterr().out
        assert ("Statistics:" in output) is expected
        assert ("Downloads:" in output) is expected

    @pytest.mark.parametrize(
        "downloads",
        [
            "1500",          # plain string: crashed the ``:,`` format
            "[/red]foo",      # unbalanced closing tag: raises MarkupError unescaped
            "[bold]x[/bold]",  # balanced tags: would silently restyle the output
        ],
    )
    def test_info_renders_non_numeric_downloads(self, downloads):
        """A non-numeric ``downloads`` from an untrusted catalog must not crash the
        info renderer — neither with 'Cannot specify ',' with 's'' (the ``:,``
        format) nor with a Rich MarkupError (the joined stats are markup)."""
        from specify_cli.extensions._commands import _print_extension_info

        manager = MagicMock()
        manager.registry.is_installed.return_value = False
        ext_info = {
            "name": "Jira", "id": "jira", "version": "1.0.0",
            "description": "desc", "downloads": downloads,  # from catalog JSON
        }
        # Must not raise ValueError or rich.errors.MarkupError.
        _print_extension_info(ext_info, manager)

    def test_info_renders_markup_bearing_stars(self):
        """``stars`` sits in the same joined stats string as ``downloads`` and is
        equally catalog-controlled, so it must be escaped too."""
        from specify_cli.extensions._commands import _print_extension_info

        manager = MagicMock()
        manager.registry.is_installed.return_value = False
        ext_info = {
            "name": "Jira", "id": "jira", "version": "1.0.0",
            "description": "desc", "stars": "[/red]x",
        }
        _print_extension_info(ext_info, manager)  # must not raise MarkupError


class TestExtensionInfoCLI:
    """CLI tests for ``specify extension info``."""

    def test_info_shows_incomplete_catalog_entry(self, incomplete_catalog_entry):
        result = CliRunner().invoke(app, ["extension", "info", "example"])

        assert result.exit_code == 0, result.output
        assert incomplete_catalog_entry in result.output
        assert "ID: example" in result.output

        healthy = CliRunner().invoke(app, ["extension", "info", "healthy"])
        assert healthy.exit_code == 0, healthy.output
        assert "Healthy (v2.0.0)" in healthy.output

    def test_info_discovery_only_shows_candidate_archive_url(self, tmp_path):
        """For a discovery-only entry that carries a ``download_url``, ``info``
        surfaces the candidate archive URL (flagged for vetting) and the vetted
        ``--from`` install guidance, so users have a CLI path to the URL."""
        from unittest.mock import MagicMock

        runner = CliRunner()

        project_dir = tmp_path / "test-project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()
        (project_dir / ".specify" / "extensions").mkdir(parents=True)

        archive_url = "https://example.com/acme-thing-1.0.0.zip"
        mock_catalog = MagicMock()
        mock_catalog.get_extension_info.return_value = {
            "id": "acme-thing",
            "name": "Acme Thing",
            "version": "1.0.0",
            "description": "A thing",
            "download_url": archive_url,
            "_install_allowed": False,
            "_catalog_name": "community",
        }
        mock_catalog.search.return_value = []

        with patch("specify_cli.extensions.ExtensionCatalog", return_value=mock_catalog), \
             patch("specify_cli.extensions.ExtensionManager") as mock_mgr, \
             patch.object(Path, "cwd", return_value=project_dir):
            mock_mgr.return_value.registry.is_installed.return_value = False
            result = runner.invoke(
                app,
                ["extension", "info", "acme-thing"],
                catch_exceptions=True,
            )

        output = " ".join(result.output.split())
        assert "discovery-only" in output
        assert f"Candidate archive (vet before installing): {archive_url}" in output
        assert "specify extension add acme-thing --from <archive-url>" in output

    def test_info_discovery_only_without_url_falls_back(self, tmp_path):
        """A discovery-only entry lacking ``download_url`` still gets vetted
        ``--from`` guidance, without claiming a candidate archive it doesn't
        have."""
        from unittest.mock import MagicMock

        runner = CliRunner()

        project_dir = tmp_path / "test-project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()
        (project_dir / ".specify" / "extensions").mkdir(parents=True)

        mock_catalog = MagicMock()
        mock_catalog.get_extension_info.return_value = {
            "id": "acme-thing",
            "name": "Acme Thing",
            "version": "1.0.0",
            "description": "A thing",
            "_install_allowed": False,
            "_catalog_name": "community",
        }
        mock_catalog.search.return_value = []

        with patch("specify_cli.extensions.ExtensionCatalog", return_value=mock_catalog), \
             patch("specify_cli.extensions.ExtensionManager") as mock_mgr, \
             patch.object(Path, "cwd", return_value=project_dir):
            mock_mgr.return_value.registry.is_installed.return_value = False
            result = runner.invoke(
                app,
                ["extension", "info", "acme-thing"],
                catch_exceptions=True,
            )

        output = " ".join(result.output.split())
        assert "Candidate archive" not in output
        assert "vetted its release archive" in output
        assert "specify extension add acme-thing --from <archive-url>" in output

    def test_info_by_name_tolerates_non_string_catalog_name(self, tmp_path):
        """Display-name resolution must not crash on a non-string catalog name.

        Catalog JSON is user-editable, so ``catalog.search()`` may return an
        entry whose ``name`` is a non-string (e.g. ``name: 123``). The
        display-name filter calls ``.lower()`` on it; without coercion this
        raises ``AttributeError`` and takes down ``extension info``/``add``.
        The entry with the bad name must simply not match, yielding a clean
        "not found" rather than a traceback.
        """
        from unittest.mock import MagicMock

        runner = CliRunner()

        project_dir = tmp_path / "test-project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()
        (project_dir / ".specify" / "extensions").mkdir(parents=True)

        # Catalog search returns an entry with a non-string name.
        mock_catalog = MagicMock()
        mock_catalog.get_extension_info.return_value = None  # ID lookup fails
        mock_catalog.search.return_value = [
            {
                "id": "acme-thing",
                "name": 123,
                "version": "1.0.0",
                "description": "A thing",
                "_install_allowed": True,
            }
        ]

        with patch("specify_cli.extensions.ExtensionCatalog", return_value=mock_catalog), \
             patch.object(Path, "cwd", return_value=project_dir):
            result = runner.invoke(
                app,
                ["extension", "info", "Some Name"],
                catch_exceptions=True,
            )

        # Must not crash with AttributeError; the bad-named entry just doesn't
        # match, so resolution ends as a clean not-found error exit.
        assert not isinstance(result.exception, AttributeError), (
            f"non-string catalog name crashed resolution: {result.exception!r}"
        )
        assert result.exit_code != 0


def test_forge_extension_info_hyphenates_command_names(
    extension_dir, project_dir, monkeypatch
):
    """`extension info` for an installed extension must show hyphenated
    /speckit-<name> command names on a Forge project, matching the names Forge
    actually registers — the same parity `extension add`'s listing already has.
    """

    from rich.console import Console

    from specify_cli.extensions import _commands

    init_options = project_dir / ".specify" / "init-options.json"
    init_options.write_text(json.dumps({"ai": "forge", "script": "sh"}))

    manager = ExtensionManager(project_dir)
    manager.install_from_directory(
        extension_dir, "1.0.0", register_commands=False
    )

    # Force the "installed locally, not in catalog" branch (the one that prints
    # the local manifest's Commands section) and avoid any network catalog
    # lookup.
    monkeypatch.setattr(
        _commands, "_resolve_catalog_extension", lambda *a, **k: (None, None)
    )

    # Call the handler directly against a plain captured Console. (Driving it
    # through CliRunner reformats output via Rich's live console, which
    # recurses under pytest's captured stdout — unrelated to this code path.)
    buf = io.StringIO()
    original_console = _commands.console
    _commands.console = Console(file=buf, force_terminal=False, width=200)
    old_cwd = os.getcwd()
    try:
        os.chdir(project_dir)
        _commands.extension_info("test-ext")
    except SystemExit:
        pass
    finally:
        os.chdir(old_cwd)
        _commands.console = original_console

    output = buf.getvalue()
    # The Commands section must render the hyphenated form Forge registers,
    # not the manifest's dotted name.
    assert "speckit-test-ext-hello" in output, output
    assert "speckit.test-ext.hello" not in output, output


@pytest.mark.parametrize(
    ("init_options", "listed", "not_listed"), LISTED_COMMAND_NAME_CASES
)
def test_extension_info_listing_matches_registered_command_names(
    extension_dir, project_dir, monkeypatch, init_options, listed, not_listed
):
    """`extension info` for an installed extension must show each command the
    way the active agent registers it, for every integration rather than only
    the agents special-cased by name."""

    from rich.console import Console

    from specify_cli.extensions import _commands

    write_listing_project_options(project_dir, init_options)

    manager = ExtensionManager(project_dir)
    manager.install_from_directory(
        extension_dir, "1.0.0", register_commands=False
    )

    # Force the "installed locally, not in catalog" branch, which prints the
    # local manifest's Commands section, and avoid any network catalog lookup.
    monkeypatch.setattr(
        _commands, "_resolve_catalog_extension", lambda *a, **k: (None, None)
    )

    buf = io.StringIO()
    monkeypatch.setattr(
        _commands, "console", Console(file=buf, force_terminal=False, width=200)
    )
    # Restore the cwd before the temp_dir fixture removes the project; Windows
    # cannot delete the current working directory.
    old_cwd = os.getcwd()
    try:
        os.chdir(project_dir)
        _commands.extension_info("test-ext")
    except SystemExit:
        pass
    finally:
        os.chdir(old_cwd)

    output = buf.getvalue()
    assert f"• {listed}: " in output, output
    assert f"• {not_listed}: " not in output, output


def _installed_info_output(
    extension_dir, project_dir, monkeypatch, catalog_entry, *, enabled=True,
    corrupt=False,
):
    """Install ``test-ext`` v1.0.0, optionally disable it or corrupt its
    registry entry, and return the ``extension info`` output with the catalog
    lookup stubbed to ``catalog_entry``."""

    from rich.console import Console

    from specify_cli.extensions import _commands

    manager = ExtensionManager(project_dir)
    manager.install_from_directory(
        extension_dir, "1.0.0", register_commands=False
    )
    if not enabled:
        manager.registry.update("test-ext", {"enabled": False})
    if corrupt:
        registry_path = manager.registry.registry_path
        data = json.loads(registry_path.read_text(encoding="utf-8"))
        data["extensions"]["test-ext"] = "corrupted"
        registry_path.write_text(json.dumps(data), encoding="utf-8")

    monkeypatch.setattr(
        _commands, "_resolve_catalog_extension", lambda *a, **k: (catalog_entry, None)
    )
    buf = io.StringIO()
    monkeypatch.setattr(
        _commands, "console", Console(file=buf, force_terminal=False, width=200)
    )
    old_cwd = os.getcwd()
    try:
        os.chdir(project_dir)
        _commands.extension_info("test-ext")
    finally:
        os.chdir(old_cwd)
    return buf.getvalue()


def _catalog_entry(version):
    return {
        "id": "test-ext",
        "name": "Test Extension",
        "version": version,
        "description": "A test extension",
        "_catalog_name": "default",
        "_install_allowed": True,
    }


def test_extension_info_shows_installed_version_when_catalog_differs(
    extension_dir, project_dir, monkeypatch
):
    """The header must show the installed version, not the catalog's, and a
    newer catalog version is offered as an update."""

    output = _installed_info_output(
        extension_dir, project_dir, monkeypatch, _catalog_entry("9.9.9")
    )

    assert "Test Extension (v1.0.0)" in output, output
    assert "(v9.9.9)" not in output, output
    assert (
        "Update available: v9.9.9 (specify extension update test-ext)" in output
    ), output
    assert "Disabled" not in output, output


def test_extension_info_update_line_has_single_v_prefix(
    extension_dir, project_dir, monkeypatch
):
    output = _installed_info_output(
        extension_dir, project_dir, monkeypatch, _catalog_entry("v2.0.0")
    )

    assert "Update available: v2.0.0 (" in output, output
    assert "vv2.0.0" not in output, output


def test_extension_info_update_line_omits_command_for_discovery_only_catalog(
    extension_dir, project_dir, monkeypatch
):
    """`extension update` does not install from discovery-only catalogs, so
    the newer version is shown without the update command."""

    entry = _catalog_entry("9.9.9")
    entry["_install_allowed"] = False
    output = _installed_info_output(extension_dir, project_dir, monkeypatch, entry)

    assert "Update available: v9.9.9" in output, output
    assert "specify extension update" not in output, output


@pytest.mark.parametrize("catalog_version", ["1.0", "1.0.0", "0.9.0"])
def test_extension_info_omits_update_unless_catalog_is_newer(
    extension_dir, project_dir, monkeypatch, catalog_version
):
    """An equal (however spelled) or older catalog version is not an update."""

    output = _installed_info_output(
        extension_dir, project_dir, monkeypatch, _catalog_entry(catalog_version)
    )

    assert "Test Extension (v1.0.0)" in output, output
    assert "Update available" not in output, output
    assert "Disabled" not in output, output


def test_extension_info_does_not_show_catalog_version_for_corrupt_entry(
    extension_dir, project_dir, monkeypatch
):
    """A corrupted registry entry must not fall back to the catalog's version
    in the header."""

    output = _installed_info_output(
        extension_dir, project_dir, monkeypatch, _catalog_entry("9.9.9"),
        corrupt=True,
    )

    assert "Extension metadata appears to be corrupted" in output, output
    assert "Test Extension (vunknown)" in output, output
    assert "(v9.9.9)" not in output, output
    assert "Update available" not in output, output
    assert "✓ Installed" in output, output


@pytest.mark.parametrize("in_catalog", [True, False])
def test_extension_info_shows_disabled_state(
    extension_dir, project_dir, monkeypatch, in_catalog
):
    """A disabled extension is reported as disabled whether or not the
    catalog also lists it."""

    catalog_entry = _catalog_entry("9.9.9") if in_catalog else None
    output = _installed_info_output(
        extension_dir, project_dir, monkeypatch, catalog_entry, enabled=False
    )

    assert "Test Extension (v1.0.0)" in output, output
    assert "✓ Installed" in output, output
    assert "Status: Disabled" in output, output
