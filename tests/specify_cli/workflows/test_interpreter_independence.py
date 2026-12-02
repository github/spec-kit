"""Interpreter prerequisites belong to execution, not workflow orchestration."""

from __future__ import annotations

import json
import shutil
import subprocess
from unittest.mock import Mock

import pytest

from specify_cli import events, interpreters
from specify_cli.integrations.base import IntegrationBase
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
    probe = Mock(side_effect=AssertionError("unexpected interpreter preflight"))
    monkeypatch.setattr(interpreters, "select_interpreter", probe)
    monkeypatch.setattr(events, "select_interpreter", probe)
    monkeypatch.setattr(IntegrationBase, "resolve_python_interpreter", probe)
    monkeypatch.setattr(shutil, "which", probe)
    monkeypatch.setattr(subprocess, "run", probe)
    monkeypatch.setattr(subprocess, "Popen", probe)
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
    probe.assert_not_called()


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


@pytest.mark.parametrize("keep_handler", [False, True])
def test_empty_handler_upgrade_cleans_owned_hooks_and_retains_active_handlers(tmp_path, keep_handler):
    integration = CopilotIntegration()
    manifest = IntegrationManifest("copilot", tmp_path)
    events.install_integration_events(integration, tmp_path, manifest, {
        "session_start": [{"command": "speckit.start"}],
        "pre_tool_use": [{"command": "speckit.check"}],
    })
    manifest.save()
    config = tmp_path / ".github/hooks/speckit.json"
    data = json.loads(config.read_text(encoding="utf-8"))
    user_hook = {"type": "command", "bash": "echo user"}
    data["hooks"]["sessionStart"].append(user_hook)
    config.write_text(json.dumps(data), encoding="utf-8")
    fresh = IntegrationManifest("copilot", tmp_path)
    events.install_integration_events(integration, tmp_path, fresh, {
        "session_start": [],
        "pre_tool_use": [{"command": "speckit.check"}] if keep_handler else [],
    })
    hooks = json.loads(config.read_text(encoding="utf-8"))["hooks"]
    assert hooks["sessionStart"] == [user_hook]
    assert (tmp_path / ".specify/events.py").exists() == keep_handler
    assert (events.EVENTS_DISPATCHER_REL in fresh.files) == keep_handler
    if keep_handler:
        assert len(hooks["preToolUse"]) == 1
        assert "speckit.check" in hooks["preToolUse"][0]["bash"]
    else:
        assert not hooks.get("preToolUse")
