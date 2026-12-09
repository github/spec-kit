"""Document checkpoints for a Spec Kit feature: which documents each covers and how they are checked.

A checkpoint is a task in a document stage (requirements, specification, UI/UX,
architecture, planning). Before a person is asked to approve it, the
orchestrator checks the documents it covers: they must exist, and must not
carry unresolved ``[NEEDS CLARIFICATION`` markers or unchecked checklist items.
Only then does the task wait for approval, so nobody approves a draft that
still has open questions.

This module is the only place that knows Spec Kit's document layout; the
rest of the orchestrator sees checkpoint kinds, paths and validation results.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ..domain import ValidationResult
from ..ports import AdapterError
from . import features
from .tasks_import import parse_tasks


@dataclass(frozen=True)
class CheckpointKind:
    kind: str
    stage: str                     # the orchestrator stage the checkpoint task belongs to
    prefix: str                    # task reference prefix: REQ-001
    title: str
    required: tuple[str, ...]      # feature-relative files that must exist
    optional: tuple[str, ...]      # feature-relative files or folder/* globs that are covered if present


KINDS: tuple[CheckpointKind, ...] = (
    CheckpointKind("requirements", "requirements", "REQ", "Approve the requirements",
                   ("spec.md",), ()),
    CheckpointKind("specification", "specification", "SPEC", "Approve the specification",
                   ("spec.md",), ("checklists/*",)),
    CheckpointKind("ux", "ux", "UX", "Approve the UI/UX design (user scenarios)",
                   ("spec.md",), ()),
    CheckpointKind("architecture", "architecture", "ARCH", "Approve the architecture and technical plan",
                   ("plan.md",), ("research.md", "data-model.md", "quickstart.md", "contracts/*")),
    CheckpointKind("planning", "planning", "PLAN", "Approve the development plan (task list)",
                   ("tasks.md",), ()),
)
KIND_BY_NAME = {k.kind: k for k in KINDS}

# An open question, in the two forms Spec Kit's templates use: a spec marker
# "[NEEDS CLARIFICATION: question]", and a plan field left unanswered,
# "**Testing**: NEEDS CLARIFICATION" (or the template's "... or NEEDS CLARIFICATION]"
# placeholder left unfilled). A bare "[NEEDS CLARIFICATION]" is only ever text
# *about* markers, as in the quality checklist ("No [NEEDS CLARIFICATION] markers
# remain"), so it is not an open question.
_MARKER = re.compile(r"\[NEEDS CLARIFICATION\s*:"
                     r"|^\s*[-*]?\s*\*\*[^*\n]+\*\*:\s*NEEDS CLARIFICATION\b"
                     r"|\bor NEEDS CLARIFICATION\]", re.IGNORECASE | re.MULTILINE)
_UNCHECKED = re.compile(r"^\s*[-*]\s+\[ \]\s+(.*)$", re.MULTILINE)
_FR = re.compile(r"\bFR-\d{3}\b")
_SCENARIOS = re.compile(r"^#{2,3}\s+.*\b(user scenarios?|user stor(?:y|ies))\b", re.IGNORECASE | re.MULTILINE)


def checkpoint_ref(kind: CheckpointKind, feature: str, round_: int = 1) -> str:
    """REQ-001 for feature 001-todo-app (or REQ-todo-app without a number); .r2 for a re-approval."""
    m = re.match(r"^(\d+)", feature)
    stem = f"{kind.prefix}-{m.group(1) if m else feature}"[:58]
    return stem if round_ == 1 else f"{stem}.r{round_}"


def documents(project_root: Path, feature: str, kind: CheckpointKind) -> list[str]:
    """Feature-relative paths the checkpoint covers that exist now, required ones first."""
    base = features.feature_dir(project_root, feature)
    found: list[str] = []
    for pattern in (*kind.required, *kind.optional):
        if pattern.endswith("/*"):
            folder = base / pattern[:-2]
            if folder.is_dir() and not folder.is_symlink():
                found += sorted(PurePosixPath(pattern[:-2], p.name).as_posix() for p in folder.iterdir()
                                if p.is_file() and not p.is_symlink() and not p.name.startswith("."))
        elif (base / pattern).is_file() and not (base / pattern).is_symlink():
            found.append(pattern)
    return list(dict.fromkeys(found))


def baseline(project_root: Path, feature: str, paths: list[str]) -> dict[str, str]:
    """{feature-relative path: sha256} for the given documents (missing ones are left out)."""
    base = features.feature_dir(project_root, feature)
    out = {}
    for rel in paths:
        path = base / rel
        if path.is_file() and not path.is_symlink():
            out[rel] = features.hash_file(path)[0]
    return out


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def validate(project_root: Path, feature: str, kind: CheckpointKind) -> list[ValidationResult]:
    """Evidence that the documents are ready for a person to approve."""
    base = features.feature_dir(project_root, feature)
    results: list[ValidationResult] = []
    missing = [r for r in kind.required if not (base / r).is_file() or (base / r).is_symlink()]
    results.append(ValidationResult(
        "documents present", not missing,
        f"missing: {', '.join(missing)}" if missing else ", ".join(documents(project_root, feature, kind))))
    if missing:
        return results
    covered = documents(project_root, feature, kind)
    open_markers = {rel: len(_MARKER.findall(_read(base / rel))) for rel in covered}
    open_markers = {k: v for k, v in open_markers.items() if v}
    results.append(ValidationResult(
        "no open clarifications", not open_markers,
        "; ".join(f"{rel}: {n} [NEEDS CLARIFICATION] marker(s)" for rel, n in open_markers.items())
        or "none"))
    spec = _read(base / "spec.md") if (base / "spec.md").is_file() else ""
    if kind.kind == "requirements":
        count = len(set(_FR.findall(spec)))
        results.append(ValidationResult("functional requirements listed", count > 0,
                                        f"{count} numbered requirement(s) (FR-###)"))
    elif kind.kind == "specification":
        unchecked = [(rel, m.group(1).strip()) for rel in covered if rel.startswith("checklists/")
                     for m in _UNCHECKED.finditer(_read(base / rel))]
        results.append(ValidationResult(
            "quality checklist complete", not unchecked,
            "; ".join(f"{rel}: {item[:80]}" for rel, item in unchecked[:5]) or "all items checked"))
    elif kind.kind == "ux":
        found = bool(_SCENARIOS.search(spec))
        results.append(ValidationResult("user scenarios described", found,
                                        "spec.md has a user scenarios section" if found
                                        else "spec.md has no 'User Scenarios' or 'User Stories' section"))
    elif kind.kind == "planning":
        ref = next(r for r in features.scan_artifacts(project_root, feature) if r.kind == "tasks")
        try:
            parsed = parse_tasks(_read(base / "tasks.md"), ref)
        except AdapterError as exc:
            results.append(ValidationResult("task list parses", False, str(exc)))
            return results
        cycles = [i for i in parsed.issues if i.code == "dependency_cycle"]
        results.append(ValidationResult(
            "task list parses", bool(parsed.tasks) and not cycles,
            f"{len(parsed.tasks)} task(s)" + (f"; dependency cycle: {cycles[0].message}" if cycles else "")))
    return results
