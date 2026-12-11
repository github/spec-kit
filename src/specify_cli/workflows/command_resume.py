"""Command handler for ``specify workflow resume``."""

from __future__ import annotations

from contextlib import ExitStack

from . import _commands as cli


@cli.workflow_app.command("resume")
def workflow_resume(
    run_id: str = cli.typer.Argument(..., help="Run ID to resume"),
    input_values: list[str] | None = cli.typer.Option(
        None, "--input", "-i", help="Updated input values as key=value pairs"
    ),
    json_output: bool = cli.typer.Option(
        False,
        "--json",
        help="Emit the resume outcome as a single JSON object instead of formatted text.",
    ),
):
    """Resume a paused or failed workflow run."""
    from ..integrations.installer import IntegrationInstallError
    from .engine import WorkflowEngine, _capture_diagnostics, _diagnostic_view
    from ._command_resume_state import _prepare_registry_owner

    project_root = cli._require_specify_project(load_integrations=False)
    inputs = cli._parse_input_values(input_values, json_output=json_output)
    err = cli._error_console(json_output)

    # Domain preparation owns the loaded snapshot and live root references.
    # Keep them through package loading, origin checks and continuation.
    engine = WorkflowEngine(project_root)
    with _capture_diagnostics() as diagnostics, ExitStack() as resume_scope:
        prepared = None
        try:
            prepared = resume_scope.enter_context(engine._prepare_resume(run_id))
            _prepare_registry_owner(prepared, resume_scope, cli._resolve_run_owner_root)
            pre_state = prepared.state
        except FileNotFoundError as exc:
            execution_state = (
                _diagnostic_view(prepared.state, exc) if prepared is not None
                else diagnostics.consume(exc)
            )
            if execution_state is not None:
                cli._fail_workflow_execution(
                    exc,
                    json_output=json_output,
                    state=execution_state,
                    resume=True,
                )
            if json_output:
                cli._fail_integration_load(FileNotFoundError(f"Run not found: {run_id}"), json_output=True, run_id=run_id)
            err.print(f"[red]Error:[/red] Run not found: {run_id}")
            raise cli.typer.Exit(1)
        except ValueError as exc:
            diagnostics.consume(exc)
            err.print(f"[red]Error:[/red] {cli._escape_markup(str(exc))}")
            raise cli.typer.Exit(1)
        except OSError as exc:
            execution_state = (
                _diagnostic_view(prepared.state, exc) if prepared is not None
                else diagnostics.consume(exc)
            )
            if execution_state is not None:
                cli._fail_workflow_execution(
                    exc,
                    json_output=json_output,
                    state=execution_state,
                    resume=True,
                )
            err.print(f"[red]Resume failed:[/red] {cli._escape_markup(str(exc))}")
            raise cli.typer.Exit(1)
        except Exception as exc:
            diagnostics.consume(exc)
            err.print(f"[red]Resume failed:[/red] {cli._escape_markup(str(exc))}")
            raise cli.typer.Exit(1)

        try:
            cli._load_project_workflow_plugins_or_exit(
                prepared.read_source.path, json_output=json_output, run_id=run_id,
                _source=prepared.read_source,
            )
            with cli._stdout_to_stderr_when(json_output):
                engine._load_integrations()
        except (IntegrationInstallError, OSError, ValueError) as exc:
            cli._fail_integration_load(exc, json_output=json_output, run_id=run_id)
        if not json_output:
            # Escape the literal bracket (\[) so Rich renders `[<step id>]` instead
            # of parsing it as a style tag named after the step id -- which it
            # silently swallows (losing the only identifying content on the line),
            # applies as formatting when the id happens to be a real style such as
            # `bold`, or raises MarkupError when the id forms a closing tag (`/`),
            # failing the whole run. Escape the interpolated values too, since both
            # come from workflow YAML. Mirrors the `\[<type>]` step-graph precedent
            # in workflow_info below.
            engine.on_step_start = lambda sid, label: cli.console.print(
                f"  \u25b8 \\[{cli._escape_markup(str(sid))}] "
                f"{cli._escape_markup(str(label))} \u2026"
            )

        if pre_state.installed_workflow_id is not None:
            cli._require_enabled_workflow(
                prepared.registry_root, pre_state.installed_workflow_id, err,
                _source=prepared.registry_source,
            )
        elif not pre_state.installed_origin_tracked:
            registered = cli._require_enabled_workflow(
                prepared.registry_root,
                pre_state.workflow_id,
                err,
                _source=prepared.registry_source,
            )
            # Authorization is a retained read. The real domain handoff applies
            # this decision only after validating execution authority.
            prepared._pending_origin = (
                pre_state.workflow_id if registered else None,
                True,
            )

        try:
            with cli._stdout_to_stderr_when(json_output):
                state = engine._resume_prepared(prepared, inputs or None)
        except FileNotFoundError as exc:
            execution_state = _diagnostic_view(prepared.state, exc)
            if execution_state is not None:
                cli._fail_workflow_execution(
                    exc,
                    json_output=json_output,
                    state=execution_state,
                    resume=True,
                )
            cli._fail_integration_load(
                FileNotFoundError(f"Run not found: {run_id}"),
                json_output=json_output,
                run_id=run_id,
            )
        except IntegrationInstallError as exc:
            execution_state = _diagnostic_view(prepared.state, exc)
            if execution_state is None:
                cli._fail_integration_load(exc, json_output=json_output, run_id=run_id)
            cli._fail_workflow_execution(
                exc,
                json_output=json_output,
                state=execution_state,
                resume=True,
            )
        except OSError as exc:
            cli._fail_workflow_execution(
                exc,
                json_output=json_output,
                state=_diagnostic_view(prepared.state, exc),
                resume=True,
            )
        except ValueError as exc:
            cli._fail_recorded_run(
                exc,
                json_output=json_output,
                state=_diagnostic_view(prepared.state, exc),
                resume=True,
            )
            err.print(f"[red]Error:[/red] {cli._escape_markup(str(exc))}")
            raise cli.typer.Exit(1)
        except Exception as exc:
            cli._fail_recorded_run(
                exc,
                json_output=json_output,
                state=_diagnostic_view(prepared.state, exc),
                resume=True,
            )
            err.print(f"[red]Resume failed:[/red] {cli._escape_markup(str(exc))}")
            raise cli.typer.Exit(1)

    if json_output:
        cli._emit_workflow_json(cli._workflow_run_payload(state))
        raise cli.typer.Exit(cli._run_outcome_exit_code(state.status.value))

    status_colors = {
        "completed": "green",
        "paused": "yellow",
        "failed": "red",
        "aborted": "red",
    }
    color = status_colors.get(state.status.value, "white")
    cli.console.print(f"\n[{color}]Status: {state.status.value}[/{color}]")

    err_msg = cli._failed_step_error(state)
    if err_msg:
        cli.console.print(f"[red]Error:[/red] {cli._escape_markup(err_msg)}")

    raise cli.typer.Exit(cli._run_outcome_exit_code(state.status.value))
