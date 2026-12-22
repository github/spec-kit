"""Public resume ownership, collected without private lock symbols.

The same oracle applies to the upstream baseline and Revision J. The first
``WorkflowEngine.resume`` is held after the real ``RunState.load`` returns
and before that caller mutates or persists state. A second resume of the
same run starts while that caller is suspended. A different run must finish
during the suspension. Upstream lets the second caller execute the same
run. Revision J refuses that caller with the existing ownership error.
The first caller is released in a ``finally`` block. A completion
event is followed by a bounded join before that worker is treated as
terminated. Only workers that started are joined. A release-file
failure does not skip those joins or replace the original failure.

The module logs the counts and outcomes it actually observed. It does not
emit a fixed success line.

Reproduction
------------

Use this file byte for byte on each source. Create a separate editable
environment for each source (``python -m venv .venv``, then
``pip install -e ".[test]"``). Point that environment at that source only.
From the source, run this module by itself. That invokes public
``WorkflowEngine.resume`` and does not import the private lock modules::

    python -m pytest tests/workflows/test_resume_public_regression.py --log-cli-level=INFO

On Windows the interpreter is ``.venv\\Scripts\\python.exe``.
``--log-cli-level=INFO`` turns on pytest's live logging. The
``public-resume-regression`` line prints the same-run effect count, the
distinct-run effect count, the competing resume outcome, the ownership
refusal result, and whether the other run completed while the first resume
stayed suspended.

Negative outcome, on upstream without the ownership change: collection
succeeds, the same run records more than one effect, the competing resume
is not refused, and pytest exits nonzero on the same-run effect assertion.

Positive outcome, on the tree that refuses a second owner: collection
succeeds, the same run records one effect, the competing resume is an
``OSError`` whose text contains ``already held``, the other run completed
while the first resume stayed suspended, and pytest exits 0.
"""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from specify_cli.workflows.base import RunStatus
from specify_cli.workflows.engine import RunState, WorkflowDefinition, WorkflowEngine

logger = logging.getLogger(__name__)

# Observation waits stay inside this bound. The in-load wait is only a
# backstop so ``finally`` releases the caller before the backstop fires.
_OBSERVE_SECONDS = 20.0
_HOLD_BACKSTOP_SECONDS = 45.0


def _pause_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    from specify_cli.workflows.step import gate as gate_module

    monkeypatch.setattr(
        gate_module,
        "sys",
        SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: False)),
    )


def _definition(log: Path, release: Path) -> WorkflowDefinition:
    command = f'"{sys.executable}" "{log.parent / "effect.py"}" "{log}" "{release}"'
    return WorkflowDefinition(
        {
            "workflow": {"id": "resume-lock", "name": "Resume lock"},
            "inputs": {"verdict": {"type": "string", "default": ""}},
            "steps": [
                {
                    "id": "review",
                    "type": "gate",
                    "message": "hold",
                    "verdict_input": "verdict",
                    "options": ["approve", "reject"],
                },
                {"id": "effect", "type": "shell", "run": command, "timeout": 45},
            ],
        }
    )


