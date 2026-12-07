"""Ports: the interfaces the orchestration core depends on.

The core never imports a specification framework directly. Spec Kit is one
implementation of :class:`SpecProvider` (see ``sdlc_orchestrator.speckit``);
another framework can be supported by implementing the same protocol.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable


class AdapterError(RuntimeError):
    """An expected failure while talking to an external tool.

    ``code`` is stable and machine-readable; ``retryable`` tells the
    orchestrator whether retrying the same request could succeed.
    """

    def __init__(self, code: str, message: str, *, retryable: bool = False,
                 details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.details = dict(details or {})


@dataclass(frozen=True)
class ArtifactRef:
    """A generated document, identified by path and content hash."""

    path: str          # POSIX path relative to the project root
    kind: str          # spec, plan, tasks, research, data_model, contract, ...
    sha256: str
    size: int
    feature: str | None = None


@dataclass(frozen=True)
class ImportedTask:
    """A task read from a provider's task list. Carries no execution status."""

    external_id: str                  # e.g. "T012"
    title: str
    phase: str
    phase_index: int
    parallel: bool
    story: str | None
    depends_on: tuple[str, ...]
    paths: tuple[str, ...]
    line: int
    # The document claims the task is done (a ticked checkbox). This is a
    # hint shown to people only; it never sets orchestrator task state.
    claimed_done: bool = False


@dataclass(frozen=True)
class ParseIssue:
    line: int
    code: str
    message: str


@dataclass(frozen=True)
class TaskImport:
    source: ArtifactRef
    tasks: tuple[ImportedTask, ...]
    issues: tuple[ParseIssue, ...] = ()


class RunStatus(str, Enum):
    """Provider-neutral workflow run status."""

    RUNNING = "running"
    PAUSED = "paused"           # waiting on a gate or other input
    COMPLETED = "completed"
    FAILED = "failed"
    ABORTED = "aborted"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class RunOutcome:
    run_id: str | None
    workflow_id: str | None
    status: RunStatus
    current_step_id: str | None = None
    error: str | None = None
    gate: Mapping[str, Any] | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExecutionReport:
    """What a bridge step observed during a run. Evidence, not a verdict."""

    run_id: str
    step_id: str
    event: str
    task_id: str
    at: str
    resumed: bool
    evidence: dict[str, Any]

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.run_id, self.step_id, self.event)


@runtime_checkable
class SpecProvider(Protocol):
    """What the orchestrator needs from a specification framework."""

    name: str

    def list_features(self, project_root: Path) -> Sequence[str]:
        """Feature identifiers known in the project, oldest first."""

    def scan_artifacts(self, project_root: Path, feature: str) -> Sequence[ArtifactRef]:
        """Every generated document for one feature, with content hashes."""

    def import_tasks(self, project_root: Path, feature: str) -> TaskImport:
        """Parse the feature's task list into tasks and dependencies."""

    def run_stage(self, project_root: Path, stage: str,
                  inputs: Mapping[str, str]) -> RunOutcome:
        """Start a provider workflow for a spec stage (specify, plan, tasks...)."""

    def resume(self, project_root: Path, run_id: str,
               inputs: Mapping[str, str] | None = None) -> RunOutcome:
        """Resume a paused run, for example after an approval decision."""

    def status(self, project_root: Path, run_id: str) -> RunOutcome:
        """Current state of a provider run."""
