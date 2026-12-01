"""Hook interpreter prerequisite checks before workflow work starts."""

from __future__ import annotations

import os
import sys
from unittest.mock import Mock

import pytest

from specify_cli.integrations.manifest import IntegrationManifest
from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine


def install_hook_claim(root, key="copilot"):
    manifest = IntegrationManifest(key, root)
    manifest.record_file(".specify/events.py", "# dispatcher\n", ownership="shared")
    manifest.save()


def test_preflight_does_not_read_manifest_for_unsafe_target(tmp_path, monkeypatch):
    from specify_cli.events import preflight_integration_hooks

    load = Mock(
        side_effect=AssertionError("must not read a user-selected manifest path")
    )
    monkeypatch.setattr(IntegrationManifest, "load", load)
    preflight_integration_hooks(tmp_path, "../../outside")
    load.assert_not_called()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink fixture")
@pytest.mark.parametrize("linked", ["directory", "manifest"])
def test_preflight_rejects_symlinked_manifest_state(tmp_path, linked):
    from specify_cli.events import installed_hook_integrations
    from specify_cli.integrations.installer import IntegrationInstallError

    root = tmp_path / "project"
    state = root / ".specify/integrations"
    state.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    if linked == "directory":
        state.symlink_to(outside, target_is_directory=True)
    else:
        state.mkdir()
        external = outside / "copilot.manifest.json"
        external.write_text("{}", encoding="utf-8")
        (state / external.name).symlink_to(external)
    with pytest.raises(IntegrationInstallError, match="[Ss]ymlink"):
        installed_hook_integrations(root)


def definition(integration="copilot"):
    return WorkflowDefinition(
        {
            "workflow": {
                "id": "hooks",
                "name": "Hooks",
                "version": "1.0",
                "integration": integration,
            },
            "steps": [
                {"id": "first", "type": "shell", "run": "echo should-not-run"},
                {"id": "agent", "type": "command", "command": "speckit.plan"},
            ],
        }
    )


def test_missing_interpreter_blocks_before_any_step(tmp_path, monkeypatch):
    install_hook_claim(tmp_path)
    from specify_cli import hook_interpreters

    monkeypatch.setattr(
        hook_interpreters, "resolve_hook_interpreter", lambda root: None
    )
    engine = WorkflowEngine(tmp_path)
    engine._execute_steps = Mock()
    starts = Mock()
    engine.on_step_start = starts
    with pytest.raises(ValueError, match="hook interpreter.*copilot"):
        engine.execute(definition())
    starts.assert_not_called()


@pytest.mark.parametrize(
    "hook_key,dispatch_key",
    [("claude", "copilot"), (None, "copilot"), ("copilot", None)],
)
def test_unrelated_or_absent_hooks_do_not_block(
    tmp_path, monkeypatch, hook_key, dispatch_key
):
    if hook_key:
        install_hook_claim(tmp_path, hook_key)
    from specify_cli import hook_interpreters

    probe = Mock(return_value=None)
    monkeypatch.setattr(hook_interpreters, "resolve_hook_interpreter", probe)
    engine = WorkflowEngine(tmp_path)
    engine._execute_steps = Mock()
    workflow = definition(dispatch_key)
    if dispatch_key is None:
        workflow.data["steps"] = [{"id": "shell", "type": "shell", "run": "echo ok"}]
        workflow = WorkflowDefinition(workflow.data)
    engine.execute(workflow)
    probe.assert_not_called()


def test_working_interpreter_allows_dependent_workflow(tmp_path, monkeypatch):
    install_hook_claim(tmp_path)
    from specify_cli import hook_interpreters

    monkeypatch.setattr(
        hook_interpreters, "resolve_hook_interpreter", lambda root: ("python",)
    )
    engine = WorkflowEngine(tmp_path)
    engine._execute_steps = Mock()
    engine.execute(definition())
    engine._execute_steps.assert_called_once()


