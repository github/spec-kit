"""Exercise project-relative gate review files through real CLI processes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml


@pytest.fixture
def review_project(tmp_path):
    project = tmp_path / "project"
    (project / ".specify").mkdir(parents=True)
    callers = [tmp_path / "caller", tmp_path / "resume-caller"]
    for caller in callers:
        (caller / "nested").mkdir(parents=True)
        (caller / "nested" / "spec.md").write_text("CALLER-DECOY", encoding="utf-8")
    env = {
        **os.environ,
        "SPECIFY_INIT_DIR": str(project),
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path),
        "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    return project, callers, env


def write_workflow(project, case, pause_at=None):
    relative = "nested/spec.md"
    if case != "missing":
        review = project / relative
        review.parent.mkdir()
        review.write_text("PROJECT-REVIEW", encoding="utf-8")
    if case == "absolute":
        review = project.parent / "external.md"
        review.write_text("EXTERNAL-REVIEW", encoding="utf-8")
        relative = str(review)
    steps = [{"id": "before", "type": "shell", "run": "echo BEFORE"}]
    if pause_at:
        steps.append({
            "id": "checkpoint", "type": "gate", "message": "Continue to review?",
            "verdict_input": "precheck",
        })
    steps.extend([
        {"id": "review", "type": "gate", "message": "Review the spec.",
         "show_file": "{{ inputs.review }}" if case == "template" else relative},
        {"id": "after", "type": "shell", "run": "echo AFTER"},
    ])
    definition = {
        "schema_version": "1.0",
        "workflow": {"id": "review-file", "name": "Review file", "version": "1.0.0"},
        "inputs": {
            "review": {"type": "string", "default": relative},
            "precheck": {"type": "string", "default": "approve" if pause_at == "review" else ""},
        },
        "steps": steps,
    }
    # Keep workflow_dir distinct from both the project and the caller.
    source_dir = project.parent / "workflow-source"
    source_dir.mkdir()
    (source_dir / "nested").mkdir()
    (source_dir / "nested" / "spec.md").write_text("SOURCE-DECOY", encoding="utf-8")
    source = source_dir / "workflow.yml"
    source.write_text(yaml.safe_dump(definition), encoding="utf-8")
    return source, definition, relative


def invoke_cli(args, caller, env, *, interactive):
    command = [sys.executable, "-B", "-c", "from specify_cli import main; main()", *args, "--json"]
    if interactive:
        if os.name != "posix":
            pytest.skip("Real TTY gate input requires a POSIX PTY")
        master, slave = os.openpty()
        try:
            with subprocess.Popen(
                command, cwd=caller, env=env, stdin=slave,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            ) as process:
                os.close(slave)
                slave = None
                os.write(master, b"1\n")
                try:
                    stdout, stderr = process.communicate(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()
                    stdout, stderr = process.communicate()
                    pytest.fail(f"CLI timed out: {stdout}\n{stderr}")
                code = process.returncode
        finally:
            os.close(master)
            if slave is not None:
                os.close(slave)
    else:
        result = subprocess.run(
            command, cwd=caller, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=30,
        )
        code, stdout, stderr = result.returncode, result.stdout, result.stderr
    assert code == 0, (stdout, stderr)
    return json.loads(stdout), stderr


def read_state(project, run_id):
    run_dir = project / ".specify" / "workflows" / "runs" / run_id
    return run_dir, json.loads((run_dir / "state.json").read_text(encoding="utf-8"))


def assert_review(prompt, state, case, relative):
    expected = {
        "literal": "PROJECT-REVIEW", "template": "PROJECT-REVIEW",
        "missing": "could not read file", "absolute": "EXTERNAL-REVIEW",
    }[case]
    assert expected in prompt
    assert "CALLER-DECOY" not in prompt
    assert "SOURCE-DECOY" not in prompt
    assert f"│ {relative}:" in prompt
    assert state["status"] == "completed"
    assert state["step_results"]["review"]["output"]["choice"] == "approve"
    assert state["step_results"]["review"]["output"]["show_file"] == relative
    assert state["step_results"]["before"]["output"]["stdout"].strip() == "BEFORE"
    assert state["step_results"]["after"]["output"]["stdout"].strip() == "AFTER"
    assert all(node["phase"] == "done" for node in state["execution"]["sequence"]["nodes"])


@pytest.mark.parametrize("case", ["literal", "template", "missing", "absolute"])
def test_cli_run_show_file(review_project, case):
    project, callers, env = review_project
    source, definition, relative = write_workflow(project, case)
    outcome, prompt = invoke_cli(["workflow", "run", str(source)], callers[0], env, interactive=True)
    run_dir, state = read_state(project, outcome["run_id"])
    assert outcome["status"] == "completed"
    assert_review(prompt, state, case, relative)
    snapshot = yaml.safe_load((run_dir / "workflow.yml").read_text(encoding="utf-8"))
    assert snapshot["steps"] == definition["steps"]


@pytest.mark.parametrize("case", ["literal", "template", "missing", "absolute"])
@pytest.mark.parametrize("pause_at", ["checkpoint", "review"])
def test_cli_resume_show_file(review_project, case, pause_at):
    project, callers, env = review_project
    source, definition, relative = write_workflow(project, case, pause_at)
    outcome, prompt = invoke_cli(["workflow", "run", str(source)], callers[0], env, interactive=False)
    run_dir, paused = read_state(project, outcome["run_id"])
    assert outcome["status"] == paused["status"] == "paused"
    assert paused["current_step_id"] == pause_at
    assert "PROJECT-REVIEW" not in prompt and "CALLER-DECOY" not in prompt
    expected_phases = ["done", "blocked", "ready", "ready"] if pause_at == "checkpoint" else [
        "done", "done", "blocked", "ready",
    ]
    assert [node["phase"] for node in paused["execution"]["sequence"]["nodes"]] == expected_phases
    if pause_at == "review":
        assert paused["step_results"]["review"]["output"]["show_file"] == relative
        assert paused["step_results"]["review"]["output"]["choice"] is None
    snapshot = (run_dir / "workflow.yml").read_bytes()
    assert yaml.safe_load(snapshot)["steps"] == definition["steps"]
    # Resume must use the frozen definition and replay the completed shell step.
    source.write_text("invalid: changed after pause\n", encoding="utf-8")
    resumed, prompt = invoke_cli(
        ["workflow", "resume", outcome["run_id"], "--input", "precheck=approve"],
        callers[1], env, interactive=True,
    )
    _, state = read_state(project, outcome["run_id"])
    assert resumed["status"] == "completed"
    assert_review(prompt, state, case, relative)
    assert (run_dir / "workflow.yml").read_bytes() == snapshot
    for step in ("before", "checkpoint"):
        if step in paused["step_results"] and paused["step_results"][step]["status"] == "completed":
            assert state["step_results"][step] == paused["step_results"][step]
    events = [json.loads(line) for line in (run_dir / "log.jsonl").read_text(encoding="utf-8").splitlines()]
    starts = [event["step_id"] for event in events if event.get("event") == "step_started"]
    assert starts.count("before") == starts.count("after") == 1
    assert starts.count(pause_at) == 2
