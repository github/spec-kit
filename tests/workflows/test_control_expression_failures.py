"""Control-flow expression failures are step failures, not executor crashes."""

import json

import pytest
import yaml
from typer.testing import CliRunner

from specify_cli import app
from specify_cli.workflows import STEP_REGISTRY
from specify_cli.workflows.base import (
    RunStatus,
    StepBase,
    StepContext,
    StepResult,
    StepStatus,
)
from specify_cli.workflows.engine import RunState, WorkflowDefinition, WorkflowEngine
from specify_cli.workflows.expressions import evaluate_expression


@pytest.fixture
def calls(monkeypatch):
    seen = []

    class Probe(StepBase):
        type_key = "expression-probe"

        def execute(self, config, context):
            seen.append(config["id"])
            return StepResult(StepStatus.COMPLETED, output={"matrix": config.get("matrix", [[True]])})

    monkeypatch.setitem(STEP_REGISTRY, Probe.type_key, Probe())
    return seen


def control(kind, expression, **extra):
    body = [{"id": "body", "type": "expression-probe"}]
    config = {"id": "gate", "type": kind, **extra}
    if kind == "if":
        return {**config, "condition": expression, "then": body, "else": []}
    if kind == "switch":
        return {**config, "expression": expression, "cases": {"True": body}, "default": []}
    return {**config, "condition": expression, "max_iterations": 2, "steps": body}


def definition(config):
    return WorkflowDefinition({
        "workflow": {"id": "expression-failure", "name": "Expression failure", "version": "1.0.0"},
        "inputs": {"flag": {"type": "string", "default": "x"}, "retry": {"type": "boolean", "default": True}},
        "steps": [{"id": "seed", "type": "expression-probe"}, config, {"id": "after", "type": "expression-probe"}],
    })


@pytest.mark.parametrize("kind", ["if", "while", "do-while", "switch"])
@pytest.mark.parametrize("expression", [
    "{{ inputs.flag[0][0] }}",
    "{{ inputs.missing[0][0] }}",
    "{{ steps.seed.output.matrix[0][9] }}",
    "{{ inputs.flag | from_json }}",
])
@pytest.mark.parametrize("handled", [False, True])
def test_expression_failure_is_recorded_for_the_step(tmp_path, calls, kind, expression, handled):
    state = WorkflowEngine(tmp_path).execute(definition(control(kind, expression, continue_on_error=handled)))
    assert state.status == (RunStatus.COMPLETED if handled else RunStatus.FAILED)
    result = state.step_results["gate"]
    assert result["status"] == "failed"
    assert "gate" in result["error"] and kind.capitalize() in result["error"]
    assert ("expression" if kind == "switch" else "condition") in result["error"]
    assert expression in result["error"]
    assert calls.count("body") == (1 if kind == "do-while" else 0)
    assert ("after" in calls) is handled
    disk = RunState.load(state.run_id, tmp_path)
    assert disk.status == state.status
    assert disk.step_results["gate"] == result
    events = [entry["event"] for entry in state.log_entries]
    assert "workflow_failed" not in events
    assert ("step_continue_on_error" if handled else "step_failed") in events


@pytest.mark.parametrize("kind", ["if", "while", "do-while", "switch"])
def test_valid_chain_still_dispatches(tmp_path, calls, kind):
    state = WorkflowEngine(tmp_path).execute(definition(control(kind, "{{ steps.seed.output.matrix[0][0] }}")))
    assert state.status == RunStatus.COMPLETED
    assert calls.count("body") == (2 if kind in {"while", "do-while"} else 1)
    assert calls[-1] == "after"


@pytest.mark.parametrize("kind", ["while", "do-while"])
@pytest.mark.parametrize("handled", [False, True])
def test_later_condition_failure_does_not_replay_completed_body_on_resume(tmp_path, calls, kind, handled):
    expression = "{{ inputs.retry and (steps.body.output.matrix[0][0] | default(true)) }}"
    config = control(kind, expression, continue_on_error=handled)
    config["steps"][0]["matrix"] = "not a list"
    engine = WorkflowEngine(tmp_path)
    state = engine.execute(definition(config))
    assert state.status == (RunStatus.COMPLETED if handled else RunStatus.FAILED)
    assert state.step_results["gate"]["status"] == "failed"
    assert expression in state.step_results["gate"]["error"]
    assert calls.count("body") == 1
    if not handled:
        still_failed = engine.resume(state.run_id)
        assert still_failed.status == RunStatus.FAILED
        assert calls.count("body") == 1
        resumed = engine.resume(state.run_id, inputs={"retry": False})
        assert resumed.status == RunStatus.COMPLETED
        assert resumed.step_results["gate"]["status"] == "completed"
        assert calls.count("body") == 1
        assert calls.count("after") == 1


@pytest.mark.parametrize("kind", ["if", "while", "do-while", "switch"])
def test_cli_reports_failed_status_and_run_id(tmp_path, monkeypatch, kind):
    config = control(kind, "{{ inputs.flag[0][0] }}")
    for branch in ("then", "else", "steps", "default"):
        if branch in config:
            config[branch] = [{"id": f"{branch}-body", "type": "shell", "run": "echo body"}]
    if kind == "switch":
        config["cases"] = {"True": [{"id": "case-body", "type": "shell", "run": "echo body"}]}
    data = definition(config).data
    data["steps"] = [config]
    path = tmp_path / "repro.yml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["workflow", "run", str(path)], env={"COLUMNS": "240"})
    assert result.exit_code == 1
    assert "Status:" in result.output and "failed" in result.output
    assert "Run ID:" in result.output
    assert "gate" in result.output and "flag[0][0]" in result.output
    assert "Workflow failed:" not in result.output
    saved = list((tmp_path / ".specify/workflows/runs").glob("*/state.json"))
    assert len(saved) == 1
    assert json.loads(saved[0].read_text(encoding="utf-8"))["step_results"]["gate"]["status"] == "failed"


def test_indexing_contract_remains_strict_only_for_chains():
    context = StepContext(inputs={"matrix": [[1, 2]], "flag": "x"})
    assert evaluate_expression("{{ inputs.matrix[0][1] }}", context) == 2
    assert evaluate_expression("{{ inputs.matrix[9] }}", context) is None
    with pytest.raises(IndexError):
        evaluate_expression("{{ inputs.matrix[0][9] }}", context)
    with pytest.raises(TypeError, match="Cannot index a non-list"):
        evaluate_expression("{{ inputs.flag[0][0] }}", context)
