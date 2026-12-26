"""The ``specify integration refresh`` command."""
from __future__ import annotations

import typer
from rich.markup import escape

from .._console import console
from .._file_policy import project_files
from .._init_options import scoped_active_integration_options
from ..integration_state import installed_integration_keys as _installed_integration_keys
from ._commands import integration_app
from ._helpers import (
    _read_integration_json,
    _reregister_integration_artifacts,
    _resolve_integration_options,
    _resolve_integration_script_type,
)
from ._lifecycle import external_lifecycle, lifecycle_success


@integration_app.command("refresh")
def integration_refresh(
    key: str = typer.Argument(help="Installed integration key to re-register extensions and presets for"),
):
    """Re-register enabled extensions and presets for an installed integration without changing the default."""
    from ._refresh import track_refresh

    # Commit successful registrations before returning a partial failure to the CLI.
    with track_refresh(key) as result:
        _refresh(key)
    if result.failed:
        console.print(f"[red]Refresh incomplete for {key}. See warnings above.[/red]")
        raise typer.Exit(1)
    lifecycle_success(
        f"[green]✓[/green] Refreshed extensions and presets for [bold]{key}[/bold]."
    )


@external_lifecycle("refresh")
def _refresh(key: str) -> None:
    from . import get_integration
    from .. import _require_specify_project
    from ._outputs import recording_outputs
    from ._refresh import check_redirected_directory, check_refresh_destination, refresh_files, trust_generated
    from ..extensions._skill_outputs import registry_output_hashes

    project_root = _require_specify_project()
    current = _read_integration_json(project_root)
    installed_keys = _installed_integration_keys(current)
    if key not in installed_keys:
        console.print(f"[red]Error:[/red] Integration '{key}' is not installed.")
        if installed_keys:
            console.print(f"[yellow]Installed integrations:[/yellow] {', '.join(installed_keys)}")
        else:
            console.print("Install one with: [cyan]specify integration install <key>[/cyan]")
        raise typer.Exit(1)

    integration = get_integration(key)
    if integration is None:
        console.print(f"[red]Error:[/red] Unknown integration '{key}'")
        raise typer.Exit(1)

    _, parsed_options = _resolve_integration_options(integration, current, key, None)
    selected_script = _resolve_integration_script_type(project_root, current, key)
    target_skills_mode = bool(
        integration.is_skills_mode(parsed_options, project_root=project_root)
    )

    with (
        project_files(project_root) as files,
        refresh_files(files),
        recording_outputs(project_root),
        integration.scoped_rendering_options(parsed_options, project_root=project_root),
        scoped_active_integration_options(
            project_root,
            key,
            ai_skills=target_skills_mode,
            script_type=selected_script,
        ),
    ):
        if key == "generic":
            from .generic import (
                configured_directories, configured_directory, registration_directory,
            )

            # Registration uses the resolved directory, so apply the project's
            # link policy to the configured one before anything is written.
            try:
                for directory in configured_directories(project_root):
                    check_refresh_destination(directory)
                check_redirected_directory(
                    configured_directory(project_root), registration_directory(project_root)
                )
            except (ValueError, OSError) as exc:
                console.print(f"[red]Error:[/red] {escape(str(exc))}")
                raise typer.Exit(1) from exc
        trust_generated(registry_output_hashes(project_root))
        _reregister_integration_artifacts(
            project_root,
            key,
            extensions_continuing="Installed extensions may need manual re-registration.",
            presets_continuing="Installed presets may need manual re-registration.",
            manifest_continuing="Manifest hashes for this integration may be stale.",
            files=files,
        )
