"""Runner tests against a fake ``specify`` executable (no Spec Kit needed)."""

from __future__ import annotations

import json
import os
import stat
import sys
import textwrap
from pathlib import Path

import pytest

from sdlc_orchestrator.ports import AdapterError, RunStatus
from sdlc_orchestrator.speckit.runner import SpecifyCli, WorkflowRunner, input_args

FAKE = textwrap.dedent("""\
    import json, os, sys, time
    mode = os.environ["FAKE_MODE"]
    with open(os.environ["FAKE_ARGS"], "w") as fh:
        json.dump(sys.argv[1:], fh)
    if mode == "sleep":
        time.sleep(5)
    if mode == "garbage":
        print("Traceback: boom"); sys.stderr.write("real error"); sys.exit(1)
    payload = {"run_id": "ab12", "workflow_id": "orchestrated-task",
               "status": os.environ.get("FAKE_STATUS", "completed"),
               "current_step_id": "report-finish"}
    if mode == "failed":
        payload.update(status="failed", error="Integration not found")
    if mode == "gate":
        payload.update(status="paused", gate={"step_id": "review-spec", "options": ["approve", "reject"]})
    print("noise line")
    print(json.dumps(payload, indent=2))
    sys.exit(1 if mode == "failed" else 0)
    """)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    script = tmp_path / "fake_specify.py"
    script.write_text(FAKE, encoding="utf-8")
    if os.name == "nt":
        exe = tmp_path / "specify.cmd"
        exe.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        exe = tmp_path / "specify"
        exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    args_file = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_ARGS", str(args_file))

    def make(mode="ok", timeout=30.0, **env):
        monkeypatch.setenv("FAKE_MODE", mode)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        return WorkflowRunner(SpecifyCli(str(exe), timeout=timeout)), args_file
    return make


def test_run_maps_status_and_passes_inputs(fake, project):
    runner, args_file = fake()
    outcome = runner.run(project, "orchestrated-task", {"task_id": "T012", "integration": "auto"})
    assert outcome.status is RunStatus.COMPLETED and outcome.run_id == "ab12"
    assert json.loads(args_file.read_text()) == [
        "workflow", "run", "orchestrated-task",
        "--input", "task_id=T012", "--input", "integration=auto", "--json"]


def test_paused_gate_is_surfaced(fake, project):
    runner, _ = fake("gate")
    outcome = runner.status(project, "ab12")
    assert outcome.status is RunStatus.PAUSED and outcome.gate["step_id"] == "review-spec"


def test_failure_with_json_is_an_outcome_not_an_exception(fake, project):
    runner, args_file = fake("failed")
    outcome = runner.resume(project, "ab12", {"speckit_review_spec_verdict": "approve"})
    assert outcome.status is RunStatus.FAILED and outcome.error == "Integration not found"
    assert json.loads(args_file.read_text())[:3] == ["workflow", "resume", "ab12"]


def test_unknown_status_is_not_guessed(fake, project):
    runner, _ = fake(FAKE_STATUS="exploded")
    assert runner.status(project, "ab12").status is RunStatus.UNKNOWN


def test_output_without_json_raises_with_stderr(fake, project):
    runner, _ = fake("garbage")
    with pytest.raises(AdapterError) as err:
        runner.status(project, "ab12")
    assert err.value.code == "specify_bad_output"
    assert err.value.details == {"exit_code": 1, "stderr_tail": "real error"}


def test_timeout_is_retryable(fake, project):
    runner, _ = fake("sleep", timeout=0.5)
    with pytest.raises(AdapterError) as err:
        runner.status(project, "ab12")
    assert err.value.code == "specify_timeout" and err.value.retryable


def test_missing_executable(project):
    runner = WorkflowRunner(SpecifyCli("definitely-not-specify-xyz"))
    with pytest.raises(AdapterError) as err:
        runner.status(project, "ab12")
    assert err.value.code == "specify_not_found"


@pytest.mark.parametrize("inputs", [{"": "x"}, {"a=b": "x"}, {"bad key": "x"}, {"ok": 3}])
def test_rejects_bad_inputs(inputs):
    with pytest.raises(AdapterError):
        input_args(inputs)
