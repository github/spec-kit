"""Resume-private installed-workflow owner state resolution."""

from __future__ import annotations

import os
from pathlib import Path


def _prepare_registry_owner(prepared, scope, resolve_owner):
    """Retain CLI authorization ownership through plugin loading and continuation."""
    from specify_cli._file_handles import _directory_identity
    from ._source_read import SourceDir

    state = prepared.state
    if state.installed_workflow_id is None and state.installed_origin_tracked:
        return
    root = resolve_owner(state.installed_registry_root, prepared.engine.project_root)
    artifacts = state._artifacts
    if root in (prepared.engine.project_root, artifacts.project_path):
        source = prepared.source or scope.enter_context(SourceDir.from_handle(
            artifacts.project_handle, artifacts.project_path,
        ))
    else:
        lease = state._root_owners.acquire(str(root.absolute()))
        try:
            # A lexical spelling with '..' can select this same project. It
            # must pass strict traversal and match the artifact object before
            # its registry can authorize continuation.
            if lease.path == artifacts.project_path:
                _directory_identity(lease.handle, _directory_identity(artifacts.project_handle))
            source = scope.enter_context(SourceDir.from_lease(lease))
        finally:
            lease.close()
    prepared.registry_root = source.path
    prepared.registry_source = source


def _path_has_symlink_component(path: Path) -> bool:
    """Return whether any component of an absolute path is a symlink."""
    absolute = Path(os.path.abspath(path))
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        if current.is_symlink():
            return True
    return False


def _resolve_run_owner_root(
    installed_registry_root: str | None, project_root: Path
) -> Path:
    """Determine which project's registry gates resuming a run.

    ``installed_registry_root`` is only ever persisted when the run's
    installed workflow genuinely belongs to a *different* project than the
    one whose ``runs/`` directory holds this run's own state (a direct
    external workflow-file invocation) -- see ``workflow_run``. The common
    case (an installed workflow run from its own project) stores ``None``,
    so a later project rename/move is transparently picked up here by
    falling back to the *current* ``project_root`` instead of a stale
    absolute path baked in at run start.

    A persisted cross-project root that no longer exists cannot be safely
    rediscovered and must fail closed instead of consulting the unrelated
    project that happens to store the run state.
    """
    if installed_registry_root:
        candidate = Path(installed_registry_root)
        if (
            candidate.is_absolute()
            and not _path_has_symlink_component(candidate)
            and candidate.is_dir()
        ):
            return candidate
        raise ValueError(
            "Installed workflow owner is unavailable; cannot safely resume"
        )
    return project_root
