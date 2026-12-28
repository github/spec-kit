"""Command handler for ``specify workflow function catalog remove``."""

from __future__ import annotations

from ... import _commands as cli
from ..._package_catalog import PackageCatalogError
from . import FunctionCatalog, catalog_app


@catalog_app.command("remove")
def workflow_function_catalog_remove(
    index: int = cli.typer.Argument(
        ..., help="Catalog index to remove (from 'function catalog list')"
    ),
):
    """Remove a function catalog source by index."""

    project_root = cli._require_specify_project()

    catalog = FunctionCatalog(project_root)
    try:
        removed_name = catalog.remove_catalog(index)
    except PackageCatalogError as exc:
        cli._print_package_error(exc)
        raise cli.typer.Exit(1) from exc

    safe_name = cli._escape_markup(removed_name)
    cli.console.print(f"[green]✓[/green] Function catalog source '{safe_name}' removed")
