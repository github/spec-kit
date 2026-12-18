"""Implementation of ``specify extension catalog remove``.

Registered by ``catalog.register()``; shared catalog helpers live in
``catalog._helpers``.
"""
from __future__ import annotations

import os

import typer
from rich.markup import escape as _escape_markup

from ...catalogs import resolve_catalog_entry_name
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
    for index, entry in enumerate(catalogs):
        if not isinstance(entry, dict):
            _commands.console.print(
                f"[red]Error:[/red] Invalid catalog entry at index {index}: "
                f"expected a mapping, got {type(entry).__name__}"
            )
            raise typer.Exit(1)
    safe_name = _escape_markup(name)
    matches: list[tuple[int, bool, object]] = []
    active_position = 0
    for index, entry in enumerate(catalogs):
        raw_url = entry.get("url", "")
        if isinstance(raw_url, (dict, list, set)):
            _commands.console.print(
                f"[red]Error:[/red] Invalid catalog entry at index {index}: "
                f"expected a scalar URL, got {type(raw_url).__name__}"
            )
            raise typer.Exit(1)
        raw_name = entry.get("name")
        if isinstance(raw_name, (dict, list, set)):
            _commands.console.print(
                f"[red]Error:[/red] Invalid catalog entry at index {index}: "
                f"expected a scalar name, got {type(raw_name).__name__}"
            )
            raise typer.Exit(1)
        url = str(raw_url).strip()
        if url:
            active_position += 1
            effective_name, is_generated = resolve_catalog_entry_name(
                entry, active_position
            )
        else:
            effective_name = str(raw_name).strip() if raw_name is not None else ""
            is_generated = False
        if effective_name and effective_name == name:
            matches.append((index, is_generated, raw_name))

    if not matches:
        _commands.console.print(f"[red]Error:[/red] Catalog '{safe_name}' not found.")
        raise typer.Exit(1)

    if len(matches) > 1:
        has_generated_collision = any(is_generated for _, is_generated, _ in matches)
        distinct_raw_names = len({(type(raw), raw) for _, _, raw in matches}) > 1
        if has_generated_collision or distinct_raw_names:
            config_label = _escape_markup(
                str(_commands._display_project_path(project_root, config_path))
            )
            reason = (
                "an explicit name collides with a generated name"
                if has_generated_collision
                else "multiple distinct names normalize to the same value"
            )
            _commands.console.print(
                f"[red]Error:[/red] Catalog name '{safe_name}' is ambiguous: "
                f"{reason} in {config_label}."
            )
            raise typer.Exit(1)

    matched_indices = {index for index, _, _ in matches}
    catalogs = [
        entry
        for index, entry in enumerate(catalogs)
        if index not in matched_indices
    ]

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
