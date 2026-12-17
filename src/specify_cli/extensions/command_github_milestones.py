"""CLI adapter for the installed GitHub milestone tracker."""

from __future__ import annotations

import json
from typing import Optional

import typer

from . import _commands


@_commands.extension_app.command("github-milestones")
def github_milestones(
    apply: Optional[str] = typer.Option(None, "--apply", help="Publish a confirmed preview."),
) -> None:
    """Preview or publish the installed GitHub extension's milestone tracker."""
    from .._project import ProjectResolutionError, render_project_error, resolve_specify_project_files
    from . import _github_milestone_tracking as tracking

    try:
        files = resolve_specify_project_files()
    except ProjectResolutionError as exc:
        render_project_error(exc)
    except (OSError, ValueError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    try:
        with files:
            try:
                registry = json.loads(files.read_text('.specify/extensions/.registry'))
                entries = registry.get('extensions', {}) if isinstance(registry, dict) else {}
                entry = entries.get('github') if isinstance(entries, dict) else None
            except FileNotFoundError:
                entry = None
            if not isinstance(entry, dict) or entry.get('enabled', True) is not True:
                raise ValueError('GitHub extension is not installed or is disabled; run specify extension add github or specify extension enable github.')
            result = tracking.run(files.root, apply, files)
    except (OSError, ValueError) as exc:
        typer.echo(f'Error: {exc}', err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))
