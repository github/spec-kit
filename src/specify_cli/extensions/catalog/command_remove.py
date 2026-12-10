"""Implementation of ``specify extension catalog remove``.

Registered by ``catalog.register()``; shared catalog helpers live in
``catalog._helpers``.
"""
from __future__ import annotations

import os

import typer
from rich.markup import escape as _escape_markup

from ...catalogs import catalog_entry_name
from .. import _commands
from . import catalog_app
from ._helpers import load_catalog_command_config


@catalog_app.command("remove")
def catalog_remove(
    name: str = typer.Argument(help="Catalog name to remove"),
):
    """Remove a catalog from .specify/extension-catalogs.yml."""
    project_root = _commands._require_specify_project()
    specify_dir = project_root / ".specify"

    config_path = specify_dir / "extension-catalogs.yml"
    if not config_path.exists():
        _commands.console.print(
            "[red]Error:[/red] No catalog config found. Nothing to remove."
        )
        raise typer.Exit(1)

    config = load_catalog_command_config(project_root, config_path)

    catalogs = config.get("catalogs", [])
    if not isinstance(catalogs, list):
        _commands.console.print(
            "[red]Error:[/red] Invalid catalog config: 'catalogs' must be a list."
        )
        raise typer.Exit(1)
    matches = []
    position = 0
    for index, entry in enumerate(catalogs):
        if not isinstance(entry, dict):
            _commands.console.print(
                f"[red]Error:[/red] Invalid catalog entry at index {index}: "
                f"expected a mapping, got {type(entry).__name__}"
            )
            raise typer.Exit(1)
        url = entry.get("url", "")
        raw_name = entry.get("name")
        for field, value in (("URL", url), ("name", raw_name)):
            if isinstance(value, (dict, list, set)):
                _commands.console.print(
                    f"[red]Error:[/red] Invalid catalog entry at index {index}: expected a scalar {field}."
                )
                raise typer.Exit(1)
        listed_name = None
        if str(url).strip():
            position += 1
            listed_name = catalog_entry_name(raw_name, position)
        if name in (raw_name, listed_name):
            matches.append(index)

    safe_name = _escape_markup(name)
    if not matches:
        _commands.console.print(f"[red]Error:[/red] Catalog '{safe_name}' not found.")
        raise typer.Exit(1)
    if len(matches) > 1:
        _commands.console.print(f"[red]Error:[/red] Multiple catalogs match '{safe_name}'. Give them unique names first.")
        raise typer.Exit(1)
    del catalogs[matches[0]]

    if catalogs:
        config["catalogs"] = catalogs
        config_path.write_text(
            _commands.yaml.safe_dump(
                config,
                default_flow_style=False,
                sort_keys=False,
                allow_unicode=True,
            ),
            encoding="utf-8",
        )
    else:
        # The catalog loader rejects an existing config with no entries, so
        # delete the file instead of writing ``catalogs: []``.
        try:
            config_path.unlink(missing_ok=True)
        except OSError as error:
            config_label = _escape_markup(
                str(_commands._display_project_path(project_root, config_path))
            )
            _commands.console.print(
                f"[red]Error:[/red] Failed to delete {config_label}: "
                f"{_escape_markup(str(error))}"
            )
            raise typer.Exit(1)

    _commands.console.print(f"[green]✓[/green] Removed catalog '{safe_name}'")
    if not catalogs:
        if os.environ.get("SPECKIT_CATALOG_URL"):
            fallback = "the SPECKIT_CATALOG_URL environment variable still takes precedence"
        else:
            fallback = "user configuration or built-in defaults will be used"
        _commands.console.print(
            f"\n[dim]Project catalog override removed; {fallback}.[/dim]"
        )
