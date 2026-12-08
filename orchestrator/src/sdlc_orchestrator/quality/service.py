"""Run quality checks, record their evidence, keep defects in step, evaluate gates.

Rules:

- A run's numbers come from the report it wrote during this run. A report
  that was not rewritten, is missing or does not parse makes the run an
  ``error``, never a pass.
- A ``junit`` check with fewer than ``min_tests`` executed tests fails, so an
  empty test suite cannot pass a gate.
- Failing tests and scan findings become defects, de-duplicated by a stable
  fingerprint. A defect is resolved only by a later run in which it no longer
  fails; finishing its remediation task does not close it.
- Runs made as task validators (``trigger = "task"``) resolve defects but
  never open them: the task is still being worked on and will be retried.
- A stage's gate covers every required check guarding any stage upstream of
  it, so a failed gate blocks all dependent release stages. Only a recorded
  exception (``release_stage(..., exception_reason=...)``) or a waiver of the
  individual defect, both audited, gets past it.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..domain import STAGE_BY_KEY, OrchestratorError, TaskState, ValidationResult, can_transition
from ..envsafe import safe_environ
from ..engine import Claim, Orchestrator, _canonical, _new_id, _ts
from .config import SEVERITIES, CheckSpec, severity_rank
from .reports import (
    CaseResult, Finding, ReportError, fingerprint_of, parse_coverage, parse_junit, parse_sarif, read_report,
)

LOG_DIR = Path(".specify") / "orchestrator" / "logs"
PRIORITY_FOR = {"critical": "P1", "high": "P1", "medium": "P2", "low": "P3", "info": None}
MAX_REMEDIATIONS_PER_RUN = 20
_TAIL = 4000


@dataclass
class RunOutcome:
    run_id: str
    started_at: str
    finished_at: str
    exit_code: int | None
    problem: str | None = None                       # set: the run is an error
    cases: list[CaseResult] | None = None
    findings: list[Finding] | None = None
    coverage: float | None = None
    report_sha256: str | None = None
    log_path: str | None = None


@dataclass
class _DefectInput:
    fingerprint: str
    source: str
    title: str
    detail: str | None
    location: str | None
    severity: str
    regression: bool = False


@dataclass
class Evaluation:
    status: str                                      # passed | failed | error
    conditions: list[str] = field(default_factory=list)
    counts: dict[str, int | None] = field(default_factory=dict)
    by_severity: dict[str, int] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# registration

def sync_checks(engine: Orchestrator, specs: Mapping[str, CheckSpec], actor: str = "system") -> dict[str, list[str]]:
    summary: dict[str, list[str]] = {"added": [], "changed": [], "removed": []}
    with engine._tx() as at:
        projects = [r["id"] for r in engine._all("SELECT id FROM project")]
        for key, spec in specs.items():
            old = engine._one("SELECT config_json, registered FROM quality_check WHERE key = ?", (key,))
            if old and old["config_json"] == spec.to_json() and old["registered"]:
                continue
            engine.db.execute(
                "INSERT INTO quality_check VALUES (?, ?, ?, ?, ?, 1, ?) ON CONFLICT(key) DO UPDATE SET"
                " kind = excluded.kind, stage = excluded.stage, required = excluded.required,"
                " config_json = excluded.config_json, registered = 1, updated_at = excluded.updated_at",
                (key, spec.kind, spec.stage, int(spec.required), spec.to_json(), at))
            summary["changed" if old else "added"].append(key)
            for pid in projects:
                engine._record(at, pid, actor, "quality.check_registered", f"check:{key}",
                               {"check": key, "kind": spec.kind, "stage": spec.stage, "required": spec.required})
        for row in engine._all("SELECT key FROM quality_check WHERE registered = 1"):
            if row["key"] not in specs:
                engine.db.execute("UPDATE quality_check SET registered = 0, updated_at = ? WHERE key = ?",
                                  (at, row["key"]))
                summary["removed"].append(row["key"])
                for pid in projects:
                    engine._record(at, pid, actor, "quality.check_removed", f"check:{row['key']}",
                                   {"check": row["key"]})
    return summary


def registered_checks(engine: Orchestrator) -> dict[str, CheckSpec]:
    return {r["key"]: CheckSpec.from_json(r["config_json"])
            for r in engine._all("SELECT key, config_json FROM quality_check WHERE registered = 1 ORDER BY key")}


def _check(engine: Orchestrator, key: str) -> CheckSpec:
    spec = registered_checks(engine).get(key)
    if spec is None:
        raise OrchestratorError("check_not_found", f"No registered quality check {key!r}. Run `sdlc quality sync`.")
    return spec


# ---------------------------------------------------------------------------
# running

def execute(engine: Orchestrator, spec: CheckSpec, project_root: Path,
            env: Mapping[str, str] | None = None) -> RunOutcome:
    """Run the check's command and read what it wrote. Touches no state."""
    root = Path(project_root)
    run_id = _new_id("trn")
    before = {rel: fingerprint_of(root, rel) for rel in (spec.report, spec.coverage) if rel}
    log_rel = str(LOG_DIR / f"quality-{run_id}.log")
    (root / LOG_DIR).mkdir(parents=True, exist_ok=True)
    started = _ts(engine.clock())
    exit_code: int | None = None
    problem: str | None = None
    try:
        with open(root / log_rel, "w", encoding="utf-8", errors="replace") as log:
            proc = subprocess.run(list(spec.command), cwd=str(root), stdout=log, stderr=subprocess.STDOUT,
                                  stdin=subprocess.DEVNULL, timeout=spec.timeout,
                                  env=safe_environ(env))
        exit_code = proc.returncode
    except subprocess.TimeoutExpired:
        problem = f"timed out after {spec.timeout:.0f}s"
    except OSError as exc:
        problem = f"could not start: {exc}"
    outcome = RunOutcome(run_id, started, "", exit_code, problem, log_path=log_rel)
    if problem is None and exit_code not in spec.ok_exit_codes and spec.format != "exit_code":
        outcome.problem = f"exit {exit_code} is not one of {list(spec.ok_exit_codes)}"
    if outcome.problem is None:
        try:
            if spec.format != "exit_code":
                data = _fresh(root, spec.report, before)
                outcome.report_sha256 = hashlib.sha256(data).hexdigest()
                if spec.format == "junit":
                    outcome.cases = parse_junit(data)
                else:
                    outcome.findings = parse_sarif(data)
            if spec.coverage:
                outcome.coverage = parse_coverage(_fresh(root, spec.coverage, before))
        except ReportError as exc:
            outcome.problem = str(exc)
    outcome.finished_at = _ts(engine.clock())
    return outcome


