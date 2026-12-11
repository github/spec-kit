"""The ``specify integration info`` command."""
from __future__ import annotations

import os
from typing import Optional

import typer
from rich.markup import escape as _rich_escape

from .._console import console
from ..integration_state import default_integration_key as _default_integration_key
from ._commands import integration_app
from ._helpers import _read_integration_json


@integration_app.command("info")
def integration_info(
    integration_id: str = typer.Argument(..., help="Integration ID"),
    versions: bool = typer.Option(False, "--versions", help="List catalog versions"),
):
    """Show catalog details for a single integration."""
    from .. import _require_specify_project
    from . import (
        BUILTIN_INTEGRATION_KEYS,
        INTEGRATION_REGISTRY,
        IntegrationCatalog,
        IntegrationCatalogError,
        IntegrationValidationError,
    )

    project_root = _require_specify_project()
    catalog = IntegrationCatalog(project_root)
    installed_key = _default_integration_key(_read_integration_json(project_root))
    safe_integration_id = _rich_escape(str(integration_id))
    from .installer import IntegrationInstallError, read_records

    try:
        packages = read_records(project_root)
    except (IntegrationInstallError, OSError) as exc:
        from .installer import unload_installed_integrations

        unload_installed_integrations()
        console.print(f"[red]Error:[/red] {_rich_escape(str(exc))}")
        raise typer.Exit(1) from exc

    try:
        info = catalog.get_integration_info(integration_id)
    except IntegrationCatalogError as exc:
        info = None
        # Keep the live exception so the fallback branch below can give
        # different guidance for local-config vs. network failures.
        catalog_error: Optional[IntegrationCatalogError] = exc
    else:
        catalog_error = None

    if versions is True:
        if info:
            from ._catalog_versions import available_versions

            try:
                advertised = available_versions(info)
            except IntegrationCatalogError as exc:
                console.print(f"[red]Error:[/red] {_rich_escape(str(exc))}")
                raise typer.Exit(1) from exc
            if not advertised:
                console.print(
                    f"[red]Error:[/red] No catalog versions advertised for {safe_integration_id}."
                )
                raise typer.Exit(1)
            console.print(f"Catalog versions for {safe_integration_id}:")
            for index, advertised_version in enumerate(advertised):
                label = " (current)" if index == 0 else ""
                console.print(f"  {_rich_escape(advertised_version)}{label}")
            if not info.get("_install_allowed", True):
                console.print("[yellow]Discovery only; catalog installation is disabled.[/yellow]")
            console.print(
                "[dim]Historical versions are metadata only; integration install supports registered built-in implementations, not catalog releases.[/dim]"
            )
            return
        if catalog_error:
            console.print(f"[red]Error:[/red] Could not query integration catalog: {_rich_escape(str(catalog_error))}")
        else:
            console.print(f"[red]Error:[/red] No catalog versions found for {safe_integration_id}.")
        raise typer.Exit(1)

    from .._catalog_compatibility_cli import (
        catalog_requirement, catalog_warnings, installed_release_warnings, render_compatibility_warnings,
    )

    package = packages.get(integration_id)
    if package:
        from ._catalog_versions import select_release

        render_compatibility_warnings(installed_release_warnings(
            info or {}, package["version"], catalog_requirement(package),
            package.get("catalog"), select_release,
        ))
    elif info:
        render_compatibility_warnings(catalog_warnings(info))

    if info:
        name = _rich_escape(str(info.get("name", integration_id)))
        version = _rich_escape(str(info.get("version", "?")))
        console.print(
            f"\n[bold cyan]{name}[/bold cyan] ({safe_integration_id}) v{version}"
        )
        if info.get("description"):
            console.print(f"  {_rich_escape(str(info['description']))}")
        console.print()

        author_value = _rich_escape(str(info.get("author", "Unknown")))
        console.print(f"  [dim]Author:[/dim] {author_value}")
        if info.get("license"):
            console.print(
                f"  [dim]License:[/dim] {_rich_escape(str(info['license']))}"
            )

        tags = info.get("tags", [])
        if isinstance(tags, list) and tags:
            safe_tags = _rich_escape(", ".join(str(t) for t in tags))
            console.print(f"  [dim]Tags:[/dim] {safe_tags}")

        cat_name_value = info.get("_catalog_name", "")
        cat_name = _rich_escape(str(cat_name_value))
        install_allowed = info.get("_install_allowed", True)
        if cat_name_value:
            install_note = "" if install_allowed else " [yellow](discovery only)[/yellow]"
            console.print(f"  [dim]Source catalog:[/dim] {cat_name}{install_note}")

        if info.get("repository"):
            console.print(
                f"  [dim]Repository:[/dim] {_rich_escape(str(info['repository']))}"
            )

        if integration_id in packages:
            console.print(f"  [dim]Installed package version:[/dim] {_rich_escape(packages[integration_id]['version'])}")
        if integration_id == installed_key:
            console.print("\n  [green]✓ Installed[/green] (currently active)")
        elif integration_id in BUILTIN_INTEGRATION_KEYS:
            console.print("\n  [dim]Built-in integration (not currently active)[/dim]")
        elif integration_id in packages:
            console.print("\n  [dim]Installed external integration (not currently active)[/dim]")
        return

    if integration_id in BUILTIN_INTEGRATION_KEYS or integration_id in packages:
        cfg = (
            INTEGRATION_REGISTRY[integration_id].config or {}
            if integration_id in BUILTIN_INTEGRATION_KEYS
            else packages[integration_id]
        )
        name = _rich_escape(str(cfg.get("name", integration_id)))
        console.print(f"\n[bold cyan]{name}[/bold cyan] ({safe_integration_id})")
        label = "Built-in integration" if integration_id in BUILTIN_INTEGRATION_KEYS else "Installed external integration"
        console.print(f"  [dim]{label} (not listed in catalog)[/dim]")
        if integration_id in packages:
            console.print(f"  [dim]Package version:[/dim] {_rich_escape(packages[integration_id]['version'])}")
        if integration_id == installed_key:
            console.print("\n  [green]✓ Installed[/green] (currently active)")
        if catalog_error:
            console.print(f"\n[yellow]Catalog unavailable:[/yellow] {catalog_error}")
        return

    if catalog_error:
        console.print(f"[red]Error:[/red] Could not query integration catalog: {catalog_error}")
        if isinstance(catalog_error, IntegrationValidationError):
            console.print(
                "\nCheck the configuration file path shown above "
                "(.specify/integration-catalogs.yml or ~/.specify/integration-catalogs.yml), "
                "or use a built-in integration ID directly."
            )
        elif os.environ.get("SPECKIT_INTEGRATION_CATALOG_URL", "").strip():
            console.print(
                "\nCheck whether SPECKIT_INTEGRATION_CATALOG_URL is set correctly and reachable, "
                "or unset it to use the configured catalog files, or use a built-in integration ID directly."
            )
        else:
            console.print("\nTry again when online, or use a built-in integration ID directly.")
    else:
        console.print(f"[red]Error:[/red] Integration '{safe_integration_id}' not found")
        console.print("\nTry: specify integration search")
    raise typer.Exit(1)
