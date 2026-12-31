"""Shared hook-interpreter pre-flight checks for workflow steps that dispatch CLIs.

When a workflow ``command`` or ``prompt`` step relies on Specify event hooks —
either because the step explicitly requests hook-delivered behavior (such as
``additional_context``) or because the target integration has active Specify
hooks installed in the project — dispatching the agent CLI without a runnable
hook Python interpreter would fail open inside the agent and silently drop hook
behavior. This module validates interpreter availability before the CLI starts.
"""

from __future__ import annotations

import warnings
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from rich.markup import escape

from specify_cli._console import err_console
from specify_cli.events import (
    HookInterpreterError,
    HookInterpreterStatus,
    _is_path_inside_project,
    format_unverified_hook_interpreter_message,
    has_installed_integration_events,
    preflight_hook_interpreter,
)
from specify_cli.integrations.base import IntegrationBase


def step_requires_hooks(
    config: Mapping[str, Any] | None,
    integration: IntegrationBase,
    project_root: Path | None,
) -> bool:
    """Return True when dispatching *config* through *integration* relies on hooks."""
    if not integration.supports_events():
        return False
    if config and _has_explicit_hook_dependency(config):
        return True
    target_root = project_root if project_root is not None else Path.cwd()
    return has_installed_integration_events(integration, target_root)


def _has_explicit_hook_dependency(config: Mapping[str, Any]) -> bool:
    """Return True when *config* declares a hook-dependent step field."""
    additional_context = config.get("additional_context")
    if isinstance(additional_context, str):
        return bool(additional_context.strip())
    if isinstance(additional_context, (list, dict)):
        return bool(additional_context)
    return bool(additional_context)


def check_step_hook_interpreter(
    config: Mapping[str, Any] | None,
    integration: IntegrationBase,
    project_root: Path | None,
    *,
    allow_probe_untrusted: bool = False,
) -> HookInterpreterStatus | None:
    """Run the hook-interpreter pre-flight check before spawning an agent CLI.

    Returns ``None`` when the step does not depend on event hooks, returns the
    resolved :class:`HookInterpreterStatus` when a runnable interpreter is
    confirmed, and raises :class:`HookInterpreterError` with an actionable
    remediation message when no runnable interpreter can be resolved.

    Project-controlled hook files never authorize executing untrusted project
    binaries on their own; untrusted probing runs only when the caller supplies
    an explicit trusted execution decision (``allow_probe_untrusted=True``)
    and the integration has recognized hooks installed. Otherwise, pre-flight
    retains static checks for project-local interpreters.
    """
    if not integration.supports_events():
        return None
    explicit = bool(config and _has_explicit_hook_dependency(config))
    target_root = project_root if project_root is not None else Path.cwd()
    has_installed = has_installed_integration_events(integration, target_root)
    if not explicit and not has_installed:
        return None
    return preflight_hook_interpreter(
        integration,
        target_root,
        required=explicit,
        allow_probe_untrusted=allow_probe_untrusted and has_installed,
    )


def hook_preflight_failure(
    label: str,
    config: Mapping[str, Any],
    error: HookInterpreterError,
) -> str:
    """Format an actionable workflow step failure for a missing hook interpreter."""
    return f"{label} step {config.get('id', '?')!r}: {error}"


def _emit_hook_preflight_warning(
    label: str,
    config: Mapping[str, Any],
    detail: str,
) -> None:
    """Emit a non-fatal warning when optional installed hooks lack a verified interpreter."""
    message = f"{label} step {config.get('id', '?')!r}: {detail}"
    err_console.print(f"[yellow]Warning:[/yellow] {escape(message)}")
    warnings.warn(message, UserWarning, stacklevel=3)


def run_step_hook_preflight(
    label: str,
    config: Mapping[str, Any] | None,
    integration: IntegrationBase,
    project_root: Path | None,
    *,
    allow_probe_untrusted: bool = False,
) -> HookInterpreterStatus | None:
    """Enforce hard preflight failure for required hooks and warn for optional hooks."""
    explicit = bool(config and _has_explicit_hook_dependency(config))
    try:
        status = check_step_hook_interpreter(
            config,
            integration,
            project_root,
            allow_probe_untrusted=allow_probe_untrusted,
        )
    except HookInterpreterError as exc:
        if explicit:
            raise
        _emit_hook_preflight_warning(label, config or {}, str(exc))
        return None
    if status is not None and not status.verified and not explicit:
        target_root = project_root if project_root is not None else Path.cwd()
        is_project_local = status.resolution_kind == "venv" or (
            status.resolved_path is not None
            and _is_path_inside_project(status.resolved_path, target_root)
        )
        if is_project_local:
            _emit_hook_preflight_warning(
                label,
                config or {},
                format_unverified_hook_interpreter_message(status, integration.key),
            )
    return status