def test_resume_rechecks_before_more_steps(tmp_path, monkeypatch):
    from specify_cli import hook_interpreters
    from specify_cli.workflows.base import RunStatus

    install_hook_claim(tmp_path)
    monkeypatch.setattr(
        hook_interpreters, "resolve_hook_interpreter", lambda root: ("python",)
    )
    engine = WorkflowEngine(tmp_path)

    def pause(steps, context, state, registry):
        state.status = RunStatus.PAUSED

    engine._execute_steps = pause
    state = engine.execute(definition())
    monkeypatch.setattr(
        hook_interpreters, "resolve_hook_interpreter", lambda root: None
    )
    engine._execute_steps = Mock()
    with pytest.raises(ValueError, match="hook interpreter"):
        engine.resume(state.run_id)
    engine._execute_steps.assert_not_called()


@pytest.mark.parametrize("operation", ["install", "refresh"])
def test_install_and_refresh_warn_without_failing(
    tmp_path, monkeypatch, capsys, operation
):
    from specify_cli import hook_interpreters
    from specify_cli.events import install_integration_events
    from specify_cli.integrations.copilot import CopilotIntegration

    monkeypatch.setattr(
        hook_interpreters, "resolve_hook_interpreter", lambda root: None
    )
    for _ in range(2 if operation == "refresh" else 1):
        manifest = IntegrationManifest("copilot", tmp_path)
        install_integration_events(
            CopilotIntegration(),
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.demo"}]},
        )
    warning = capsys.readouterr().err
    assert "Warning:" in warning and "copilot" in warning
    assert "PATH" in warning and "retry" in warning
    assert "unverified" in warning
    assert (tmp_path / ".github/hooks/speckit.json").is_file()


@pytest.mark.parametrize("enabled", [True, False, None])
def test_working_or_disabled_hooks_do_not_warn(tmp_path, monkeypatch, capsys, enabled):
    from specify_cli import hook_interpreters
    from specify_cli.events import install_integration_events
    from specify_cli.integrations.copilot import CopilotIntegration

    probe = Mock(return_value=("python",))
    monkeypatch.setattr(hook_interpreters, "resolve_hook_interpreter", probe)
    install_integration_events(
        CopilotIntegration(),
        tmp_path,
        IntegrationManifest("copilot", tmp_path),
        {"session_start": [{"command": "speckit.demo"}]}
        if enabled
        else {"session_start": []}
        if enabled is None
        else {},
    )
    assert not capsys.readouterr().err
    assert probe.call_count == int(enabled is True)


@pytest.mark.parametrize("take_hook", [True, False])
def test_only_selected_branch_requires_hooks(tmp_path, monkeypatch, take_hook):
    from specify_cli import hook_interpreters

    install_hook_claim(tmp_path)
    monkeypatch.setattr(
        hook_interpreters, "resolve_hook_interpreter", lambda root: None
    )
    workflow = definition()
    workflow.data["inputs"] = {"take_hook": {"type": "boolean", "default": take_hook}}
    workflow.data["steps"] = [
        {
            "id": "branch",
            "type": "if",
            "condition": "{{ inputs.take_hook }}",
            "then": [workflow.steps[1]],
            "else": [],
        }
    ]
    engine = WorkflowEngine(tmp_path)
    engine._execute_steps = Mock()
    if take_hook:
        with pytest.raises(ValueError, match="hook interpreter"):
            engine.execute(WorkflowDefinition(workflow.data))
        engine._execute_steps.assert_not_called()
    else:
        engine.execute(WorkflowDefinition(workflow.data))
        engine._execute_steps.assert_called_once()