def _write_effect(project: Path) -> None:
    script = project / "effect.py"
    script.write_text(
        "\n".join(
            [
                "import os, sys, time",
                "from pathlib import Path",
                "log = Path(sys.argv[1])",
                "release = Path(sys.argv[2])",
                "with log.open('a', encoding='utf-8') as handle:",
                "    handle.write(str(os.getpid()))",
                "    handle.write(chr(10))",
                "deadline = time.time() + 30",
                "while not release.exists():",
                "    if time.time() > deadline:",
                "        raise SystemExit('release timeout')",
                "    time.sleep(0.02)",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line]


def _observed_outcome(value: object) -> str:
    """Format the competing resume result this process recorded."""
    if isinstance(value, RunState):
        return f"RunState:{value.status.name}"
    if isinstance(value, BaseException):
        return f"{type(value).__name__}:{value}"
    if value is None:
        return "absent"
    return type(value).__name__


def _ownership_refusal(value: object) -> str:
    """Format an ownership OSError, or none when resume was not refused."""
    if isinstance(value, OSError):
        return f"{type(value).__name__}:{value}"
    return "none"


class _PausedLoadBarrier:
    """Hold the first same-run ``RunState.load`` after the real load returns.

    Later loads of that run, and every load of another run, return immediately.
    The wrapper returns the object ``RunState.load`` produced. It does not
    mutate that object or replace the ownership decision.
    """

    def __init__(self) -> None:
        self.suspended = threading.Event()
        self.release = threading.Event()
        self._guard = threading.Lock()
        self._holding = False
        self.first_status: RunStatus | None = None
        self.second_status: RunStatus | None = None
        self._original = RunState.load.__func__

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        barrier = self
        original = self._original

        def load(cls: type[RunState], run_id: str, project_root: Path) -> RunState:
            state = original(cls, run_id, project_root)
            if run_id != "run-a":
                return state
            hold = False
            with barrier._guard:
                if not barrier._holding:
                    barrier._holding = True
                    barrier.first_status = state.status
                    hold = True
                else:
                    barrier.second_status = state.status
            if not hold:
                return state
            barrier.suspended.set()
            if not barrier.release.wait(_HOLD_BACKSTOP_SECONDS):
                raise TimeoutError("paused-load release backstop expired")
            return state

        monkeypatch.setattr(RunState, "load", classmethod(load))


def test_public_resume_rejects_a_second_owner_and_allows_another_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One owner per run, and a different run may finish while that owner is suspended."""
    project = tmp_path / "project"
    project.mkdir()
    release = project / "release"
    log_a = project / "a.log"
    log_b = project / "b.log"
    _write_effect(project)
    _pause_gate(monkeypatch)
    for run_id, log in (("run-a", log_a), ("run-b", log_b)):
        state = WorkflowEngine(project).execute(
            _definition(log, release), run_id=run_id
        )
        assert state.status is RunStatus.PAUSED

    errors: list[BaseException] = []
    outcomes: dict[str, object] = {}
    finished = {
        slot: threading.Event() for slot in ("first", "second", "other")
    }
    recorded = threading.Lock()

    def resume(slot: str, run_id: str) -> None:
        try:
            resumed = WorkflowEngine(project).resume(run_id, {"verdict": "approve"})
            with recorded:
                outcomes[slot] = resumed
        except BaseException as exc:  # noqa: BLE001 - the oracle records the rejection
            with recorded:
                errors.append(exc)
                outcomes[slot] = exc
        finally:
            finished[slot].set()

    barrier = _PausedLoadBarrier()
    barrier.install(monkeypatch)
    threads = {
        "first": threading.Thread(
            target=resume, args=("first", "run-a"), name="first-a"
        ),
        "second": threading.Thread(
            target=resume, args=("second", "run-a"), name="second-a"
        ),
        "other": threading.Thread(
            target=resume, args=("other", "run-b"), name="run-b"
        ),
    }
    started: list[threading.Thread] = []
    effects_while_held: list[str] = []
    other_completed_while_held = False
    try:
        threads["first"].start()
        started.append(threads["first"])
        assert barrier.suspended.wait(_OBSERVE_SECONDS), (
            "first resume did not return from RunState.load"
        )
        assert barrier.first_status is RunStatus.PAUSED
        assert _lines(log_a) == []
        release.write_text("go", encoding="utf-8")
        threads["second"].start()
        started.append(threads["second"])
        threads["other"].start()
        started.append(threads["other"])
        assert finished["second"].wait(_OBSERVE_SECONDS), (
            "second resume did not finish"
        )
        assert finished["other"].wait(_OBSERVE_SECONDS), (
            "different run did not finish"
        )
        # The finished event is set before that worker thread terminates.
        threads["second"].join(_OBSERVE_SECONDS)
        threads["other"].join(_OBSERVE_SECONDS)
        other = outcomes.get("other")
        effects_while_held = _lines(log_a)
        other_completed_while_held = (
            threads["first"].is_alive()
            and not barrier.release.is_set()
            and not threads["second"].is_alive()
            and not threads["other"].is_alive()
            and isinstance(other, RunState)
            and other.status is RunStatus.COMPLETED
            and len(_lines(log_b)) == 1
        )
    finally:
        pending = sys.exc_info()[1]
        cleanup_error: BaseException | None = None
        try:
            barrier.release.set()
        except BaseException as exc:  # noqa: BLE001 - cleanup must not mask the original failure
            cleanup_error = exc
        try:
            release.write_text("go", encoding="utf-8")
        except BaseException as exc:  # noqa: BLE001 - cleanup must not mask the original failure
            if cleanup_error is None:
                cleanup_error = exc
        for thread in started:
            try:
                thread.join(_OBSERVE_SECONDS)
            except BaseException as exc:  # noqa: BLE001 - cleanup must not mask the original failure
                if cleanup_error is None:
                    cleanup_error = exc
        if pending is None and cleanup_error is not None:
            raise cleanup_error

    same_run_effects = _lines(log_a)
    distinct_run_effects = _lines(log_b)
    competing = outcomes.get("second")
    logger.info(
        "public-resume-regression same_run_effect_count=%s same_run_effects=%s "
        "distinct_run_effect_count=%s distinct_run_effects=%s "
        "competing_resume_outcome=%s ownership_refusal=%s "
        "other_completed_while_first_suspended=%s",
        len(same_run_effects),
        same_run_effects,
        len(distinct_run_effects),
        distinct_run_effects,
        _observed_outcome(competing),
        _ownership_refusal(competing),
        other_completed_while_held,
    )

    observed = {key: type(value).__name__ for key, value in outcomes.items()}
    assert other_completed_while_held, (
        "different run did not complete while the first resume stayed suspended: "
        f"b={_lines(log_b)!r} outcomes={observed!r} errors={errors!r}"
    )
    effects_a = _lines(log_a)
    assert len(effects_a) == 1, (
        "duplicate same-run execution: "
        f"run-a effects={effects_a!r} while_held={effects_while_held!r} "
        f"second={type(outcomes.get('second')).__name__} "
        f"second_status={barrier.second_status!r} errors={errors!r}"
    )
    assert len(_lines(log_b)) == 1
    second = outcomes["second"]
    assert isinstance(second, OSError)
    assert "already held" in str(second)
    assert [type(exc).__name__ for exc in errors] == ["OSError"]
    first = outcomes["first"]
    assert isinstance(first, RunState)
    assert first.status is RunStatus.COMPLETED
    for thread in threads.values():
        assert not thread.is_alive()
