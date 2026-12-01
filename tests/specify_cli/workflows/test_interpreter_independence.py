"""Interpreter prerequisites belong to execution, not workflow orchestration."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from specify_cli import events
from specify_cli.integrations.copilot import CopilotIntegration
from specify_cli.integrations.manifest import IntegrationManifest
from specify_cli.workflows.base import RunStatus
from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine


@pytest.mark.parametrize("operation", ["start", "resume"])
@pytest.mark.parametrize("kind", ["command", "prompt"])
@pytest.mark.parametrize("manifest_state", ["installed", "corrupt", "absent"])
def test_workflow_does_not_preflight_interpreters(
    tmp_path, monkeypatch, operation, kind, manifest_state
):
    if manifest_state != "absent":
        manifest = IntegrationManifest("copilot", tmp_path)
        manifest.record_file(".specify/events.py", "# dispatcher\n", ownership="shared")
        manifest.save()
        if manifest_state == "corrupt":
            (tmp_path / ".specify/integrations/copilot.manifest.json").write_text(
                "{invalid json", encoding="utf-8"
            )
    preflight = Mock(side_effect=AssertionError("unexpected interpreter preflight"))
    monkeypatch.setattr(events, "preflight_integration_hooks", preflight, raising=False)
    monkeypatch.setenv("SPEC_KIT_INTERPRETER_PYTHON", "missing-python")
    workflow = WorkflowDefinition({
        "workflow": {"id": "hooks", "name": "Hooks", "version": "1.0", "integration": "copilot"},
        "steps": [
            {"id": "first", "type": "shell", "run": "echo earlier-work"},
            {"id": "agent", "type": kind, "command": "speckit.plan", "prompt": "Continue"},
        ],
    })
    engine = WorkflowEngine(tmp_path)
    execute = Mock()
    if operation == "resume":
        def pause(steps, context, state, registry):
            state.status = RunStatus.PAUSED
        engine._execute_steps = pause
        state = engine.execute(workflow)
        engine._execute_steps = execute
        engine.resume(state.run_id)
    else:
        engine._execute_steps = execute
        engine.execute(workflow)
    execute.assert_called_once()
    preflight.assert_not_called()


@pytest.mark.parametrize("operation", ["install", "refresh"])
@pytest.mark.parametrize("handlers", [None, [], [{"command": "speckit.demo"}]])
def test_setup_does_not_probe_or_warn_about_interpreters(
    tmp_path, monkeypatch, capsys, operation, handlers
):
    import subprocess

    probe = Mock(side_effect=AssertionError("unexpected interpreter probe"))
    monkeypatch.setattr(subprocess, "run", probe)
    monkeypatch.setenv("SPEC_KIT_INTERPRETER_PYTHON", "missing-python")
    for _ in range(2 if operation == "refresh" else 1):
        events.install_integration_events(
            CopilotIntegration(), tmp_path, IntegrationManifest("copilot", tmp_path),
            {} if handlers is None else {"session_start": handlers},
        )
    probe.assert_not_called()
    assert not capsys.readouterr().err
    if handlers:
        assert (tmp_path / ".specify/events.py").is_file()
        assert (tmp_path / ".github/hooks/speckit.json").is_file()
