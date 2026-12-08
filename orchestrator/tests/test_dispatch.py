"""Dispatcher with real command agents: subprocesses, logs, heartbeats, parallelism."""

from __future__ import annotations

import json
import shlex
import sys
import threading

import pytest

from sdlc_orchestrator import cli
from sdlc_orchestrator.assignment import sync_registry
from sdlc_orchestrator.engine import Orchestrator
from sdlc_orchestrator.registry import AgentSpec, Registry, SkillOffer, SkillSpec
from sdlc_orchestrator.speckit import SpecKitAdapter
from sdlc_orchestrator.store import Store
from sdlc_orchestrator.worker import Dispatcher

PY = shlex.quote(sys.executable)


def _cmd(code: str) -> str:
    return f"{PY} -c {shlex.quote(code)}"


@pytest.fixture
def env(project):
    store = Store.for_project(project)
    engine = Orchestrator(store)
    pid = engine.ensure_project(project)
    engine.release_stage(pid, "implementation", "ana", exception_reason="test")
    yield engine, pid, project
    store.close()


def _register(engine, command: str, *, capacity=1, validators=(_cmd("pass"),)):
    sync_registry(engine, Registry(
        skills={"build": SkillSpec("build", "1.0.0", validators=tuple(validators))},
        agents={"runner": AgentSpec("runner", "command", command=command, capacity=capacity,
                                    skills=(SkillOffer("build"),))}), "ana")


def _dispatcher(engine, pid, project, **kw):
    return Dispatcher(engine.store.path, project, pid, adapter_factory=SpecKitAdapter, **kw)


def test_command_agent_completes_with_logs_and_skill_validators(env, capsys):
    engine, pid, project = env
    _register(engine, _cmd("import os; print('built', os.environ['SDLC_TASK_REF'])"))
    engine.add_task(pid, "T001", "build it", stage="implementation", skill="build")
    (result,) = _dispatcher(engine, pid, project).run(max_tasks=5)
    assert (result.ref, result.agent, result.state, result.problem) == ("T001", "runner", "completed", None)

    assert cli.main(["logs", "T001", "--project", str(project)]) == 0
    logs = json.loads(capsys.readouterr().out)
    (execution,) = logs["executions"]
    assert execution["log_path"].startswith(".specify/orchestrator/logs/")
    assert execution["validations"][0]["passed"] == 1
    assert logs["latest_log_tail"].strip() == "built T001"


def test_failing_validator_from_skill_prevents_completion(env):
    engine, pid, project = env
    _register(engine, _cmd("pass"), validators=[_cmd("import sys; sys.exit(3)")])
    engine.add_task(pid, "T001", "x", stage="implementation", skill="build", backoff_seconds=0)
    (result,) = _dispatcher(engine, pid, project).run()
    assert result.state == "ready" and "failed" in result.problem


def test_failing_command_is_retried_then_fails(env):
    engine, pid, project = env
    _register(engine, _cmd("import sys; sys.exit(2)"))
    engine.add_task(pid, "T001", "x", stage="implementation", skill="build", backoff_seconds=0, max_attempts=2)
    results = _dispatcher(engine, pid, project).run(max_tasks=5)
    assert [r.state for r in results] == ["ready", "failed"]
    assert results[-1].problem == "command exited 2"


def test_parallel_runs_overlap_up_to_the_limit(env, tmp_path):
    engine, pid, project = env
    marker = tmp_path / "marks"
    marker.mkdir()
    code = ("import os, time, pathlib; d = pathlib.Path(%r); p = d / os.environ['SDLC_TASK_REF'];"
            " p.write_text('x'); time.sleep(0.6); print(len(list(d.iterdir()))); p.unlink()") % str(marker)
    _register(engine, _cmd(code), capacity=2)
    for ref in ("T001", "T002", "T003"):
        engine.add_task(pid, ref, ref, stage="implementation", skill="build")
    results = _dispatcher(engine, pid, project, parallel=2).run(max_tasks=10)
    assert sorted(r.ref for r in results) == ["T001", "T002", "T003"]
    assert {r.state for r in results} == {"completed"}
    peaks = []
    for r in results:
        log = engine._one("SELECT log_path FROM execution WHERE id = ?", (r.execution_id,))["log_path"]
        peaks.append(int((project / log).read_text().strip()))
    assert max(peaks) == 2                                             # two at once, never three


