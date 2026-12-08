from __future__ import annotations

from dataclasses import dataclass

import pytest

from sdlc_orchestrator.domain import OrchestratorError, ValidationResult
from sdlc_orchestrator.quality import service as q
from sdlc_orchestrator.worker import execute_claim

from qtools import UNIT, tool_command

OK = [ValidationResult("unit tests", True)]
PASSING = [["app", "test_login", "passed"], ["app", "test_logout", "passed"]]


# -- runs -----------------------------------------------------------------------

def test_passing_run_records_counts_from_the_report(qp):
    qp.checks(unit={**UNIT, "coverage": "reports/cov.xml", "min_coverage": 80,
                    "command": tool_command("junit", "reports/unit.xml", "reports/cov.xml")})
    qp.plan(cases=[*PASSING, ["app", "test_slow", "skipped"]], coverage=85.5, exit=0)
    run = qp.run("unit")
    assert run["status"] == "passed" and run["problem"] is None
    assert (run["executed"], run["passed"], run["failed"], run["skipped"], run["coverage"]) == (2, 2, 0, 1, 85.5)
    assert run["generated"] == 3                                  # new cases: never seen before
    [stored] = q.runs(qp.engine, qp.pid, run_id=run["run_id"])    # what the dashboard reads back
    assert {k: stored[k] for k in ("executed", "passed", "failed", "errors", "skipped", "coverage", "status")} == {
        "executed": 2, "passed": 2, "failed": 0, "errors": 0, "skipped": 1, "coverage": 85.5, "status": "passed"}
    assert qp.run("unit")["generated"] == 0
    [event] = qp.events("quality.run_recorded")[-1:]
    assert event["data"]["status"] == "passed" and event["actor"] == "ci"


@pytest.mark.parametrize("plan,extra,status,problem", [
    ({"cases": [], "exit": 5}, {}, "error", "exit 5 is not one of"),
    ({"cases": [], "exit": 0}, {}, "failed", "0 test(s) executed, at least 1 required"),
    ({"cases": PASSING, "write": False}, {}, "error", "was not written"),
    ({"cases": PASSING, "coverage": 50}, {"coverage": "reports/cov.xml", "min_coverage": 80}, "failed",
     "line coverage 50% is below 80%"),
])
def test_runs_that_prove_nothing_never_pass(qp, plan, extra, status, problem):
    cmd = tool_command("junit", "reports/unit.xml", "reports/cov.xml")
    qp.checks(unit={**UNIT, "command": cmd, **extra})
    qp.plan(**plan)
    run = qp.run("unit")
    assert run["status"] == status and problem in run["problem"]


def test_a_stale_report_from_an_earlier_run_is_not_evidence(qp):
    qp.checks(unit=UNIT)
    qp.plan(cases=PASSING)
    assert qp.run("unit")["status"] == "passed"
    qp.plan(cases=PASSING, write=False)                          # tool crashes before writing; old file remains
    run = qp.run("unit")
    assert run["status"] == "error" and "not rewritten by this run" in run["problem"]


def test_command_that_cannot_start_or_times_out_is_an_error(qp):
    qp.checks(missing={**UNIT, "command": "definitely-not-a-real-tool-xyz"},
              slow={**UNIT, "command": tool_command("junit", "reports/unit.xml"), "timeout": 0.001})
    qp.plan(cases=PASSING)
    assert "could not start" in qp.run("missing")["problem"]
    assert "timed out" in qp.run("slow")["problem"]


def test_exit_code_check_passes_only_on_an_allowed_exit(qp):
    qp.checks(lint={"kind": "static_analysis", "stage": "unit_testing", "format": "exit_code",
                    "command": tool_command("none", "x")})
    qp.plan(write=False, exit=0)
    assert qp.run("lint")["status"] == "passed"
    qp.plan(write=False, exit=2)
    run = qp.run("lint")
    assert run["status"] == "failed" and run["problem"] == "exit 2"


# -- defects and remediation ----------------------------------------------------

