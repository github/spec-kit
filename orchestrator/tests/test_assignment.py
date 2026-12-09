from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone

import pytest

from sdlc_orchestrator.assignment import (
    agent_report, choose, eligible_agents, set_agent_enabled, skill_report, sync_registry,
)
from sdlc_orchestrator.domain import OrchestratorError, ValidationResult
from sdlc_orchestrator.engine import Orchestrator
from sdlc_orchestrator.registry import AgentSpec, Registry, SkillOffer, SkillSpec
from sdlc_orchestrator.store import Store

OK = [ValidationResult("check", True)]
PY = sys.executable


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


@pytest.fixture
def env(project):
    store = Store.for_project(project)
    engine = Orchestrator(store, clock=Clock())
    pid = engine.ensure_project(project)
    engine.release_stage(pid, "implementation", "ana", exception_reason="test")
    yield engine, pid
    store.close()


def _reg(*agents, skills=(("implement.python", "1.2.0"),)):
    return Registry(skills={k: SkillSpec(k, v) for k, v in skills}, agents={a.id: a for a in agents})


def _speckit(agent_id, *skills, **kw):
    return AgentSpec(agent_id, "speckit", integration=agent_id,
                     skills=tuple(SkillOffer.parse(s) for s in skills), **kw)


def _state(engine, pid, ref):
    return next(t for t in engine.tasks(pid) if t["external_ref"] == ref)


def _finish(engine, pid, agent, ok=True):
    claim = engine.claim(pid, agent)
    engine.finish(claim.execution_id, agent, exit_code=0 if ok else 1, validations=OK, retryable=False)


def test_sync_is_idempotent_and_tracks_changes(env):
    engine, pid = env
    first = sync_registry(engine, _reg(_speckit("claude", "implement.python")), "ana")
    assert first["agents_added"] == ["claude"] and first["skills_added"] == ["implement.python"]
    again = sync_registry(engine, _reg(_speckit("claude", "implement.python")), "ana")
    assert not any(again.values())
    changed = sync_registry(engine, _reg(_speckit("claude", "implement.python", capacity=3),
                                         skills=(("implement.python", "1.3.0"),)), "ana")
    assert changed["agents_changed"] == ["claude"] and changed["skills_changed"] == ["implement.python"]
    removed = sync_registry(engine, _reg(), "ana")
    assert removed["agents_removed"] == ["claude"]
    types = [e["type"] for e in engine.events(pid, limit=1000)]
    for t in ("agent.registered", "skill.registered", "agent.updated", "agent.deregistered"):
        assert t in types
    assert engine.verify_audit() is None


def test_incompatible_skill_version_blocks_until_fixed(env):
    engine, pid = env
    engine.add_task(pid, "T001", "py", stage="implementation", skill="implement.python")
    sync_registry(engine, _reg(_speckit("claude", "implement.python@>=2")), "ana")
    task = _state(engine, pid, "T001")
    assert task["state"] == "blocked" and task["reason"] == "no eligible agent for skill implement.python"
    assert any(e["type"] == "task.unassignable" for e in engine.events(pid, limit=1000))

    sync_registry(engine, _reg(_speckit("claude", "implement.python@>=2"),
                               skills=(("implement.python", "2.0.0"),)), "ana")
    assert _state(engine, pid, "T001")["state"] == "ready"


def test_environment_and_kind_rules(env):
    engine, pid = env
    engine.release_stage(pid, "production", "ana", exception_reason="test")
    engine.add_task(pid, "P1", "deploy", stage="production", requires_approval=False)
    engine.add_task(pid, "T001", "no skill", stage="implementation")
    sync_registry(engine, _reg(_speckit("claude"),
                               AgentSpec("runner", "command", command=f"{PY} -c pass")), "ana")
    assert _state(engine, pid, "P1")["state"] == "blocked"             # claude is dev/test only
    assert [a["id"] for a in eligible_agents(engine, _state(engine, pid, "T001"))] == ["claude"]

    sync_registry(engine, _reg(_speckit("claude", environments=("dev", "test", "prod")),
                               AgentSpec("runner", "command", command=f"{PY} -c pass")), "ana")
    assert _state(engine, pid, "P1")["state"] == "ready"


def test_disabled_and_unhealthy_agents_are_not_eligible(env):
    engine, pid = env
    engine.add_task(pid, "T001", "py", stage="implementation", skill="implement.python")
    sync_registry(engine, _reg(_speckit("claude", "implement.python")), "ana")
    set_agent_enabled(engine, "claude", False, "ana")
    assert _state(engine, pid, "T001")["state"] == "blocked"
    set_agent_enabled(engine, "claude", True, "ana")
    assert _state(engine, pid, "T001")["state"] == "ready"
    with pytest.raises(OrchestratorError):
        set_agent_enabled(engine, "ghost", True, "ana")

    sync_registry(engine, _reg(_speckit("claude", "implement.python", requires_tools=("no-tool-xyz",))), "ana")
    assert _state(engine, pid, "T001")["state"] == "blocked"
    assert agent_report(engine, pid)[0]["status"] == "unhealthy"


