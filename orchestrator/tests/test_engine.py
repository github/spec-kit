from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from sdlc_orchestrator.domain import (
    TRANSITIONS, Decision, OrchestratorError, ProjectState, TaskState, ValidationResult,
)
from sdlc_orchestrator.engine import Orchestrator
from sdlc_orchestrator.ports import ArtifactRef, ImportedTask, ParseIssue, TaskImport
from sdlc_orchestrator.store import Store

OK = [ValidationResult("unit tests", True)]
BAD = [ValidationResult("unit tests", False, "1 failed")]


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def env(project, clock):
    store = Store.for_project(project)
    engine = Orchestrator(store, clock=clock)
    pid = engine.ensure_project(project)
    yield engine, pid
    store.close()


def _import(*tasks, feature="001-portal", issues=()):
    src = ArtifactRef("specs/001-portal/tasks.md", "tasks", "a" * 64, 1, feature)
    items = tuple(ImportedTask(external_id=ref, title=f"Task {ref}", phase=phase, phase_index=1,
                               parallel=False, story=None, depends_on=tuple(deps), paths=(), line=i)
                  for i, (ref, deps, phase) in enumerate(tasks, 1))
    return TaskImport(source=src, tasks=items, issues=tuple(issues))


def _state(engine, pid, ref):
    return next(t for t in engine.tasks(pid) if t["external_ref"] == ref)["state"]


def _release_impl(engine, pid):
    engine.release_stage(pid, "implementation", "ana", exception_reason="pilot: no planning stage tasks")


def _complete(engine, pid, executor="w1", validations=OK):
    claim = engine.claim(pid, executor)
    assert claim is not None
    return claim, engine.finish(claim.execution_id, executor, exit_code=0, validations=validations)


def test_transition_table_has_terminal_completed_and_no_self_loops():
    assert TRANSITIONS[TaskState.COMPLETED] == frozenset()
    assert all(state not in targets for state, targets in TRANSITIONS.items())
    assert set(TRANSITIONS) == set(TaskState)


def test_import_then_gate_then_release(env):
    engine, pid = env
    engine.import_tasks(pid, _import(("T001", [], "Setup"), ("T002", ["T001"], "Setup")))
    assert {_state(engine, pid, r) for r in ("T001", "T002")} == {"not_started"}
    assert engine.claim(pid, "w1") is None                        # stage not released

    with pytest.raises(OrchestratorError) as err:
        engine.release_stage(pid, "implementation", "ana")
    assert err.value.code == "stage_gate_failed" and "planning has not been released" in str(err.value)
    audit_rows = engine.db.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]

    unmet = engine.release_stage(pid, "implementation", "ana", exception_reason="pilot")
    assert unmet == ["planning has not been released"]
    assert engine.db.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] > audit_rows
    assert any(e["type"] == "stage.released_with_exception" for e in engine.events(pid))
    assert _state(engine, pid, "T001") == "ready" and _state(engine, pid, "T002") == "pending"
    with pytest.raises(OrchestratorError) as again:
        engine.release_stage(pid, "implementation", "ana", exception_reason="x")
    assert again.value.code == "stage_already_released"


def test_failed_gate_writes_nothing(env):
    engine, pid = env
    before = engine.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
    with pytest.raises(OrchestratorError):
        engine.release_stage(pid, "production", "ana")
    assert engine.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == before


def test_gate_passes_when_prerequisite_stages_are_done(env):
    engine, pid = env
    engine.release_stage(pid, "requirements", "ana")
    engine.add_task(pid, "R1", "Capture requirements", stage="requirements", requires_approval=False)
    assert engine.stage_gate(pid, "specification") == ["requirements has 1 unfinished task(s)"]
    _complete(engine, pid)
    assert engine.stage_gate(pid, "specification") == []
    assert engine.release_stage(pid, "specification", "ana") == []


def test_claim_order_and_lease(env):
    engine, pid = env
    _release_impl(engine, pid)
    engine.add_task(pid, "T010", "low", stage="implementation", priority="P3")
    engine.add_task(pid, "T002", "high", stage="implementation", priority="P1")
    engine.add_task(pid, "T001", "none", stage="implementation")
    order = [engine.claim(pid, f"w{i}").external_ref for i in range(3)]
    assert order == ["T002", "T010", "T001"]
    assert engine.claim(pid, "w9") is None


