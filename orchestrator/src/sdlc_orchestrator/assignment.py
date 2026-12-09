"""Assign tasks to agents, and report what every agent and skill is doing.

Eligibility (all must hold):

* the agent is registered, enabled and not ``unhealthy``;
* it may work in the task stage's environment (``registry.STAGE_ENVIRONMENT``);
* it offers the task's skill and the registered skill version satisfies the
  agent's constraint; a task with no skill needs a ``speckit`` agent.

Ranking among eligible agents with free capacity: higher success rate for the
skill over the window, then fewer running executions, then agent id. Success
rates come from recorded executions only (succeeded / finished), never from
what an agent reports about itself. ``human`` agents are eligible, so their
tasks are not blocked, but they are never dispatched automatically.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any, Mapping

from .domain import PRIORITIES, STAGE_BY_KEY, OrchestratorError, ProjectState, TaskState
from .engine import Orchestrator, _canonical, _natural, _ts
from .registry import (
    STAGE_ENVIRONMENT, AgentSpec, Registry, SkillOffer, check_health, satisfies,
)

WINDOW_DAYS = 30
NO_HISTORY_RATE = 0.5     # neutral prior: neither preferred nor avoided


# ---------------------------------------------------------------------------
# registry sync

def _record_all(engine: Orchestrator, at: str, actor: str, type_: str, subject: str,
                data: Mapping[str, Any]) -> None:
    """Registry changes are global: audit once, publish to every project."""
    engine._audit(at, actor, type_, subject, data)
    for row in engine._all("SELECT id FROM project"):
        engine._event(at, row["id"], type_, subject, actor, data)


def _recompute_all(engine: Orchestrator, at: str) -> None:
    for row in engine._all("SELECT id FROM project"):
        engine._recompute(at, row["id"])


def sync_registry(engine: Orchestrator, registry: Registry, actor: str = "system") -> dict[str, list[str]]:
    summary: dict[str, list[str]] = {"skills_added": [], "skills_changed": [], "agents_added": [],
                                     "agents_changed": [], "agents_removed": [], "unhealthy": []}
    with engine._tx() as at:
        for spec in registry.skills.values():
            row = (spec.version, spec.description, _canonical(list(spec.requires_tools)),
                   _canonical(list(spec.validators)))
            old = engine._one("SELECT version, description, requires_tools_json, validators_json"
                              " FROM skill WHERE key = ?", (spec.key,))
            if old is not None and tuple(old.values()) == row:
                continue
            engine.db.execute("INSERT INTO skill VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET"
                              " version = excluded.version, description = excluded.description,"
                              " requires_tools_json = excluded.requires_tools_json,"
                              " validators_json = excluded.validators_json, updated_at = excluded.updated_at",
                              (spec.key, *row, at))
            summary["skills_changed" if old else "skills_added"].append(spec.key)
            _record_all(engine, at, actor, "skill.registered", f"skill:{spec.key}",
                        {"key": spec.key, "version": spec.version, "previous": old["version"] if old else None})

        for spec in registry.agents.values():
            health, reason = check_health(spec, registry.skills)
            if health == "unhealthy":
                summary["unhealthy"].append(spec.id)
            row = (spec.kind, spec.integration, spec.command, spec.capacity,
                   _canonical(list(spec.environments)), _canonical(list(spec.requires_tools)), spec.source)
            offers = sorted((o.key, o.constraint) for o in spec.skills)
            old = engine._one("SELECT kind, integration, command, capacity, environments_json,"
                              " requires_tools_json, source, registered FROM agent WHERE id = ?", (spec.id,))
            old_offers = sorted((r["skill_key"], r["version_constraint"]) for r in engine._all(
                "SELECT skill_key, version_constraint FROM agent_skill WHERE agent_id = ?", (spec.id,)))
            engine.db.execute(
                "INSERT INTO agent(id, kind, integration, command, capacity, environments_json,"
                " requires_tools_json, source, health, health_reason, checked_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET"
                " kind = excluded.kind, integration = excluded.integration, command = excluded.command,"
                " capacity = excluded.capacity, environments_json = excluded.environments_json,"
                " requires_tools_json = excluded.requires_tools_json, source = excluded.source,"
                " registered = 1, health = excluded.health, health_reason = excluded.health_reason,"
                " checked_at = excluded.checked_at, updated_at = excluded.updated_at",
                (spec.id, *row, health, reason, at, at))
            engine.db.execute("DELETE FROM agent_skill WHERE agent_id = ?", (spec.id,))
            engine.db.executemany("INSERT INTO agent_skill VALUES (?, ?, ?)",
                                  [(spec.id, k, c) for k, c in offers])
            if old is None or not old["registered"]:
                summary["agents_added"].append(spec.id)
                _record_all(engine, at, actor, "agent.registered", f"agent:{spec.id}",
                            {"id": spec.id, "kind": spec.kind, "skills": [o.render() for o in spec.skills],
                             "health": health})
            elif tuple(list(old.values())[:7]) != row or old_offers != offers:
                summary["agents_changed"].append(spec.id)
                _record_all(engine, at, actor, "agent.updated", f"agent:{spec.id}",
                            {"id": spec.id, "skills": [o.render() for o in spec.skills], "health": health})

        for row in engine._all("SELECT id FROM agent WHERE registered = 1"):
            if row["id"] not in registry.agents:
                engine.db.execute("UPDATE agent SET registered = 0, updated_at = ? WHERE id = ?", (at, row["id"]))
                summary["agents_removed"].append(row["id"])
                _record_all(engine, at, actor, "agent.deregistered", f"agent:{row['id']}", {"id": row["id"]})
        _recompute_all(engine, at)
    return summary


def set_agent_enabled(engine: Orchestrator, agent_id: str, enabled: bool, actor: str) -> None:
    engine._require_actor(actor)
    with engine._tx() as at:
        if engine._one("SELECT 1 AS x FROM agent WHERE id = ? AND registered = 1", (agent_id,)) is None:
            raise OrchestratorError("agent_not_found", f"No registered agent {agent_id!r}.")
        engine.db.execute("UPDATE agent SET enabled = ?, updated_at = ? WHERE id = ?", (int(enabled), at, agent_id))
        _record_all(engine, at, actor, "agent.enabled" if enabled else "agent.disabled",
                    f"agent:{agent_id}", {"id": agent_id})
        _recompute_all(engine, at)


def agent_spec(row: Mapping[str, Any], offers: list[Mapping[str, Any]]) -> AgentSpec:
    return AgentSpec(id=row["id"], kind=row["kind"], integration=row["integration"], command=row["command"],
                     skills=tuple(SkillOffer(o["skill_key"], o["version_constraint"]) for o in offers),
                     capacity=row["capacity"], environments=tuple(json.loads(row["environments_json"])),
                     requires_tools=tuple(json.loads(row["requires_tools_json"])), source=row["source"])


# ---------------------------------------------------------------------------
# eligibility and choice

def skill_row(engine: Orchestrator, key: str | None) -> dict[str, Any] | None:
    if key is None:
        return None
    row = engine._one("SELECT * FROM skill WHERE key = ?", (key,))
    return dict(row) if row else None


def eligible_agents(engine: Orchestrator, task: Mapping[str, Any], *,
                    include_human: bool = False) -> list[dict[str, Any]]:
    env = STAGE_ENVIRONMENT[task["stage"]]
    skill = skill_row(engine, task["skill"])
    if task["skill"] is not None and skill is None:
        return []
    out = []
    for agent in engine._all("SELECT * FROM agent WHERE registered = 1 AND enabled = 1"
                             " AND health != 'unhealthy' ORDER BY id"):
        if agent["kind"] == "human" and not include_human:
            continue
        if env not in json.loads(agent["environments_json"]):
            continue
        if skill is None:
            if agent["kind"] != "speckit":
                continue
        else:
            offer = engine._one("SELECT version_constraint FROM agent_skill WHERE agent_id = ? AND skill_key = ?",
                                (agent["id"], skill["key"]))
            if offer is None or not satisfies(skill["version"], offer["version_constraint"]):
                continue
        out.append(agent)
    return out


def running_count(engine: Orchestrator, agent_id: str) -> int:
    return engine._one("SELECT COUNT(*) AS n FROM execution WHERE executor = ? AND status = 'running'",
                       (agent_id,))["n"]


def success_rate(engine: Orchestrator, agent_id: str, skill: str | None = None) -> tuple[float | None, int]:
    """(rate, finished executions) over the window; rate is None without history."""
    since = _ts(engine.clock() - timedelta(days=WINDOW_DAYS))
    sql = ("SELECT e.status, COUNT(*) AS n FROM execution e JOIN task t ON t.id = e.task_id"
           " WHERE e.executor = ? AND e.started_at >= ? AND e.status IN ('succeeded', 'failed', 'lost')")
    args: list[Any] = [agent_id, since]
    if skill is not None:
        sql += " AND t.skill = ?"
        args.append(skill)
    counts = {r["status"]: r["n"] for r in engine._all(sql + " GROUP BY e.status", args)}
    finished = sum(counts.values())
    return (counts.get("succeeded", 0) / finished if finished else None), finished


def choose(engine: Orchestrator, project_id: str) -> tuple[dict[str, Any], dict[str, Any], str | None] | None:
    """The next (task, agent, skill_version) to dispatch, or None."""
    if engine._project(project_id)["state"] != ProjectState.RUNNING.value:
        return None
    now = _ts(engine.clock())
    tasks = engine._all("SELECT * FROM task WHERE project_id = ? AND state = ?"
                        " AND (not_before IS NULL OR not_before <= ?)",
                        (project_id, TaskState.READY.value, now))
    tasks.sort(key=lambda t: (PRIORITIES.index(t["priority"]) if t["priority"] in PRIORITIES else len(PRIORITIES),
                              STAGE_BY_KEY[t["stage"]].ordinal, _natural(t["external_ref"]), t["created_at"]))
    for task in tasks:
        free = [a for a in eligible_agents(engine, task) if running_count(engine, a["id"]) < a["capacity"]]
        if not free:
            continue

        def rank(agent: Mapping[str, Any]) -> tuple[float, int, str]:
            rate, _ = success_rate(engine, agent["id"], task["skill"])
            return (-(NO_HISTORY_RATE if rate is None else rate), running_count(engine, agent["id"]), agent["id"])

        best = min(free, key=rank)
        skill = skill_row(engine, task["skill"])
        return task, best, skill["version"] if skill else None
    return None


# ---------------------------------------------------------------------------
# monitoring

def _activity(engine: Orchestrator, project_id: str, executor: str, since: str) -> dict[str, Any]:
    """Current work and 30-day execution statistics for one executor in one project."""
    current = engine._all(
        "SELECT t.external_ref, t.title, t.skill, e.id AS execution_id, e.started_at, e.lease_until, e.log_path"
        " FROM execution e JOIN task t ON t.id = e.task_id"
        " WHERE e.executor = ? AND e.status = 'running' AND t.project_id = ? ORDER BY e.started_at",
        (executor, project_id))
    runs = engine._all(
        "SELECT e.status, e.started_at, e.finished_at FROM execution e JOIN task t ON t.id = e.task_id"
        " WHERE e.executor = ? AND t.project_id = ? AND e.started_at >= ?", (executor, project_id, since))
    finished = [r for r in runs if r["status"] in ("succeeded", "failed", "lost")]
    durations = [_seconds(r["started_at"], r["finished_at"]) for r in finished if r["finished_at"]]
    return {
        "current": current, "window_days": WINDOW_DAYS, "executions": len(runs),
        "succeeded": sum(r["status"] == "succeeded" for r in runs),
        "failed": sum(r["status"] == "failed" for r in runs),
        "lost": sum(r["status"] == "lost" for r in runs),
        "success_rate": success_rate(engine, executor)[0],
        "avg_duration_seconds": round(sum(durations) / len(durations), 1) if durations else None,
        "last_started_at": max((r["started_at"] for r in runs), default=None),
    }


def agent_report(engine: Orchestrator, project_id: str) -> list[dict[str, Any]]:
    """Registered agents, then any other executor that has worked on this project recently.

    Without a registry (``sdlc work`` in single mode) the worker that runs tasks
    is not a registered agent, but what it is doing must still be visible.
    """
    since = _ts(engine.clock() - timedelta(days=WINDOW_DAYS))
    ready = engine._all("SELECT * FROM task WHERE project_id = ? AND state = ?",
                        (project_id, TaskState.READY.value))
    report = []
    registered = engine._all("SELECT * FROM agent WHERE registered = 1 ORDER BY id")
    for agent in registered:
        offers = engine._all("SELECT skill_key, version_constraint FROM agent_skill WHERE agent_id = ?"
                             " ORDER BY skill_key", (agent["id"],))
        activity = _activity(engine, project_id, agent["id"], since)
        waiting = [t["external_ref"] for t in ready if any(a["id"] == agent["id"] for a in eligible_agents(engine, t, include_human=True))]
        if not agent["enabled"]:
            status = "disabled"
        elif agent["health"] == "unhealthy":
            status = "unhealthy"
        elif activity["current"]:
            status = "executing"
        elif waiting:
            status = "waiting_for_human" if agent["kind"] == "human" else "queued"
        else:
            status = "idle"
        skills = []
        for o in offers:
            s = skill_row(engine, o["skill_key"])
            skills.append({"skill": o["skill_key"], "constraint": o["version_constraint"],
                           "registered_version": s["version"] if s else None,
                           "compatible": bool(s) and satisfies(s["version"], o["version_constraint"]),
                           "success_rate": success_rate(engine, agent["id"], o["skill_key"])[0]})
        report.append({
            "id": agent["id"], "kind": agent["kind"], "integration": agent["integration"],
            "source": agent["source"], "registered": True, "enabled": bool(agent["enabled"]),
            "health": agent["health"], "health_reason": agent["health_reason"], "status": status,
            "capacity": agent["capacity"], "environments": json.loads(agent["environments_json"]),
            "skills": skills, "ready_for_it": waiting, **activity,
        })
    known = {a["id"] for a in registered}
    others = engine._all(
        "SELECT DISTINCT e.executor FROM execution e JOIN task t ON t.id = e.task_id WHERE t.project_id = ?"
        " AND (e.status = 'running' OR e.started_at >= ?) ORDER BY e.executor", (project_id, since))
    for row in others:
        if row["executor"] in known:
            continue
        activity = _activity(engine, project_id, row["executor"], since)
        report.append({
            "id": row["executor"], "kind": "worker", "integration": None, "source": "unregistered",
            "registered": False, "enabled": True, "health": "unknown", "health_reason": None,
            "status": "executing" if activity["current"] else "idle", "capacity": None, "environments": [],
            "skills": [], "ready_for_it": [], **activity,
        })
    return report


# Tasks without a declared skill still do a kind of work; the skills view counts them under it.
BUILTIN_SKILLS = (
    ("document-review", "Approval checkpoints: documents checked, then held for a person's decision",
     "t.id IN (SELECT task_id FROM checkpoint)"),
    ("speckit.implement", "Tasks without a declared skill, implemented through Spec Kit (orchestrated-task)",
     "t.id NOT IN (SELECT task_id FROM checkpoint)"),
)


def _skill_counts(engine: Orchestrator, project_id: str, where: str, params: tuple) -> dict[str, Any]:
    counts = {r["state"]: r["n"] for r in engine._all(
        f"SELECT t.state, COUNT(*) AS n FROM task t WHERE t.project_id = ? AND {where} GROUP BY t.state",
        (project_id, *params))}
    running = engine._all(
        f"SELECT t.external_ref AS ref, t.title, e.executor, e.started_at FROM task t"
        f" JOIN execution e ON e.task_id = t.id AND e.status = 'running'"
        f" WHERE t.project_id = ? AND {where} ORDER BY e.started_at", (project_id, *params))
    return {
        "executing": counts.get("in_progress", 0), "executing_tasks": running,
        "waiting": sum(counts.get(s, 0) for s in ("not_started", "pending", "ready", "blocked")),
        "completed": counts.get("completed", 0), "failed": counts.get("failed", 0),
        "awaiting_approval": counts.get("awaiting_approval", 0),
    }


def skill_report(engine: Orchestrator, project_id: str) -> list[dict[str, Any]]:
    report = []
    for skill in engine._all("SELECT * FROM skill ORDER BY key"):
        offered = engine._all("SELECT a.id, s.version_constraint FROM agent_skill s JOIN agent a ON a.id = s.agent_id"
                              " WHERE s.skill_key = ? AND a.registered = 1 ORDER BY a.id", (skill["key"],))
        report.append({
            "key": skill["key"], "version": skill["version"], "description": skill["description"],
            "builtin": False, "requires_tools": json.loads(skill["requires_tools_json"]),
            "validators": json.loads(skill["validators_json"]),
            "agents": [{"id": o["id"], "compatible": satisfies(skill["version"], o["version_constraint"])}
                       for o in offered],
            **_skill_counts(engine, project_id, "t.skill = ?", (skill["key"],)),
        })
    for key, description, where in BUILTIN_SKILLS:
        counts = _skill_counts(engine, project_id, f"t.skill IS NULL AND {where}", ())
        if not any(counts[k] for k in ("executing", "waiting", "completed", "failed", "awaiting_approval")):
            continue
        executors = engine._all(
            f"SELECT DISTINCT e.executor FROM execution e JOIN task t ON t.id = e.task_id"
            f" WHERE t.project_id = ? AND t.skill IS NULL AND {where} ORDER BY e.executor", (project_id,))
        report.append({"key": key, "version": "built-in", "description": description, "builtin": True,
                       "requires_tools": [], "validators": [],
                       "agents": [{"id": r["executor"], "compatible": True} for r in executors], **counts})
    return report


def _seconds(start: str, end: str) -> float:
    from datetime import datetime
    fmt = "%Y-%m-%dT%H:%M:%S.%fZ"
    return (datetime.strptime(end, fmt) - datetime.strptime(start, fmt)).total_seconds()
