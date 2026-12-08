"""Locate Spec Kit features and their generated documents on disk.

Spec Kit writes each feature to ``specs/<feature>/`` (for example
``specs/001-merchant-portal``) and records the active one in
``.specify/feature.json``. Both are read-only inputs here.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath

from ..ports import AdapterError, ArtifactRef

SPECS_DIR = "specs"

# Top-level documents Spec Kit commands generate, by file name.
_KNOWN = {
    "spec.md": "spec",
    "plan.md": "plan",
    "tasks.md": "tasks",
    "research.md": "research",
    "data-model.md": "data_model",
    "quickstart.md": "quickstart",
}
# Documents grouped in a sub-folder, by folder name.
_FOLDERS = {"contracts": "contract", "checklists": "checklist"}

MAX_ARTIFACT_BYTES = 16 * 1024 * 1024


def require_project(project_root: Path) -> Path:
    root = Path(project_root).resolve()
    if not (root / ".specify").is_dir():
        raise AdapterError("not_a_speckit_project",
                           f"{root} is not a Spec Kit project (no .specify/ directory).")
    return root


def list_features(project_root: Path) -> list[str]:
    root = require_project(project_root)
    specs = root / SPECS_DIR
    if not specs.is_dir():
        return []
    return sorted(p.name for p in specs.iterdir()
                  if p.is_dir() and not p.is_symlink() and not p.name.startswith("."))


def active_feature(project_root: Path) -> str | None:
    """The feature recorded in ``.specify/feature.json``, if any."""
    root = require_project(project_root)
    try:
        data = json.loads((root / ".specify" / "feature.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    value = data.get("feature_directory") if isinstance(data, dict) else None
    if not isinstance(value, str) or not value:
        return None
    name = PurePosixPath(value.replace("\\", "/")).name
    return name if name in list_features(root) else None


def feature_dir(project_root: Path, feature: str) -> Path:
    root = require_project(project_root)
    if not feature or "/" in feature or "\\" in feature or feature in {".", ".."}:
        raise AdapterError("invalid_feature", f"Invalid feature name: {feature!r}")
    path = root / SPECS_DIR / feature
    if not path.is_dir() or path.is_symlink():
        raise AdapterError("feature_not_found", f"Feature {feature!r} not found under {SPECS_DIR}/.")
    return path


def classify(relative_to_feature: PurePosixPath) -> str:
    parts = relative_to_feature.parts
    if len(parts) == 1:
        return _KNOWN.get(parts[0], "other")
    return _FOLDERS.get(parts[0], "other")


def hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 16):
            size += len(chunk)
            if size > MAX_ARTIFACT_BYTES:
                raise AdapterError("artifact_too_large",
                                   f"{path} exceeds {MAX_ARTIFACT_BYTES} bytes.")
            digest.update(chunk)
    return digest.hexdigest(), size


def scan_artifacts(project_root: Path, feature: str) -> list[ArtifactRef]:
    root = require_project(project_root)
    base = feature_dir(root, feature)
    real_base = base.resolve()
    refs: list[ArtifactRef] = []
    for path in sorted(base.rglob("*")):
        # Symlinks could point outside the project; generated documents never need them.
        if path.is_symlink() or not path.is_file() or path.name.startswith("."):
            continue
        if not path.resolve().is_relative_to(real_base):
            continue
        rel_feature = PurePosixPath(path.relative_to(base).as_posix())
        sha, size = hash_file(path)
        refs.append(ArtifactRef(
            path=path.relative_to(root).as_posix(), kind=classify(rel_feature),
            sha256=sha, size=size, feature=feature,
        ))
    return refs
