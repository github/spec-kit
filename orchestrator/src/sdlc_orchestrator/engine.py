"""The SDLC orchestration engine: the authoritative owner of execution state.

Every operation runs in one SQLite ``BEGIN IMMEDIATE`` transaction that
writes the state change, a hash-chained audit row and an outbox event
together, so state, history and the event stream can never disagree. Rows
carry a ``version`` that each update checks, which guards against lost
updates if a connection ever runs outside the write lock.

Completion rule: a task completes only when its execution exited 0 *and* at
least one validator ran *and* every validator passed. Exit codes, run status
and agent replies are recorded as evidence but never complete a task alone.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

from .domain import (
    BLOCKING, DONE, OPEN, PRIORITIES, SCHEDULABLE, STAGE_BY_KEY, STAGES,
    Decision, OrchestratorError, ProjectState, TaskState, ValidationResult,
    can_transition,
)
from .ports import TaskImport
from .store import Store

GENESIS = "0" * 64
_PRIORITY_RE = re.compile(r"\bPriority:\s*(P[1-3])\b", re.IGNORECASE)
_REF_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")


def _ts(dt: datetime) -> str:
    """Fixed-width UTC timestamp, so string order equals time order."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


def _canonical(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


@dataclass(frozen=True)
class Claim:
    task_id: str
    external_ref: str
    title: str
    stage: str
    skill: str | None
    feature: str | None
    execution_id: str
    attempt: int
    lease_until: str
    instructions: str = ""     # the reviewer's comment when the last decision requested changes


@dataclass
class ImportSummary:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)