def _fresh(root: Path, rel: str, before: Mapping[str, Any]) -> bytes:
    data = read_report(root, rel)
    if before.get(rel) is not None and fingerprint_of(root, rel) == before[rel]:
        raise ReportError(f"{rel} was not rewritten by this run, so it is not evidence of it")
    return data


def evaluate(spec: CheckSpec, outcome: RunOutcome) -> Evaluation:
    counts: dict[str, int | None] = {k: None for k in ("executed", "passed", "failed", "errors", "skipped")}
    by_severity = {s: 0 for s in SEVERITIES}
    if outcome.problem:
        return Evaluation("error", [outcome.problem], counts, by_severity)
    conditions: list[str] = []
    blocking = 0
    if spec.format == "exit_code":
        if outcome.exit_code not in spec.ok_exit_codes:
            conditions.append(f"exit {outcome.exit_code}")
    if outcome.cases is not None:
        c = {o: sum(1 for x in outcome.cases if x.outcome == o) for o in ("passed", "failed", "error", "skipped")}
        counts = {"executed": c["passed"] + c["failed"] + c["error"], "passed": c["passed"],
                  "failed": c["failed"], "errors": c["error"], "skipped": c["skipped"]}
        if counts["executed"] < spec.min_tests:
            conditions.append(f"{counts['executed']} test(s) executed, at least {spec.min_tests} required")
        failing = c["failed"] + c["error"]
        by_severity[spec.failure_severity] += failing
        if failing and severity_rank(spec.failure_severity) >= severity_rank(spec.block_at):
            blocking += failing
    for f in outcome.findings or ():
        by_severity[f.severity] += 1
        if severity_rank(f.severity) >= severity_rank(spec.block_at):
            blocking += 1
    if spec.min_coverage is not None and outcome.coverage is not None and outcome.coverage < spec.min_coverage:
        conditions.append(f"line coverage {outcome.coverage:g}% is below {spec.min_coverage:g}%")
    status = "failed" if conditions or blocking else "passed"
    return Evaluation(status, conditions, counts, by_severity)


