"""Read models and commands of the public API, without HTTP."""

from __future__ import annotations

import pytest

from sdlc_orchestrator.api import COLUMNS, Api, ApiError
from sdlc_orchestrator.domain import ValidationResult
from sdlc_orchestrator.engine import Orchestrator
from sdlc_orchestrator.store import Store

OK = [ValidationResult("unit tests", True)]
BAD = [ValidationResult("unit tests", False, "1 failed")]


@pytest.fixture
def seeded(project):
    """T001 completed, T002 awaiting approval, T003 failed for good, so T004 (needs T003) is blocked."""
    store = Store.for_project(project)
    engine = Orchestrator(store)
    pid = engine.ensure_project(project, name="Portal")
    for ref, deps, extra in (("T001", [], {}), ("T002", ["T001"], {"requires_approval": True}),
                             ("T003", ["T001"], {"max_attempts": 1, "priority": "P1"}),
                             ("T004", ["T003"], {})):
        engine.add_task(pid, ref, f"Task {ref}", stage="implementation", depends_on=deps, **extra)
    engine.release_stage(pid, "implementation", "ana", exception_reason="pilot")
    for ref, result in (("T001", OK), ("T002", OK), ("T003", BAD)):
        claim = engine.claim(pid, "agent-a", task_ref=ref)
        engine.finish(claim.execution_id, "agent-a", exit_code=0, validations=result)
    yield Api(engine, project), engine, pid
    store.close()


def _state(api, ref):
    return api.task(ref)["state"]


def test_overview_counts_come_from_engine_state(seeded):
    api, engine, pid = seeded
    o = api.overview()
    assert o["project"]["name"] == "Portal"
    assert o["kpis"] == {"total": 4, "completed": 1, "running": 0, "waiting": 0, "awaiting_approval": 1,
                         "failed": 1, "blocked": 1, "cancelled": 0, "active_agents": 0,
                         "open_defects": 0, "failing_checks": 0}
    assert o["percent"] == 25
    assert [t["ref"] for t in o["approvals"]] == ["T002"]
    assert [t["ref"] for t in o["intervention"]] == ["T003", "T004"]
    assert o["event_seq"] == engine.last_event_seq(pid) > 0
    assert o["next_stages"][0]["stage"] == "requirements" and o["next_stages"][0]["gate_unmet"] == []
    assert len(o["activity"]) == 8 and o["activity"][0]["seq"] == o["event_seq"]   # newest first


def test_stages_list_all_thirteen_and_mark_the_current_one(seeded):
    api, *_ = seeded
    stages = api.stages()
    assert [s["ordinal"] for s in stages] == list(range(1, 14))
    impl = next(s for s in stages if s["stage"] == "implementation")
    assert impl["current"] and impl["released"] and impl["total"] == 4 and impl["agents"] == ["agent-a"]
    assert sum(s["current"] for s in stages) == 1


def test_stage_detail_has_tasks_gate_and_deliverables(seeded, project):
    api, engine, pid = seeded
    from sdlc_orchestrator.speckit import SpecKitAdapter
    engine.store.record_scan("001-portal", SpecKitAdapter().scan_artifacts(project, "001-portal"))
    arch = api.stage("architecture")
    assert [d["path"] for d in arch["deliverables"]] == ["specs/001-portal/contracts/api.yaml",
                                                         "specs/001-portal/plan.md"]
    assert arch["gate_unmet"] and all(isinstance(u, str) for u in arch["gate_unmet"])   # prerequisites unreleased
    assert api.stage("implementation")["gate_unmet"] == []          # released: no gate shown
    with pytest.raises(ApiError) as err:
        api.stage("nope")
    assert err.value.status == 404


def test_tasks_are_grouped_into_kanban_columns_and_filterable(seeded):
    api, *_ = seeded
    data = api.tasks({})
    assert data["column_order"] == list(COLUMNS)
    assert {c: [t["ref"] for t in ts] for c, ts in data["columns"].items()} == {
        "backlog": [], "ready": [], "in_progress": [], "review": ["T002"],
        "blocked": ["T003", "T004"], "completed": ["T001"]}
    assert [t["ref"] for t in api.tasks({"priority": "P1"})["tasks"]] == ["T003"]
    assert [t["ref"] for t in api.tasks({"agent": "agent-a", "state": "completed"})["tasks"]] == ["T001"]
    assert api.tasks({"stage": "production"})["tasks"] == []
    with pytest.raises(ApiError) as err:
        api.tasks({"colour": "red"})
    assert err.value.status == 400


def test_task_detail_shows_executions_validations_dependents_and_history(seeded):
    api, *_ = seeded
    t = api.task("T003")
    assert t["state"] == "failed" and t["dependents"] == ["T004"] and t["depends_on"] == ["T001"]
    [ex] = t["executions"]
    assert ex["executor"] == "agent-a" and ex["validations"] == [
        {"name": "unit tests", "passed": False, "details": "1 failed"}]
    seqs = [e["seq"] for e in t["history"]]
    assert seqs == sorted(seqs) and any(e["type"] == "task.state_changed" for e in t["history"])
    mine = {f"task:{t['id']}", f"execution:{ex['id']}"}
    assert {e["subject"] for e in t["history"]} == mine          # the task and its executions, nothing else
    assert {"execution.started", "execution.finished"} <= {e["type"] for e in t["history"]}
    with pytest.raises(ApiError) as err:
        api.task("T999")
    assert err.value.status == 404


