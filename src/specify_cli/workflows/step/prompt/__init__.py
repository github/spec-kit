"""Prompt step — sends an arbitrary prompt to an integration CLI."""

from __future__ import annotations

import math
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from specify_cli.events import HookInterpreterError
from specify_cli.integrations._capture import run_captured
from specify_cli.integrations.base import (
    DispatchSettingsError,
    check_dispatch_settings,
    requested_dispatch_settings,
)
from specify_cli.integrations.installer import project_dispatch
from specify_cli.workflows.base import StepBase, StepContext, StepResult, StepStatus
from specify_cli.workflows.expressions import evaluate_expression
from specify_cli.workflows.step._capture import (
    capture_errors,
    capture_failure,
    capture_limit,
    record_capture,
)
from specify_cli.workflows.step._dispatch_settings import (
    dispatch_setting_errors,
    dispatch_settings_failure,
    resolve_dispatch_settings,
)
from specify_cli.workflows.step._hook_preflight import (
    hook_preflight_failure,
    run_step_hook_preflight,
)


class PromptStep(StepBase):
    """Send a free-form prompt to an integration CLI.

    Unlike ``CommandStep`` which invokes an installed Spec Kit command
    by name (e.g. ``/speckit.specify`` or ``/speckit-specify``),
    ``PromptStep`` sends an arbitrary inline ``prompt:`` string
    directly to the CLI.  This is useful for ad-hoc instructions
    that don't map to a registered command.

    .. note::

        CLI output is streamed to the terminal for live progress.
        ``output.exit_code`` is always captured and can be referenced
        by later steps.  ``capture: true`` retains the CLI's textual
        stdout and stderr in ``output.stdout``/``output.stderr`` instead
        of streaming them, capped per stream by ``capture_max_bytes``.

    Example YAML::

        - id: review-security
          type: prompt
          prompt: "Review {{ inputs.file }} for security vulnerabilities"
          integration: claude
    """

    type_key = "prompt"

    def execute(self, config: dict[str, Any], context: StepContext) -> StepResult:
        prompt_template = config.get("prompt", "")
        prompt = evaluate_expression(prompt_template, context)
        if not isinstance(prompt, str):
            prompt = str(prompt)

        # Resolve integration (step → workflow default).
        # Fall back to the workflow default ONLY for a genuinely-unset value
        # (missing / YAML-null / empty string). A ``config.get(...) or ...``
        # would also swallow a falsey *non-string* ([], {}, 0, False), coercing
        # it to the default before the guard below runs — so on an unvalidated
        # execute() such a step would silently dispatch with the configured
        # default instead of failing. Fall through instead, so every non-string
        # reaches the type guard.
        integration = config.get("integration")
        if integration is None or integration == "":
            integration = context.default_integration
        if integration and isinstance(integration, str) and "{{" in integration:
            integration = evaluate_expression(integration, context)

        # Resolve model (same fallback rationale as 'integration' above).
        model = config.get("model")
        if model is None or model == "":
            model = context.default_model
        if model and isinstance(model, str) and "{{" in model:
            model = evaluate_expression(model, context)

        # A non-string integration/model — a literal list/dict/number that
        # skipped validation, an unvalidated workflow-level default, or an
        # expression that resolved to one — crashes downstream: get_integration()
        # uses the value as a dict key (raw TypeError on an unhashable list/dict,
        # even on a *validated* run) and build_exec_args() feeds model into the
        # CLI argv. Fail the step with the contract error rather than taking down
        # the whole run. ``None`` stays valid — it means "unset" and falls back
        # to dispatch-not-possible.
        if integration is not None and not isinstance(integration, str):
            return StepResult(
                status=StepStatus.FAILED,
                error=(
                    f"Prompt step {config.get('id', '?')!r}: 'integration' must "
                    f"be a string, got {type(integration).__name__}."
                ),
            )
        if model is not None and not isinstance(model, str):
            return StepResult(
                status=StepStatus.FAILED,
                error=(
                    f"Prompt step {config.get('id', '?')!r}: 'model' must be a "
                    f"string, got {type(model).__name__}."
                ),
            )

        dispatch = resolve_dispatch_settings(config, context, "Prompt")
        if isinstance(dispatch, str):
            return StepResult(status=StepStatus.FAILED, error=dispatch)

        # An invalid timeout reaches subprocess.run() and raises a raw
        # TypeError ("unsupported operand type(s) for +: 'float' and 'str'")
        # or ValueError, which the engine re-raises — taking down the whole
        # run with a message that names neither the step nor 'timeout'. Fail
        # this step cleanly instead, mirroring the shell step.
        timeout_error = self._timeout_error(config)
        if timeout_error is not None:
            return StepResult(status=StepStatus.FAILED, error=timeout_error)

        # Same rationale: fail the step on a malformed capture config rather
        # than silently streaming or capturing with a coerced limit.
        capture_config_errors = capture_errors(config, "Prompt")
        if capture_config_errors:
            return StepResult(
                status=StepStatus.FAILED, error=capture_config_errors[0]
            )
        capture_max_bytes = capture_limit(config)

        output: dict[str, Any] = {
            "prompt": prompt,
            "integration": integration,
            "model": model,
            **dispatch.outputs,
        }

        # Attempt CLI dispatch. A rejected dispatch setting fails the step;
        # any other error propagates.
        timeout = config.get("timeout", 300)
        try:
            dispatch_result = self._try_dispatch(
                prompt,
                integration,
                model,
                context,
                timeout=timeout,
                capture_max_bytes=capture_max_bytes,
                step_config=config,
                **dispatch.settings,
            )
        except DispatchSettingsError as exc:
            output["exit_code"] = 1
            output["dispatched"] = False
            return StepResult(
                status=StepStatus.FAILED,
                output=output,
                error=dispatch_settings_failure(
                    "Prompt", config, exc, dispatch.sources
                ),
            )
        except HookInterpreterError as exc:
            output["exit_code"] = 1
            output["dispatched"] = False
            return StepResult(
                status=StepStatus.FAILED,
                output=output,
                error=hook_preflight_failure("Prompt", config, exc),
            )

        if dispatch_result is not None:
            output["exit_code"] = dispatch_result["exit_code"]
            output["stdout"] = dispatch_result["stdout"]
            output["stderr"] = dispatch_result["stderr"]
            output["dispatched"] = True
            if capture_max_bytes is not None:
                record_capture(output, dispatch_result)
            if dispatch_result["exit_code"] != 0:
                if capture_max_bytes is not None:
                    error = capture_failure(
                        dispatch_result, subject="Prompt", timeout=timeout
                    )
                else:
                    error = (
                        dispatch_result["stderr"]
                        or f"Prompt exited with code {dispatch_result['exit_code']}"
                    )
                return StepResult(
                    status=StepStatus.FAILED,
                    output=output,
                    error=error,
                )
            return StepResult(
                status=StepStatus.COMPLETED,
                output=output,
            )
        else:
            output["exit_code"] = 1
            output["dispatched"] = False
            return StepResult(
                status=StepStatus.FAILED,
                output=output,
                error=(
                    f"Cannot dispatch prompt: "
                    f"integration {integration!r} "
                    f"CLI not found or not installed, "
                    f"or the integration does not support CLI dispatch. "
                    f"If the CLI is missing, install it; if the integration "
                    f"does not support CLI dispatch, set the step's "
                    f"'integration' to one that does."
                ),
            )

    @staticmethod
    def _timeout_error(config: dict[str, Any]) -> str | None:
        """Return an error message if ``config['timeout']`` is invalid, else None.

        Shared by execute() and validate() so both paths reject the same
        values with the same message, mirroring the shell step. An absent
        ``timeout`` is valid (the default is used). bool is a subclass of int,
        but ``timeout: true`` is a config error rather than a duration, so it
        is rejected explicitly. Non-finite floats (YAML ``.inf``/``.nan``) pass
        a plain ``> 0`` check but would raise in subprocess.run(), and a
        non-positive timeout makes subprocess.run() report an immediate
        TimeoutExpired, so both are rejected too.
        """
        if "timeout" not in config:
            return None
        timeout = config["timeout"]
        try:
            valid_timeout = (
                not isinstance(timeout, bool)
                and isinstance(timeout, (int, float))
                and timeout > 0
                and math.isfinite(timeout)
            )
        except OverflowError:
            # An int too large to convert to float (e.g. a 400-digit YAML
            # scalar) clears every clause above and raises here — and would
            # raise the same from subprocess.run(timeout=...).
            valid_timeout = False
        if not valid_timeout:
            return (
                f"Prompt step {config.get('id', '?')!r}: 'timeout' must be a "
                f"positive number of seconds, got {timeout!r}."
            )
        return None

    @staticmethod
    @project_dispatch
    def _try_dispatch(
        prompt: str,
        integration_key: str | None,
        model: str | None,
        context: StepContext,
        timeout: int = 300,
        capture_max_bytes: int | None = None,
        *,
        reasoning_effort: str | None = None,
        context_size: str | None = None,
        step_config: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Dispatch *prompt* directly through the integration CLI.

        With *capture_max_bytes* set, stdout and stderr are captured (bounded
        by that limit) and returned instead of streamed to the terminal.

        *reasoning_effort* and *context_size* are checked by
        ``check_dispatch_settings`` before executable detection and forwarded
        to ``build_exec_args`` only when set; a rejected setting raises
        ``DispatchSettingsError``.
        """
        if not integration_key or not isinstance(integration_key, str) or not prompt:
            # A non-string integration would raise TypeError: unhashable type
            # from get_integration's dict lookup and abort the run; treat it as
            # not dispatchable so execute() falls through to its FAILED result.
            return None

        try:
            from specify_cli.integrations import get_integration
        except ImportError:
            return None

        impl = get_integration(integration_key)
        if impl is None:
            return None

        dispatch_settings = requested_dispatch_settings(
            reasoning_effort=reasoning_effort, context_size=context_size
        )
        if dispatch_settings:
            check_dispatch_settings(impl, dispatch_settings, via="build_exec_args")

        project_root = (
            Path(context.project_root) if context.project_root else Path.cwd()
        )

        exec_args = impl.build_exec_args(
            prompt,
            model=model,
            output_json=False,
            project_root=project_root,
            **dispatch_settings,
        )

        # Check if the CLI tool is actually installed.
        # Try the integration key first (covers most agents), then fall back
        # to exec_args[0] for agents whose executable differs.
        cli_path = shutil.which(impl.key)
        fallback_cli_path = shutil.which(exec_args[0]) if exec_args else None
        if cli_path is None and fallback_cli_path is None:
            return None

        # Prompt dispatch executes exec_args directly; require a non-empty argv.
        if not exec_args:
            return None

        # Windows: ``subprocess.run`` calls ``CreateProcess``, which does not
        # consult ``PATHEXT``, so a bare command name like ``claude`` installed
        # as ``claude.cmd`` (the usual npm shim layout) fails with
        # ``WinError 2``. That OSError is swallowed below and reported as "CLI
        # not found or not installed" -- even though the preflight above just
        # found it. Reuse the already-resolved path so the shim is executed,
        # mirroring ``IntegrationBase.dispatch_command``, which the ``command``
        # step already goes through. On POSIX this is the same executable.
        if fallback_cli_path:
            exec_args = [fallback_cli_path, *exec_args[1:]]

        run_step_hook_preflight(
            "Prompt",
            step_config,
            impl,
            project_root,
            allow_probe_untrusted=context.allow_untrusted_hook_probes,
        )

        import subprocess

        if capture_max_bytes is not None:
            try:
                return run_captured(
                    exec_args,
                    cwd=str(project_root),
                    timeout=timeout,
                    max_bytes=capture_max_bytes,
                ).as_dispatch_result()
            except OSError:
                return None

        try:
            result = subprocess.run(
                exec_args,
                text=True,
                cwd=str(project_root),
                timeout=timeout,
            )
            return {
                "exit_code": result.returncode,
                "stdout": "",
                "stderr": "",
            }
        except KeyboardInterrupt:
            return {
                "exit_code": 130,
                "stdout": "",
                "stderr": "Interrupted by user",
            }
        except subprocess.TimeoutExpired:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": f"Prompt timed out after {timeout} seconds.",
            }
        except OSError:
            return None

    def validate(self, config: dict[str, Any]) -> list[str]:
        errors = super().validate(config)
        if "prompt" not in config:
            errors.append(
                f"Prompt step {config.get('id', '?')!r} is missing 'prompt' field."
            )
        elif not isinstance(config["prompt"], str):
            # execute() str()-coerces prompt and dispatches it to the
            # integration CLI, so a null or list 'prompt' would send the Python
            # repr ('None', "['review', 'this']") to the model as instructions —
            # silently wrong, with no error. Reject non-strings at validation,
            # mirroring the shell-step 'run' and command-step input/options type
            # checks. An expression like "{{ ... }}" is still a str, so it stays
            # valid.
            errors.append(
                f"Prompt step {config.get('id', '?')!r}: 'prompt' must be a "
                f"string, got {type(config['prompt']).__name__}."
            )
        # execute() passes 'integration' to get_integration(), which uses it as a
        # dict key — a non-string (list/dict) raises a raw TypeError (unhashable),
        # even on a validated run — and feeds 'model' into the CLI argv. Reject a
        # literal non-string here, mirroring the 'prompt' check above. ``None``
        # (an explicit ``integration:``/``model:`` YAML null) means "inherit the
        # workflow default" and stays valid; an expression like "{{ ... }}" is
        # still a str, so it stays valid too.
        integration = config.get("integration")
        if integration is not None and not isinstance(integration, str):
            errors.append(
                f"Prompt step {config.get('id', '?')!r}: 'integration' must be a "
                f"string, got {type(integration).__name__}."
            )
        model = config.get("model")
        if model is not None and not isinstance(model, str):
            errors.append(
                f"Prompt step {config.get('id', '?')!r}: 'model' must be a "
                f"string, got {type(model).__name__}."
            )
        errors.extend(dispatch_setting_errors(config, "Prompt"))
        timeout_error = self._timeout_error(config)
        if timeout_error is not None:
            errors.append(timeout_error)
        errors.extend(capture_errors(config, "Prompt"))
        return errors