@pytest.mark.parametrize("kind", ["if", "while"])
def test_preflight_preserves_false_text_condition_semantics(
    tmp_path, monkeypatch, kind
):
    from specify_cli import hook_interpreters

    install_hook_claim(tmp_path)
    monkeypatch.setattr(
        hook_interpreters, "resolve_hook_interpreter", lambda root: None
    )
    workflow = definition()
    workflow.data["inputs"] = {"condition": {"type": "string", "default": " false\n"}}
    workflow.data["steps"] = [
        {
            "id": "branch",
            "type": kind,
            "condition": "{{ inputs.condition }}",
            "then" if kind == "if" else "steps": [workflow.steps[1]],
        }
    ]
    engine = WorkflowEngine(tmp_path)
    engine._execute_steps = Mock()
    engine.execute(WorkflowDefinition(workflow.data))
    engine._execute_steps.assert_called_once()


@pytest.mark.parametrize("take_hook", [True, False])
def test_resume_checks_frozen_branch_not_changed_condition(
    tmp_path, monkeypatch, take_hook
):
    from specify_cli import hook_interpreters
    from specify_cli.workflows import STEP_REGISTRY
    from specify_cli.workflows.base import StepResult, StepStatus

    install_hook_claim(tmp_path)
    monkeypatch.setattr(
        hook_interpreters, "resolve_hook_interpreter", lambda root: ("python",)
    )
    hold = Mock()
    hold.execute.return_value = StepResult(status=StepStatus.PAUSED)
    monkeypatch.setitem(STEP_REGISTRY, "hold", hold)
    workflow = definition()
    workflow.data["inputs"] = {"take_hook": {"type": "boolean", "default": take_hook}}
    workflow.data["steps"] = [
        {
            "id": "branch",
            "type": "if",
            "condition": "{{ inputs.take_hook }}",
            "then": [{"id": "hold", "type": "hold"}, workflow.steps[1]],
            "else": [{"id": "hold", "type": "hold"}],
        }
    ]
    engine = WorkflowEngine(tmp_path)
    state = engine.execute(WorkflowDefinition(workflow.data))
    hold.execute.reset_mock()
    monkeypatch.setattr(
        hook_interpreters, "resolve_hook_interpreter", lambda root: None
    )
    if take_hook:
        with pytest.raises(ValueError, match="hook interpreter"):
            engine.resume(state.run_id, {"take_hook": False})
    else:
        engine._execute_steps = Mock()
        engine.resume(state.run_id, {"take_hook": True})
        engine._execute_steps.assert_called_once()
    hold.execute.assert_not_called()


def test_dynamic_target_checks_after_producer_before_dispatch(tmp_path, monkeypatch):
    from specify_cli import hook_interpreters
    from specify_cli.integrations.copilot import CopilotIntegration
    from specify_cli.workflows import STEP_REGISTRY
    from specify_cli.workflows.base import StepResult

    install_hook_claim(tmp_path)
    monkeypatch.setattr(
        hook_interpreters, "resolve_hook_interpreter", lambda root: None
    )
    dispatch = Mock(side_effect=AssertionError("must not dispatch without interpreter"))
    monkeypatch.setattr(CopilotIntegration, "dispatch_command", dispatch)
    producer = Mock()
    producer.execute.return_value = StepResult(output={"agent": "copilot"})
    monkeypatch.setitem(STEP_REGISTRY, "produce", producer)
    workflow = definition()
    workflow.data["steps"] = [
        {"id": "producer", "type": "produce"},
        {**workflow.steps[1], "integration": "{{ steps.producer.output.agent }}"},
    ]
    state = WorkflowEngine(tmp_path).execute(WorkflowDefinition(workflow.data))
    producer.execute.assert_called_once()
    dispatch.assert_not_called()
    assert state.status.value == "failed"
    assert "hook interpreter" in state.error


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink repair fixture")
def test_repair_allows_same_workflow_to_retry(tmp_path, monkeypatch):
    from specify_cli import hook_interpreters

    install_hook_claim(tmp_path)
    interpreter = tmp_path / ".venv/bin/python"
    monkeypatch.setattr(
        hook_interpreters,
        "interpreter_candidates",
        lambda **kwargs: [(".venv/bin/python",)],
    )
    engine = WorkflowEngine(tmp_path)
    engine._execute_steps = Mock()
    with pytest.raises(ValueError, match="retry"):
        engine.execute(definition())
    interpreter.parent.mkdir(parents=True)
    interpreter.symlink_to(sys.executable)
    state = engine.execute(definition())
    assert state.status.value == "completed"
    engine._execute_steps.assert_called_once()


