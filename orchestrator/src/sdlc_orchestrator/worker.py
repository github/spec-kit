"""Execute claimed tasks and report verified results to the engine.

One execution:

1. the task is claimed under a lease, which a heartbeat thread keeps renewing;
2. the agent runs it: a ``speckit`` agent through Spec Kit's
   ``orchestrated-task`` workflow, a ``command`` agent by running its command;
3. evidence is collected (the bridge's ``task_finished`` record, or the
   command's exit code) and the log location is recorded;
4. validators run, only after a clean exit: the skill's own validators, any
   given on the command line, and the quality checks configured to validate
   tasks in this stage (recorded as test runs linked to the execution);
5. the engine decides the task's next state.

Validators are run by the orchestrator, not inside the agent's session, so an
agent cannot vouch for its own work. ``human`` agents are never dispatched.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import threading
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

from .domain import OrchestratorError, TaskState, ValidationResult
from .envsafe import safe_environ
from .engine import Claim, Orchestrator
from .ports import AdapterError, RunStatus
from .speckit import SpecKitAdapter
from .speckit.bridge import read_inbox
from .store import Store

_TAIL = 4000
LOG_DIR = Path(".specify") / "orchestrator" / "logs"


class Validator(Protocol):
    name: str

    def run(self, project_root: Path, claim: Claim) -> ValidationResult: ...


def _task_env(claim: Claim) -> dict[str, str]:
    return safe_environ({"SDLC_TASK_REF": claim.external_ref, "SDLC_TASK_ID": claim.task_id,
                         "SDLC_EXECUTION_ID": claim.execution_id, "SDLC_INSTRUCTIONS": claim.instructions})


def _split(spec: str) -> tuple[str, ...]:
    argv = tuple(shlex.split(spec, posix=os.name != "nt"))
    if not argv:
        raise ValueError("A command cannot be empty.")
    return argv


@dataclass(frozen=True)
class CommandValidator:
    """Passes when the command exits 0. Runs without a shell."""

    name: str
    argv: tuple[str, ...]
    timeout: float = 1800.0

    @classmethod
    def parse(cls, spec: str) -> "CommandValidator":
        return cls(name=spec, argv=_split(spec))

    def run(self, project_root: Path, claim: Claim) -> ValidationResult:
        try:
            proc = subprocess.run(list(self.argv), cwd=str(project_root), capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=self.timeout,
                                  stdin=subprocess.DEVNULL, env=_task_env(claim))
        except subprocess.TimeoutExpired:
            return ValidationResult(self.name, False, f"timed out after {self.timeout:.0f}s")
        except OSError as exc:
            return ValidationResult(self.name, False, f"could not start: {exc}")
        output = (proc.stdout + proc.stderr)[-_TAIL:]
        return ValidationResult(self.name, proc.returncode == 0, f"exit {proc.returncode}\n{output}")


@dataclass(frozen=True)
class WorkResult:
    ref: str
    execution_id: str
    agent: str
    run_id: str | None
    state: str
    problem: str | None


class Heartbeat:
    """Renews a lease from its own thread and SQLite connection."""

    def __init__(self, db_path: Path, execution_id: str, executor: str, lease_seconds: float,
                 interval: float | None = None) -> None:
        self.args = (db_path, execution_id, executor, lease_seconds)
        self.interval = interval if interval is not None else max(1.0, lease_seconds / 3)
        self.stop = threading.Event()
        self.lost = threading.Event()
        self.beats = 0
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        db_path, execution_id, executor, lease_seconds = self.args
        with Store(db_path) as store:
            engine = Orchestrator(store)
            while not self.stop.wait(self.interval):
                try:
                    engine.heartbeat(execution_id, executor, lease_seconds=lease_seconds)
                    self.beats += 1
                except OrchestratorError:
                    self.lost.set()          # cancelled or expired: the result will be discarded
                    return

    def __enter__(self) -> "Heartbeat":
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop.set()
        self.thread.join(timeout=30)


def _speckit_evidence(engine: Orchestrator, root: Path, claim: Claim, run_id: str | None,
                      run_status: RunStatus, run_error: str | None) -> tuple[int | None, dict[str, Any], str | None]:
    """Exit code and evidence from the bridge report. Run status alone proves nothing."""
    inbox = read_inbox(root)
    engine.store.ingest_reports(inbox.reports)
    finished = [r for r in inbox.reports if r.run_id == run_id and r.event == "task_finished"
                and r.task_id == claim.external_ref]
    evidence: dict[str, Any] = {"run_status": run_status.value, "run_id": run_id}
    if run_status is RunStatus.PAUSED:
        return None, evidence, "the task workflow paused waiting for input"
    if not finished:
        return None, evidence, run_error or "no execution report from the bridge for this run"
    step = finished[-1].evidence.get("implement", {})
    evidence["implement"] = step
    exit_code = step.get("exit_code")
    if step.get("status") != "completed":
        return (exit_code if isinstance(exit_code, int) and exit_code != 0 else 1), evidence, \
            f"agent step {step.get('status', 'missing')}"
    return (exit_code if isinstance(exit_code, int) else 0), evidence, None


def _run_command_agent(root: Path, claim: Claim, command: str, timeout: float
                       ) -> tuple[int | None, dict[str, Any], str | None, str]:
    log_rel = (LOG_DIR / f"{claim.execution_id}.log").as_posix()
    log_path = root / log_rel
    log_path.parent.mkdir(parents=True, exist_ok=True)
    argv = _split(command)
    try:
        with open(log_path, "w", encoding="utf-8") as log:
            proc = subprocess.run(list(argv), cwd=str(root), stdout=log, stderr=subprocess.STDOUT,
                                  stdin=subprocess.DEVNULL, timeout=timeout, env=_task_env(claim))
    except subprocess.TimeoutExpired:
        return None, {"command": command}, f"command timed out after {timeout:.0f}s", log_rel
    except OSError as exc:
        return None, {"command": command}, f"command could not start: {exc}", log_rel
    error = None if proc.returncode == 0 else f"command exited {proc.returncode}"
    return proc.returncode, {"command": command, "exit_code": proc.returncode}, error, log_rel


def skill_validators(engine: Orchestrator, skill: str | None) -> list[Validator]:
    row = engine._one("SELECT validators_json FROM skill WHERE key = ?", (skill,)) if skill else None
    return [CommandValidator.parse(v) for v in json.loads(row["validators_json"])] if row else []


def execute_claim(engine: Orchestrator, adapter: SpecKitAdapter, root: Path, claim: Claim, *,
                  agent: Mapping[str, Any] | None, extra_validators: Sequence[Validator] = (),
                  integration: str = "auto", lease_seconds: float = 600,
                  heartbeat_interval: float | None = None) -> WorkResult:
    executor = agent["id"] if agent else None
    executor = executor or engine._one("SELECT executor FROM execution WHERE id = ?", (claim.execution_id,))["executor"]
    run_id = None
    with Heartbeat(engine.store.path, claim.execution_id, executor, lease_seconds, heartbeat_interval) as beat:

        def attach(run: str | None = None, log: str | None = None) -> None:
            # A task cancelled (or a lease expired) mid-run must not crash the
            # worker: note it and discard the result below.
            try:
                engine.attach_run(claim.execution_id, executor, run, log_path=log)
            except OrchestratorError as exc:
                if exc.code != "lease_lost":
                    raise
                beat.lost.set()

        from .intake import checkpoint_of, review_checkpoint, revision_inputs, unchanged_by_revision
        cp = checkpoint_of(engine, claim.task_id)
        try:
            if cp is not None:
                # A document checkpoint: no agent unless a reviewer asked for changes.
                exit_code, error = 0, None
                evidence: dict[str, Any] = {"checkpoint": cp["kind"], "feature": cp["feature"]}
                if claim.instructions:
                    chosen = (agent or {}).get("integration") or integration
                    outcome = adapter.run_stage(root, "revise",
                                                revision_inputs(root, cp, claim.instructions, chosen))
                    run_id = outcome.run_id
                    if run_id:
                        attach(run_id, f".specify/workflows/runs/{run_id}/log.jsonl")
                    evidence["revision_run"] = run_id
                    if outcome.status is not RunStatus.COMPLETED:
                        exit_code = 1
                        error = f"revision run {outcome.status.value}" + (f": {outcome.error}" if outcome.error else "")
                    elif unchanged_by_revision(root, cp):
                        exit_code, error = 1, "the revision did not change the documents"
            elif agent is not None and agent["kind"] == "command":
                exit_code, evidence, error, log_rel = _run_command_agent(root, claim, agent["command"],
                                                                         adapter.cli.timeout)
                attach(log=log_rel)
            else:
                chosen = (agent or {}).get("integration") or integration
                inputs = {"task_id": claim.external_ref, "integration": chosen}
                if claim.instructions:
                    inputs["instructions"] = f"Reviewer instructions for this attempt: {claim.instructions}"
                outcome = adapter.run_stage(root, "task", inputs)
                run_id = outcome.run_id
                if run_id:
                    attach(run_id, f".specify/workflows/runs/{run_id}/log.jsonl")
                exit_code, evidence, error = _speckit_evidence(engine, root, claim, run_id,
                                                               outcome.status, outcome.error)
        except AdapterError as exc:
            return _finish(engine, claim, executor, run_id, exit_code=None, validations=[],
                           error=f"{exc.code}: {exc}", retryable=exc.retryable,
                           evidence={"adapter_error": exc.code})
        if beat.lost.is_set():
            return WorkResult(claim.external_ref, claim.execution_id, executor, run_id, "discarded",
                              "lease lost during execution; result discarded")
        from .quality.service import task_validators
        project_id = engine._task_by_id(claim.task_id)["project_id"]
        if cp is not None:                  # the documents are the evidence, plus the stage's quality checks
            validators = list(task_validators(engine, project_id, claim.stage, executor))
            validations = [*review_checkpoint(engine, root, cp), *(v.run(root, claim) for v in validators)] \
                if exit_code == 0 else []
        else:
            validators = [*skill_validators(engine, claim.skill), *extra_validators,
                          *task_validators(engine, project_id, claim.stage, executor)]
            validations = [v.run(root, claim) for v in validators] if exit_code == 0 else []
        if beat.lost.is_set():
            return WorkResult(claim.external_ref, claim.execution_id, executor, run_id, "discarded",
                              "lease lost during execution; result discarded")
    return _finish(engine, claim, executor, run_id, exit_code=exit_code, validations=validations,
                   error=error, evidence=evidence)


def _finish(engine: Orchestrator, claim: Claim, executor: str, run_id: str | None, **kwargs: Any) -> WorkResult:
    try:
        state = engine.finish(claim.execution_id, executor, **kwargs)
    except OrchestratorError as exc:
        if exc.code != "lease_lost":
            raise
        return WorkResult(claim.external_ref, claim.execution_id, executor, run_id, "discarded", str(exc))
    validations = kwargs.get("validations") or []
    problem = None if state in (TaskState.COMPLETED, TaskState.AWAITING_APPROVAL) else (
        kwargs.get("error") or "; ".join(f"{v.name} failed" + (f" ({v.details[:300]})" if v.details else "")
                                         for v in validations if not v.passed) or None)
    return WorkResult(claim.external_ref, claim.execution_id, executor, run_id, state.value, problem)


class SpecKitWorker:
    """Single executor without a registry (Phase 2 mode): any ready task, one at a time."""

    def __init__(self, orchestrator: Orchestrator, adapter: SpecKitAdapter, *, project_root: Path,
                 project_id: str, executor: str, validators: Sequence[Validator],
                 integration: str = "auto", lease_seconds: float = 600,
                 heartbeat_interval: float | None = None) -> None:
        self.engine, self.adapter, self.root = orchestrator, adapter, Path(project_root)
        self.project_id, self.executor = project_id, executor
        self.validators, self.integration = list(validators), integration
        self.lease_seconds, self.heartbeat_interval = lease_seconds, heartbeat_interval

    def run_once(self) -> WorkResult | None:
        self.engine.expire_leases()
        claim = self.engine.claim(self.project_id, self.executor, lease_seconds=self.lease_seconds)
        if claim is None:
            return None
        return execute_claim(self.engine, self.adapter, self.root, claim, agent=None,
                             extra_validators=self.validators, integration=self.integration,
                             lease_seconds=self.lease_seconds, heartbeat_interval=self.heartbeat_interval)


class Dispatcher:
    """Assign ready tasks to the best eligible agents and run them in parallel.

    Tasks running in parallel share the project's working tree, so keep
    ``parallel`` at 1 unless the tasks touch different files (``[P]`` tasks in
    tasks.md are written that way). Per-task worktrees are not provided; see VALIDATION.md.
    """

    def __init__(self, db_path: Path, project_root: Path, project_id: str, *,
                 adapter_factory: Callable[[], SpecKitAdapter], extra_validators: Sequence[Validator] = (),
                 parallel: int = 1, lease_seconds: float = 600, heartbeat_interval: float | None = None,
                 clock: Callable[[], Any] | None = None) -> None:
        if parallel < 1:
            raise ValueError("parallel must be at least 1")
        self.db_path, self.root, self.project_id = Path(db_path), Path(project_root), project_id
        self.adapter_factory, self.extra = adapter_factory, list(extra_validators)
        self.parallel, self.lease_seconds, self.interval = parallel, lease_seconds, heartbeat_interval
        self.clock = clock

    def _job(self, claim: Claim, agent: dict[str, Any]) -> WorkResult:
        with Store(self.db_path) as store:
            engine = Orchestrator(store, clock=self.clock)
            return execute_claim(engine, self.adapter_factory(), self.root, claim, agent=agent,
                                 extra_validators=self.extra, lease_seconds=self.lease_seconds,
                                 heartbeat_interval=self.interval)

    def run(self, max_tasks: int = 1) -> list[WorkResult]:
        from .assignment import choose
        results: list[WorkResult] = []
        running: dict[Future, Claim] = {}
        started = 0
        with Store(self.db_path) as store, ThreadPoolExecutor(max_workers=self.parallel) as pool:
            engine = Orchestrator(store, clock=self.clock)
            while True:
                engine.expire_leases()
                while started < max_tasks and len(running) < self.parallel:
                    picked = choose(engine, self.project_id)
                    if picked is None:
                        break
                    task, agent, version = picked
                    claim = engine.claim(self.project_id, agent["id"], lease_seconds=self.lease_seconds,
                                         task_ref=task["id"], skill_version=version)
                    if claim is None:
                        break
                    running[pool.submit(self._job, claim, agent)] = claim
                    started += 1
                if not running:
                    break
                done, _ = wait(running, return_when=FIRST_COMPLETED)
                for future in done:
                    running.pop(future)
                    results.append(future.result())
        return results
