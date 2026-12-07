"""Orchestration domain: task states, allowed transitions and SDLC stages.

The orchestrator is the only writer of task state. Nothing here reads status
from generated documents or from what an agent says about its own work.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class TaskState(str, Enum):
    NOT_STARTED = "not_started"        # imported; its stage is not released yet
    PENDING = "pending"                # released; waiting on dependencies
    READY = "ready"                    # dependencies done; can be claimed
    IN_PROGRESS = "in_progress"        # an executor holds the lease
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    BLOCKED = "blocked"                # a dependency failed, was cancelled or is blocked
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


S = TaskState

#: from-state -> states it may move to. Anything else is refused.
TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    S.NOT_STARTED: frozenset({S.PENDING, S.SKIPPED, S.CANCELLED}),
    S.PENDING: frozenset({S.READY, S.BLOCKED, S.SKIPPED, S.CANCELLED}),
    S.READY: frozenset({S.IN_PROGRESS, S.PENDING, S.BLOCKED, S.SKIPPED, S.CANCELLED}),
    S.IN_PROGRESS: frozenset({S.AWAITING_APPROVAL, S.COMPLETED, S.READY, S.FAILED, S.CANCELLED}),
    S.AWAITING_APPROVAL: frozenset({S.COMPLETED, S.FAILED, S.READY, S.CANCELLED}),
    S.COMPLETED: frozenset(),
    S.FAILED: frozenset({S.PENDING, S.SKIPPED, S.CANCELLED}),
    S.BLOCKED: frozenset({S.PENDING, S.READY, S.SKIPPED, S.CANCELLED}),
    S.SKIPPED: frozenset({S.PENDING}),
    S.CANCELLED: frozenset({S.PENDING, S.NOT_STARTED}),   # restart
}

#: States that satisfy a dependency.
DONE = frozenset({S.COMPLETED, S.SKIPPED})
#: States of a dependency that block its dependents.
BLOCKING = frozenset({S.FAILED, S.BLOCKED, S.CANCELLED})
#: States the readiness pass may move between.
SCHEDULABLE = frozenset({S.PENDING, S.READY, S.BLOCKED})
#: States a project cancel moves to CANCELLED.
OPEN = frozenset(set(S) - {S.COMPLETED, S.SKIPPED, S.CANCELLED})


def can_transition(source: TaskState, target: TaskState) -> bool:
    return target in TRANSITIONS[source]


@dataclass(frozen=True)
class StageDef:
    key: str
    name: str
    ordinal: int
    prerequisites: tuple[str, ...]
    approve_each_task: bool          # every task stops at Awaiting approval


#: The default SDLC workflow definition. Unit testing and CI/CD start once
#: development planning is done, so they run alongside implementation.
STAGES: tuple[StageDef, ...] = (
    StageDef("requirements", "Requirements & Discovery", 1, (), True),
    StageDef("specification", "Specification & Documentation", 2, ("requirements",), True),
    StageDef("ux", "UI/UX Design", 3, ("specification",), True),
    StageDef("architecture", "Architecture & Technical Planning", 4, ("specification",), True),
    StageDef("planning", "Development Planning", 5, ("architecture", "ux"), True),
    StageDef("implementation", "Implementation", 6, ("planning",), False),
    StageDef("unit_testing", "Unit Testing", 7, ("planning",), False),
    StageDef("integration_testing", "Integration & Functional Testing", 8, ("implementation", "unit_testing"), False),
    StageDef("security_performance", "Security & Performance Testing", 9, ("integration_testing",), False),
    StageDef("cicd", "CI/CD Configuration", 10, ("planning",), False),
    StageDef("staging_uat", "Staging & User Acceptance Testing", 11, ("security_performance", "cicd"), True),
    StageDef("production", "Production Deployment", 12, ("staging_uat",), True),
    StageDef("maintenance", "Post-release Monitoring & Maintenance", 13, ("production",), False),
)
STAGE_BY_KEY = {s.key: s for s in STAGES}

PRIORITIES = ("P1", "P2", "P3")


class ProjectState(str, Enum):
    RUNNING = "running"
    PAUSED = "paused"
    CANCELLED = "cancelled"


class Decision(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"
    REQUEST_CHANGES = "request_changes"


class OrchestratorError(RuntimeError):
    """An expected refusal. ``code`` is stable and machine-readable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ValidationResult:
    name: str
    passed: bool
    details: str = ""
