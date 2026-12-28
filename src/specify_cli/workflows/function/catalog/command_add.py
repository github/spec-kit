"""Command handler for ``specify workflow function catalog add``."""

from __future__ import annotations

from ... import _commands as cli
from ..._package_catalog import PackageCatalogError
from . import FunctionCatalog, catalog_app


@catalog_app.command("add")
def workflow_function_catalog_add(
    url: str = cli.typer.Argument(..., help="Catalog URL to add"),
    name: str | None = cli.typer.Option(None, "--name", help="Catalog name"),
):
    """Add a function catalog source."""

    project_root = cli._require_specify_project()

    catalog = FunctionCatalog(project_root)
    try:
        status = catalog.add_catalog(url, name)
    except PackageCatalogError as exc:
        cli._print_package_error(exc)
        raise cli.typer.Exit(1) from exc

    safe_url = cli._escape_markup(url.strip())
    if status == "unchanged":
        cli.console.print(
            f"[green]✓[/green] Function catalog source already configured: {safe_url}"
        )
    else:
        cli.console.print(
            f"[green]✓[/green] Function catalog source added: {safe_url}"
        )
