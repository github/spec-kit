"""Pi Coding Agent integration."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
import sys
from typing import TYPE_CHECKING, Any

from .._capture import run_captured
from .._context import (
    dispatch_which,
    env_key_matches,
    integration_environment,
    resolve_dispatch_executable,
    scoped_dispatch,
)
from ..base import (
    MarkdownIntegration,
    check_dispatch_settings,
    requested_dispatch_settings,
)
from ._events import (
    PI_PYTHON_ENV,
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
        import subprocess

        if stream and capture_max_bytes is not None:
            raise ValueError("capture_max_bytes requires stream=False.")

        self.validate_runtime_config(integration_args, integration_options)
        dispatch_settings = requested_dispatch_settings(
            reasoning_effort=reasoning_effort, context_size=context_size
        )
        if dispatch_settings:
            check_dispatch_settings(self, dispatch_settings, via="build_exec_args")
        prompt = self._build_dispatch_prompt(command_name, args, project_root)
        if output_json is None:
            output_json = not stream
        exec_args = self.build_exec_args(
            prompt,
            model=model,
            output_json=output_json,
            integration_args=integration_args,
            integration_options=integration_options,
            project_root=project_root,
            **dispatch_settings,
        )

        if exec_args is None:
            msg = (
                f"Integration {self.key!r} does not support CLI dispatch. "
                f"Override build_exec_args() to enable it."
            )
            raise NotImplementedError(msg)

        resolved = resolve_dispatch_executable(exec_args[0], which=dispatch_which)
        if resolved is None:
            raise FileNotFoundError(f"Integration executable not found: {exec_args[0]}")
        exec_args = [resolved, *exec_args[1:]]

        cwd = str(project_root) if project_root else None
        env = integration_environment(additional_context)
        for key in list(env):
            if env_key_matches(key, PI_PYTHON_ENV):
                del env[key]
        if sys.executable:
            env[PI_PYTHON_ENV] = sys.executable

        if stream:
            try:
                result = subprocess.run(
                    exec_args,
                    text=True,
                    cwd=cwd,
                    env=env,
                )
            except KeyboardInterrupt:
                return {
                    "exit_code": 130,
                    "stdout": "",
                    "stderr": "Interrupted by user",
                }
            return {
                "exit_code": result.returncode,
                "stdout": "",
                "stderr": "",
            }

        if capture_max_bytes is not None:
            return run_captured(
                exec_args,
                cwd=cwd,
                timeout=timeout,
                max_bytes=capture_max_bytes,
                env=env,
            ).as_dispatch_result()

        result = subprocess.run(
            exec_args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=cwd,
            timeout=timeout,
            env=env,
        )
        return {
            "exit_code": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
        }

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