@pytest.mark.parametrize(
    "items,blocked",
    [([], False), ([{"agent": "claude"}], False), ([{"agent": "copilot"}], True)],
)
def test_fan_out_preflight_uses_each_item(tmp_path, monkeypatch, items, blocked):
    from specify_cli import hook_interpreters

    install_hook_claim(tmp_path)
    monkeypatch.setattr(
        hook_interpreters, "resolve_hook_interpreter", lambda root: None
    )
    workflow = definition()
    workflow.data["steps"] = [
        {
            "id": "fan",
            "type": "fan-out",
            "items": items,
            "step": {**workflow.steps[1], "integration": "{{ item.agent }}"},
        }
    ]
    engine = WorkflowEngine(tmp_path)
    engine._execute_steps = Mock()
    if blocked:
        with pytest.raises(ValueError, match="hook interpreter"):
            engine.execute(WorkflowDefinition(workflow.data))
        engine._execute_steps.assert_not_called()
    else:
        engine.execute(WorkflowDefinition(workflow.data))
        engine._execute_steps.assert_called_once()


@pytest.mark.parametrize(
    "supplied,blocked",
    [
        ({}, True),
        ({"agent": "claude"}, False),
        ({"agent": "{{ steps.producer.output.agent }}"}, False),
    ],
)
def test_nested_preflight_preserves_input_overrides_and_defaults(
    tmp_path, monkeypatch, supplied, blocked
):
    from specify_cli import hook_interpreters
    from specify_cli.workflows import composition

    install_hook_claim(tmp_path)
    monkeypatch.setattr(
        hook_interpreters, "resolve_hook_interpreter", lambda root: None
    )
    child = definition()
    child.data["inputs"] = {"agent": {"type": "string", "default": "copilot"}}
    child.data["steps"] = [{**child.steps[1], "integration": "{{ inputs.agent }}"}]
    monkeypatch.setattr(
        composition, "resolve_target", lambda *args: WorkflowDefinition(child.data)
    )
    workflow = definition()
    workflow.data["steps"] = [
        {"id": "call", "type": "workflow", "workflow": "child", "input": supplied}
    ]
    engine = WorkflowEngine(tmp_path)
    engine._execute_steps = Mock()
    if blocked:
        with pytest.raises(ValueError, match="hook interpreter"):
            engine.execute(WorkflowDefinition(workflow.data))
        engine._execute_steps.assert_not_called()
    else:
        engine.execute(WorkflowDefinition(workflow.data))
        engine._execute_steps.assert_called_once()


@pytest.mark.parametrize(
    "previous,current,rebind,blocked",
    [
        ("copilot", "claude", True, False),
        ("claude", "copilot", True, True),
        ("copilot", "claude", False, True),
        ("claude", "copilot", False, False),
    ],
)
def test_bound_workflow_preflight_matches_resume_input_rebinding(
    tmp_path,
    monkeypatch,
    previous,
    current,
    rebind,
    blocked,
):
    import yaml

    from specify_cli import hook_interpreters
    from specify_cli.workflows._execution import new_execution, occurrences
    from specify_cli.workflows.base import StepContext

    install_hook_claim(tmp_path)
    monkeypatch.setattr(
        hook_interpreters, "resolve_hook_interpreter", lambda root: None
    )
    child = definition()
    child.data["inputs"] = {"agent": {"type": "string"}}
    child.data["steps"] = [{**child.steps[1], "integration": "{{ inputs.agent }}"}]
    child = WorkflowDefinition(child.data)
    call = {
        "id": "call",
        "type": "workflow",
        "workflow": "child",
        "input": {"agent": "{{ inputs.agent }}"},
    }
    execution = new_execution([call], 0, {})
    execution["sequence"]["nodes"][0].update(
        phase="children",
        binding={
            "workflow": "child",
            "definition": yaml.safe_dump(child.data),
            "inputs": {"agent": previous},
            "workflow_dir": "",
        },
        children=[occurrences(child.steps)],
    )
    context = StepContext(inputs={"agent": current}, project_root=str(tmp_path))
    engine = WorkflowEngine(tmp_path)
    if blocked:
        with pytest.raises(ValueError, match="hook interpreter"):
            engine._preflight_hook_interpreters(
                [call], context, execution=execution, rebind=rebind
            )
    else:
        engine._preflight_hook_interpreters(
            [call], context, execution=execution, rebind=rebind
        )


