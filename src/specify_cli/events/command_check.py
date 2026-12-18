"""CLI adapter for ``specify event check``."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import typer

from . import event_app


@event_app.command("check")
def event_check(
    integration: str | None = typer.Option(
        None,
        "--integration",
        "-i",
        help="Check a specific event-capable integration instead of all installed integrations.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit machine-readable JSON output.",
    ),
    probe: bool = typer.Option(
        False,
        "--probe",
        help="Execution-probe project-local and configured hook interpreters to verify they run.",
    ),
) -> None:
    """Verify that generated event hooks can resolve a runnable Python interpreter."""
    from .._console import _stdout_to_stderr_when
    from .._project import (
        ProjectResolutionError,
        _resolve_init_dir_override_unrendered,
        preflight_project_policy,
        render_project_error,
    )
    from ..integrations.installer import IntegrationInstallError, project_integrations
    from . import (
        EventCheckError,
        check_project_event_interpreters,
        format_missing_hook_interpreter_message,
    )

    try:
        project_root = _resolve_init_dir_override_unrendered()
        if project_root is None:
            project_root = Path.cwd()
            preflight_project_policy(project_root)
    except ProjectResolutionError as exc:
        if json_output:
            raw_init_dir = os.environ.get("SPECIFY_INIT_DIR", "")
            typer.echo(
                json.dumps(
                    {
                        "ok": False,
                        "project_root": raw_init_dir or str(Path.cwd()),
                        "error": str(exc),
                        "integrations": [],
                    },
                    indent=2,
                )
            )
            raise typer.Exit(code=1) from None
        render_project_error(exc)

    try:
        with _stdout_to_stderr_when(json_output):
            with project_integrations(project_root):
                results = check_project_event_interpreters(
                    project_root,
                    integration_key=integration,
                    allow_probe_untrusted=probe,
                )
    except (EventCheckError, IntegrationInstallError, OSError, ValueError) as exc:
        if json_output:
            error_payload: dict[str, Any] = {
                "ok": False,
                "project_root": str(project_root),
                "error": str(exc),
                "integrations": [],
            }
            if isinstance(exc, EventCheckError):
                error_payload["error_code"] = exc.code
                error_payload["error_details"] = exc.details
                error_payload["retryable"] = exc.retryable
            typer.echo(json.dumps(error_payload, indent=2))
        else:
            typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from None

    all_ok = all(status.available for _, _, status in results)
    entries = [
        {
            "integration": key,
            "hooks_installed": installed,
            "available": status.available,
            "verified": status.verified,
            "interpreter": status.interpreter,
            "resolved_path": status.resolved_path,
            "resolution_kind": status.resolution_kind,
            "tried": list(status.tried),
            "message": (
                None
                if status.available
                else (status.message or format_missing_hook_interpreter_message(status, key))
            ),
        }
        for key, installed, status in results
    ]

    if json_output:
        typer.echo(
            json.dumps(
                {
                    "ok": all_ok,
                    "project_root": str(project_root),
                    "integrations": entries,
                },
                indent=2,
            )
        )
        raise typer.Exit(code=0 if all_ok else 1)

    if not entries:
        typer.echo("No event-capable integrations are installed in this project.")
        raise typer.Exit(code=0)

    for entry in entries:
        hooks_note = "hooks installed" if entry["hooks_installed"] else "no hooks installed"
        if entry["available"]:
            detail = entry["resolved_path"] or entry["interpreter"]
            kind_label = (
                entry["resolution_kind"]
                if entry["verified"]
                else f"{entry['resolution_kind']}, unverified"
            )
            typer.echo(
                f"[OK] {entry['integration']} ({hooks_note}): "
                f"{entry['interpreter']} -> {detail} [{kind_label}]"
            )
        else:
            typer.echo(
                f"[FAIL] {entry['integration']} ({hooks_note}): {entry['message']}",
                err=True,
            )

    raise typer.Exit(code=0 if all_ok else 1)
