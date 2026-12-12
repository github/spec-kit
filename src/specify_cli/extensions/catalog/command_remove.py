"""Implementation of ``specify extension catalog remove``.

Registered by ``catalog.register()``; shared catalog helpers live in
``catalog._helpers``.
"""
from __future__ import annotations

import os

import typer
from rich.markup import escape as _escape_markup

from .. import _commands
from . import catalog_app
from ._helpers import _COLLECTION_TYPES, inspect_catalog_entries, load_catalog_command_config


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
    try:
        inspected = inspect_catalog_entries(catalogs)
    except ValueError as error:
        _commands.console.print(f"[red]Error:[/red] {_escape_markup(str(error))}")
        raise typer.Exit(1)

    target = name.strip()

    def _match_indices(indices: list[int]) -> tuple[set[int], str]:
        exact_indices = [
            index for index in indices if catalogs[index].get("name") == name
        ]
        if exact_indices:
            return set(exact_indices), _escape_markup(name)
        display_indices = [
            index
            for index in indices
            if target and inspected[index].display_name == target
        ]
        safe_label = _escape_markup(target or name)
        if len(display_indices) > 1:
            _commands.console.print(
                f"[red]Error:[/red] Multiple catalog entries match '{safe_label}'. "
                "Specify the exact stored name or edit .specify/extension-catalogs.yml."
            )
            raise typer.Exit(1)
        return set(display_indices), safe_label

    listed_indices = [
        index
        for index, info in enumerate(inspected)
        if info.is_listed and info.collection_url_error is None
    ]
    hidden_indices = [
        index
        for index, info in enumerate(inspected)
        if not info.is_listed and info.collection_url_error is None
    ]

    exact_all = [
        index
        for index, catalog in enumerate(catalogs)
        if not isinstance(catalog.get("name"), _COLLECTION_TYPES)
        and catalog.get("name") == name
    ]
    malformed_exact = [
        index
        for index in exact_all
        if inspected[index].collection_url_error is not None
    ]
    if malformed_exact:
        if len(exact_all) == 1:
            # Allow repairing a uniquely named row with a malformed collection URL
            # by exact stored name without converting the URL to a string.
            remove_indices = {exact_all[0]}
            safe_name = _escape_markup(name)
        else:
            err = inspected[malformed_exact[0]].collection_url_error
            assert err is not None
            _commands.console.print(f"[red]Error:[/red] {_escape_markup(str(err))}")
            raise typer.Exit(1)
    else:
        # Listed (non-blank URL) entries take precedence over hidden blank-URL rows.
        remove_indices, safe_name = _match_indices(listed_indices)
        if not remove_indices:
            remove_indices, safe_name = _match_indices(hidden_indices)

    if not remove_indices:
        for info in inspected:
            err = info.collection_name_error or info.collection_url_error
            if err is not None:
                _commands.console.print(
                    f"[red]Error:[/red] {_escape_markup(str(err))}"
                )
                raise typer.Exit(1)
        _commands.console.print(f"[red]Error:[/red] Catalog '{safe_name}' not found.")
        raise typer.Exit(1)

    catalogs = [
        catalog for index, catalog in enumerate(catalogs) if index not in remove_indices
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
