"""Run Spec Kit workflows through the ``specify`` CLI's JSON interface.

Only documented, machine-readable surfaces are used: ``specify workflow
run|resume|status --json``. The CLI prints one JSON object on stdout with
``run_id``, ``workflow_id``, ``status``, ``current_step_id`` and optional
``gate`` and ``error`` fields, and routes human diagnostics to stderr.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..envsafe import safe_environ
from ..ports import AdapterError, RunOutcome, RunStatus

_STATUS = {
    "created": RunStatus.RUNNING,
    "running": RunStatus.RUNNING,
    "paused": RunStatus.PAUSED,
    "completed": RunStatus.COMPLETED,
    "failed": RunStatus.FAILED,
    "aborted": RunStatus.ABORTED,
}
_STDERR_TAIL = 2000


class SpecifyCli:
    """Thin, timeout-bounded wrapper around the ``specify`` executable."""

    def __init__(self, executable: str | None = None, *, timeout: float = 3600.0,
                 env: Mapping[str, str] | None = None) -> None:
        self.executable = executable or os.environ.get("SDLC_SPECIFY_BIN") or "specify"
        self.timeout = timeout
        self.env = dict(env) if env is not None else None

    def _resolve(self) -> str:
        found = shutil.which(self.executable)
        if not found:
            raise AdapterError("specify_not_found",
                               f"The Spec Kit CLI ({self.executable!r}) is not on PATH.")
        return found

    def call(self, project_root: Path, args: Sequence[str]) -> tuple[int, str, str]:
        argv = [self._resolve(), *args]
        env = safe_environ(self.env)
        try:
            proc = subprocess.run(
                argv, cwd=str(project_root), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=self.timeout, env=env,
                stdin=subprocess.DEVNULL,   # never let a gate block on a prompt
            )
        except subprocess.TimeoutExpired as exc:
            raise AdapterError("specify_timeout",
                               f"specify {' '.join(args[:2])} exceeded {self.timeout:.0f}s.",
                               retryable=True) from exc
        except OSError as exc:
            raise AdapterError("specify_unavailable", str(exc), retryable=True) from exc
        return proc.returncode, proc.stdout, proc.stderr

    def json_call(self, project_root: Path, args: Sequence[str]) -> RunOutcome:
        code, out, err = self.call(project_root, args)
        payload = _parse_payload(out)
        if payload is None:
            raise AdapterError(
                "specify_bad_output",
                f"specify {' '.join(args[:2])} exited {code} without a JSON result.",
                retryable=False,
                details={"exit_code": code, "stderr_tail": err[-_STDERR_TAIL:]},
            )
        return to_outcome(payload)


def _parse_payload(stdout: str) -> dict[str, Any] | None:
    text = stdout.strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # Tolerate stray lines before the object; the JSON object is last.
        start = text.rfind("\n{")
        if start < 0:
            return None
        try:
            data = json.loads(text[start + 1:])
        except json.JSONDecodeError:
            return None
    return data if isinstance(data, dict) else None


def to_outcome(payload: Mapping[str, Any]) -> RunOutcome:
    raw_status = payload.get("status")
    status = _STATUS.get(raw_status, RunStatus.UNKNOWN) if isinstance(raw_status, str) else RunStatus.UNKNOWN
    gate = payload.get("gate")
    return RunOutcome(
        run_id=_str_or_none(payload.get("run_id")),
        workflow_id=_str_or_none(payload.get("workflow_id")),
        status=status,
        current_step_id=_str_or_none(payload.get("current_step_id")),
        error=_str_or_none(payload.get("error")),
        gate=gate if isinstance(gate, dict) else None,
        raw=dict(payload),
    )


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def input_args(inputs: Mapping[str, str] | None) -> list[str]:
    args: list[str] = []
    for key, value in (inputs or {}).items():
        if not key or "=" in key or not key.replace("_", "").replace("-", "").isalnum():
            raise AdapterError("invalid_input_name", f"Invalid workflow input name: {key!r}")
        if not isinstance(value, str):
            raise AdapterError("invalid_input_value", f"Input {key!r} must be a string.")
        args += ["--input", f"{key}={value}"]
    return args


class WorkflowRunner:
    def __init__(self, cli: SpecifyCli | None = None) -> None:
        self.cli = cli or SpecifyCli()

    def run(self, project_root: Path, workflow: str,
            inputs: Mapping[str, str] | None = None) -> RunOutcome:
        return self.cli.json_call(project_root, ["workflow", "run", workflow, *input_args(inputs), "--json"])

    def resume(self, project_root: Path, run_id: str,
               inputs: Mapping[str, str] | None = None) -> RunOutcome:
        return self.cli.json_call(project_root, ["workflow", "resume", run_id, *input_args(inputs), "--json"])

    def status(self, project_root: Path, run_id: str) -> RunOutcome:
        return self.cli.json_call(project_root, ["workflow", "status", run_id, "--json"])
