"""Shared helpers for extension catalog commands."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import typer
from rich.markup import escape as _escape_markup

from .. import _commands


@dataclass(frozen=True)
class CatalogEntryName:
    """Normalized catalog entry name metadata matching ``CatalogStackBase``."""

    display_name: str
    is_listed: bool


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


def inspect_catalog_entries(catalogs: list) -> list[CatalogEntryName]:
    """Inspect catalog entries to compute display names and listing status.

    Mirrors ``CatalogStackBase._load_catalog_config`` so ``catalog add`` and
    ``catalog remove`` distinguish listed entries (non-blank URL, including
    explicit ``url: null``) from hidden blank-URL entries while computing the
    same effective names ``catalog list`` displays.
    """
    valid_count = 0
    inspected: list[CatalogEntryName] = []
    for entry in catalogs:
        if not isinstance(entry, dict):
            inspected.append(CatalogEntryName(display_name="", is_listed=False))
            continue
        url = str(entry.get("url", "")).strip()
        raw_name = entry.get("name")
        stripped = str(raw_name).strip() if raw_name is not None else ""
        if not url:
            inspected.append(
                CatalogEntryName(display_name=stripped, is_listed=False)
            )
            continue

        valid_count += 1
        inspected.append(
            CatalogEntryName(
                display_name=stripped or f"catalog-{valid_count}",
                is_listed=True,
            )
        )
    return inspected


def displayed_catalog_names(catalogs: list, *, usable_only: bool = False) -> list[str]:
    """Return the effective display name for each catalog entry.

    Mirrors ``CatalogStackBase._load_catalog_config`` so ``catalog add`` and
    ``catalog remove`` match legacy whitespace-padded or blank entries by the
    same name ``catalog list`` displays (including ``catalog-{n}`` fallbacks).

    Entries with a missing or blank URL are skipped by the loader and never
    listed (explicit ``url: null`` is not skipped by the loader and therefore
    retains its entry). By default skipped entries keep their stripped name;
    with ``usable_only=True`` they yield ``""`` so ``catalog add`` does not
    treat an unlisted entry as an existing duplicate.
    """
    return [
        "" if usable_only and not info.is_listed else info.display_name
        for info in inspect_catalog_entries(catalogs)
    ]