def test_skills_filter_claims(env):
    engine, pid = env
    _release_impl(engine, pid)
    engine.add_task(pid, "T001", "react", stage="implementation", skill="implement.react")
    assert engine.claim(pid, "py", skills=["implement.python"]) is None
    assert engine.claim(pid, "web", skills=["implement.react"]).external_ref == "T001"


def test_success_completes_and_unblocks_dependents(env):
    engine, pid = env
    _release_impl(engine, pid)
    engine.add_task(pid, "T001", "a", stage="implementation")
    engine.add_task(pid, "T002", "b", stage="implementation", depends_on=["T001"])
    assert _state(engine, pid, "T002") == "pending"
    _, state = _complete(engine, pid)
    assert state is TaskState.COMPLETED
    assert _state(engine, pid, "T002") == "ready"


def test_clean_exit_without_validators_is_not_completion(env):
    engine, pid = env
    _release_impl(engine, pid)
    engine.add_task(pid, "T001", "a", stage="implementation")
    claim = engine.claim(pid, "w1")
    state = engine.finish(claim.execution_id, "w1", exit_code=0, validations=[])
    assert state is TaskState.FAILED                                   # not retried either
    assert "no validators ran" in next(t for t in engine.tasks(pid))["reason"]


def test_retry_backoff_then_escalation_then_blocking(env, clock):
    engine, pid = env
    _release_impl(engine, pid)
    engine.add_task(pid, "T001", "a", stage="implementation", backoff_seconds=10)
    engine.add_task(pid, "T002", "b", stage="implementation", depends_on=["T001"])

    claim = engine.claim(pid, "w1")
    assert engine.finish(claim.execution_id, "w1", exit_code=0, validations=BAD) is TaskState.READY
    assert engine.claim(pid, "w1") is None                             # backing off 10s
    clock.advance(10)
    claim = engine.claim(pid, "w1")
    assert claim.attempt == 2
    assert engine.finish(claim.execution_id, "w1", exit_code=2, validations=[]) is TaskState.READY
    clock.advance(19)
    assert engine.claim(pid, "w1") is None                             # 20s on the second backoff
    clock.advance(1)
    claim = engine.claim(pid, "w1")
    assert engine.finish(claim.execution_id, "w1", exit_code=0, validations=BAD) is TaskState.FAILED

    assert any(e["type"] == "task.escalated" for e in engine.events(pid))
    t2 = next(t for t in engine.tasks(pid) if t["external_ref"] == "T002")
    assert t2["state"] == "blocked" and t2["reason"] == "dependency T001 is failed"

    engine.retry(pid, "T001", "ana")
    assert _state(engine, pid, "T001") == "ready" and _state(engine, pid, "T002") == "pending"


def test_approval_checkpoint(env):
    engine, pid = env
    _release_impl(engine, pid)
    engine.add_task(pid, "T001", "auth middleware", stage="implementation")
    engine.set_requires_approval(pid, "T001", True, "ana")
    claim, state = _complete(engine, pid)
    assert state is TaskState.AWAITING_APPROVAL
    assert claim.instructions == ""

    with pytest.raises(OrchestratorError) as err:
        engine.decide(pid, "T001", Decision.REJECT, "ana")
    assert err.value.code == "comment_required"
    with pytest.raises(OrchestratorError):
        engine.decide(pid, "T001", Decision.APPROVE, " ")

    assert engine.decide(pid, "T001", Decision.REQUEST_CHANGES, "ana", "use scoped tokens") is TaskState.READY
    claim, state = _complete(engine, pid)
    assert state is TaskState.AWAITING_APPROVAL
    assert claim.instructions == "use scoped tokens"          # the next attempt carries the instructions
    assert engine.decide(pid, "T001", Decision.APPROVE, "ana") is TaskState.COMPLETED
    decided = engine.db.execute("SELECT decision, decided_by FROM approval ORDER BY id").fetchall()
    assert decided == [("request_changes", "ana"), ("approve", "ana")]
    with pytest.raises(OrchestratorError) as err:
        engine.decide(pid, "T001", Decision.APPROVE, "ana")
    assert err.value.code == "not_awaiting_approval"