def test_log_tail_never_reads_outside_the_project(seeded, project, tmp_path):
    api, *_ = seeded
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    assert api.log_tail("../secret.txt") is None
    (project / "run.log").write_text("x" * 50 + "END", encoding="utf-8")
    assert api.log_tail("run.log") is None                       # inside the project, but not a log folder
    logs = project / ".specify" / "orchestrator" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "run.log").write_text("x" * 50 + "END", encoding="utf-8")
    assert api.log_tail(".specify/orchestrator/logs/run.log", limit=3) == "END"


def test_events_filter_by_type_and_text_and_page_both_ways(seeded):
    api, *_ = seeded
    approvals = api.events(type_="approval.requested")["events"]
    assert [e["data"]["ref"] for e in approvals] == ["T002"]
    by_ana = api.events(query="ana")["events"]
    assert by_ana and all(e["actor"] == "ana" for e in by_ana)
    first = api.events(limit=2)
    assert len(first["events"]) == 2 and first["last_seq"] == first["events"][-1]["seq"]
    nxt = api.events(after=first["last_seq"], limit=2)["events"]
    assert nxt[0]["seq"] > first["last_seq"]
    newest = api.events(limit=3, newest_first=True)
    assert [e["seq"] for e in newest["events"]] == sorted((e["seq"] for e in newest["events"]), reverse=True)
    assert newest["last_seq"] is None


def test_commands_change_state_and_record_the_actor(seeded):
    api, engine, pid = seeded
    assert api.command("decision", "rita", "T002", {"decision": "approve"}) == {"state": "completed"}
    decided = api.events(type_="approval.decided")["events"][-1]
    assert decided["actor"] == "rita"
    api.command("retry", "ops", "T003", {})
    assert _state(api, "T003") == "ready"
    api.command("cancel", "ops", "T003", {"reason": "superseded"})
    assert _state(api, "T003") == "cancelled"
    api.command("approval-flag", "ops", "T004", {"required": True})
    assert api.task("T004")["requires_approval"] is True
    api.command("project", "boss", None, {"action": "pause"})
    assert api.overview()["project"]["state"] == "paused"


@pytest.mark.parametrize("name,ref,body,status,code", [
    ("decision", "T002", {"decision": "reject"}, 409, "comment_required"),
    ("decision", "T002", {"decision": "maybe"}, 400, "invalid_body"),
    ("decision", "T001", {"decision": "approve"}, 409, None),
    ("skip", "T004", {}, 400, "invalid_body"),
    ("skip", "T004", {"reason": 5}, 400, "invalid_body"),
    ("cancel", "T999", {"reason": "x"}, 404, None),
    ("approval-flag", "T004", {"required": "yes"}, 400, "invalid_body"),
    ("explode", "T001", {}, 404, "unknown_command"),
    ("release", "implementation", {}, 409, "stage_already_released"),
    ("release", "nope", {}, 404, "unknown_stage"),
    ("project", None, {"action": "nap"}, 400, "invalid_body"),
])
def test_commands_reject_bad_requests_without_changing_state(seeded, name, ref, body, status, code):
    api, engine, pid = seeded
    before = engine.last_event_seq(pid)
    with pytest.raises(ApiError) as err:
        api.command(name, "ops", ref, body)
    assert err.value.status == status
    if code:
        assert err.value.code == code
    assert engine.last_event_seq(pid) == before


def test_release_with_failed_gate_needs_an_exception_reason(seeded):
    api, *_ = seeded
    with pytest.raises(ApiError) as err:
        api.command("release", "ana", "production", {})
    assert err.value.status == 409 and err.value.code == "stage_gate_failed"
    result = api.command("release", "ana", "production", {"exception_reason": "hotfix approved by CAB"})
    assert result["exception_for"]
    assert api.events(type_="stage.released_with_exception")["events"][-1]["data"]["exception_reason"] \
        == "hotfix approved by CAB"


def test_active_agents_counts_running_executions_even_for_unregistered_agents(seeded):
    api, engine, pid = seeded
    assert api.overview()["kpis"]["active_agents"] == 0
    engine.add_task(pid, "T005", "Task T005", stage="implementation")
    engine.claim(pid, "copilot", task_ref="T005")                 # copilot never ran registry-sync
    assert api.overview()["kpis"]["active_agents"] == 1


def test_log_tail_refuses_symlinks_and_paths_outside_the_log_folders(tmp_path):
    from sdlc_orchestrator.api import read_log_tail
    logs = tmp_path / ".specify" / "orchestrator" / "logs"
    runs = tmp_path / ".specify" / "workflows" / "runs" / "r1"
    secrets = tmp_path / ".specify" / "orchestrator" / "secrets"
    for d in (logs, runs, secrets):
        d.mkdir(parents=True)
    (secrets / "prod.env").write_text("DATABASE_URL=postgres://secret\n")
    (logs / "exe_1.log").write_text("built ok\n")
    assert read_log_tail(tmp_path, ".specify/orchestrator/logs/exe_1.log") == "built ok\n"
    (runs / "log.jsonl").symlink_to(secrets / "prod.env")              # an agent swaps its run log
    assert read_log_tail(tmp_path, ".specify/workflows/runs/r1/log.jsonl") is None
    (tmp_path / ".specify" / "workflows" / "runs" / "r2").symlink_to(secrets)   # or links the folder
    assert read_log_tail(tmp_path, ".specify/workflows/runs/r2/prod.env") is None
    assert read_log_tail(tmp_path, ".specify/orchestrator/secrets/prod.env") is None
    assert read_log_tail(tmp_path, ".specify/orchestrator/logs/../secrets/prod.env") is None
    assert read_log_tail(tmp_path, None) is None