def run_check(engine: Orchestrator, project_root: Path, project_id: str, key: str, *, actor: str,
              trigger: str = "manual", claim: Claim | None = None) -> dict[str, Any]:
    spec = _check(engine, key)
    env = ({"SDLC_TASK_REF": claim.external_ref, "SDLC_TASK_ID": claim.task_id,
            "SDLC_EXECUTION_ID": claim.execution_id} if claim else {})
    outcome = execute(engine, spec, project_root, env)
    return record(engine, project_id, spec, outcome, trigger=trigger, actor=actor,
                  execution_id=claim.execution_id if claim else None)


def run_checks(engine: Orchestrator, project_root: Path, project_id: str, *, actor: str,
               keys: Sequence[str] = (), stage: str | None = None) -> list[dict[str, Any]]:
    checks = registered_checks(engine)
    if stage is not None and stage not in STAGE_BY_KEY:
        raise OrchestratorError("unknown_stage", f"Unknown stage {stage!r}.")
    for key in keys:
        _check(engine, key)
    chosen = [k for k, s in checks.items() if (not keys or k in keys) and (stage is None or s.stage == stage)]
    return [run_check(engine, project_root, project_id, k, actor=actor) for k in chosen]


# ---------------------------------------------------------------------------
# recording

def record(engine: Orchestrator, project_id: str, spec: CheckSpec, outcome: RunOutcome, *,
           trigger: str, actor: str, execution_id: str | None = None) -> dict[str, Any]:
    ev = evaluate(spec, outcome)
    engine._require_actor(actor)
    with engine._tx() as at:
        engine._project(project_id)
        history = {r["case_key"]: r["outcome"] for r in engine._all(
            "SELECT c.case_key, c.outcome FROM test_case c JOIN test_run r ON r.id = c.run_id"
            " WHERE r.project_id = ? AND c.check_key = ? ORDER BY r.started_at, r.rowid",
            (project_id, spec.key))}
        cases = outcome.cases or []
        generated = sum(1 for c in cases if c.key not in history) if outcome.cases is not None else None
        regressions = [c.key for c in cases if c.outcome in ("failed", "error") and history.get(c.key) == "passed"]
        engine.db.execute(
            "INSERT INTO test_run(id, project_id, check_key, kind, stage, trigger, execution_id, actor,"
            " started_at, finished_at, exit_code, status, problem, generated, executed, passed, failed,"
            " errors, skipped, coverage, findings_json, report_sha256, log_path)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (outcome.run_id, project_id, spec.key, spec.kind, spec.stage, trigger, execution_id, actor,
             outcome.started_at, outcome.finished_at, outcome.exit_code, ev.status,
             "; ".join(ev.conditions) or None, generated, ev.counts["executed"], ev.counts["passed"],
             ev.counts["failed"], ev.counts["errors"], ev.counts["skipped"], outcome.coverage,
             _canonical({"by_severity": ev.by_severity, "conditions": ev.conditions,
                         "regressions": regressions[:50]}),
             outcome.report_sha256, outcome.log_path))
        engine.db.executemany(
            "INSERT INTO test_case(run_id, check_key, case_key, outcome, duration, message) VALUES (?, ?, ?, ?, ?, ?)",
            [(outcome.run_id, spec.key, c.key, c.outcome, c.duration, c.message) for c in cases])
        defects: dict[str, Any] = {"opened": [], "reopened": [], "resolved": [], "remediation": []}
        if ev.status != "error":
            current = _defect_inputs(spec, outcome, set(regressions))
            if trigger != "task":
                _open_defects(engine, at, project_id, spec, outcome.run_id, current, actor, defects)
            _resolve_defects(engine, at, project_id, spec, outcome.run_id, set(current), actor, defects)
        summary = {
            "run_id": outcome.run_id, "check": spec.key, "kind": spec.kind, "stage": spec.stage,
            "trigger": trigger, "status": ev.status, "problem": "; ".join(ev.conditions) or None,
            "exit_code": outcome.exit_code, "generated": generated, **ev.counts, "coverage": outcome.coverage,
            "by_severity": {k: v for k, v in ev.by_severity.items() if v}, "regressions": len(regressions),
            "execution_id": execution_id, "defects": {k: v for k, v in defects.items() if v},
        }
        engine._record(at, project_id, actor, "quality.run_recorded", f"check:{spec.key}",
                       {k: v for k, v in summary.items() if k != "defects"}
                       | {"defects_opened": len(defects["opened"]) + len(defects["reopened"]),
                          "defects_resolved": len(defects["resolved"])})
        if defects["remediation"] or defects["resolved"]:
            engine._recompute(at, project_id)
    return summary


