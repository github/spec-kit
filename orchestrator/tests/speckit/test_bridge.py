"""The orchestrator-report step (runs inside Spec Kit) and the inbox reader."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from sdlc_orchestrator.speckit.bridge import INBOX, read_inbox

pytest.importorskip("specify_cli")
from specify_cli.workflows.base import StepContext, StepStatus  # noqa: E402

STEP_DIR = Path(__file__).resolve().parents[2] / "src" / "sdlc_orchestrator" / "bridge_assets" / "orchestrator-report"


@pytest.fixture(scope="module")
def step():
    spec = importlib.util.spec_from_file_location("orchestrator_report_under_test", STEP_DIR / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.OrchestratorReportStep()


def _ctx(project, run_id="ab12", steps=None):
    return StepContext(inputs={"task_id": "T012"}, steps=steps or {},
                       project_root=str(project), run_id=run_id)


FINISH = {"id": "report-finish", "type": "orchestrator-report", "event": "task_finished",
          "task_id": "{{ inputs.task_id }}", "evidence_from": ["implement", "never-ran"]}


def test_records_evidence_from_named_steps(step, project):
    steps = {"implement": {"status": "failed", "output": {"exit_code": 1}}}
    result = step.execute(FINISH, _ctx(project, steps=steps))
    assert result.status == StepStatus.COMPLETED
    (line,) = (project / INBOX / "ab12.jsonl").read_text(encoding="utf-8").splitlines()
    record = json.loads(line)
    assert record["task_id"] == "T012" and record["event"] == "task_finished"
    assert record["evidence"] == {"implement": {"status": "failed", "exit_code": 1},
                                  "never-ran": {"status": "missing"}}


@pytest.mark.parametrize("config, message", [
    ({**FINISH, "event": "task_done"}, "'event' must be one of"),
    ({**FINISH, "task_id": ""}, "requires a 'task_id'"),
    ({**FINISH, "evidence_from": "implement"}, "must be a list"),
])
def test_invalid_config_fails_validation(step, project, config, message):
    assert any(message in e for e in step.validate(config))
    result = step.execute(config, _ctx(project))
    assert result.status == StepStatus.FAILED and message in result.error
    assert not (project / INBOX).exists()


def test_rejects_unsafe_task_id_and_run_id(step, project):
    bad_task = step.execute({**FINISH, "task_id": "../../etc"}, _ctx(project))
    assert bad_task.status == StepStatus.FAILED
    bad_run = step.execute(FINISH, _ctx(project, run_id="../escape"))
    assert bad_run.status == StepStatus.FAILED
    assert not (project / INBOX).exists()


def test_read_inbox_accepts_good_lines_and_reports_bad_ones(project):
    inbox = project / INBOX
    inbox.mkdir(parents=True)
    good = {"schema": 1, "event": "task_started", "run_id": "r1", "step_id": "s",
            "task_id": "T001", "at": "2026-12-07T10:00:00+00:00", "evidence": {}}
    lines = [
        json.dumps(good),
        "{not json",
        json.dumps({**good, "schema": 2}),
        json.dumps({**good, "run_id": "other"}),
        json.dumps({**good, "event": "task_exploded"}),
        json.dumps({**good, "task_id": None}),
    ]
    # The last line has no newline yet: a writer is mid-append, so skip it.
    (inbox / "r1.jsonl").write_text("\n".join(lines) + "\n" + json.dumps(good), encoding="utf-8")
    result = read_inbox(project)
    assert [r.key for r in result.reports] == [("r1", "s", "task_started")]
    assert [p.split(": ", 1)[1] for p in result.problems] == [
        "not valid JSON", "unsupported record schema", "run_id does not match file name",
        "unknown event 'task_exploded'", "missing required fields"]


def test_read_inbox_without_inbox(project):
    result = read_inbox(project)
    assert result.reports == [] and result.problems == []