def test_failing_test_opens_one_defect_with_a_remediation_task(qp):
    qp.release("implementation")
    qp.checks(unit=UNIT)
    qp.plan(cases=[["app", "test_login", "failed"], ["app", "test_logout", "passed"]], exit=1)
    run = qp.run("unit")
    assert run["status"] == "failed" and run["defects"]["remediation"] == [f"FIX-{run['defects']['opened'][0]}"]
    [d] = q.defects(qp.engine, qp.pid)
    assert (d["title"], d["severity"], d["priority"], d["status"]) == (
        "Failing test app::test_login", "high", "P1", "open")
    assert d["task_ref"] == f"FIX-{d['id']}" and qp.state(d["task_ref"]) == "ready"
    assert "assert 1 == 2" in d["detail"]

    again = qp.run("unit")                                       # same failure: no duplicate defect or task
    assert again["defects"] == {}
    [d] = q.defects(qp.engine, qp.pid)
    assert d["occurrences"] == 2 and len([t for t in qp.engine.tasks(qp.pid)
                                          if t["external_ref"].startswith("FIX-")]) == 1


def test_only_a_later_passing_run_resolves_a_defect(qp):
    qp.release("implementation")
    qp.checks(unit=UNIT)
    qp.plan(cases=[["app", "test_login", "failed"]], exit=1)
    qp.run("unit")
    [d] = q.defects(qp.engine, qp.pid)
    qp.plan(cases=[["app", "test_login", "passed"]])
    run = qp.run("unit")
    assert run["defects"]["resolved"] == [d["id"]]
    [d] = q.defects(qp.engine, qp.pid)
    assert d["status"] == "resolved" and d["task_state"] == "skipped"   # unstarted fix no longer needed


def test_reappearing_failure_reopens_the_defect_as_a_regression_with_a_new_task(qp):
    qp.release("implementation")
    qp.checks(unit=UNIT)
    qp.plan(cases=[["app", "test_login", "failed"]], exit=1)
    first = qp.run("unit")
    qp.plan(cases=[["app", "test_login", "passed"]])
    qp.run("unit")
    qp.plan(cases=[["app", "test_login", "failed"]], exit=1)
    run = qp.run("unit")
    did = first["defects"]["opened"][0]
    assert run["defects"]["reopened"] == [did] and run["regressions"] == 1
    assert run["defects"]["remediation"] == [f"FIX-{did}-2"]
    [d] = q.defects(qp.engine, qp.pid)
    assert d["status"] == "open" and d["regression"] is True
    assert [e["data"]["defect"] for e in qp.events("defect.reopened")] == [did]


def test_scan_findings_become_defects_with_severity_and_only_blocking_ones_fail(qp):
    qp.checks(sast={"kind": "static_analysis", "stage": "security_performance", "format": "sarif",
                    "report": "reports/s.sarif", "command": tool_command("sarif", "reports/s.sarif"),
                    "remediate_at": "none"})
    qp.plan(findings=[{"rule": "weak-hash", "text": "md5", "level": "warning"},
                      {"rule": "style", "text": "nit", "level": "note"}])
    run = qp.run("sast")
    assert run["status"] == "passed" and run["by_severity"] == {"medium": 1, "low": 1}
    assert {d["severity"] for d in q.defects(qp.engine, qp.pid)} == {"medium", "low"}
    qp.plan(findings=[{"rule": "sqli", "text": "SQL injection", "score": "9.1"}], exit=1)
    run = qp.run("sast")
    assert run["status"] == "failed" and run["by_severity"] == {"critical": 1}
    assert [d["severity"] for d in q.defects(qp.engine, qp.pid, status="open")] == ["critical"]
    assert not [t for t in qp.engine.tasks(qp.pid) if t["external_ref"].startswith("FIX-")]   # remediate_at none


