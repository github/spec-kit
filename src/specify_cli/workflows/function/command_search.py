"""Search workflow function catalogs."""

from __future__ import annotations

from .. import _commands as cli
from .._package_catalog import PackageCatalogError
from . import function_app
from .catalog import FunctionCatalog


@function_app.command("search")
def workflow_function_search(query: str | None = cli.typer.Argument(None, help="Search query")):
    """Search function packages by ID, name or description."""
    catalog = FunctionCatalog(cli._require_specify_project())
    try:
        matches = catalog.search(query)
    except PackageCatalogError as exc:
        cli._print_package_error(exc)
        raise cli.typer.Exit(1) from exc

    if not matches:
        cli.console.print("No function packages found.")
        return
    for info in matches:
        policy = "" if info.install_allowed else " (discovery only)"
        cli.console.print(
            f"{info.name} ({info.id}) v{info.current.version}{policy}", markup=False
        )
        if info.description:
            cli.console.print(f"  {info.description}", markup=False)
