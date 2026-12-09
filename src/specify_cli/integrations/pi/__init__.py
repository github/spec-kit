"""Pi Coding Agent integration."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .._context import scoped_dispatch
from ..base import MarkdownIntegration
from ._events import (
    ensure_pi_context_python,
    install_pi_events,
    preflight_pi_events,
    read_pi_installed_event_handlers,
    remove_pi_events,
)

if TYPE_CHECKING:
    from ...events import InstalledEventHandler, ResolvedEvents
    from ..manifest import IntegrationManifest


class PiIntegration(MarkdownIntegration):
    key = "pi"
    config = {
        "name": "Pi Coding Agent",
        "folder": ".pi/",
        "commands_subdir": "prompts",
        "install_url": "https://www.npmjs.com/package/@earendil-works/pi-coding-agent",
        "requires_cli": True,
    }
    registrar_config = {
        "dir": ".pi/prompts",
        "format": "markdown",
        "args": "$ARGUMENTS",
        "extension": ".md",
    }
    multi_install_safe = True
    CANONICAL_TO_NATIVE = {"session_start": "before_agent_start"}
    events_config_file = ".pi/extensions/speckit-events.ts"
    events_format = "custom"
    context_delivery_events = frozenset({"session_start"})

    def preflight_custom_events(
        self,
        project_root: Path,
        filtered: ResolvedEvents,
        *,
        force: bool = False,
    ) -> None:
        preflight_pi_events(self, project_root, filtered, force=force)

    def install_custom_events(
        self,
        project_root: Path,
        manifest: IntegrationManifest,
        filtered: ResolvedEvents,
        *,
        force: bool = False,
    ) -> list[Path]:
        return install_pi_events(self, project_root, manifest, filtered, force=force)

    def remove_custom_events(
        self,
        project_root: Path,
        manifest: IntegrationManifest | None,
        *,
        force: bool = False,
        check_only: bool = False,
    ) -> bool:
        return remove_pi_events(self, project_root, manifest, force=force, check_only=check_only)

    def installed_event_handlers(
        self, project_root: Path
    ) -> dict[str, list[InstalledEventHandler]] | None:
        return read_pi_installed_event_handlers(self, project_root)

    @scoped_dispatch
    def dispatch_command(
        self,
        command_name: str,
        args: str = "",
        *,
        project_root: Path | None = None,
        model: str | None = None,
        timeout: int = 600,
        stream: bool = True,
        integration_args: Sequence[str] | None = None,
        integration_options: Mapping[str, Any] | None = None,
        output_json: bool | None = None,
        capture_max_bytes: int | None = None,
        reasoning_effort: str | None = None,
        context_size: str | None = None,
        additional_context: str | None = None,
    ) -> dict[str, Any]:
        if additional_context:
            ensure_pi_context_python(project_root if project_root is not None else Path.cwd())
        return super().dispatch_command(
            command_name,
            args,
            project_root=project_root,
            model=model,
            timeout=timeout,
            stream=stream,
            integration_args=integration_args,
            integration_options=integration_options,
            output_json=output_json,
            capture_max_bytes=capture_max_bytes,
            reasoning_effort=reasoning_effort,
            context_size=context_size,
            additional_context=additional_context,
        )

    def build_exec_args(
        self,
        prompt: str,
        *,
        model: str | None = None,
        output_json: bool = True,
        integration_args: Sequence[str] | None = None,
        integration_options: Mapping[str, Any] | None = None,
        project_root: Path | None = None,
    ) -> list[str] | None:
        """Build CLI arguments for non-interactive ``pi`` execution.

        ``MarkdownIntegration``'s default requests ``--output-format json``,
        which Pi does not define: it rejects the unknown option and exits 1
        before the prompt runs. Pi selects JSONL events with ``--mode json``,
        the same flag the OMP integration already passes.
        """
        self.validate_runtime_config(integration_args, integration_options)
        if not self.config or not self.config.get("requires_cli"):
            return None
        args = [self._resolve_executable(), "-p", prompt]
        self._apply_extra_args_env_var(args)
        if model:
            args.extend(["--model", model])
        if output_json:
            args.extend(["--mode", "json"])
        return args