def _defect_inputs(spec: CheckSpec, outcome: RunOutcome, regressions: set[str]) -> dict[str, _DefectInput]:
    out: dict[str, _DefectInput] = {}
    for c in outcome.cases or ():
        if c.outcome in ("failed", "error"):
            fp = f"{spec.key}:test:{c.key}"
            out[fp] = _DefectInput(fp, "test", f"Failing test {c.key}"[:300], c.message, c.key,
                                   spec.failure_severity, c.key in regressions)
    for f in outcome.findings or ():
        if f.severity == "info":
            continue
        fp = f"{spec.key}:finding:{f.fingerprint}"
        out[fp] = _DefectInput(fp, "finding", f"{f.rule}: {f.title}"[:300], f.detail, f.location, f.severity)
    return out


def _open_defects(engine: Orchestrator, at: str, project_id: str, spec: CheckSpec, run_id: str,
                  current: Mapping[str, _DefectInput], actor: str, out: dict[str, list]) -> None:
    for fp, d in current.items():
        row = engine._one("SELECT * FROM defect WHERE project_id = ? AND fingerprint = ?", (project_id, fp))
        if row is None:
            cur = engine.db.execute(
                "INSERT INTO defect(project_id, check_key, fingerprint, source, title, detail, location, severity,"
                " priority, regression, status, first_run_id, last_run_id, occurrences, opened_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, 1, ?)",
                (project_id, spec.key, fp, d.source, d.title, d.detail, d.location, d.severity,
                 PRIORITY_FOR[d.severity], int(d.regression), run_id, run_id, at))
            defect_id, event = cur.lastrowid, "defect.opened"
            out["opened"].append(defect_id)
        else:
            defect_id = row["id"]
            reopen = row["status"] == "resolved"
            engine.db.execute(
                "UPDATE defect SET last_run_id = ?, occurrences = occurrences + 1, detail = ?, severity = ?,"
                " priority = ?, regression = MAX(regression, ?), status = ?, resolved_at = NULL,"
                " version = version + 1 WHERE id = ?",
                (run_id, d.detail, d.severity, PRIORITY_FOR[d.severity], int(d.regression),
                 "open" if reopen else row["status"], defect_id))
            if not reopen:
                continue
            event = "defect.reopened"
            out["reopened"].append(defect_id)
        engine._record(at, project_id, actor, event, f"defect:{defect_id}",
                       {"defect": defect_id, "check": spec.key, "title": d.title, "severity": d.severity,
                        "regression": d.regression, "run_id": run_id})
        if spec.remediate_at and severity_rank(d.severity) >= severity_rank(spec.remediate_at):
            if len(out["remediation"]) < MAX_REMEDIATIONS_PER_RUN:
                ref = _remediation_task(engine, at, project_id, spec, defect_id, d, actor)
                if ref:
                    out["remediation"].append(ref)


