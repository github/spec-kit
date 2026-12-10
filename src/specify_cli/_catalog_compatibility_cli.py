"""Render catalog compatibility messages without changing version validation."""

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from ._assets import get_speckit_version
from ._catalog_compatibility import CompatibilityWarning, compatibility_warnings
from ._console import err_console


def catalog_requirement(entry: Mapping[str, object]) -> object:
    """Extract the compatibility range from catalog or manifest metadata."""
    requires = entry.get("requires")
    return requires.get("speckit_version") if isinstance(requires, Mapping) else None


def catalog_warnings(
    entry: Mapping[str, object],
    manifest_requirement: object = None,
    *,
    cli_version: str | None = None,
) -> list[CompatibilityWarning]:
    return compatibility_warnings(
        cli_version or get_speckit_version(),
        catalog_requirement(entry),
        manifest_requirement=manifest_requirement,
    )


def installed_release_warnings(
    entry: dict[str, Any],
    version: str,
    manifest_requirement: object,
    source_catalog: str | None,
    select_release: Callable[[dict[str, Any], str], dict[str, Any] | None],
) -> list[CompatibilityWarning]:
    """Compare a package only with the same source and installed release."""
    release = None
    if version and (not source_catalog or entry.get("_catalog_name", source_catalog) == source_catalog):
        release = select_release(entry, version)
    return catalog_warnings(release or {}, manifest_requirement)


def render_compatibility_warnings(warnings: Iterable[CompatibilityWarning]) -> None:
    for warning in warnings:
        err_console.print(f"Compatibility warning: {warning['message']}", style="yellow", markup=False)