def test_instructions_only_follow_a_request_for_changes(env):
    engine, pid = env
    _release_impl(engine, pid)
    engine.add_task(pid, "T001", "auth middleware", stage="implementation")
    engine.set_requires_approval(pid, "T001", True, "ana")
    _complete(engine, pid)
    engine.decide(pid, "T001", Decision.REJECT, "ana", "wrong approach entirely")
    engine.retry(pid, "T001", "ana")
    claim, _ = _complete(engine, pid)
    assert claim.instructions == ""                           # a rejection is not an instruction
    engine.decide(pid, "T001", Decision.REQUEST_CHANGES, "ana", "add rate limits")
    claim, _ = _complete(engine, pid)
    assert claim.instructions == "add rate limits"
    engine.decide(pid, "T001", Decision.REJECT, "ana", "still wrong")
    engine.retry(pid, "T001", "ana", instructions="  start from the RFC  ")
    claim, _ = _complete(engine, pid)
    assert claim.instructions == "start from the RFC"         # given on restart


def test_approval_stages_default_to_checkpoints(env):
    engine, pid = env
    engine.release_stage(pid, "requirements", "ana")
    engine.add_task(pid, "R1", "requirements baseline", stage="requirements")
    assert _complete(engine, pid)[1] is TaskState.AWAITING_APPROVAL


def test_expired_lease_is_recovered_and_late_result_discarded(env, clock):
    engine, pid = env
    _release_impl(engine, pid)
    engine.add_task(pid, "T001", "a", stage="implementation", backoff_seconds=0)
    claim = engine.claim(pid, "w1", lease_seconds=60)
    engine.heartbeat(claim.execution_id, "w1", lease_seconds=60)
    clock.advance(61)
    assert engine.expire_leases() == ["T001"]
    assert _state(engine, pid, "T001") == "ready"
    with pytest.raises(OrchestratorError) as err:
        engine.finish(claim.execution_id, "w1", exit_code=0, validations=OK)
    assert err.value.code == "lease_lost"
    again = engine.claim(pid, "w2")
    assert again.attempt == 2


def test_only_the_owner_can_finish(env):
    engine, pid = env
    _release_impl(engine, pid)
    engine.add_task(pid, "T001", "a", stage="implementation")
    claim = engine.claim(pid, "w1")
    with pytest.raises(OrchestratorError) as err:
        engine.finish(claim.execution_id, "intruder", exit_code=0, validations=OK)
    assert err.value.code == "not_owner"


def test_skip_needs_reason_and_satisfies_dependents(env):
    engine, pid = env
    _release_impl(engine, pid)
    engine.add_task(pid, "T001", "a", stage="implementation")
    engine.add_task(pid, "T002", "b", stage="implementation", depends_on=["T001"])
    with pytest.raises(OrchestratorError):
        engine.skip(pid, "T001", "ana", "  ")
    engine.skip(pid, "T001", "ana", "covered by vendor library")
    assert _state(engine, pid, "T002") == "ready"
    _complete(engine, pid)
    with pytest.raises(OrchestratorError) as err:
        engine.skip(pid, "T002", "ana", "too late")
    assert err.value.code == "invalid_transition"


def test_pause_cancel_and_restart(env):
    engine, pid = env
    _release_impl(engine, pid)
    engine.add_task(pid, "T001", "a", stage="implementation")
    engine.add_task(pid, "U1", "later", stage="unit_testing")
    engine.set_project_state(pid, ProjectState.PAUSED, "ana")
    assert engine.claim(pid, "w1") is None
    engine.set_project_state(pid, ProjectState.RUNNING, "ana")
    claim = engine.claim(pid, "w1")

    engine.set_project_state(pid, ProjectState.CANCELLED, "ana")
    assert {t["state"] for t in engine.tasks(pid)} == {"cancelled"}
    assert engine.db.execute("SELECT status FROM execution WHERE id = ?",
                             (claim.execution_id,)).fetchone()[0] == "cancelled"
    with pytest.raises(OrchestratorError):
        engine.set_project_state(pid, ProjectState.PAUSED, "ana")

    engine.set_project_state(pid, ProjectState.RUNNING, "ana")
    assert _state(engine, pid, "T001") == "ready"
    assert _state(engine, pid, "U1") == "not_started"                 # its stage was never released


def test_reimport_keeps_state_updates_titles_and_cancels_removed(env):
    engine, pid = env
    _release_impl(engine, pid)
    engine.import_tasks(pid, _import(("T001", [], "Setup"), ("T002", ["T001"], "Setup"),
                                     ("T003", [], "Story (Priority: P2)")))
    assert next(t for t in engine.tasks(pid) if t["external_ref"] == "T003")["priority"] == "P2"
    first, _ = _complete(engine, pid)
    assert first.external_ref == "T003"                               # P2 outranks no priority
    _complete(engine, pid)                                            # then T001
    summary = engine.import_tasks(pid, _import(("T001", [], "Setup"), ("T003", [], "Story (Priority: P2)"),
                                               ("T004", ["T001"], "Setup")))
    assert summary.created == ["T004"] and summary.cancelled == ["T002"]
    states = {t["external_ref"]: t["state"] for t in engine.tasks(pid)}
    assert states["T002"] == "cancelled" and states["T004"] == "ready"