@pytest.mark.parametrize("shell_only", [True, False])
def test_unrelated_corrupt_manifest_does_not_block(
    tmp_path, monkeypatch, shell_only
):
    from specify_cli import hook_interpreters

    install_hook_claim(tmp_path)
    (tmp_path / ".specify/integrations/claude.manifest.json").write_text(
            "{invalid JSON", encoding="utf-8"
    )
    monkeypatch.setattr(
            hook_interpreters, "resolve_hook_interpreter", lambda root: ("python",)
    )
    workflow = definition()
    if shell_only:
            workflow.data["steps"] = [workflow.steps[0]]
    engine = WorkflowEngine(tmp_path)
    engine._execute_steps = Mock()
    engine.execute(WorkflowDefinition(workflow.data))
    engine._execute_steps.assert_called_once()


def test_relevant_corrupt_manifest_remains_an_error(tmp_path):
    from specify_cli.events import preflight_integration_hooks

    install_hook_claim(tmp_path)
    (tmp_path / ".specify/integrations/copilot.manifest.json").write_text(
            "{invalid JSON", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="invalid JSON"):
            preflight_integration_hooks(tmp_path, "copilot")


@pytest.mark.parametrize("phase", ["ready", "blocked", "done"])
def test_resume_preflight_uses_only_settled_producer_results(
    tmp_path, monkeypatch, phase
):
    from specify_cli import hook_interpreters
    from specify_cli.workflows._execution import new_execution
    from specify_cli.workflows.base import StepContext

    install_hook_claim(tmp_path)
    monkeypatch.setattr(
            hook_interpreters, "resolve_hook_interpreter", lambda root: None
    )
    steps = [
            {"id": "producer", "type": "produce"},
            {
                "id": "agent", "type": "command",
                "integration": "{{ steps.producer.output.agent }}",
            },
    ]
    result = {"output": {"agent": "copilot"}, "status": "completed"}
    execution = new_execution(steps, 0, {})
    execution["sequence"]["nodes"][0].update(phase=phase, result=result)
    context = StepContext(project_root=str(tmp_path), steps={"producer": result})
    engine = WorkflowEngine(tmp_path)
    if phase == "done":
            with pytest.raises(ValueError, match="hook interpreter"):
                engine._preflight_hook_interpreters(steps, context, execution=execution)
    else:
            engine._preflight_hook_interpreters(steps, context, execution=execution)
    assert context.steps == {"producer": result}


def test_unbound_child_preflight_uses_execution_private_scope(tmp_path, monkeypatch):
    from specify_cli import hook_interpreters
    from specify_cli.workflows import _execution, composition
    from specify_cli.workflows.base import StepContext

    install_hook_claim(tmp_path)
    monkeypatch.setattr(
            hook_interpreters, "resolve_hook_interpreter", lambda root: None
    )
    child = WorkflowDefinition(
            {
                "workflow": {"id": "child", "integration": "copilot"},
                "steps": [{
                    "id": "branch", "type": "if", "condition": "{{ item }}",
                    "then": [{"id": "agent", "type": "command"}],
                }],
            },
            source_path=tmp_path / "child/workflow.yml",
    )
    monkeypatch.setattr(composition, "resolve_target", lambda *args: child)
    helper = Mock(wraps=_execution.child_context_for_call)
    monkeypatch.setattr(_execution, "child_context_for_call", helper)
    context = StepContext(
            project_root=str(tmp_path), item={"caller": True}, inside_fan_out=True,
            fan_in={"caller": "result"}, workflow_dir=str(tmp_path / "parent"),
    )
    WorkflowEngine(tmp_path)._preflight_hook_interpreters(
            [{"id": "call", "type": "workflow", "workflow": "child"}], context
    )
    helper.assert_called_once()
    assert helper.call_args.args[1]["workflow_dir"] == str(tmp_path / "child")