def _remediation_task(engine: Orchestrator, at: str, project_id: str, spec: CheckSpec, defect_id: int,
                      d: _DefectInput, actor: str) -> str | None:
    row = engine._one("SELECT task_id FROM defect WHERE id = ?", (defect_id,))
    if row["task_id"]:
        task = engine._task_by_id(row["task_id"])
        if task["state"] not in (TaskState.COMPLETED.value, TaskState.SKIPPED.value, TaskState.CANCELLED.value):
            return None                                   # still being worked on
    ref, n = f"FIX-{defect_id}", 1
    while engine._one("SELECT 1 AS x FROM task WHERE project_id = ? AND external_ref = ?", (project_id, ref)):
        n += 1
        ref = f"FIX-{defect_id}-{n}"
    task_id = engine._insert_task(
        at, project_id, ref, f"Fix {d.severity} defect: {d.title}"[:200], stage=spec.remediation_stage,
        priority=PRIORITY_FOR[d.severity], skill=spec.remediation_skill, requires_approval=None,
        max_attempts=3, backoff_seconds=30.0, feature=None, story=None, hint=False, actor=actor)
    engine.db.execute("UPDATE defect SET task_id = ? WHERE id = ?", (task_id, defect_id))
    return ref


def _resolve_defects(engine: Orchestrator, at: str, project_id: str, spec: CheckSpec, run_id: str,
                     still_failing: set[str], actor: str, out: dict[str, list]) -> None:
    for row in engine._all("SELECT * FROM defect WHERE project_id = ? AND check_key = ?"
                           " AND status IN ('open', 'waived')", (project_id, spec.key)):
        if row["fingerprint"] in still_failing:
            continue
        engine.db.execute("UPDATE defect SET status = 'resolved', resolved_at = ?, last_run_id = ?,"
                          " version = version + 1 WHERE id = ?", (at, run_id, row["id"]))
        out["resolved"].append(row["id"])
        engine._record(at, project_id, actor, "defect.resolved", f"defect:{row['id']}",
                       {"defect": row["id"], "check": spec.key, "title": row["title"], "run_id": run_id})
        _stand_down(engine, at, row["task_id"], actor, f"defect {row['id']} resolved by quality run {run_id}")


_UNSTARTED = (TaskState.NOT_STARTED.value, TaskState.PENDING.value, TaskState.READY.value, TaskState.BLOCKED.value)


def _stand_down(engine: Orchestrator, at: str, task_id: str | None, actor: str, reason: str) -> None:
    """Skip a remediation task nobody has started; one in progress is left to finish."""
    if not task_id:
        return
    task = engine._task_by_id(task_id)
    if task["state"] in _UNSTARTED and can_transition(TaskState(task["state"]), TaskState.SKIPPED):
        engine._transition(at, task, TaskState.SKIPPED, actor, reason=reason)


# ---------------------------------------------------------------------------
# defects

def waive(engine: Orchestrator, project_id: str, defect_id: int, actor: str, reason: str) -> dict[str, Any]:
    """Accept an open defect's risk. It stops blocking gates but stays tracked, and its
    remediation task is skipped if nobody has started it. A later failure keeps it waived."""
    engine._require_actor(actor)
    if not reason or not reason.strip():
        raise OrchestratorError("reason_required", "Waiving a defect needs a reason.")
    with engine._tx() as at:
        row = engine._one("SELECT * FROM defect WHERE id = ? AND project_id = ?", (defect_id, project_id))
        if row is None:
            raise OrchestratorError("defect_not_found", f"No defect {defect_id}.")
        if row["status"] != "open":
            raise OrchestratorError("defect_not_open", f"Defect {defect_id} is {row['status']}, not open.")
        engine.db.execute("UPDATE defect SET status = 'waived', waived_by = ?, waiver_reason = ?,"
                          " version = version + 1 WHERE id = ?", (actor, reason.strip(), defect_id))
        engine._record(at, project_id, actor, "defect.waived", f"defect:{defect_id}",
                       {"defect": defect_id, "check": row["check_key"], "title": row["title"],
                        "severity": row["severity"], "reason": reason.strip()})
        _stand_down(engine, at, row["task_id"], actor, f"defect {defect_id} waived: {reason.strip()}")
        engine._recompute(at, project_id)
    return {"defect": defect_id, "status": "waived"}


