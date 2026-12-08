"""Public application API: read models and commands, independent of HTTP.

The dashboard and any other client see only these shapes (served under
``/api/v1``), never the engine's tables, so the engine can change without
breaking clients. Every number is derived from engine state; nothing here is
stored or hand-maintained.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any, Callable, Mapping

from .assignment import agent_report, eligible_agents, skill_report
from .domain import (
    PRIORITIES, STAGE_BY_KEY, STAGES, Decision, OrchestratorError, ProjectState, TaskState,
)
from .engine import Orchestrator, _natural
from .delivery import service as delivery
from .quality import service as quality
from .registry import STAGE_ENVIRONMENT

API_VERSION = 1

#: Kanban columns, per the brief: Backlog, Ready, In progress, Review, Blocked, Completed.
COLUMN = {
    "not_started": "backlog", "pending": "backlog", "ready": "ready", "in_progress": "in_progress",
    "awaiting_approval": "review", "failed": "blocked", "blocked": "blocked",
    "completed": "completed", "skipped": "completed", "cancelled": None,
}
COLUMNS = ("backlog", "ready", "in_progress", "review", "blocked", "completed")

#: Which generated documents count as each stage's deliverables.
STAGE_ARTIFACT_KINDS = {
    "requirements": ("spec", "checklist"), "specification": ("spec", "checklist", "research"),
    "architecture": ("plan", "data_model", "contract", "research"), "planning": ("tasks", "quickstart"),
}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


def _task_view(t: Mapping[str, Any], agents: Mapping[str, str]) -> dict[str, Any]:
    return {
        "ref": t["external_ref"], "id": t["id"], "title": t["title"], "stage": t["stage"],
        "state": t["state"], "column": COLUMN[t["state"]], "priority": t["priority"],
        "skill": t["skill"], "environment": STAGE_ENVIRONMENT[t["stage"]], "feature": t["feature"],
        "depends_on": t["depends_on"], "attempt": t["attempt"], "max_attempts": t["max_attempts"],
        "reason": t["reason"], "requires_approval": bool(t["requires_approval"]),
        "claimed_done_hint": bool(t["claimed_done_hint"]), "agent": agents.get(t["id"]),
        "updated_at": t["updated_at"],
    }


class Api:
    def __init__(self, engine: Orchestrator, project_root: Path) -> None:
        self.engine = engine
        self.root = Path(project_root)
        self.pid = engine.project_for_root(self.root)

    # -- helpers -----------------------------------------------------------

    def _latest_agents(self) -> dict[str, str]:
        """task id -> agent of its most recent execution."""
        rows = self.engine._all(
            "SELECT e.task_id, e.executor FROM execution e JOIN task t ON t.id = e.task_id"
            " WHERE t.project_id = ? ORDER BY e.started_at", (self.pid,))
        return {r["task_id"]: r["executor"] for r in rows}

    def _tasks(self) -> list[dict[str, Any]]:
        agents = self._latest_agents()
        return [_task_view(t, agents) for t in self.engine.tasks(self.pid)]

    def _task(self, ref: str) -> dict[str, Any]:
        try:
            return self.engine._task(self.pid, ref)
        except OrchestratorError as exc:
            raise ApiError(404, exc.code, str(exc)) from exc

    # -- read models -------------------------------------------------------

    def overview(self) -> dict[str, Any]:
        progress = self.engine.progress(self.pid)
        tasks = self._tasks()
        counts = progress["overall"]["counts"]
        # Agents with a running execution, registered or not: evidence, not registry state.
        active = self.engine._one(
            "SELECT COUNT(DISTINCT e.executor) AS n FROM execution e JOIN task t ON t.id = e.task_id"
            " WHERE t.project_id = ? AND e.status = 'running'", (self.pid,))["n"]
        next_stages = []
        for s in STAGES:
            if not self.engine._released(self.pid, s.key):
                next_stages.append({"stage": s.key, "name": s.name,
                                    "gate_unmet": self.engine.stage_gate(self.pid, s.key)})
            if len(next_stages) == 3:
                break
        return {
            "api_version": API_VERSION,
            "project": {k: progress["project"][k] for k in ("id", "name", "state", "provider")},
            "percent": progress["overall"]["percent"],
            "current_stage": progress["current_stage"],
            "kpis": {
                "total": progress["overall"]["total"],
                "completed": counts["completed"] + counts["skipped"],
                "running": counts["in_progress"],
                "waiting": counts["not_started"] + counts["pending"] + counts["ready"],
                "awaiting_approval": counts["awaiting_approval"],
                "failed": counts["failed"], "blocked": counts["blocked"],
                "cancelled": counts["cancelled"],
                "active_agents": active,
                "open_defects": self.engine._one("SELECT COUNT(*) AS n FROM defect WHERE project_id = ?"
                                                 " AND status = 'open'", (self.pid,))["n"],
                "failing_checks": sum(1 for c in quality.report(self.engine, self.pid)["checks"]
                                      if c["required"] and not c["passing"]),
            },
            "approvals": [t for t in tasks if t["state"] == "awaiting_approval"],
            "intervention": [t for t in tasks if t["state"] in ("failed", "blocked")],
            "next_stages": next_stages,
            "activity": self.events(limit=8, newest_first=True)["events"],
            # Stream from here (Last-Event-ID) so nothing between snapshot and stream is missed.
            "event_seq": self.engine.last_event_seq(self.pid),
        }

    def stages(self) -> list[dict[str, Any]]:
        progress = self.engine.progress(self.pid)
        tasks = self._tasks()
        out = []
        for s, p in zip(STAGES, progress["stages"]):
            mine = [t for t in tasks if t["stage"] == s.key]
            out.append({
                "stage": s.key, "name": s.name, "ordinal": s.ordinal, "released": p["released"],
                "percent": p["percent"], "total": p["total"], "counts": p["counts"],
                "prerequisites": list(s.prerequisites), "environment": STAGE_ENVIRONMENT[s.key],
                "agents": sorted({t["agent"] for t in mine if t["agent"]}),
                "skills": sorted({t["skill"] for t in mine if t["skill"]}),
                "current": progress["current_stage"] == s.key,
            })
        return out

    def stage(self, key: str) -> dict[str, Any]:
        if key not in STAGE_BY_KEY:
            raise ApiError(404, "unknown_stage", f"No stage {key!r}.")
        summary = next(s for s in self.stages() if s["stage"] == key)
        kinds = STAGE_ARTIFACT_KINDS.get(key, ())
        deliverables = self.engine._all(
            "SELECT path, kind, sha256, seen_at FROM artifact_version v WHERE removed_at IS NULL"
            " AND id = (SELECT MAX(id) FROM artifact_version WHERE path = v.path)"
            f" AND kind IN ({','.join('?' * len(kinds))}) ORDER BY path", kinds) if kinds else []
        checks = [c for c in quality.report(self.engine, self.pid)["checks"] if c["stage"] == key]
        return {**summary, "tasks": [t for t in self._tasks() if t["stage"] == key], "quality": checks,
                "gate_unmet": [] if summary["released"] else self.engine.stage_gate(self.pid, key),
                "deliverables": deliverables}

    def tasks(self, filters: Mapping[str, str]) -> dict[str, Any]:
        allowed = {"stage", "state", "priority", "agent", "skill", "environment", "column"}
        unknown = set(filters) - allowed
        if unknown:
            raise ApiError(400, "unknown_filter", f"Unknown filter(s): {', '.join(sorted(unknown))}")
        rows = [t for t in self._tasks()
                if all(str(t.get(k)) == v for k, v in filters.items() if v)]
        columns = {c: [t for t in rows if t["column"] == c] for c in COLUMNS}
        return {"tasks": rows, "columns": columns, "column_order": list(COLUMNS)}

    def task(self, ref: str) -> dict[str, Any]:
        row = self._task(ref)
        all_tasks = {t["ref"]: t for t in self._tasks()}
        view = all_tasks[row["external_ref"]]
        executions = self.engine._all(
            "SELECT id, attempt, executor, status, run_id, exit_code, error, log_path, skill_version,"
            " started_at, finished_at, lease_until FROM execution WHERE task_id = ? ORDER BY started_at",
            (row["id"],))
        for e in executions:
            e["validations"] = self.engine._all(
                "SELECT name, passed, details FROM validation WHERE execution_id = ? ORDER BY id", (e["id"],))
            for v in e["validations"]:
                v["passed"] = bool(v["passed"])
            e["test_runs"] = quality.runs(self.engine, self.pid, execution_id=e["id"])
        approvals = self.engine._all(
            "SELECT requested_at, decision, decided_by, comment, decided_at FROM approval"
            " WHERE task_id = ? ORDER BY id", (row["id"],))
        # Every event about a task is on the task or one of its executions: most recent 200, oldest first.
        history = self.engine.subject_events(
            self.pid, [f"task:{row['id']}", *(f"execution:{x['id']}" for x in executions)], limit=200)
        return {
            **view,
            "dependents": sorted((t["ref"] for t in all_tasks.values() if view["ref"] in t["depends_on"]),
                                 key=_natural),
            "eligible_agents": [a["id"] for a in eligible_agents(self.engine, row, include_human=True)],
            "executions": executions, "approvals": approvals,
            "log_tail": self.log_tail(executions[-1]["log_path"]) if executions else None,
            "history": history,
            "defects": [d for d in quality.defects(self.engine, self.pid) if d["task_ref"] == view["ref"]],
        }

    def log_tail(self, rel: str | None, limit: int = 8000) -> str | None:
        return read_log_tail(self.root, rel, limit)

    def agents(self) -> list[dict[str, Any]]:
        return agent_report(self.engine, self.pid)

    def skills(self) -> list[dict[str, Any]]:
        return skill_report(self.engine, self.pid)

    def quality(self) -> dict[str, Any]:
        return quality.report(self.engine, self.pid)

    def quality_runs(self, filters: Mapping[str, str]) -> list[dict[str, Any]]:
        unknown = set(filters) - {"check", "limit"}
        if unknown:
            raise ApiError(400, "unknown_filter", f"Unknown filter(s): {', '.join(sorted(unknown))}")
        try:
            limit = int(filters.get("limit") or 50)
        except ValueError:
            raise ApiError(400, "invalid_query", "limit must be an integer.") from None
        return quality.runs(self.engine, self.pid, check=filters.get("check") or None, limit=limit)

    def quality_run(self, run_id: str) -> dict[str, Any]:
        found = quality.runs(self.engine, self.pid, run_id=run_id, limit=1)
        if not found:
            raise ApiError(404, "run_not_found", f"No test run {run_id!r}.")
        run = found[0]
        return {**run, "failing_cases": quality.failing_cases(self.engine, run_id),
                "log_tail": self.log_tail(run["log_path"])}

    def defects(self, filters: Mapping[str, str]) -> list[dict[str, Any]]:
        unknown = set(filters) - {"status", "severity", "check"}
        if unknown:
            raise ApiError(400, "unknown_filter", f"Unknown filter(s): {', '.join(sorted(unknown))}")
        try:
            return quality.defects(self.engine, self.pid, **{k: v or None for k, v in filters.items()})
        except OrchestratorError as exc:
            raise ApiError(400, exc.code, str(exc)) from exc

    def environments(self) -> list[dict[str, Any]]:
        return delivery.report(self.engine, self.root, self.pid)

    def deployments(self, filters: Mapping[str, str]) -> list[dict[str, Any]]:
        unknown = set(filters) - {"environment", "limit"}
        if unknown:
            raise ApiError(400, "unknown_filter", f"Unknown filter(s): {', '.join(sorted(unknown))}")
        try:
            limit = int(filters.get("limit") or 50)
        except ValueError:
            raise ApiError(400, "invalid_query", "limit must be an integer.") from None
        return delivery.deployments(self.engine, self.pid, environment=filters.get("environment") or None,
                                    limit=limit)

    def deployment(self, deployment_id: str) -> dict[str, Any]:
        found = delivery.deployments(self.engine, self.pid, deployment_id=deployment_id, limit=1)
        if not found:
            raise ApiError(404, "deployment_not_found", f"No deployment {deployment_id!r}.")
        dep = found[0]
        build = next(iter(delivery.builds(self.engine, self.pid, 1, build_id=dep["build_id"])), None)
        history = self.engine.subject_events(self.pid, [f"deployment:{deployment_id}"], limit=100)
        return {**dep, "build": build, "log_tail": self.log_tail(dep["log_path"]), "history": history}

    def builds(self) -> list[dict[str, Any]]:
        return delivery.builds(self.engine, self.pid)

    def intakes(self) -> list[dict[str, Any]]:
        from . import intake
        return intake.intakes(self.engine, self.pid)

    def impacts(self, filters: Mapping[str, str]) -> list[dict[str, Any]]:
        from . import intake
        unknown = set(filters) - {"feature"}
        if unknown:
            raise ApiError(400, "invalid_query", f"Unknown filter(s): {sorted(unknown)}.")
        return intake.impacts(self.engine, self.pid, filters.get("feature"))

    def events(self, *, after: int = 0, limit: int = 100, type_: str | None = None,
               query: str | None = None, newest_first: bool = False) -> dict[str, Any]:
        """Filtered events. Ascending from ``after`` (for streams and paging), or newest first.

        ``last_seq`` is the last event scanned in ascending mode, so a client can
        continue from it even when filters skipped the rest.
        """
        q = (query or "").lower()

        def match(e: Mapping[str, Any]) -> bool:
            if type_ and e["type"] != type_:
                return False
            return not q or q in json.dumps(e["data"]).lower() or q in e["subject"].lower() \
                or q in str(e["actor"]).lower()

        out, last_seq = self._scan(match, limit=limit, after=after, newest_first=newest_first)
        return {"events": out, "last_seq": None if newest_first else last_seq}

    def _scan(self, match: Callable[[Mapping[str, Any]], bool], *, limit: int, after: int = 0,
              newest_first: bool = False, cap: int = 20_000) -> tuple[list[dict[str, Any]], int | None]:
        """Walk the outbox in batches, keeping up to ``limit`` matches; scans at most ``cap`` events."""
        limit = max(1, min(limit, 1000))
        out: list[dict[str, Any]] = []
        cursor: int | None = None if newest_first else after
        scanned, last_seq = 0, None
        while len(out) < limit and scanned < cap:
            batch = (self.engine.events(self.pid, before=cursor, limit=500, descending=True) if newest_first
                     else self.engine.events(self.pid, after=cursor or 0, limit=500))
            if not batch:
                break
            for event in batch:
                scanned += 1
                last_seq = event["seq"]
                if match(event):
                    out.append(event)
                    if len(out) == limit:
                        break
            cursor = last_seq
        return out, last_seq

    # -- commands ----------------------------------------------------------

    def command(self, name: str, actor: str, ref: str | None, body: Mapping[str, Any]) -> dict[str, Any]:
        def text(key: str, required: bool = False) -> str:
            value = body.get(key, "")
            if not isinstance(value, str):
                raise ApiError(400, "invalid_body", f"'{key}' must be a string.")
            if required and not value.strip():
                raise ApiError(400, "invalid_body", f"'{key}' is required.")
            return value

        e, pid = self.engine, self.pid
        handlers: dict[str, Callable[[], Any]] = {
            "decision": lambda: {"state": e.decide(pid, ref, _decision(text("decision", True)), actor,
                                                   text("comment")).value},
            "skip": lambda: e.skip(pid, ref, actor, text("reason", True)),
            "retry": lambda: e.retry(pid, ref, actor, instructions=text("instructions")),
            "cancel": lambda: e.cancel(pid, ref, actor, text("reason", True)),
            "approval-flag": lambda: e.set_requires_approval(pid, ref, _bool(body.get("required")), actor),
            "release": lambda: {"exception_for": e.release_stage(pid, ref, actor,
                                                                 exception_reason=text("exception_reason") or None)},
            "project": lambda: e.set_project_state(pid, _project_target(text("action", True)), actor),
            "waive": lambda: quality.waive(e, pid, _defect_id(ref), actor, text("reason", True)),
            "deploy-request": lambda: delivery.request(e, self.root, pid, text("environment", True),
                                                       text("version", True), actor=actor,
                                                       confirm=text("confirm") or None, reason=text("reason") or None),
            "deploy-decision": lambda: delivery.decide(e, pid, ref, actor, approve=_approve(text("decision", True)),
                                                       comment=text("comment")),
            "deploy-cancel": lambda: delivery.cancel(e, pid, ref, actor, text("reason", True)),
        }
        if name not in handlers:
            raise ApiError(404, "unknown_command", f"No command {name!r}.")
        if name == "release" and ref not in STAGE_BY_KEY:
            raise ApiError(404, "unknown_stage", f"No stage {ref!r}.")
        if ref is not None and name in ("decision", "skip", "retry", "cancel", "approval-flag"):
            self._task(ref)
        try:
            result = handlers[name]()
        except OrchestratorError as exc:
            status = 404 if exc.code.endswith("not_found") else 409
            raise ApiError(status, exc.code, str(exc)) from exc
        return result if isinstance(result, dict) else {"ok": True}


# Logs are only ever read from these folders, and never through a symlink: an
# agent that swaps its run log for a link to the secrets folder gets nothing.
LOG_ROOTS = (Path(".specify") / "orchestrator" / "logs", Path(".specify") / "workflows" / "runs")


def read_log_tail(root: Path, rel: str | None, limit: int = 8000) -> str | None:
    if not rel:
        return None
    root = Path(root).resolve()
    candidate = root / rel
    if not any(candidate.resolve().is_relative_to(root / base) for base in LOG_ROOTS):
        return None
    try:                                               # and the file itself must not be a link
        fd = os.open(candidate, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        fh.seek(max(0, os.fstat(fd).st_size - limit))
        return fh.read().decode("utf-8", errors="replace")


def _decision(value: str) -> Decision:
    try:
        return Decision(value)
    except ValueError as exc:
        raise ApiError(400, "invalid_body", f"decision must be one of {[d.value for d in Decision]}.") from exc


def _defect_id(ref: str | None) -> int:
    try:
        return int(ref or "")
    except ValueError:
        raise ApiError(404, "defect_not_found", f"No defect {ref!r}.") from None


def _approve(value: str) -> bool:
    if value not in ("approve", "reject"):
        raise ApiError(400, "invalid_body", "decision must be approve or reject.")
    return value == "approve"


def _bool(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ApiError(400, "invalid_body", "'required' must be true or false.")
    return value


def _project_target(action: str) -> ProjectState:
    targets = {"pause": ProjectState.PAUSED, "resume": ProjectState.RUNNING,
               "cancel": ProjectState.CANCELLED, "restart": ProjectState.RUNNING}
    if action not in targets:
        raise ApiError(400, "invalid_body", f"action must be one of {sorted(targets)}.")
    return targets[action]


__all__ = ["Api", "ApiError", "COLUMNS", "PRIORITIES", "TaskState"]
