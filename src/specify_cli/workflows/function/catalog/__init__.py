"""Function catalog commands."""

import typer

from ._domain import FunctionCatalog, FunctionInfo, FunctionRelease

__all__ = ["FunctionCatalog", "FunctionInfo", "FunctionRelease"]

catalog_app = typer.Typer(name="catalog", help="Manage function catalogs", add_completion=False)


def register(app: typer.Typer) -> None:
    from . import command_list  # noqa: F401
    from . import command_add  # noqa: F401
    from . import command_remove  # noqa: F401

    app.add_typer(catalog_app, name="catalog")
