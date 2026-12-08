"""Spec Kit implementation of the :class:`SpecProvider` port."""

from __future__ import annotations

from pathlib import Path
from typing import Mapping

from ..ports import AdapterError, RunOutcome, TaskImport
from . import features
from .runner import SpecifyCli, WorkflowRunner
from .tasks_import import parse_tasks

# Orchestrator stage -> Spec Kit workflow ID. ``full_cycle`` is Spec Kit's
# bundled specify -> plan -> tasks -> implement workflow with review gates;
# ``plan`` is the bridge workflow that stops after tasks (the orchestrator
# then runs each task); ``task`` is the bridge workflow that runs one task;
# ``revise`` edits documents after a reviewer requested changes.
DEFAULT_STAGE_WORKFLOWS: Mapping[str, str] = {
    "full_cycle": "speckit",
    "plan": "orchestrated-plan",
    "task": "orchestrated-task",
    "revise": "orchestrated-revise",
}

SUPPORTED_SPECKIT = ">=1.4,<2"


class SpecKitAdapter:
    name = "speckit"

    def __init__(self, cli: SpecifyCli | None = None,
                 stage_workflows: Mapping[str, str] | None = None) -> None:
        self.cli = cli or SpecifyCli()
        self.runner = WorkflowRunner(self.cli)
        self.stage_workflows = dict(stage_workflows or DEFAULT_STAGE_WORKFLOWS)

    def list_features(self, project_root: Path) -> list[str]:
        return features.list_features(project_root)

    def scan_artifacts(self, project_root: Path, feature: str):
        return features.scan_artifacts(project_root, feature)

    def import_tasks(self, project_root: Path, feature: str) -> TaskImport:
        base = features.feature_dir(project_root, feature)
        tasks_path = base / "tasks.md"
        if not tasks_path.is_file() or tasks_path.is_symlink():
            raise AdapterError("tasks_not_generated",
                               f"{feature} has no tasks.md yet; run the tasks stage first.")
        ref = next(r for r in features.scan_artifacts(project_root, feature) if r.kind == "tasks")
        text = tasks_path.read_text(encoding="utf-8", errors="replace")
        return parse_tasks(text, ref)

    def run_stage(self, project_root: Path, stage: str,
                  inputs: Mapping[str, str]) -> RunOutcome:
        workflow = self.stage_workflows.get(stage)
        if workflow is None:
            raise AdapterError("unknown_stage", f"No Spec Kit workflow is mapped to stage {stage!r}.",
                               details={"known": sorted(self.stage_workflows)})
        return self.runner.run(features.require_project(project_root), workflow, inputs)

    def resume(self, project_root: Path, run_id: str,
               inputs: Mapping[str, str] | None = None) -> RunOutcome:
        return self.runner.resume(features.require_project(project_root), run_id, inputs)

    def status(self, project_root: Path, run_id: str) -> RunOutcome:
        return self.runner.status(features.require_project(project_root), run_id)
