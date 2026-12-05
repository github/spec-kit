"""Shared helpers for extension catalog commands."""
from __future__ import annotations

from pathlib import Path

import typer
from rich.markup import escape as _escape_markup

from .. import _commands


def load_catalog_command_config(project_root: Path, config_path: Path) -> dict:
    """Load extension catalog CLI config with user-facing shape errors."""
    try:
        config = _commands.yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except Exception as error:
        config_label = _escape_markup(
            str(_commands._display_project_path(project_root, config_path))
        )
        _commands.console.print(
            f"[red]Error:[/red] Failed to read {config_label}: "
            f"{_escape_markup(str(error))}"
        )
        raise typer.Exit(1)

    if config is None:
        return {}
    if not isinstance(config, dict):
        config_label = _escape_markup(
            str(_commands._display_project_path(project_root, config_path))
        )
        _commands.console.print(
            f"[red]Error:[/red] Invalid catalog config {config_label}: "
            "expected a YAML mapping at the root."
        )
        raise typer.Exit(1)
    return config


def displayed_catalog_names(catalogs: list, *, usable_only: bool = False) -> list[str]:
    """Return the effective display name for each catalog entry.

    Mirrors ``CatalogStackBase._load_catalog_config`` so ``catalog add`` and
    ``catalog remove`` match legacy whitespace-padded or blank entries by the
    same name ``catalog list`` displays (including ``catalog-{n}`` fallbacks).

    Entries without a usable URL are skipped by the loader and never listed. By
    default they keep their stripped name so ``catalog remove`` can still clean
    them up; with ``usable_only=True`` they yield ``""`` so ``catalog add`` does
    not treat an unlisted entry as an existing duplicate.
    """
    valid_count = 0
    names: list[str] = []
    for entry in catalogs:
        if not isinstance(entry, dict):
            names.append("")
            continue
        url = str(entry.get("url", "")).strip()
        raw_name = entry.get("name")
        stripped = str(raw_name).strip() if raw_name is not None else ""
        if url:
            valid_count += 1
            names.append(stripped or f"catalog-{valid_count}")
        else:
            names.append("" if usable_only else stripped)
    return names
