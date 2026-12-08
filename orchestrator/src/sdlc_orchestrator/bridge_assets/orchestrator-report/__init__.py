"""orchestrator-report: a Spec Kit workflow step that records execution evidence.

Installed into a target project with ``specify workflow step add
orchestrator-report --dev <dir>``. It runs inside the Spec Kit workflow
engine, so it may import ``specify_cli``; the orchestrator itself never does.

YAML::

    - id: report-finish
      type: orchestrator-report
      event: task_finished              # task_started | task_finished
      task_id: "{{ inputs.task_id }}"
      evidence_from: [implement]        # step IDs whose status to record

Each execution appends one JSON line to
``<project>/.specify/orchestrator/inbox/<run_id>.jsonl``. The record carries
what the engine observed (step status, exit code); it does not decide whether
the task is done. The orchestrator makes that call after running validators.

The step keeps no state on ``self``: the engine shares one instance across
threads. Spec Kit's resume is at-least-once, so a record can be written twice;
the orchestrator de-duplicates on (run_id, step_id, event).
"""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from specify_cli.workflows.base import StepBase, StepResult, StepStatus
from specify_cli.workflows.expressions import evaluate_expression

SCHEMA = 1
EVENTS = ("task_started", "task_finished")
INBOX = Path(".specify") / "orchestrator" / "inbox"
_TASK_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_WRITE_LOCK = threading.Lock()


class OrchestratorReportStep(StepBase):
    type_key = "orchestrator-report"

    def validate(self, config):
        errors = super().validate(config)
        event = config.get("event")
        if event not in EVENTS:
            errors.append(f"orchestrator-report 'event' must be one of {', '.join(EVENTS)}.")
        if not isinstance(config.get("task_id"), str) or not config.get("task_id"):
            errors.append("orchestrator-report requires a 'task_id' string.")
        evidence = config.get("evidence_from", [])
        if not isinstance(evidence, list) or not all(isinstance(s, str) and s for s in evidence):
            errors.append("orchestrator-report 'evidence_from' must be a list of step IDs.")
        return errors

    def execute(self, config, context):
        errors = self.validate(config)
        if errors:
            return StepResult(status=StepStatus.FAILED, error="; ".join(errors))
        if not context.project_root or not context.run_id or not _RUN_ID.match(context.run_id):
            return StepResult(status=StepStatus.FAILED,
                              error="orchestrator-report needs a project root and a valid run ID.")

        try:
            task_id = evaluate_expression(config["task_id"], context)
        except Exception as exc:  # expression errors are reported, never raised
            return StepResult(status=StepStatus.FAILED, error=f"task_id expression failed: {exc}")
        if not isinstance(task_id, str) or not _TASK_ID.match(task_id):
            return StepResult(status=StepStatus.FAILED,
                              error=f"task_id resolved to an invalid value: {task_id!r}")

        evidence = {}
        for step_id in config.get("evidence_from", []):
            recorded = (context.steps or {}).get(step_id)
            if not isinstance(recorded, dict):
                evidence[step_id] = {"status": "missing"}
                continue
            output = recorded.get("output") if isinstance(recorded.get("output"), dict) else {}
            exit_code = output.get("exit_code")
            evidence[step_id] = {
                "status": str(recorded.get("status", "unknown")),
                "exit_code": exit_code if isinstance(exit_code, int) else None,
            }

        record = {
            "schema": SCHEMA,
            "event": config["event"],
            "run_id": context.run_id,
            "step_id": config["id"],
            "task_id": task_id,
            "resumed": bool(getattr(context, "is_resume", False)),
            "at": datetime.now(timezone.utc).isoformat(),
            "evidence": evidence,
        }
        inbox = Path(context.project_root) / INBOX
        try:
            inbox.mkdir(parents=True, exist_ok=True)
            line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
            with _WRITE_LOCK, open(inbox / f"{context.run_id}.jsonl", "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            return StepResult(status=StepStatus.FAILED, error=f"Could not write report: {exc}")
        return StepResult(output={"recorded": True, "event": config["event"], "task_id": task_id})
