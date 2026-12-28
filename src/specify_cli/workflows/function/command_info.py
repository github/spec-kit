"""Show installed or available workflow function packages."""

from __future__ import annotations

import os
import shlex

from .. import _commands as cli
from .._package_catalog import PackageCatalogError
from . import function_app
from ._domain import FunctionRegistry, WorkflowFunctionError
from .catalog import FunctionCatalog


@function_app.command("info")
def workflow_function_info(
    function_id: str = cli.typer.Argument(..., help="Function package ID"),
    versions: bool = cli.typer.Option(False, "--versions", help="List releases in the winning catalog"),
):
    """Show installed metadata or look up a function package in the catalog."""
    root = cli._require_specify_project()
    try:
        if not versions:
            registry = FunctionRegistry(root)
            if registry.is_installed(function_id):
                installed = registry.get(function_id)
                if not isinstance(installed, dict):
                    raise WorkflowFunctionError(f"Invalid registry entry for function package '{function_id}'.")
                source = installed.get("catalog_name") or installed.get("source", "")
                cli.console.print(
                    f"{installed.get('name', function_id)} ({function_id})\n"
                    f"  Version: {installed.get('version', '?')}\n"
                    f"  Source: {source}\n  Installed", markup=False,
                )
                if installed.get("description"):
                    cli.console.print(installed["description"], markup=False)
                return
        info = FunctionCatalog(root).get_function_info(function_id)
    except (PackageCatalogError, WorkflowFunctionError) as exc:
        cli._print_package_error(exc)
        raise cli.typer.Exit(1) from exc

    policy = "" if info.install_allowed else " (discovery only)"
    cli.console.print(f"{info.name} ({info.id}){policy}", markup=False)
    cli.console.print(f"  Catalog: {info.current.catalog_name}", markup=False)
    if versions:
        for index, release in enumerate(info.releases):
            suffix = " (current)" if index == 0 else ""
            cli.console.print(f"  {release.version}{suffix}", markup=False)
        return
    cli.console.print(f"  Version: {info.current.version}", markup=False)
    if info.description:
        cli.console.print(info.description, markup=False)
    if info.install_allowed:
        argument = shlex.quote(info.id)
        # PowerShell splats a bare @name and escapes apostrophes by doubling them.
        if argument.startswith("@") or (os.name == "nt" and argument != info.id):
            argument = "'" + info.id.replace("'", "''") + "'"
        if info.id.startswith("-"):
            argument = f"-- {argument}"
        cli.console.print(f"Install with: specify workflow function add {argument}", markup=False)