def test_waiving_needs_a_reason_and_an_open_defect(qp):
    qp.checks(unit=UNIT)
    qp.plan(cases=[["app", "test_login", "failed"]], exit=1)
    qp.run("unit")
    [d] = q.defects(qp.engine, qp.pid)
    with pytest.raises(OrchestratorError, match="needs a reason"):
        q.waive(qp.engine, qp.pid, d["id"], "rita", " ")
    q.waive(qp.engine, qp.pid, d["id"], "rita", "flaky upstream; tracked in INC-7")
    with pytest.raises(OrchestratorError) as err:
        q.waive(qp.engine, qp.pid, d["id"], "rita", "again")
    assert err.value.code == "defect_not_open"
    with pytest.raises(OrchestratorError) as err:
        q.waive(qp.engine, qp.pid, 999, "rita", "x")
    assert err.value.code == "defect_not_found"
    assert qp.events("defect.waived")[0]["data"]["reason"] == "flaky upstream; tracked in INC-7"


# -- gates ----------------------------------------------------------------------

@pytest.fixture
def gated(qp):
    """Implementation and unit testing released and finished; the unit check guards unit_testing."""
    qp.release("implementation", "unit_testing")
    qp.checks(unit=UNIT)
    return qp


def _gate(qp, stage="integration_testing"):
    return qp.engine.stage_gate(qp.pid, stage)


def test_gate_blocks_until_the_check_has_passed(gated):
    assert _gate(gated) == ["quality check unit has not run"]
    gated.plan(cases=[["app", "test_login", "failed"]], exit=1)
    gated.run("unit")
    assert _gate(gated) == ["implementation has 1 unfinished task(s)",             # the FIX task
                            "quality check unit has 1 open defect(s) at high or above"]
    with pytest.raises(OrchestratorError) as err:
        gated.engine.release_stage(gated.pid, "integration_testing", "ana")
    assert err.value.code == "stage_gate_failed"
    gated.plan(cases=[["app", "test_login", "passed"]])
    gated.run("unit")
    assert _gate(gated) == []
    gated.engine.release_stage(gated.pid, "integration_testing", "ana")


def test_gate_failure_blocks_every_downstream_stage_not_just_the_next(gated):
    gated.plan(cases=[], exit=0)
    gated.run("unit")
    for stage in ("integration_testing", "security_performance", "staging_uat", "production", "maintenance"):
        assert "quality check unit failed: 0 test(s) executed, at least 1 required" in _gate(gated, stage)
    assert not any("quality" in u for u in _gate(gated, "unit_testing"))   # a check never gates its own stage


def test_waiver_clears_the_gate_for_that_defect(gated):
    gated.plan(cases=[["app", "test_login", "failed"]], exit=1)
    gated.run("unit")
    [d] = q.defects(gated.engine, gated.pid)
    q.waive(gated.engine, gated.pid, d["id"], "rita", "accepted for pilot")
    assert gated.state(d["task_ref"]) == "skipped"                # its unstarted fix is stood down
    assert _gate(gated) == []
    gated.run("unit")                                             # still failing: stays waived, still passes
    assert [x["status"] for x in q.defects(gated.engine, gated.pid)] == ["waived"] and _gate(gated) == []


def test_exception_release_past_a_failed_quality_gate_is_audited(gated):
    gated.engine.release_stage(gated.pid, "integration_testing", "boss", exception_reason="CAB-12 approved")
    [event] = gated.events("stage.released_with_exception")[-1:]
    assert event["data"]["unmet"] == ["quality check unit has not run"]
    assert event["data"]["exception_reason"] == "CAB-12 approved" and event["actor"] == "boss"


def test_new_work_makes_a_passing_result_out_of_date(gated):
    gated.plan(cases=PASSING)
    gated.run("unit")
    gated.engine.add_task(gated.pid, "T001", "Change code", stage="implementation")
    claim = gated.engine.claim(gated.pid, "bot")
    gated.engine.finish(claim.execution_id, "bot", exit_code=0, validations=OK)
    assert _gate(gated) == ["quality check unit is out of date: T001 completed work after it ran"]
    gated.run("unit")
    assert _gate(gated) == []