@pytest.mark.parametrize("continued", [True, False])
@pytest.mark.parametrize(
    "failure", ["missing", "disabled", "invalid-input", "missing-input", "undeclared-input"]
)
def test_child_call_boundary_errors_remain_step_failures(
    tmp_path, monkeypatch, continued, failure
):
    from specify_cli import hook_interpreters
    from specify_cli.workflows import STEP_REGISTRY, composition
    from specify_cli.workflows.base import StepResult

    install_hook_claim(tmp_path)
    monkeypatch.setattr(
            hook_interpreters, "resolve_hook_interpreter", lambda root: None
    )
    child = definition()
    child.data["inputs"] = {"count": {"type": "number", "required": True}}
    if failure.endswith("input"):
            target = Mock(return_value=WorkflowDefinition(child.data))
    else:
            target = Mock(side_effect=composition.CallError(f"Child {failure}"))
    monkeypatch.setattr(composition, "resolve_target", target)
    marker = Mock()
    marker.execute.return_value = StepResult()
    monkeypatch.setitem(STEP_REGISTRY, "marker", marker)
    workflow = definition()
    workflow.data["steps"] = [
            {
                "id": "call", "type": "workflow", "workflow": "child",
                "input": (
                    {} if failure == "missing-input"
                    else {"count": 1, "extra": 2} if failure == "undeclared-input"
                    else {"count": "invalid"}
                ),
                "continue_on_error": continued,
            },
            {"id": "after", "type": "marker"},
    ]
    state = WorkflowEngine(tmp_path).execute(WorkflowDefinition(workflow.data))
    assert state.status.value == ("completed" if continued else "failed")
    assert state.step_results["call"]["status"] == "failed"
    assert marker.execute.call_count == int(continued)


@pytest.mark.parametrize("continued", [True, False])
def test_dynamic_prompt_prerequisite_failure_is_recorded(
    tmp_path, monkeypatch, continued
):
    from specify_cli import hook_interpreters
    from specify_cli.integrations.copilot import CopilotIntegration
    from specify_cli.workflows import STEP_REGISTRY
    from specify_cli.workflows.base import StepResult

    install_hook_claim(tmp_path)
    monkeypatch.setattr(
            hook_interpreters, "resolve_hook_interpreter", lambda root: None
    )
    dispatch = Mock(side_effect=AssertionError("must not dispatch"))
    monkeypatch.setattr(CopilotIntegration, "build_exec_args", dispatch)
    producer = Mock()
    producer.execute.return_value = StepResult(output={"agent": "copilot"})
    marker = Mock()
    marker.execute.return_value = StepResult()
    monkeypatch.setitem(STEP_REGISTRY, "produce", producer)
    monkeypatch.setitem(STEP_REGISTRY, "marker", marker)
    workflow = definition()
    workflow.data["steps"] = [
            {"id": "producer", "type": "produce"},
            {
                "id": "agent", "type": "prompt", "prompt": "hello",
                "integration": "{{ steps.producer.output.agent }}",
                "continue_on_error": continued,
            },
            {"id": "after", "type": "marker"},
    ]
    state = WorkflowEngine(tmp_path).execute(WorkflowDefinition(workflow.data))
    assert state.status.value == ("completed" if continued else "failed")
    assert state.step_results["agent"]["output"]["dispatched"] is False
    assert state.step_results["agent"]["status"] == "failed"
    assert marker.execute.call_count == int(continued)
    dispatch.assert_not_called()