def test_human_agents_hold_tasks_without_being_dispatched(env):
    engine, pid = env
    engine.add_task(pid, "T001", "review", stage="implementation", skill="implement.python")
    sync_registry(engine, _reg(AgentSpec("ana", "human", skills=(SkillOffer("implement.python"),))), "ana")
    assert _state(engine, pid, "T001")["state"] == "ready"
    assert choose(engine, pid) is None
    assert agent_report(engine, pid)[0]["status"] == "waiting_for_human"


def test_choose_prefers_proven_agents_and_respects_capacity(env):
    engine, pid = env
    sync_registry(engine, _reg(_speckit("alpha", "implement.python"), _speckit("beta", "implement.python")), "ana")
    for i in range(3):
        engine.add_task(pid, f"H{i}", "history", stage="implementation", skill="implement.python")
    _finish(engine, pid, "alpha", ok=False)
    _finish(engine, pid, "beta", ok=True)
    _finish(engine, pid, "beta", ok=True)
    engine.add_task(pid, "T001", "new", stage="implementation", skill="implement.python")

    task, agent, version = choose(engine, pid)
    assert (task["external_ref"], agent["id"], version) == ("T001", "beta", "1.2.0")
    claim = engine.claim(pid, "beta", task_ref=task["id"], skill_version=version)
    assert claim.external_ref == "T001"
    engine.add_task(pid, "T002", "next", stage="implementation", skill="implement.python")
    assert choose(engine, pid)[1]["id"] == "alpha"                       # beta is at capacity
    assert engine.db.execute("SELECT skill_version FROM execution WHERE id = ?",
                             (claim.execution_id,)).fetchone()[0] == "1.2.0"


def test_reports(env):
    engine, pid = env
    sync_registry(engine, _reg(_speckit("alpha", "implement.python")), "ana")
    engine.add_task(pid, "T001", "a", stage="implementation", skill="implement.python")
    engine.add_task(pid, "T002", "b", stage="implementation", skill="implement.python")
    engine.add_task(pid, "T003", "c", stage="implementation", skill="implement.python")
    _finish(engine, pid, "alpha", ok=True)
    engine.clock.now += timedelta(seconds=90)
    _finish(engine, pid, "alpha", ok=False)
    claim = engine.claim(pid, "alpha")

    (alpha,) = agent_report(engine, pid)
    assert alpha["status"] == "executing" and alpha["current"][0]["external_ref"] == claim.external_ref
    assert (alpha["executions"], alpha["succeeded"], alpha["failed"]) == (3, 1, 1)
    assert alpha["success_rate"] == 0.5
    assert alpha["skills"] == [{"skill": "implement.python", "constraint": None, "registered_version": "1.2.0",
                                "compatible": True, "success_rate": 0.5}]
    (skill,) = skill_report(engine, pid)
    assert (skill["executing"], skill["completed"], skill["failed"]) == (1, 1, 1)
    assert skill["agents"] == [{"id": "alpha", "compatible": True}]


def test_history_outside_the_window_is_ignored(env):
    engine, pid = env
    sync_registry(engine, _reg(_speckit("alpha", "implement.python")), "ana")
    engine.add_task(pid, "T001", "a", stage="implementation", skill="implement.python")
    _finish(engine, pid, "alpha", ok=False)
    engine.clock.now += timedelta(days=31)
    assert agent_report(engine, pid)[0]["success_rate"] is None


def test_unregistered_workers_and_unskilled_work_are_visible(project):
    """Single-mode `sdlc work` (no registry) must still show who is running what."""
    from sdlc_orchestrator import intake
    from sdlc_orchestrator.speckit import SpecKitAdapter
    store = Store.for_project(project)
    engine = Orchestrator(store)
    pid = engine.ensure_project(project)
    intake._open(engine, SpecKitAdapter(), project, pid, "001-portal", None, "ana")   # checkpoints, no tasks.md
    engine.release_stage(pid, "implementation", "ana", exception_reason="test")
    engine.add_task(pid, "T001", "build it", stage="implementation")
    done = engine.claim(pid, "speckit-worker", task_ref="REQ-001")
    engine.finish(done.execution_id, "speckit-worker", exit_code=0, validations=[ValidationResult("ok", True)])
    running = engine.claim(pid, "speckit-worker", task_ref="T001")

    (agent,) = agent_report(engine, pid)
    assert agent["id"] == "speckit-worker" and agent["registered"] is False
    assert agent["status"] == "executing" and [c["external_ref"] for c in agent["current"]] == ["T001"]
    assert agent["executions"] == 2 and agent["succeeded"] == 1

    skills = {s["key"]: s for s in skill_report(engine, pid)}
    assert skills["speckit.implement"]["executing_tasks"][0]["ref"] == "T001"
    assert skills["speckit.implement"]["agents"] == [{"id": "speckit-worker", "compatible": True}]
    review = skills["document-review"]
    assert review["awaiting_approval"] == 1 and review["waiting"] == 4 and review["executing"] == 0
    engine.finish(running.execution_id, "speckit-worker", exit_code=0, validations=[ValidationResult("ok", True)])
    assert agent_report(engine, pid)[0]["status"] == "idle"
    store.close()
