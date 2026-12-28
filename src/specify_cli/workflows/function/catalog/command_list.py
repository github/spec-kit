"""Command handler for ``specify workflow function catalog list``."""

from __future__ import annotations

from ... import _commands as cli
from ..._package_catalog import PackageCatalogError
from . import FunctionCatalog, catalog_app


@catalog_app.command("list")
def workflow_function_catalog_list():
    """List configured function catalog sources."""

    project_root = cli._require_specify_project()
    catalog = FunctionCatalog(project_root)

    try:
        configs = catalog.get_catalog_configs()
    except PackageCatalogError as exc:
        cli._print_package_error(exc)
        raise cli.typer.Exit(1) from exc

    cli.console.print("\n[bold cyan]Function Catalog Sources:[/bold cyan]\n")
    for i, cfg in enumerate(configs):
        install_status = (
            "[green]install allowed[/green]"
            if cfg["install_allowed"]
            else "[yellow]discovery only[/yellow]"
        )
        cli.console.print(
            f"  [{i}] [bold]{cli._escape_markup(str(cfg['name']))}[/bold] — {install_status}"
        )
        cli.console.print(f"      {cli._escape_markup(str(cfg['url']))}")
        if cfg.get("description"):
            cli.console.print(
                f"      [dim]{cli._escape_markup(str(cfg['description']))}[/dim]"
            )
        cli.console.print()
