"""Public resume ownership, collected without private lock symbols.

The same oracle applies to the upstream baseline and this tree. A second
``WorkflowEngine.resume`` of one run is rejected. A different run may
enter while that owner still holds the run.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from specify_cli.workflows.base import RunStatus
from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine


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


def test_public_resume_rejects_a_second_owner_and_allows_another_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One owner per run, and a different run may proceed at the same time."""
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
    recorded = threading.Lock()

    def resume(run_id: str) -> None:
        try:
            WorkflowEngine(project).resume(run_id, {"verdict": "approve"})
        except BaseException as exc:  # noqa: BLE001 - the oracle records the rejection
            with recorded:
                errors.append(exc)

    threads = [
        threading.Thread(target=resume, args=("run-a",)),
        threading.Thread(target=resume, args=("run-a",)),
        threading.Thread(target=resume, args=("run-b",)),
    ]
    for thread in threads:
        thread.start()
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            with recorded:
                rejected = [
                    exc for exc in errors
                    if isinstance(exc, OSError) and "already held" in str(exc)
                ]
            if _lines(log_a) and _lines(log_b) and rejected:
                break
            time.sleep(0.02)
        else:
            with recorded:
                seen = list(errors)
            pytest.fail(
                f"oracle not reached: a={_lines(log_a)!r} b={_lines(log_b)!r} errors={seen!r}"
            )
    finally:
        release.write_text("go", encoding="utf-8")
        for thread in threads:
            thread.join(20)

    with recorded:
        seen = list(errors)
    assert [type(exc).__name__ for exc in seen] == ["OSError"]
    assert "already held" in str(seen[0])
    assert len(_lines(log_a)) == 1
    assert len(_lines(log_b)) == 1
    for thread in threads:
        assert not thread.is_alive()