def test_import_rejects_cycles(env):
    engine, pid = env
    cyclic = _import(("T001", [], "Setup"), issues=[ParseIssue(1, "dependency_cycle", "T001 -> T001")])
    with pytest.raises(OrchestratorError) as err:
        engine.import_tasks(pid, cyclic)
    assert err.value.code == "dependency_cycle"
    assert engine.tasks(pid) == []


def test_cycle_introduced_by_reimport_rolls_back_everything(env):
    engine, pid = env
    engine.import_tasks(pid, _import(("T001", [], "Setup"), ("T002", ["T001"], "Setup")))
    events_before = len(engine.events(pid, limit=1000))
    # The parser normally reports cycles; the engine still refuses one it missed.
    with pytest.raises(OrchestratorError) as err:
        engine.import_tasks(pid, _import(("T001", ["T002"], "Setup"), ("T002", ["T001"], "Setup"),
                                         ("T003", [], "Setup")))
    assert err.value.code == "dependency_cycle"
    tasks = {t["external_ref"]: t for t in engine.tasks(pid)}
    assert set(tasks) == {"T001", "T002"} and tasks["T001"]["depends_on"] == []
    assert len(engine.events(pid, limit=1000)) == events_before


def test_state_survives_restart(project, clock):
    with Store.for_project(project) as store:
        engine = Orchestrator(store, clock=clock)
        pid = engine.ensure_project(project)
        _release_impl(engine, pid)
        engine.add_task(pid, "T001", "a", stage="implementation")
        claim = engine.claim(pid, "w1", lease_seconds=30)
    clock.advance(31)
    with Store.for_project(project) as store:                          # a new process
        engine = Orchestrator(store, clock=clock)
        assert engine.ensure_project(project) == pid
        assert engine.expire_leases() == ["T001"]
        clock.advance(60)
        again = engine.claim(pid, "w2")
        assert again.attempt == 2 and again.execution_id != claim.execution_id


def test_audit_chain_detects_tampering(env):
    engine, pid = env
    _release_impl(engine, pid)
    engine.add_task(pid, "T001", "a", stage="implementation")
    assert engine.verify_audit() is None
    engine.db.execute("UPDATE audit_log SET actor = 'mallory' WHERE seq = 2")
    assert engine.verify_audit() == 2


def test_events_and_progress(env):
    engine, pid = env
    _release_impl(engine, pid)
    for ref in ("T001", "T002", "T003", "T004"):
        engine.add_task(pid, ref, ref, stage="implementation")
    _complete(engine, pid)
    engine.cancel(pid, "T004", "ana", "descoped")

    progress = engine.progress(pid)
    impl = next(s for s in progress["stages"] if s["stage"] == "implementation")
    assert impl["percent"] == 33 and impl["counts"]["cancelled"] == 1 and impl["released"]
    assert progress["current_stage"] == "implementation"
    assert progress["overall"]["percent"] == 33

    events = engine.events(pid)
    assert [e["seq"] for e in events] == sorted(e["seq"] for e in events)
    changed = [e for e in events if e["type"] == "task.state_changed" and e["data"]["ref"] == "T001"]
    assert [e["data"]["to"] for e in changed] == ["ready", "in_progress", "completed"]
    engine.mark_published([events[0]["seq"]])
    assert engine.events(pid, after=0, limit=1)[0]["published_at"] is not None
    assert engine.events(pid, after=events[-1]["seq"]) == []


def test_actor_is_required_for_human_actions(env):
    engine, pid = env
    with pytest.raises(OrchestratorError) as err:
        engine.release_stage(pid, "requirements", "")
    assert err.value.code == "actor_required"


@pytest.mark.parametrize("kwargs, code", [
    ({"stage": "nope"}, "unknown_stage"),
    ({"stage": "implementation", "priority": "P9"}, "invalid_priority"),
    ({"stage": "implementation", "max_attempts": 0}, "invalid_retry_policy"),
])
def test_add_task_validation(env, kwargs, code):
    engine, pid = env
    with pytest.raises(OrchestratorError) as err:
        engine.add_task(pid, "T001", "a", **kwargs)
    assert err.value.code == code
    assert engine.tasks(pid) == []