def test_optional_checks_and_unreleased_stages_do_not_gate(qp):
    qp.release("implementation", "unit_testing")
    qp.checks(unit={**UNIT, "required": False}, perf={**UNIT, "stage": "security_performance"})
    assert _gate(qp) == []                                        # unit optional, perf's stage not released


def test_removed_check_stops_gating(gated):
    assert _gate(gated)
    assert gated.checks() == {"added": [], "changed": [], "removed": ["unit"]}
    assert _gate(gated) == []


# -- validators on tasks and test planning ---------------------------------------

@dataclass
class _Cli:
    timeout: float = 60.0


@dataclass
class _Adapter:
    cli: _Cli = None

    def __post_init__(self):
        self.cli = _Cli()


def _work(qp):
    """Run the next task with a command agent that itself writes the JUnit report."""
    agent = {"id": "bot", "kind": "command", "command": tool_command("junit", "reports/unit.xml")}
    claim = qp.engine.claim(qp.pid, "bot")
    return claim, execute_claim(qp.engine, _Adapter(), qp.root, claim, agent=agent, heartbeat_interval=0.05)


def test_check_validates_tasks_in_configured_stages_without_opening_defects(qp):
    qp.release("implementation")
    qp.checks(unit={**UNIT, "validate_tasks_in": ["implementation"]})
    qp.engine.add_task(qp.pid, "T001", "Login", stage="implementation", backoff_seconds=0)
    qp.plan(cases=[["app", "test_login", "failed"]], exit=0)
    claim, result = _work(qp)
    assert result.state == "ready" and "quality:unit failed" in result.problem     # retried, not completed
    [run] = q.runs(qp.engine, qp.pid, execution_id=claim.execution_id)
    assert run["trigger"] == "task" and run["failed"] == 1
    assert q.defects(qp.engine, qp.pid) == []                    # the task is still being worked on

    qp.plan(cases=[["app", "test_login", "passed"]], exit=0)
    claim, result = _work(qp)
    assert result.state == "completed"
    [run] = q.runs(qp.engine, qp.pid, execution_id=claim.execution_id)
    assert run["status"] == "passed"


def test_validator_failure_shows_in_the_gate(qp):
    qp.release("implementation", "unit_testing")
    qp.checks(unit={**UNIT, "validate_tasks_in": ["unit_testing"]})
    qp.engine.add_task(qp.pid, "T009", "Tests", stage="unit_testing", max_attempts=1)
    qp.plan(cases=[["app", "test_x", "failed"]], exit=0)
    _work(qp)
    assert "quality check unit failed while validating T009; run it again" in _gate(qp)


def test_plan_creates_test_writing_tasks_once(qp):
    qp.release("unit_testing")
    qp.checks(unit={**UNIT, "generate": {"skill": "test.unit", "title": "Write unit tests"}},
              lint={"kind": "static_analysis", "stage": "unit_testing", "format": "exit_code",
                    "command": tool_command("none", "x")})
    assert q.plan(qp.engine, qp.pid, "ana") == {"created": ["QA-unit"], "existing": []}
    assert q.plan(qp.engine, qp.pid, "ana") == {"created": [], "existing": ["QA-unit"]}
    task = next(t for t in qp.engine.tasks(qp.pid) if t["external_ref"] == "QA-unit")
    assert (task["stage"], task["skill"], task["title"]) == ("unit_testing", "test.unit", "Write unit tests")


def test_report_summarises_checks_and_unreleased_gates(gated):
    gated.plan(cases=[["app", "test_login", "failed"]], exit=1)
    gated.run("unit")
    rep = q.report(gated.engine, gated.pid)
    [check] = rep["checks"]
    assert check["passing"] is False and check["open_defects"] == {"high": 1}
    assert check["latest"]["failed"] == 1 and "by_severity" in check["latest"]
    assert "unit_testing" not in rep["gates"] and rep["gates"]["integration_testing"]
    assert rep["defects"] == {"open": 1}
