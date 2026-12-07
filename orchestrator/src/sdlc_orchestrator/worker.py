"""Execute claimed tasks through Spec Kit and report verified results.

One worker iteration:

1. claim the next ready task (a lease, so a crash is recovered later);
2. run Spec Kit's ``orchestrated-task`` workflow for that one task;
3. read the bridge's ``task_finished`` evidence for that run;
4. run the validators, only when the agent step exited cleanly;
5. hand everything to the engine, which decides the task's next state.

Validators are commands run by the orchestrator, not by the agent's own
workflow, so an agent session cannot vouch for itself. Phase 3 replaces the
single executor with agent and skill assignment and adds a heartbeat thread
for runs longer than the lease.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, Sequence

from .domain import TaskState, ValidationResult
from .engine import Claim, Orchestrator
from .ports import AdapterError, RunStatus
from .speckit import SpecKitAdapter
from .speckit.bridge import read_inbox

_TAIL = 4000


class Validator(Protocol):
    name: str

    def run(self, project_root: Path, claim: Claim) -> ValidationResult: ...


@dataclass(frozen=True)
class CommandValidator:
    """Passes when the command exits 0. Runs without a shell."""

    name: str
    argv: tuple[str, ...]
    timeout: float = 1800.0

    @classmethod
    def parse(cls, spec: str) -> "CommandValidator":
        argv = tuple(shlex.split(spec, posix=os.name != "nt"))
        if not argv:
            raise ValueError("A validator command cannot be empty.")
        return cls(name=spec, argv=argv)

    def run(self, project_root: Path, claim: Claim) -> ValidationResult:
        env = {**os.environ, "SDLC_TASK_REF": claim.external_ref, "SDLC_TASK_ID": claim.task_id}
        try:
            proc = subprocess.run(list(self.argv), cwd=str(project_root), capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=self.timeout,
                                  stdin=subprocess.DEVNULL, env=env)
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
    run_id: str | None
    state: str
    problem: str | None


class SpecKitWorker:
    def __init__(self, orchestrator: Orchestrator, adapter: SpecKitAdapter, *, project_root: Path,
                 project_id: str, executor: str, validators: Sequence[Validator],
                 integration: str = "auto", lease_seconds: float | None = None) -> None:
        self.engine = orchestrator
        self.adapter = adapter
        self.root = Path(project_root)
        self.project_id = project_id
        self.executor = executor
        self.validators = list(validators)
        self.integration = integration
        # Without a heartbeat thread the lease must outlast the longest run.
        self.lease_seconds = lease_seconds or adapter.cli.timeout + 300

    def run_once(self) -> WorkResult | None:
        self.engine.expire_leases()
        claim = self.engine.claim(self.project_id, self.executor, lease_seconds=self.lease_seconds)
        if claim is None:
            return None
        run_id = None
        try:
            outcome = self.adapter.run_stage(self.root, "task",
                                             {"task_id": claim.external_ref, "integration": self.integration})
            run_id = outcome.run_id
            if run_id:
                self.engine.attach_run(claim.execution_id, self.executor, run_id)
            exit_code, evidence, error = self._evidence(claim, run_id, outcome.status, outcome.error)
        except AdapterError as exc:
            state = self.engine.finish(claim.execution_id, self.executor, exit_code=None, validations=[],
                                       error=f"{exc.code}: {exc}", retryable=exc.retryable,
                                       evidence={"adapter_error": exc.code})
            return WorkResult(claim.external_ref, claim.execution_id, run_id, state.value, str(exc))

        validations = ([v.run(self.root, claim) for v in self.validators] if exit_code == 0 else [])
        state = self.engine.finish(claim.execution_id, self.executor, exit_code=exit_code,
                                   validations=validations, evidence=evidence, error=error)
        problem = None if state in (TaskState.COMPLETED, TaskState.AWAITING_APPROVAL) else (
            error or "; ".join(f"{v.name} failed" for v in validations if not v.passed) or None)
        return WorkResult(claim.external_ref, claim.execution_id, run_id, state.value, problem)

    def _evidence(self, claim: Claim, run_id: str | None, run_status: RunStatus,
                  run_error: str | None) -> tuple[int | None, dict[str, Any], str | None]:
        """Exit code and evidence from the bridge report. Run status alone proves nothing."""
        inbox = read_inbox(self.root)
        self.engine.store.ingest_reports(inbox.reports)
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
