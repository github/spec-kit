from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field

import pytest

from sdlc_orchestrator.engine import Orchestrator
from sdlc_orchestrator.ports import AdapterError, RunOutcome, RunStatus
from sdlc_orchestrator.speckit.bridge import INBOX
from sdlc_orchestrator.store import Store
from sdlc_orchestrator.worker import CommandValidator, SpecKitWorker

PASS = CommandValidator("passes", (sys.executable, "-c", "pass"))
FAIL = CommandValidator("fails", (sys.executable, "-c", "import sys; print('1 failed'); sys.exit(1)"))


@dataclass
class FakeCli:
    timeout: float = 60.0


@dataclass
class FakeAdapter:
    """Behaves like SpecKitAdapter.run_stage plus the bridge step's inbox writes."""

    project: object
    implement: dict | None = field(default_factory=lambda: {"status": "completed", "exit_code": 0})
    run_status: str = "completed"
    raise_error: AdapterError | None = None
    cli: FakeCli = field(default_factory=FakeCli)
    calls: list = field(default_factory=list)

    def run_stage(self, root, stage, inputs):
        self.calls.append((stage, dict(inputs)))
        if self.raise_error:
            raise self.raise_error
        run_id = f"run{len(self.calls)}"
        if self.implement is not None:
            inbox = root / INBOX
            inbox.mkdir(parents=True, exist_ok=True)
            record = {"schema": 1, "event": "task_finished", "run_id": run_id, "step_id": "report-finish",
                      "task_id": inputs["task_id"], "at": "2026-12-07T10:00:00+00:00", "resumed": False,
                      "evidence": {"implement": self.implement}}
            with open(inbox / f"{run_id}.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
        return RunOutcome(run_id, "orchestrated-task", RunStatus(self.run_status))


@pytest.fixture
def setup(project):
    store = Store.for_project(project)
    engine = Orchestrator(store)
    pid = engine.ensure_project(project)
    engine.release_stage(pid, "implementation", "ana", exception_reason="test")
    engine.add_task(pid, "T001", "a", stage="implementation", backoff_seconds=0)

    def make(adapter, validators=(PASS,)):
        return SpecKitWorker(engine, adapter, project_root=project, project_id=pid, executor="w1",
                             validators=list(validators))
    yield engine, pid, make
    store.close()


def _state(engine, pid):
    return engine.tasks(pid)[0]


def test_clean_run_with_passing_validators_completes(setup, project):
    engine, pid, make = setup
    adapter = FakeAdapter(project)
    result = make(adapter).run_once()
    assert result.state == "completed" and result.run_id == "run1" and result.problem is None
    assert adapter.calls == [("task", {"task_id": "T001", "integration": "auto"})]
    row = engine.db.execute("SELECT run_id, status, evidence_json FROM execution").fetchone()
    assert row[0] == "run1" and row[1] == "succeeded"
    assert json.loads(row[2])["implement"] == {"status": "completed", "exit_code": 0}
    assert make(adapter).run_once() is None                            # nothing left


def test_failed_agent_step_inside_completed_run_is_a_failure(setup, project):
    engine, pid, make = setup
    adapter = FakeAdapter(project, implement={"status": "failed", "exit_code": 1})
    result = make(adapter, validators=[PASS]).run_once()
    assert adapter.run_status == "completed"
    assert result.state == "ready" and result.problem == "agent step failed"   # retried
    assert engine.db.execute("SELECT COUNT(*) FROM validation").fetchone()[0] == 0   # validators skipped


def test_failing_validator_blocks_completion(setup, project):
    engine, pid, make = setup
    result = make(FakeAdapter(project), validators=[PASS, FAIL]).run_once()
    assert result.state == "ready" and "fails failed" in result.problem
    details = engine.db.execute("SELECT name, passed, details FROM validation ORDER BY id").fetchall()
    assert [(n, p) for n, p, _ in details] == [("passes", 1), ("fails", 0)]
    assert "1 failed" in details[1][2]


def test_missing_bridge_report_is_a_failure(setup, project):
    engine, pid, make = setup
    result = make(FakeAdapter(project, implement=None)).run_once()
    assert result.state == "ready"
    assert result.problem == "no execution report from the bridge for this run"


def test_paused_task_workflow_is_a_failure(setup, project):
    engine, pid, make = setup
    result = make(FakeAdapter(project, run_status="paused")).run_once()
    assert result.state == "ready" and "paused" in result.problem


def test_non_retryable_adapter_error_fails_the_task(setup, project):
    engine, pid, make = setup
    err = AdapterError("specify_bad_output", "no JSON", retryable=False)
    result = make(FakeAdapter(project, raise_error=err)).run_once()
    assert result.state == "failed"
    assert _state(engine, pid)["reason"].startswith("specify_bad_output")


def test_retryable_adapter_error_requeues(setup, project):
    engine, pid, make = setup
    err = AdapterError("specify_timeout", "slow", retryable=True)
    assert make(FakeAdapter(project, raise_error=err)).run_once().state == "ready"


def test_validator_parse_and_missing_program(project):
    with pytest.raises(ValueError):
        CommandValidator.parse("   ")
    v = CommandValidator.parse("definitely-not-a-program-xyz --flag")
    assert v.argv == ("definitely-not-a-program-xyz", "--flag")
    from sdlc_orchestrator.engine import Claim
    claim = Claim("tsk_1", "T001", "a", "implementation", None, None, "exe_1", 1, "z")
    result = v.run(project, claim)
    assert not result.passed and "could not start" in result.details
