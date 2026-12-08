"""Shared hook-interpreter pre-flight checks for workflow steps that dispatch CLIs.

When a workflow ``command`` or ``prompt`` step relies on Specify event hooks —
either because the step explicitly requests hook-delivered behavior (such as
``additional_context``) or because the target integration has active Specify
hooks installed in the project — dispatching the agent CLI without a runnable
hook Python interpreter would fail open inside the agent and silently drop hook
behavior. This module validates interpreter availability before the CLI starts.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from specify_cli.events import (
    HookInterpreterError,
    HookInterpreterStatus,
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
) -> HookInterpreterStatus | None:
    """Run the hook-interpreter pre-flight check before spawning an agent CLI.

    Returns ``None`` when the step does not depend on event hooks, returns the
    resolved :class:`HookInterpreterStatus` when a runnable interpreter is
    confirmed, and raises :class:`HookInterpreterError` with an actionable
    remediation message when no runnable interpreter can be resolved.

    Because this gate runs immediately before an explicitly authorized workflow
    CLI dispatch, it enables ``allow_probe_untrusted=True`` **only** when the
    project actually has installed Specify hooks that the agent CLI is about to
    execute. When a step declares ``additional_context`` without any installed
    hooks, pre-flight still validates interpreter availability statically
    (``allow_probe_untrusted=False``) so an untrusted project ``.venv`` binary
    is never executed.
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
        allow_probe_untrusted=has_installed,
    )


def hook_preflight_failure(
    label: str,
    config: Mapping[str, Any],
    error: HookInterpreterError,
) -> str:
    """Format an actionable workflow step failure for a missing hook interpreter."""
    return f"{label} step {config.get('id', '?')!r}: {error}"