class Orchestrator:
    def __init__(self, store: Store, *, clock: Callable[[], datetime] | None = None) -> None:
        self.store = store
        self.db = store.db
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    # ------------------------------------------------------------------
    # plumbing

    @contextmanager
    def _tx(self) -> Iterator[str]:
        """One atomic unit of work. Yields the transaction's timestamp."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield _ts(self.clock())
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def _one(self, sql: str, args: Sequence[Any] = ()) -> Mapping[str, Any] | None:
        cur = self.db.execute(sql, args)
        row = cur.fetchone()
        return None if row is None else dict(zip([c[0] for c in cur.description], row))

    def _all(self, sql: str, args: Sequence[Any] = ()) -> list[dict[str, Any]]:
        cur = self.db.execute(sql, args)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]

    def _audit(self, at: str, actor: str, action: str, subject: str, payload: Mapping[str, Any]) -> None:
        last = self._one("SELECT hash FROM audit_log ORDER BY seq DESC LIMIT 1")
        prev = last["hash"] if last else GENESIS
        body = _canonical(payload)
        digest = hashlib.sha256(f"{prev}|{at}|{actor}|{action}|{subject}|{body}".encode()).hexdigest()
        self.db.execute(
            "INSERT INTO audit_log(at, actor, action, subject, payload_json, prev_hash, hash)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)", (at, actor, action, subject, body, prev, digest))

    def _event(self, at: str, project_id: str, type_: str, subject: str, actor: str,
               data: Mapping[str, Any]) -> None:
        self.db.execute(
            "INSERT INTO outbox(event_id, type, subject, project_id, occurred_at, payload_json)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (_new_id("evt"), type_, subject, project_id, at, _canonical({"actor": actor, "data": data})))

    def _record(self, at: str, project_id: str, actor: str, type_: str, subject: str,
                data: Mapping[str, Any]) -> None:
        self._audit(at, actor, type_, subject, data)
        self._event(at, project_id, type_, subject, actor, data)

    def _transition(self, at: str, task: Mapping[str, Any], target: TaskState, actor: str, *,
                    reason: str | None = None, **changes: Any) -> None:
        source = TaskState(task["state"])
        if not can_transition(source, target):
            raise OrchestratorError("invalid_transition",
                                    f"{task['external_ref']} cannot move from {source.value} to {target.value}.")
        sets = {"state": target.value, "reason": reason, "updated_at": at, **changes}
        assignments = ", ".join(f"{k} = ?" for k in sets)
        cur = self.db.execute(
            f"UPDATE task SET {assignments}, version = version + 1 WHERE id = ? AND version = ?",
            (*sets.values(), task["id"], task["version"]))
        if cur.rowcount != 1:
            raise OrchestratorError("conflict", f"{task['external_ref']} changed concurrently; retry.")
        self._record(at, task["project_id"], actor, "task.state_changed", f"task:{task['id']}",
                     {"ref": task["external_ref"], "from": source.value, "to": target.value,
                      "reason": reason})

    def _task(self, project_id: str, ref: str) -> dict[str, Any]:
        row = self._one("SELECT * FROM task WHERE project_id = ? AND (id = ? OR external_ref = ?)",
                        (project_id, ref, ref))
        if row is None:
            raise OrchestratorError("task_not_found", f"No task {ref!r} in this project.")
        return dict(row)

    def _project(self, project_id: str) -> dict[str, Any]:
        row = self._one("SELECT * FROM project WHERE id = ?", (project_id,))
        if row is None:
            raise OrchestratorError("project_not_found", f"No project {project_id!r}.")
        return dict(row)

    def _released(self, project_id: str, stage: str) -> bool:
        return self._one("SELECT 1 AS x FROM stage_release WHERE project_id = ? AND stage = ?",
                         (project_id, stage)) is not None

    @staticmethod
    def _require_actor(actor: str) -> None:
        if not actor or not actor.strip():
            raise OrchestratorError("actor_required", "This action needs a named actor.")

    # ------------------------------------------------------------------
    # projects

    def ensure_project(self, root: Path, *, name: str | None = None, provider: str = "speckit",
                       actor: str = "system") -> str:
        root_s = str(Path(root).resolve())
        existing = self._one("SELECT id FROM project WHERE root = ?", (root_s,))
        if existing:
            return existing["id"]
        project_id = _new_id("prj")
        with self._tx() as at:
            self.db.execute("INSERT INTO project VALUES (?, ?, ?, ?, ?, ?)",
                            (project_id, name or Path(root_s).name, root_s, provider,
                             ProjectState.RUNNING.value, at))
            self._record(at, project_id, actor, "project.created", f"project:{project_id}",
                         {"name": name or Path(root_s).name, "provider": provider})
        return project_id

    def project_for_root(self, root: Path) -> str:
        row = self._one("SELECT id FROM project WHERE root = ?", (str(Path(root).resolve()),))
        if row is None:
            raise OrchestratorError("project_not_found", "This project is not registered; run `sdlc init` first.")
        return row["id"]

    def set_project_state(self, project_id: str, target: ProjectState, actor: str) -> None:
        """Pause, resume or cancel the whole workflow; restart a cancelled one."""
        self._require_actor(actor)
        with self._tx() as at:
            project = self._project(project_id)
            source = ProjectState(project["state"])
            allowed = {
                ProjectState.RUNNING: {ProjectState.PAUSED, ProjectState.CANCELLED},
                ProjectState.PAUSED: {ProjectState.RUNNING, ProjectState.CANCELLED},
                ProjectState.CANCELLED: {ProjectState.RUNNING},
            }[source]
            if target not in allowed:
                raise OrchestratorError("invalid_project_transition",
                                        f"Project cannot move from {source.value} to {target.value}.")
            self.db.execute("UPDATE project SET state = ? WHERE id = ?", (target.value, project_id))
            self._record(at, project_id, actor, "project.state_changed", f"project:{project_id}",
                         {"from": source.value, "to": target.value})
            if target is ProjectState.CANCELLED:
                for task in self._all("SELECT * FROM task WHERE project_id = ?", (project_id,)):
                    if TaskState(task["state"]) in OPEN:
                        self._close_execution(at, task["id"], "cancelled")
                        self._transition(at, task, TaskState.CANCELLED, actor, reason="project cancelled")
            elif source is ProjectState.CANCELLED:
                for task in self._all("SELECT * FROM task WHERE project_id = ? AND state = ?",
                                      (project_id, TaskState.CANCELLED.value)):
                    entry = TaskState.PENDING if self._released(project_id, task["stage"]) else TaskState.NOT_STARTED
                    self._transition(at, task, entry, actor, reason="project restarted",
                                     attempt=0, not_before=None)
                self._recompute(at, project_id)

    # ------------------------------------------------------------------
    # tasks: creation and import

    def add_task(self, project_id: str, external_ref: str, title: str, *, stage: str,
                 depends_on: Iterable[str] = (), priority: str | None = None,
                 skill: str | None = None, requires_approval: bool | None = None,
                 max_attempts: int = 3, backoff_seconds: float = 30.0,
                 actor: str = "system") -> str:
        with self._tx() as at:
            task_id = self._insert_task(
                at, project_id, external_ref, title, stage=stage, priority=priority, skill=skill,
                requires_approval=requires_approval, max_attempts=max_attempts,
                backoff_seconds=backoff_seconds, feature=None, story=None, hint=False, actor=actor)
            self._set_dependencies(at, project_id, task_id, list(depends_on), actor)
            self._recompute(at, project_id)
        return task_id

    def _insert_task(self, at: str, project_id: str, external_ref: str, title: str, *, stage: str,
                     priority: str | None, skill: str | None, requires_approval: bool | None,
                     max_attempts: int, backoff_seconds: float, feature: str | None,
                     story: str | None, hint: bool, actor: str) -> str:
        self._project(project_id)
        stage_def = STAGE_BY_KEY.get(stage)
        if stage_def is None:
            raise OrchestratorError("unknown_stage", f"Unknown stage {stage!r}.")
        if not _REF_RE.match(external_ref):
            raise OrchestratorError("invalid_ref", f"Invalid task reference {external_ref!r}.")
        if priority is not None and priority not in PRIORITIES:
            raise OrchestratorError("invalid_priority", f"Priority must be one of {PRIORITIES}.")
        if max_attempts < 1 or backoff_seconds < 0:
            raise OrchestratorError("invalid_retry_policy", "max_attempts >= 1 and backoff >= 0 required.")
        if self._one("SELECT 1 AS x FROM task WHERE project_id = ? AND external_ref = ?",
                     (project_id, external_ref)):
            raise OrchestratorError("duplicate_task", f"Task {external_ref} already exists.")
        approval = stage_def.approve_each_task if requires_approval is None else requires_approval
        state = TaskState.PENDING if self._released(project_id, stage) else TaskState.NOT_STARTED
        task_id = _new_id("tsk")
        self.db.execute(
            "INSERT INTO task(id, project_id, stage, external_ref, title, state, priority, skill,"
            " feature, story, requires_approval, max_attempts, backoff_seconds, claimed_done_hint,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (task_id, project_id, stage, external_ref, title, state.value, priority, skill, feature,
             story, int(approval), max_attempts, backoff_seconds, int(hint), at, at))
        self._record(at, project_id, actor, "task.created", f"task:{task_id}",
                     {"ref": external_ref, "title": title, "stage": stage, "state": state.value,
                      "priority": priority, "skill": skill, "requires_approval": approval})
        return task_id

    def _set_dependencies(self, at: str, project_id: str, task_id: str, refs: list[str],
                          actor: str, *, check_cycle: bool = True) -> None:
        ids = []
        for ref in refs:
            dep = self._task(project_id, ref)
            if dep["id"] == task_id:
                raise OrchestratorError("self_dependency", f"{ref} cannot depend on itself.")
            ids.append(dep["id"])
        current = {r["depends_on_id"] for r in self._all(
            "SELECT depends_on_id FROM task_dependency WHERE task_id = ?", (task_id,))}
        if current == set(ids):
            return
        self.db.execute("DELETE FROM task_dependency WHERE task_id = ?", (task_id,))
        self.db.executemany("INSERT INTO task_dependency VALUES (?, ?)", [(task_id, d) for d in set(ids)])
        if check_cycle and self._has_cycle(project_id):
            raise OrchestratorError("dependency_cycle", "These dependencies would create a cycle.")
        task = self._task(project_id, task_id)
        self._record(at, project_id, actor, "task.dependencies_changed", f"task:{task_id}",
                     {"ref": task["external_ref"], "depends_on": sorted(refs)})

    def _has_cycle(self, project_id: str) -> bool:
        edges: dict[str, list[str]] = {}
        for row in self._all("SELECT d.task_id, d.depends_on_id FROM task_dependency d"
                             " JOIN task t ON t.id = d.task_id WHERE t.project_id = ?", (project_id,)):
            edges.setdefault(row["task_id"], []).append(row["depends_on_id"])
        state: dict[str, int] = {}

        def visit(node: str) -> bool:
            state[node] = 1
            for nxt in edges.get(node, ()):
                if state.get(nxt) == 1 or (state.get(nxt) is None and visit(nxt)):
                    return True
            state[node] = 2
            return False

        return any(state.get(n) is None and visit(n) for n in list(edges))

    def import_tasks(self, project_id: str, imported: TaskImport, *, stage: str = "implementation",
                     skill: str | None = None, actor: str = "system") -> ImportSummary:
        """Create or update tasks from a provider task list.

        Existing tasks keep their state; titles and dependencies follow the
        document. Tasks of the same feature that disappeared from the document
        are cancelled unless already completed or skipped.
        """
        if any(issue.code == "dependency_cycle" for issue in imported.issues):
            raise OrchestratorError("dependency_cycle", "The task list has a dependency cycle; fix it first.")
        feature = imported.source.feature
        summary = ImportSummary()
        with self._tx() as at:
            refs = {t.external_id for t in imported.tasks}
            for item in imported.tasks:
                existing = self._one("SELECT * FROM task WHERE project_id = ? AND external_ref = ?",
                                     (project_id, item.external_id))
                priority_match = _PRIORITY_RE.search(item.phase)
                priority = priority_match.group(1).upper() if priority_match else None
                if existing is None:
                    self._insert_task(at, project_id, item.external_id, item.title, stage=stage,
                                      priority=priority, skill=skill, requires_approval=None,
                                      max_attempts=3, backoff_seconds=30.0, feature=feature,
                                      story=item.story, hint=item.claimed_done, actor=actor)
                    summary.created.append(item.external_id)
                elif (existing["title"], existing["claimed_done_hint"], existing["story"]) != (
                        item.title, int(item.claimed_done), item.story):
                    self.db.execute("UPDATE task SET title = ?, claimed_done_hint = ?, story = ?,"
                                    " updated_at = ?, version = version + 1 WHERE id = ?",
                                    (item.title, int(item.claimed_done), item.story, at, existing["id"]))
                    self._record(at, project_id, actor, "task.updated", f"task:{existing['id']}",
                                 {"ref": item.external_id, "title": item.title})
                    summary.updated.append(item.external_id)
            for item in imported.tasks:
                task_id = self._task(project_id, item.external_id)["id"]
                self._set_dependencies(at, project_id, task_id,
                                       [d for d in item.depends_on if d in refs], actor, check_cycle=False)
            if self._has_cycle(project_id):              # once for the whole list; the transaction rolls back
                raise OrchestratorError("dependency_cycle", "These dependencies would create a cycle.")
            if feature is not None:
                # Document checkpoints belong to the feature but not to its task list.
                for gone in self._all("SELECT * FROM task WHERE project_id = ? AND feature = ?"
                                      " AND id NOT IN (SELECT task_id FROM checkpoint)", (project_id, feature)):
                    if gone["external_ref"] not in refs and TaskState(gone["state"]) in OPEN:
                        self._close_execution(at, gone["id"], "cancelled")
                        self._transition(at, gone, TaskState.CANCELLED, actor,
                                         reason="removed from the task list")
                        summary.cancelled.append(gone["external_ref"])
            self._record(at, project_id, actor, "tasks.imported", f"project:{project_id}",
                         {"source": imported.source.path, "sha256": imported.source.sha256,
                          "created": len(summary.created), "updated": len(summary.updated),
                          "cancelled": len(summary.cancelled)})
            self._recompute(at, project_id)
        return summary

    # ------------------------------------------------------------------
    # stages

    def stage_gate(self, project_id: str, stage: str) -> list[str]:
        """Why a stage may not be released yet. Empty means the gate passes."""
        stage_def = STAGE_BY_KEY.get(stage)
        if stage_def is None:
            raise OrchestratorError("unknown_stage", f"Unknown stage {stage!r}.")
        unmet = []
        for prereq in stage_def.prerequisites:
            if not self._released(project_id, prereq):
                unmet.append(f"{prereq} has not been released")
                continue
            open_tasks = self._all(
                "SELECT external_ref, state FROM task WHERE project_id = ? AND stage = ?"
                " AND state NOT IN (?, ?)", (project_id, prereq, *[s.value for s in DONE]))
            if open_tasks:
                unmet.append(f"{prereq} has {len(open_tasks)} unfinished task(s)")
        from .quality.service import gate_unmet   # quality gates of every released upstream stage
        unmet.extend(gate_unmet(self, project_id, stage))
        return unmet

    def release_stage(self, project_id: str, stage: str, actor: str, *,
                      exception_reason: str | None = None) -> list[str]:
        """Start a stage. A failed gate needs an exception reason, which is audited."""
        self._require_actor(actor)
        with self._tx() as at:
            if self._released(project_id, stage):
                raise OrchestratorError("stage_already_released", f"{stage} is already released.")
            unmet = self.stage_gate(project_id, stage)
            if unmet and not (exception_reason and exception_reason.strip()):
                raise OrchestratorError("stage_gate_failed", f"{stage} gate failed: " + "; ".join(unmet))
            self.db.execute("INSERT INTO stage_release VALUES (?, ?, ?, ?, ?)",
                            (project_id, stage, at, actor, exception_reason if unmet else None))
            self._record(at, project_id, actor,
                         "stage.released_with_exception" if unmet else "stage.released",
                         f"stage:{stage}", {"stage": stage, "unmet": unmet,
                                            "exception_reason": exception_reason if unmet else None})
            for task in self._all("SELECT * FROM task WHERE project_id = ? AND stage = ? AND state = ?",
                                  (project_id, stage, TaskState.NOT_STARTED.value)):
                self._transition(at, task, TaskState.PENDING, actor, reason="stage released")
            self._recompute(at, project_id)
        return unmet

    # ------------------------------------------------------------------
    # readiness

    def _recompute(self, at: str, project_id: str) -> None:
        """Move released tasks between Pending, Ready and Blocked until stable.

        One read of the tasks and dependencies, then a worklist: a task is
        looked at again only when one of its dependencies changed state.
        """
        tasks = {t["id"]: t for t in self._all(
            "SELECT id, project_id, external_ref, state, version, reason, skill, stage FROM task"
            " WHERE project_id = ? ORDER BY rowid", (project_id,))}
        deps: dict[str, list[str]] = {}
        dependents: dict[str, list[str]] = {}
        for row in self._all("SELECT d.task_id, d.depends_on_id FROM task_dependency d"
                             " JOIN task t ON t.id = d.task_id WHERE t.project_id = ?", (project_id,)):
            deps.setdefault(row["task_id"], []).append(row["depends_on_id"])
            dependents.setdefault(row["depends_on_id"], []).append(row["task_id"])
        agents_registered = self._one("SELECT 1 AS x FROM agent WHERE registered = 1") is not None
        queue = deque(tasks)
        queued = set(queue)
        steps = 0
        while queue:
            steps += 1
            if steps > 50 * (len(tasks) + 1):
                raise RuntimeError("readiness did not converge")
            task_id = queue.popleft()
            queued.discard(task_id)
            task = tasks[task_id]
            state = TaskState(task["state"])
            if state not in SCHEDULABLE:
                continue
            dep_rows = [tasks[d] for d in deps.get(task_id, []) if d in tasks]
            blocker = next((d for d in sorted(dep_rows, key=lambda r: r["external_ref"])
                            if TaskState(d["state"]) in BLOCKING), None)
            if blocker is not None:
                target = TaskState.BLOCKED
                reason = f"dependency {blocker['external_ref']} is {blocker['state']}"
            elif all(TaskState(d["state"]) in DONE for d in dep_rows):
                reason = self._agent_block(task) if agents_registered else None
                target = TaskState.BLOCKED if reason else TaskState.READY
            else:
                target, reason = TaskState.PENDING, None
            if target is not state:
                self._transition(at, task, target, "system", reason=reason)
                tasks[task_id] = {**task, "state": target.value, "reason": reason, "version": task["version"] + 1,
                                  "updated_at": at}
                if target is TaskState.BLOCKED and reason and reason.startswith("no eligible agent"):
                    self._record(at, project_id, "system", "task.unassignable", f"task:{task_id}",
                                 {"ref": task["external_ref"], "skill": task["skill"], "reason": reason})
                for nxt in dependents.get(task_id, ()):
                    if nxt not in queued:
                        queue.append(nxt)
                        queued.add(nxt)
            elif target is TaskState.BLOCKED and task["reason"] != reason:
                self.db.execute("UPDATE task SET reason = ?, version = version + 1 WHERE id = ?",
                                (reason, task_id))
                tasks[task_id] = {**task, "reason": reason, "version": task["version"] + 1}

    def _agent_block(self, task: Mapping[str, Any]) -> str | None:
        """Why no registered agent could ever run this task, or None.

        With no agents registered (Phase 2 mode) nothing is blocked. Capacity
        is not checked here: a busy agent is a wait, not a block.
        """
        from .assignment import eligible_agents
        if self._one("SELECT 1 AS x FROM agent WHERE registered = 1") is None:
            return None
        if eligible_agents(self, task, include_human=True):
            return None
        return f"no eligible agent for skill {task['skill']}" if task["skill"] else \
            "no eligible agent (needs an enabled, healthy speckit agent)"

    # ------------------------------------------------------------------
    # execution

    def claim(self, project_id: str, executor: str, *, lease_seconds: float = 900,
              skills: Iterable[str] | None = None, task_ref: str | None = None,
              skill_version: str | None = None) -> Claim | None:
        """Lease the next ready task, or return None when nothing can run.

        ``task_ref`` claims one specific task (the assigner chose it);
        ``skill_version`` is recorded on the execution for metrics.
        """
        self._require_actor(executor)
        if lease_seconds <= 0:
            raise OrchestratorError("invalid_lease", "lease_seconds must be positive.")
        allowed = None if skills is None else set(skills)
        with self._tx() as at:
            if self._project(project_id)["state"] != ProjectState.RUNNING.value:
                return None
            candidates = [t for t in self._all(
                "SELECT * FROM task WHERE project_id = ? AND state = ?"
                " AND (not_before IS NULL OR not_before <= ?)",
                (project_id, TaskState.READY.value, at))
                if (allowed is None or t["skill"] is None or t["skill"] in allowed)
                and (task_ref is None or task_ref in (t["id"], t["external_ref"]))]
            if not candidates:
                return None
            candidates.sort(key=lambda t: (
                PRIORITIES.index(t["priority"]) if t["priority"] in PRIORITIES else len(PRIORITIES),
                STAGE_BY_KEY[t["stage"]].ordinal, _natural(t["external_ref"]), t["created_at"]))
            task = candidates[0]
            attempt = task["attempt"] + 1
            now = datetime.strptime(at, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
            lease_until = _ts(now + timedelta(seconds=lease_seconds))
            execution_id = _new_id("exe")
            self._transition(at, task, TaskState.IN_PROGRESS, executor, attempt=attempt, not_before=None)
            self.db.execute(
                "INSERT INTO execution(id, task_id, attempt, executor, status, lease_until, started_at,"
                " skill_version) VALUES (?, ?, ?, ?, 'running', ?, ?, ?)",
                (execution_id, task["id"], attempt, executor, lease_until, at, skill_version))
            self._record(at, project_id, executor, "execution.started", f"execution:{execution_id}",
                         {"ref": task["external_ref"], "task_id": task["id"], "attempt": attempt,
                          "executor": executor, "lease_until": lease_until})
            return Claim(task["id"], task["external_ref"], task["title"], task["stage"], task["skill"],
                         task["feature"], execution_id, attempt, lease_until, task["instructions"] or "")

    def _running(self, execution_id: str, executor: str) -> dict[str, Any]:
        row = self._one("SELECT * FROM execution WHERE id = ?", (execution_id,))
        if row is None:
            raise OrchestratorError("execution_not_found", f"No execution {execution_id!r}.")
        if row["executor"] != executor:
            raise OrchestratorError("not_owner", "This execution belongs to another executor.")
        if row["status"] != "running":
            raise OrchestratorError("lease_lost", f"Execution is {row['status']}; its result is discarded.")
        return dict(row)

    def heartbeat(self, execution_id: str, executor: str, *, lease_seconds: float = 900) -> str:
        with self._tx() as at:
            self._running(execution_id, executor)
            now = datetime.strptime(at, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
            lease_until = _ts(now + timedelta(seconds=lease_seconds))
            self.db.execute("UPDATE execution SET lease_until = ? WHERE id = ?", (lease_until, execution_id))
            return lease_until

    def attach_run(self, execution_id: str, executor: str, run_id: str | None = None, *,
                   log_path: str | None = None) -> None:
        """Link an execution to the provider run and the log that records it."""
        with self._tx():
            self._running(execution_id, executor)
            self.db.execute("UPDATE execution SET run_id = COALESCE(?, run_id),"
                            " log_path = COALESCE(?, log_path) WHERE id = ?",
                            (run_id, log_path, execution_id))

    def finish(self, execution_id: str, executor: str, *, exit_code: int | None,
               validations: Sequence[ValidationResult], evidence: Mapping[str, Any] | None = None,
               error: str | None = None, retryable: bool = True) -> TaskState:
        """Record an execution's result and decide the task's next state."""
        with self._tx() as at:
            execution = self._running(execution_id, executor)
            task = self._task_by_id(execution["task_id"])
            for v in validations:
                self.db.execute("INSERT INTO validation(execution_id, name, passed, details, recorded_at)"
                                " VALUES (?, ?, ?, ?, ?)", (execution_id, v.name, int(v.passed), v.details, at))
            failed = [f"{v.name} ({v.details[:300]})" if v.details else v.name
                      for v in validations if not v.passed]
            if exit_code != 0:
                problem = error or f"execution exited {exit_code}"
            elif not validations:
                problem, retryable = "no validators ran, so completion cannot be verified", False
            elif failed:
                problem = "validation failed: " + ", ".join(failed)
            else:
                problem = None
            self.db.execute(
                "UPDATE execution SET status = ?, exit_code = ?, error = ?, evidence_json = ?,"
                " finished_at = ? WHERE id = ?",
                ("succeeded" if problem is None else "failed", exit_code, problem,
                 _canonical(evidence or {}), at, execution_id))
            self._record(at, task["project_id"], executor, "execution.finished", f"execution:{execution_id}",
                         {"ref": task["external_ref"], "exit_code": exit_code, "problem": problem,
                          "validations": [{"name": v.name, "passed": v.passed} for v in validations]})
            target = self._settle(at, task, execution_id, problem, retryable, executor)
            self._recompute(at, task["project_id"])
            return target

    def _settle(self, at: str, task: Mapping[str, Any], execution_id: str, problem: str | None,
                retryable: bool, actor: str) -> TaskState:
        if problem is None:
            if task["requires_approval"]:
                self._transition(at, task, TaskState.AWAITING_APPROVAL, actor, reason="output validated")
                self.db.execute("INSERT INTO approval(task_id, execution_id, requested_at) VALUES (?, ?, ?)",
                                (task["id"], execution_id, at))
                self._record(at, task["project_id"], actor, "approval.requested", f"task:{task['id']}",
                             {"ref": task["external_ref"], "execution_id": execution_id})
                return TaskState.AWAITING_APPROVAL
            self._transition(at, task, TaskState.COMPLETED, actor, reason="output validated")
            return TaskState.COMPLETED
        if retryable and task["attempt"] < task["max_attempts"]:
            now = datetime.strptime(at, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
            delay = task["backoff_seconds"] * (2 ** (task["attempt"] - 1))
            self._transition(at, task, TaskState.READY, actor,
                             reason=f"attempt {task['attempt']} of {task['max_attempts']} failed: {problem}",
                             not_before=_ts(now + timedelta(seconds=delay)))
            return TaskState.READY
        self._transition(at, task, TaskState.FAILED, actor, reason=problem)
        self._record(at, task["project_id"], actor, "task.escalated", f"task:{task['id']}",
                     {"ref": task["external_ref"], "attempts": task["attempt"], "problem": problem})
        return TaskState.FAILED

    def _task_by_id(self, task_id: str) -> dict[str, Any]:
        row = self._one("SELECT * FROM task WHERE id = ?", (task_id,))
        assert row is not None
        return dict(row)

    def _close_execution(self, at: str, task_id: str, status: str) -> None:
        self.db.execute("UPDATE execution SET status = ?, finished_at = ? WHERE task_id = ? AND status = 'running'",
                        (status, at, task_id))

    def expire_leases(self) -> list[str]:
        """Recover tasks whose executor stopped heart-beating (crash, restart)."""
        recovered = []
        with self._tx() as at:
            for execution in self._all("SELECT * FROM execution WHERE status = 'running' AND lease_until < ?", (at,)):
                task = self._task_by_id(execution["task_id"])
                self.db.execute("UPDATE execution SET status = 'lost', error = 'lease expired',"
                                " finished_at = ? WHERE id = ?", (at, execution["id"]))
                self._record(at, task["project_id"], "system", "execution.lease_expired",
                             f"execution:{execution['id']}", {"ref": task["external_ref"],
                                                              "executor": execution["executor"]})
                self._settle(at, task, execution["id"], "lease expired", True, "system")
                self._recompute(at, task["project_id"])
                recovered.append(task["external_ref"])
        return recovered

    # ------------------------------------------------------------------
    # people

    def decide(self, project_id: str, ref: str, decision: Decision, actor: str, comment: str = "") -> TaskState:
        self._require_actor(actor)
        if decision is not Decision.APPROVE and not comment.strip():
            raise OrchestratorError("comment_required", "Rejecting or requesting changes needs a comment.")
        with self._tx() as at:
            task = self._task(project_id, ref)
            if task["state"] != TaskState.AWAITING_APPROVAL.value:
                raise OrchestratorError("not_awaiting_approval", f"{task['external_ref']} is {task['state']}.")
            self.db.execute("UPDATE approval SET decision = ?, decided_by = ?, comment = ?, decided_at = ?"
                            " WHERE task_id = ? AND decision IS NULL",
                            (decision.value, actor, comment, at, task["id"]))
            self._record(at, project_id, actor, "approval.decided", f"task:{task['id']}",
                         {"ref": task["external_ref"], "decision": decision.value, "comment": comment})
            if decision is Decision.APPROVE:
                target = TaskState.COMPLETED
                self._transition(at, task, target, actor, reason=f"approved by {actor}", instructions=None)
            elif decision is Decision.REJECT:
                target = TaskState.FAILED
                self._transition(at, task, target, actor, reason=f"rejected by {actor}: {comment}",
                                 instructions=None)
            else:
                # Requested changes do not use up the retry budget.
                target = TaskState.READY
                # The comment becomes the agent's instructions for the next attempt.
                self._transition(at, task, target, actor, reason=f"changes requested by {actor}: {comment}",
                                 max_attempts=max(task["max_attempts"], task["attempt"] + 1),
                                 instructions=comment.strip())
            self._recompute(at, project_id)
            return target

    def skip(self, project_id: str, ref: str, actor: str, reason: str) -> None:
        self._require_actor(actor)
        if not reason.strip():
            raise OrchestratorError("reason_required", "Skipping a task needs a reason.")
        with self._tx() as at:
            task = self._task(project_id, ref)
            self._transition(at, task, TaskState.SKIPPED, actor, reason=reason)
            self._recompute(at, project_id)

    def cancel(self, project_id: str, ref: str, actor: str, reason: str) -> None:
        self._require_actor(actor)
        with self._tx() as at:
            task = self._task(project_id, ref)
            self._close_execution(at, task["id"], "cancelled")
            self._transition(at, task, TaskState.CANCELLED, actor, reason=reason or "cancelled")
            self._recompute(at, project_id)

    def retry(self, project_id: str, ref: str, actor: str, instructions: str | None = None) -> None:
        """Restart a failed, skipped or cancelled task with a fresh retry budget.

        ``instructions`` (optional) are passed to the agent on the next attempt.
        """
        self._require_actor(actor)
        with self._tx() as at:
            task = self._task(project_id, ref)
            if task["state"] not in {TaskState.FAILED.value, TaskState.SKIPPED.value, TaskState.CANCELLED.value}:
                raise OrchestratorError("not_retryable", f"{task['external_ref']} is {task['state']}.")
            entry = TaskState.PENDING if self._released(project_id, task["stage"]) else TaskState.NOT_STARTED
            self._transition(at, task, entry, actor, reason=f"restarted by {actor}", attempt=0, not_before=None,
                             instructions=(instructions or "").strip() or None)
            self._recompute(at, project_id)

    def set_requires_approval(self, project_id: str, ref: str, required: bool, actor: str) -> None:
        """Flag a task as a checkpoint, for example a critical code change."""
        self._require_actor(actor)
        with self._tx() as at:
            task = self._task(project_id, ref)
            self.db.execute("UPDATE task SET requires_approval = ?, version = version + 1 WHERE id = ?",
                            (int(required), task["id"]))
            self._record(at, project_id, actor, "task.approval_flag_changed", f"task:{task['id']}",
                         {"ref": task["external_ref"], "requires_approval": required})

    # ------------------------------------------------------------------
    # queries

    def tasks(self, project_id: str) -> list[dict[str, Any]]:
        rows = self._all("SELECT * FROM task WHERE project_id = ?", (project_id,))
        deps: dict[str, list[str]] = {}
        for row in self._all("SELECT d.task_id, t.external_ref FROM task_dependency d"
                             " JOIN task t ON t.id = d.depends_on_id WHERE t.project_id = ?", (project_id,)):
            deps.setdefault(row["task_id"], []).append(row["external_ref"])
        for row in rows:
            row["depends_on"] = sorted(deps.get(row["id"], []), key=_natural)
        rows.sort(key=lambda t: (STAGE_BY_KEY[t["stage"]].ordinal, _natural(t["external_ref"])))
        return rows

    def progress(self, project_id: str) -> dict[str, Any]:
        """Progress derived only from task states the engine set."""
        rows = self.tasks(project_id)

        def summarise(items: list[dict[str, Any]]) -> dict[str, Any]:
            counts = {s.value: 0 for s in TaskState}
            for t in items:
                counts[t["state"]] += 1
            countable = len(items) - counts["cancelled"]
            done = counts["completed"] + counts["skipped"]
            return {"total": len(items), "counts": counts,
                    "percent": round(100 * done / countable) if countable else 0}

        stages = []
        current = None
        for s in STAGES:
            items = [t for t in rows if t["stage"] == s.key]
            summary = summarise(items)
            open_count = sum(summary["counts"][st.value] for st in OPEN)
            if current is None and open_count:
                current = s.key
            stages.append({"stage": s.key, "name": s.name, "ordinal": s.ordinal,
                           "released": self._released(project_id, s.key), **summary})
        return {"project": self._project(project_id), "overall": summarise(rows),
                "current_stage": current, "stages": stages}

    def events(self, project_id: str, *, after: int = 0, limit: int = 100,
               before: int | None = None, descending: bool = False) -> list[dict[str, Any]]:
        """Outbox events after ``after`` (ascending), or before ``before`` (descending)."""
        limit = max(1, min(limit, 1000))
        if descending:
            rows = self._all("SELECT * FROM outbox WHERE project_id = ? AND seq < ? ORDER BY seq DESC LIMIT ?",
                             (project_id, before if before is not None else 2**62, limit))
        else:
            rows = self._all("SELECT * FROM outbox WHERE project_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                             (project_id, after, limit))
        out = []
        for r in rows:
            body = json.loads(r["payload_json"])
            out.append({"seq": r["seq"], "id": r["event_id"], "type": r["type"], "version": 1,
                        "occurred_at": r["occurred_at"], "project_id": r["project_id"],
                        "subject": r["subject"], "actor": body["actor"], "data": body["data"],
                        "published_at": r["published_at"]})
        return out

    def subject_events(self, project_id: str, subjects: Sequence[str], limit: int = 200) -> list[dict[str, Any]]:
        """The newest ``limit`` events about these subjects, oldest first (indexed, not scanned)."""
        if not subjects:
            return []
        marks = ",".join("?" * len(subjects))
        rows = self._all(f"SELECT * FROM outbox WHERE project_id = ? AND subject IN ({marks})"
                         f" ORDER BY seq DESC LIMIT ?", (project_id, *subjects, max(1, min(limit, 1000))))
        return [{"seq": r["seq"], "id": r["event_id"], "type": r["type"], "version": 1,
                 "occurred_at": r["occurred_at"], "project_id": r["project_id"], "subject": r["subject"],
                 "actor": (body := json.loads(r["payload_json"]))["actor"], "data": body["data"],
                 "published_at": r["published_at"]} for r in reversed(rows)]

    def last_event_seq(self, project_id: str) -> int:
        row = self._one("SELECT COALESCE(MAX(seq), 0) AS s FROM outbox WHERE project_id = ?", (project_id,))
        return int(row["s"]) if row else 0

    def mark_published(self, seqs: Iterable[int]) -> None:
        with self._tx() as at:
            self.db.executemany("UPDATE outbox SET published_at = ? WHERE seq = ? AND published_at IS NULL",
                                [(at, s) for s in seqs])

    def verify_audit(self) -> int | None:
        """Return the first audit ``seq`` whose hash chain is broken, or None."""
        prev = GENESIS
        for r in self._all("SELECT * FROM audit_log ORDER BY seq"):
            expected = hashlib.sha256(
                f"{prev}|{r['at']}|{r['actor']}|{r['action']}|{r['subject']}|{r['payload_json']}".encode()
            ).hexdigest()
            if r["prev_hash"] != prev or r["hash"] != expected:
                return r["seq"]
            prev = r["hash"]
        return None


def _natural(ref: str) -> tuple[str, int, str]:
    match = re.match(r"^([A-Za-z_.-]*)(\d+)(.*)$", ref)
    return (match.group(1), int(match.group(2)), match.group(3)) if match else (ref, 0, "")
