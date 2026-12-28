"""CLI for installing workflow function packages."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from .. import _archive_install as archive
from .. import _commands as cli
from .._package_catalog import PackageCatalogError
from . import function_app, installer
from .catalog import FunctionCatalog, FunctionRelease


def _install_from_url(
    project_root: Path, function_id: str, source: str | FunctionRelease, force: bool,
) -> dict:
    """Share archive handling between direct URLs and selected catalog releases."""
    if isinstance(source, FunctionRelease):
        url, digest, provenance = source.download_url, source.sha256, source
    else:
        url, digest, provenance = source, None, "url"
    return archive.install_from_archive_url(
        archive.ArchiveRequest(
            project_root, function_id, url, force,
            catalog_authorized=isinstance(source, FunctionRelease), expected_sha256=digest,
        ),
        installer._function_spec(),
        archive.ArchiveHooks(
            preflight=lambda root, fid, force: installer.check_installable(
                root, fid, force=force
            ),
            resolve_root=lambda extracted: installer.resolve_package_root(extracted),
            install=lambda root, fid, package, force: installer.install_function_package(
                root, fid, package, source=provenance, force=force
            ),
        ),
    )


@function_app.command("add")
def workflow_function_add(
    function_id: str = cli.typer.Argument(..., help="Function package ID"),
    dev: Annotated[str | None, cli.typer.Option("--dev", help="Install from a local package directory")] = None,
    from_url: Annotated[str | None, cli.typer.Option("--from", help="Install from an archive URL")] = None,
    version: Annotated[str | None, cli.typer.Option("--version", help="Install an exact catalog release")] = None,
    force: bool = cli.typer.Option(False, "--force", help="Replace an existing installation"),
):
    """Install project workflow expression functions."""
    project_root = cli._require_specify_project()
    if dev is not None and from_url is not None:
        cli.console.print("[red]Error:[/red] --dev and --from are mutually exclusive")
        raise cli.typer.Exit(1)
    if version is not None and (dev is not None or from_url is not None):
        cli.console.print("[red]Error:[/red] --version requires a catalog function ID")
        raise cli.typer.Exit(1)
    if version is not None and not version.strip():
        cli.console.print("[red]Error:[/red] --version value must not be empty")
        raise cli.typer.Exit(1)
    try:
        if dev is not None:
            source = Path(dev).expanduser()
            if source.is_symlink() or not source.is_dir():
                raise installer.WorkflowFunctionError(
                    f"--dev source must be a directory: '{source}'"
                )
            installer.install_function_package(
                project_root, function_id, source, source="local", force=force
            )
        elif from_url is not None:
            _install_from_url(project_root, function_id, from_url, force)
        else:
            installer.check_installable(project_root, function_id, force=force)
            release = FunctionCatalog(project_root).resolve_install(function_id, version)
            _install_from_url(project_root, function_id, release, force)
    except (installer.WorkflowFunctionError, PackageCatalogError) as exc:
        cli._print_package_error(exc)
        raise cli.typer.Exit(1) from exc
    cli.console.print(
        f"[green]✓[/green] Workflow function package '{cli._escape_markup(function_id)}' installed"
    )
