"""Shared helpers for extension catalog commands."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import typer
from rich.markup import escape as _escape_markup

from .. import _commands

_COLLECTION_TYPES = (dict, list, tuple, set, frozenset)


@dataclass(frozen=True)
class CatalogEntryName:
    """Normalized catalog entry name metadata without stringifying collections."""

    display_name: str
    is_listed: bool
    collection_name_error: ValueError | None = None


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
    if isinstance(value, _COLLECTION_TYPES):
        raise ValueError(
            f"Invalid catalog entry at index {index}: '{field}' must be a scalar "
            f"value, got {type(value).__name__}"
        )
    return str(value).strip()


def inspect_catalog_entries(catalogs: list) -> list[CatalogEntryName]:
    """Inspect catalog entries to compute display names and listing status.

    Mirrors ``CatalogStackBase._load_catalog_config`` so ``catalog add`` and
    ``catalog remove`` distinguish listed entries (non-blank URL, including
    explicit ``url: null``) from hidden blank-URL entries without ever
    stringifying collection-valued ``name`` or ``url`` fields.
    """
    valid_count = 0
    inspected: list[CatalogEntryName] = []
    for index, entry in enumerate(catalogs):
        if not isinstance(entry, dict):
            inspected.append(CatalogEntryName(display_name="", is_listed=False))
            continue
        url = _scalar_catalog_field(entry, "url", index, default="")
        raw_name = entry.get("name")
        is_collection_name = isinstance(raw_name, _COLLECTION_TYPES)
        if not url:
            display_name = (
                ""
                if is_collection_name or raw_name is None
                else str(raw_name).strip()
            )
            inspected.append(
                CatalogEntryName(display_name=display_name, is_listed=False)
            )
            continue

        valid_count += 1
        if is_collection_name:
            err = ValueError(
                f"Invalid catalog entry at index {index}: 'name' must be a "
                f"scalar value, got {type(raw_name).__name__}"
            )
            inspected.append(
                CatalogEntryName(
                    display_name="",
                    is_listed=True,
                    collection_name_error=err,
                )
            )
            continue

        stripped = str(raw_name).strip() if raw_name is not None else ""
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
    retains its entry). By default skipped entries keep their stripped name so
    ``catalog remove`` can still clean them up; with ``usable_only=True`` they
    yield ``""`` so ``catalog add`` does not treat an unlisted entry as an
    existing duplicate.
    """
    names: list[str] = []
    for info in inspect_catalog_entries(catalogs):
        if not info.is_listed:
            names.append("" if usable_only else info.display_name)
            continue
        if info.collection_name_error is not None:
            raise info.collection_name_error
        names.append(info.display_name)
    return names
