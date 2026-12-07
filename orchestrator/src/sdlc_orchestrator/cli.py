"""``sdlc`` command line: Phase 1 operations, JSON on stdout.

    sdlc features        [--project DIR]
    sdlc import-tasks    FEATURE [--project DIR]
    sdlc scan-artifacts  FEATURE [--project DIR]
    sdlc install-bridge  [--project DIR]
    sdlc run-task        TASK_ID [--integration KEY] [--project DIR]
    sdlc ingest          [--project DIR]

Exit status: 0 on success, 2 on an expected adapter error (JSON ``error``
object on stdout), 1 on an unexpected failure.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, Sequence

from .ports import AdapterError
from .speckit import SpecKitAdapter
from .speckit.bridge import install_bridge, read_inbox
from .store import Store


def _emit(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def _cmd_features(args, adapter: SpecKitAdapter) -> Any:
    from .speckit.features import active_feature
    return {"features": adapter.list_features(args.project),
            "active": active_feature(args.project)}


def _cmd_import(args, adapter: SpecKitAdapter) -> Any:
    result = adapter.import_tasks(args.project, args.feature)
    return {
        "source": asdict(result.source),
        "tasks": [asdict(t) for t in result.tasks],
        "issues": [asdict(i) for i in result.issues],
    }


def _cmd_scan(args, adapter: SpecKitAdapter) -> Any:
    refs = adapter.scan_artifacts(args.project, args.feature)
    with Store.for_project(args.project) as store:
        changes = store.record_scan(args.feature, refs)
    return {
        "artifacts": [asdict(r) for r in refs],
        "added": [r.path for r in changes.added],
        "changed": [r.path for r in changes.changed],
        "removed": changes.removed,
        "unchanged": changes.unchanged,
    }


def _cmd_install(args, adapter: SpecKitAdapter) -> Any:
    return asdict(install_bridge(args.project, adapter.cli))


def _cmd_run_task(args, adapter: SpecKitAdapter) -> Any:
    outcome = adapter.run_stage(args.project, "task",
                                {"task_id": args.task_id, "integration": args.integration})
    data = asdict(outcome)
    data["status"] = outcome.status.value
    return data


def _cmd_ingest(args, adapter: SpecKitAdapter) -> Any:
    inbox = read_inbox(args.project)
    with Store.for_project(args.project) as store:
        new = store.ingest_reports(inbox.reports)
    return {"read": len(inbox.reports), "new": new, "problems": inbox.problems}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sdlc", description="SDLC orchestrator for Spec Kit projects.")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, func, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--project", type=Path, default=Path.cwd(),
                       help="Spec Kit project directory (default: current directory)")
        p.set_defaults(func=func)
        return p

    add("features", _cmd_features, "List features under specs/.")
    add("import-tasks", _cmd_import, "Parse a feature's tasks.md into tasks and dependencies.") \
        .add_argument("feature")
    add("scan-artifacts", _cmd_scan, "Hash a feature's documents and record new versions.") \
        .add_argument("feature")
    add("install-bridge", _cmd_install, "Install the orchestrator workflow and step into the project.")
    run = add("run-task", _cmd_run_task, "Run one task through the orchestrated-task workflow.")
    run.add_argument("task_id")
    run.add_argument("--integration", default="auto")
    add("ingest", _cmd_ingest, "Read execution reports from the project inbox.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        _emit(args.func(args, SpecKitAdapter()))
    except AdapterError as exc:
        _emit({"error": {"code": exc.code, "message": str(exc),
                         "retryable": exc.retryable, "details": exc.details}})
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