def test_heartbeat_keeps_a_short_lease_alive(env):
    engine, pid, project = env
    _register(engine, _cmd("import time; time.sleep(1.5)"))
    engine.add_task(pid, "T001", "slow", stage="implementation", skill="build")
    (result,) = _dispatcher(engine, pid, project, lease_seconds=0.6, heartbeat_interval=0.15).run()
    assert result.state == "completed"
    assert engine.db.execute("SELECT status FROM execution").fetchone()[0] == "succeeded"


def test_result_is_discarded_when_task_is_cancelled_mid_run(env):
    engine, pid, project = env
    _register(engine, _cmd("import time; time.sleep(1.2)"))
    engine.add_task(pid, "T001", "slow", stage="implementation", skill="build")

    def cancel():
        with Store(engine.store.path) as other:
            Orchestrator(other).cancel(pid, "T001", "ana", "descoped")

    timer = threading.Timer(0.4, cancel)
    timer.start()
    (result,) = _dispatcher(engine, pid, project, heartbeat_interval=0.1).run()
    timer.join()
    assert result.state == "discarded"
    assert next(t for t in engine.tasks(pid))["state"] == "cancelled"


def test_command_agent_receives_reviewer_instructions(env, capsys):
    from sdlc_orchestrator.domain import Decision
    engine, pid, project = env
    _register(engine, _cmd("import os; print('instr=' + os.environ['SDLC_INSTRUCTIONS'])"))
    engine.add_task(pid, "T001", "build it", stage="implementation", skill="build")
    engine.set_requires_approval(pid, "T001", True, "ana")
    _dispatcher(engine, pid, project).run()
    assert cli.main(["logs", "T001", "--project", str(project)]) == 0
    assert json.loads(capsys.readouterr().out)["latest_log_tail"].strip() == "instr="
    engine.decide(pid, "T001", Decision.REQUEST_CHANGES, "bo", "log every refusal")
    _dispatcher(engine, pid, project).run()
    assert cli.main(["logs", "T001", "--project", str(project)]) == 0
    assert json.loads(capsys.readouterr().out)["latest_log_tail"].strip() == "instr=log every refusal"


def test_work_uses_the_dispatcher_once_agents_are_registered(env, capsys):
    engine, pid, project = env
    manifest = project / ".specify" / "orchestrator" / "registry.toml"
    manifest.write_text(
        '[skills.build]\nversion = "1.0.0"\n'
        f'validators = [{json.dumps(_cmd("pass"))}]\n'
        f'[agents.runner]\nkind = "command"\ncommand = {json.dumps(_cmd("pass"))}\nskills = ["build"]\n',
        encoding="utf-8")
    engine.add_task(pid, "T001", "x", stage="implementation", skill="build")
    assert cli.main(["registry-sync", "--actor", "ana", "--project", str(project)]) == 0
    assert json.loads(capsys.readouterr().out)["agents_added"] == ["runner"]
    assert cli.main(["work", "--project", str(project)]) == 0
    worked = json.loads(capsys.readouterr().out)
    assert worked["mode"] == "registry" and worked["ran"][0]["state"] == "completed"
    assert cli.main(["agents", "--project", str(project)]) == 0
    (agent,) = json.loads(capsys.readouterr().out)
    assert agent["succeeded"] == 1 and agent["success_rate"] == 1.0

    manifest.write_text("[agents.bad]\nkind = 'robot'\n", encoding="utf-8")
    assert cli.main(["registry-sync", "--actor", "ana", "--project", str(project)]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_registry"
