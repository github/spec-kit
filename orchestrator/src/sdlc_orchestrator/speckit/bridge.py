"""Install the bridge into a Spec Kit project and read what it reports.

Installation uses Spec Kit's own supported commands, so nothing in Spec Kit is
patched:

* ``specify workflow step add orchestrator-report --dev <dir>``
* ``specify workflow add <dir> --dev``
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from ..ports import AdapterError, ExecutionReport
from .features import require_project
from .runner import SpecifyCli

STEP_ID = "orchestrator-report"
WORKFLOW_ID = "orchestrated-task"
PLAN_WORKFLOW_ID = "orchestrated-plan"
REVISE_WORKFLOW_ID = "orchestrated-revise"
WORKFLOW_IDS = (WORKFLOW_ID, PLAN_WORKFLOW_ID, REVISE_WORKFLOW_ID)
INBOX = Path(".specify") / "orchestrator" / "inbox"
MAX_LINE_BYTES = 64 * 1024


@dataclass(frozen=True)
class InstallResult:
    step: str                      # installed | updated
    workflow: str                  # the task workflow: installed | already_installed | updated
    workflows: dict[str, str] = field(default_factory=dict)   # every bridge workflow -> the same states


def _asset_dir(name: str) -> Path:
    path = Path(str(resources.files("sdlc_orchestrator") / "bridge_assets" / name))
    if not path.is_dir():
        raise AdapterError("bridge_assets_missing", f"Bridge asset {name!r} is not packaged.")
    return path


def _declared_version(workflow_yml: Path) -> str | None:
    """The ``workflow.version`` of a workflow file (first ``version:`` under ``workflow:``)."""
    if not workflow_yml.is_file():
        return None
    in_workflow = False
    for line in workflow_yml.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("workflow:"):
            in_workflow = True
        elif in_workflow and line and not line.startswith(" "):
            break
        elif in_workflow and (m := re.match(r'^\s+version:\s*"?([^"\s]+)"?\s*$', line)):
            return m.group(1)
    return None


def install_bridge(project_root: Path, cli: SpecifyCli | None = None) -> InstallResult:
    """Install or update the report step and every bridge workflow. Safe to re-run."""
    root = require_project(project_root)
    cli = cli or SpecifyCli(timeout=300)

    step_existed = (root / ".specify" / "workflows" / "steps" / STEP_ID).is_dir()
    args = ["workflow", "step", "add", STEP_ID, "--dev", str(_asset_dir(STEP_ID))]
    if step_existed:
        args.append("--force")
    code, _out, err = cli.call(root, args)
    if code != 0:
        raise AdapterError("bridge_step_install_failed",
                           "Installing the orchestrator-report step failed.",
                           details={"stderr_tail": err[-2000:]})

    states: dict[str, str] = {}
    for workflow_id in WORKFLOW_IDS:
        asset = _asset_dir(workflow_id)
        installed = root / ".specify" / "workflows" / workflow_id
        state = "installed"
        if installed.is_dir():
            if _declared_version(installed / "workflow.yml") == _declared_version(asset / "workflow.yml"):
                states[workflow_id] = "already_installed"
                continue
            code, _out, err = cli.call(root, ["workflow", "remove", workflow_id])
            if code != 0:
                raise AdapterError("bridge_workflow_update_failed", f"Removing the old {workflow_id} failed.",
                                   details={"stderr_tail": err[-2000:]})
            state = "updated"
        code, _out, err = cli.call(root, ["workflow", "add", str(asset), "--dev"])
        if code != 0:
            raise AdapterError("bridge_workflow_install_failed", f"Installing the {workflow_id} workflow failed.",
                               details={"stderr_tail": err[-2000:]})
        states[workflow_id] = state
    return InstallResult(step="updated" if step_existed else "installed", workflow=states[WORKFLOW_ID],
                         workflows=states)


@dataclass
class InboxRead:
    reports: list[ExecutionReport] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def read_inbox(project_root: Path) -> InboxRead:
    root = require_project(project_root)
    inbox = root / INBOX
    result = InboxRead()
    if not inbox.is_dir():
        return result
    for path in sorted(inbox.glob("*.jsonl")):
        if path.is_symlink():
            result.problems.append(f"{path.name}: symlink ignored")
            continue
        with path.open("rb") as fh:
            for lineno, raw in enumerate(fh, start=1):
                where = f"{path.name}:{lineno}"
                if len(raw) > MAX_LINE_BYTES:
                    result.problems.append(f"{where}: line too long")
                    continue
                if not raw.endswith(b"\n"):
                    # A writer may still be appending; pick it up next time.
                    continue
                report = _parse_report(raw, path.stem)
                if isinstance(report, str):
                    result.problems.append(f"{where}: {report}")
                else:
                    result.reports.append(report)
    return result


def _parse_report(raw: bytes, file_run_id: str) -> ExecutionReport | str:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "not valid JSON"
    if not isinstance(data, dict) or data.get("schema") != 1:
        return "unsupported record schema"
    fields = {k: data.get(k) for k in ("run_id", "step_id", "event", "task_id", "at")}
    if not all(isinstance(v, str) and v for v in fields.values()):
        return "missing required fields"
    if fields["run_id"] != file_run_id:
        return "run_id does not match file name"
    if fields["event"] not in ("task_started", "task_finished"):
        return f"unknown event {fields['event']!r}"
    evidence = data.get("evidence")
    return ExecutionReport(
        run_id=fields["run_id"], step_id=fields["step_id"], event=fields["event"],
        task_id=fields["task_id"], at=fields["at"], resumed=bool(data.get("resumed")),
        evidence=evidence if isinstance(evidence, dict) else {},
    )
