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


def _scalar_catalog_field(
    entry: dict, field: str, index: int, *, default: object = None
) -> str:
    """Return a stripped scalar catalog field without stringifying collections."""
    value = entry.get(field, default)
    if value is None and default is None:
        return ""
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        raise ValueError(
            f"Invalid catalog entry at index {index}: '{field}' must be a scalar "
            f"value, got {type(value).__name__}"
        )
    return str(value).strip()


def displayed_catalog_names(catalogs: list, *, usable_only: bool = False) -> list[str]:
    """Return the effective display name for each catalog entry.

    Mirrors ``CatalogStackBase._load_catalog_config`` so ``catalog add`` and
    ``catalog remove`` match legacy whitespace-padded or blank entries by the
    same name ``catalog list`` displays (including ``catalog-{n}`` fallbacks).

    Entries with a missing or blank URL are skipped by the loader and never
    listed (explicit ``url: null`` is not skipped by the loader and therefore
    retains its entry). By default skipped entries keep their stripped name so
    ``catalog remove`` can still clean them up; with ``usable_only=True`` they
    yield ``""`` so ``catalog add`` does not treat an unlisted entry as an
    existing duplicate.
    """
    valid_count = 0
    names: list[str] = []
    for index, entry in enumerate(catalogs):
        if not isinstance(entry, dict):
            names.append("")
            continue
        url = _scalar_catalog_field(entry, "url", index, default="")
        if not url:
            if usable_only:
                names.append("")
            else:
                # Ignored blank-URL entries may carry collection-valued names;
                # skip those while retaining scalar names for cleanup.
                raw_name = entry.get("name")
                if isinstance(raw_name, (dict, list, tuple, set, frozenset)):
                    names.append("")
                else:
                    names.append(str(raw_name).strip() if raw_name is not None else "")
            continue
        stripped = _scalar_catalog_field(entry, "name", index)
        valid_count += 1
        names.append(stripped or f"catalog-{valid_count}")
    return names