def defects(engine: Orchestrator, project_id: str, *, status: str | None = None, severity: str | None = None,
            check: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
    where, args = ["d.project_id = ?"], [project_id]
    if status:
        where.append("d.status = ?")
        args.append(status)
    if severity:
        if severity not in SEVERITIES:
            raise OrchestratorError("invalid_severity", f"Severity must be one of {SEVERITIES}.")
        where.append("d.severity = ?")
        args.append(severity)
    if check:
        where.append("d.check_key = ?")
        args.append(check)
    rows = engine._all(
        "SELECT d.id, d.check_key AS check_key, d.source, d.title, d.detail, d.location, d.severity, d.priority,"
        " d.regression, d.status, d.occurrences, d.first_run_id, d.last_run_id, d.opened_at, d.resolved_at,"
        " d.waived_by, d.waiver_reason, t.external_ref AS task_ref, t.state AS task_state"
        " FROM defect d LEFT JOIN task t ON t.id = d.task_id WHERE " + " AND ".join(where) +
        " ORDER BY CASE d.status WHEN 'open' THEN 0 WHEN 'waived' THEN 1 ELSE 2 END,"
        " CASE d.severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END,"
        " d.id LIMIT ?", (*args, max(1, min(limit, 5000))))
    for r in rows:
        r["regression"] = bool(r["regression"])
    return rows


# ---------------------------------------------------------------------------
# gates

def _upstream(stage: str) -> set[str]:
    seen: set[str] = set()
    todo = list(STAGE_BY_KEY[stage].prerequisites)
    while todo:
        s = todo.pop()
        if s not in seen:
            seen.add(s)
            todo.extend(STAGE_BY_KEY[s].prerequisites)
    return seen


def latest_run(engine: Orchestrator, project_id: str, key: str) -> dict[str, Any] | None:
    return engine._one("SELECT * FROM test_run WHERE project_id = ? AND check_key = ?"
                       " ORDER BY started_at DESC, rowid DESC LIMIT 1", (project_id, key))


def check_unmet(engine: Orchestrator, project_id: str, spec: CheckSpec) -> list[str]:
    """Why this check does not currently pass. Empty means it passes."""
    run = latest_run(engine, project_id, spec.key)
    name = f"quality check {spec.key}"
    if run is None:
        return [f"{name} has not run"]
    if run["status"] == "error":
        return [f"{name} could not run: {run['problem']}"]
    unmet = [f"{name} failed: {c}" for c in json.loads(run["findings_json"])["conditions"]]
    if run["status"] == "failed" and run["trigger"] == "task" and not unmet:
        ref = engine._one("SELECT t.external_ref FROM execution e JOIN task t ON t.id = e.task_id"
                          " WHERE e.id = ?", (run["execution_id"],))
        unmet.append(f"{name} failed while validating {ref['external_ref'] if ref else 'a task'}; run it again")
    blocking = [s for s in SEVERITIES if severity_rank(s) >= severity_rank(spec.block_at)]
    open_count = engine._one(
        f"SELECT COUNT(*) AS n FROM defect WHERE project_id = ? AND check_key = ? AND status = 'open'"
        f" AND severity IN ({','.join('?' * len(blocking))})", (project_id, spec.key, *blocking))["n"]
    if open_count:
        unmet.append(f"{name} has {open_count} open defect(s) at {spec.block_at} or above")
    earlier = [s for s, d in STAGE_BY_KEY.items() if d.ordinal <= STAGE_BY_KEY[spec.stage].ordinal]
    newer = engine._one(
        "SELECT t.external_ref FROM execution e JOIN task t ON t.id = e.task_id WHERE t.project_id = ?"
        " AND e.status = 'succeeded' AND e.started_at > ? AND e.id IS NOT ?"
        f" AND t.stage IN ({','.join('?' * len(earlier))}) ORDER BY e.started_at DESC LIMIT 1",
        (project_id, run["started_at"], run["execution_id"], *earlier))
    if newer:
        unmet.append(f"{name} is out of date: {newer['external_ref']} completed work after it ran")
    return unmet


def gate_unmet(engine: Orchestrator, project_id: str, stage: str) -> list[str]:
    """Quality reasons ``stage`` may not be released: required checks guarding any released upstream stage."""
    upstream = {s for s in _upstream(stage) if engine._released(project_id, s)}
    unmet: list[str] = []
    for spec in registered_checks(engine).values():
        if spec.required and spec.stage in upstream:
            unmet.extend(check_unmet(engine, project_id, spec))
    return unmet


# ---------------------------------------------------------------------------
# tasks: validators and test planning

class QualityValidator:
    """A check run after a task's agent exits cleanly; recorded as a test run linked to the execution."""

    def __init__(self, engine: Orchestrator, project_id: str, key: str, actor: str) -> None:
        self.engine, self.project_id, self.key, self.actor = engine, project_id, key, actor
        self.name = f"quality:{key}"

    def run(self, project_root: Path, claim: Claim) -> ValidationResult:
        summary = run_check(self.engine, project_root, self.project_id, self.key, actor=self.actor,
                            trigger="task", claim=claim)
        counts = (f"{summary['passed']}/{summary['executed']} passed" if summary["executed"] is not None
                  else f"exit {summary['exit_code']}")
        details = f"{summary['status']}: {counts}" + (f"; {summary['problem']}" if summary["problem"] else "")
        return ValidationResult(self.name, summary["status"] == "passed", details)


def task_validators(engine: Orchestrator, project_id: str, stage: str, actor: str) -> list[QualityValidator]:
    return [QualityValidator(engine, project_id, key, actor)
            for key, spec in registered_checks(engine).items() if stage in spec.validate_tasks_in]


def plan(engine: Orchestrator, project_id: str, actor: str) -> dict[str, list[str]]:
    """Create a test-writing task for each check with ``generate``; the check validates it."""
    created, existing = [], []
    for key, spec in registered_checks(engine).items():
        if not spec.generate_title:
            continue
        ref = f"QA-{key}"
        if engine._one("SELECT 1 AS x FROM task WHERE project_id = ? AND external_ref = ?", (project_id, ref)):
            existing.append(ref)
            continue
        engine.add_task(project_id, ref, spec.generate_title, stage=spec.stage, skill=spec.generate_skill,
                        actor=actor)
        created.append(ref)
    return {"created": created, "existing": existing}


# ---------------------------------------------------------------------------
# read models

def runs(engine: Orchestrator, project_id: str, *, check: str | None = None, execution_id: str | None = None,
         run_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    where, args = ["project_id = ?"], [project_id]
    if run_id:
        where.append("id = ?")
        args.append(run_id)
    if check:
        where.append("check_key = ?")
        args.append(check)
    if execution_id:
        where.append("execution_id = ?")
        args.append(execution_id)
    rows = engine._all("SELECT * FROM test_run WHERE " + " AND ".join(where) +
                       " ORDER BY started_at DESC, rowid DESC LIMIT ?", (*args, max(1, min(limit, 1000))))
    for r in rows:
        extra = json.loads(r.pop("findings_json"))
        r["by_severity"] = {k: v for k, v in extra["by_severity"].items() if v}
        r["regressions"] = extra["regressions"]
    return rows


def failing_cases(engine: Orchestrator, run_id: str, limit: int = 200) -> list[dict[str, Any]]:
    return engine._all("SELECT case_key, outcome, message FROM test_case WHERE run_id = ?"
                       " AND outcome IN ('failed', 'error') ORDER BY case_key LIMIT ?", (run_id, limit))


def report(engine: Orchestrator, project_id: str) -> dict[str, Any]:
    checks = []
    for key, spec in registered_checks(engine).items():
        latest = runs(engine, project_id, check=key, limit=1)
        open_rows = engine._all("SELECT severity, COUNT(*) AS n FROM defect WHERE project_id = ? AND check_key = ?"
                                " AND status = 'open' GROUP BY severity", (project_id, key))
        unmet = check_unmet(engine, project_id, spec)
        checks.append({"key": key, "kind": spec.kind, "stage": spec.stage, "required": spec.required,
                       "format": spec.format, "block_at": spec.block_at, "min_tests": spec.min_tests,
                       "min_coverage": spec.min_coverage, "validates_tasks_in": list(spec.validate_tasks_in),
                       "latest": latest[0] if latest else None,
                       "open_defects": {r["severity"]: r["n"] for r in open_rows},
                       "passing": not unmet, "unmet": unmet})
    gates = {s: gate_unmet(engine, project_id, s) for s in STAGE_BY_KEY}
    totals = engine._all("SELECT status, COUNT(*) AS n FROM defect WHERE project_id = ? GROUP BY status",
                         (project_id,))
    return {"checks": checks, "gates": {s: u for s, u in gates.items() if not engine._released(project_id, s)},
            "defects": {r["status"]: r["n"] for r in totals}}
