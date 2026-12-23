"""Operation-local results and manifest protections for explicit refresh."""

import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from ..file_helper import FileHelper, FileHelperError


@dataclass
class RefreshResult:
    failed: bool = False
    files: FileHelper | None = None
    protected: set[Path] = field(default_factory=set)
    protected_ids: set[tuple[int, int]] = field(default_factory=set)


_current: ContextVar[RefreshResult | None] = ContextVar("integration_refresh", default=None)


@contextmanager
def track_refresh():
    result = RefreshResult()
    token = _current.set(result)
    try:
        yield result
    finally:
        _current.reset(token)


def refresh_active() -> bool:
    return _current.get() is not None


def registration_failed() -> None:
    result = _current.get()
    if result is not None:
        result.failed = True


def protect_edits(root: Path, paths: set[str]) -> None:
    result = _current.get()
    if result is None:
        return
    for path in paths:
        target = root / path
        result.protected.add(target)
        if result.files is not None:
            try:
                identity = result.files.file_identity(target)
                if identity is not None:
                    result.protected_ids.add(identity)
                resolved, resolved_id = result.files.resolved_file(target)
            except (OSError, ValueError):
                # The manifest snapshot already warned about unsafe paths.
                # Keep their lexical protection without traversing them.
                continue
            result.protected.add(resolved)
            if resolved_id is not None:
                result.protected_ids.add(resolved_id)


@contextmanager
def refresh_files(files: FileHelper):
    result = _current.get()
    if result is None:
        yield
        return
    previous = result.files
    result.files = files
    try:
        yield
    finally:
        result.files = previous


def _check_protected(result: RefreshResult, path: Path) -> None:
    if path in result.protected:
        result.failed = True
        raise OSError(f"Preserving local edits in {path}")


def check_refresh_destination(path: Path, *, removal: bool = False) -> None:
    result = _current.get()
    if result is None:
        return
    _check_protected(result, path)
    files = result.files
    if files is None:
        return
    try:
        if path.is_absolute() and not (
            path.is_relative_to(files.root) or path.is_relative_to(files.canonical_root)
        ):
            _check_home_destination(path, removal=removal)
            return
        target = files.change_destination(path, removal=removal)
        relative = path.relative_to(files.root) if path.is_relative_to(files.root) else path
        _validate_destination(result, files.canonical_root, relative, target)
    except (ValueError, OSError):
        result.failed = True
        raise


def _check_home_destination(path: Path, *, removal: bool) -> None:
    """Check a home-scoped output, such as a Hermes skill, below the user's home.

    Links are always refused: the project's ``allow_symlinks`` setting covers
    its own tree, not the user's home directory.
    """
    with FileHelper(Path.home()) as home:
        home.change_destination(path, removal=removal)


def _validate_destination(result: RefreshResult, root: Path, relative: Path, destination: Path) -> None:
    _check_protected(result, destination)
    if destination == root:
        # Generic outputs may live directly in the trusted project root, which
        # is a directory and so never shares an identity with a tracked file.
        return
    if result.protected_ids and result.files is not None:
        identity = result.files.file_identity(destination)
        if identity in result.protected_ids:
            result.failed = True
            raise OSError(f"Preserving local edits in {destination}")
    if destination == root / relative:
        return

    # Redirects may target project state, shared speckit files, or another
    # installed integration's tracked output.
    from .._init_options import INIT_OPTIONS_FILE
    from ..integration_state import INTEGRATION_JSON, installed_integration_keys
    from . import get_integration
    from ._helpers import _read_integration_json
    from .manifest import IntegrationManifest

    relative_dest = destination.relative_to(root)
    rel = relative_dest.as_posix()
    rel_key = os.path.normcase(rel)
    if rel_key == os.path.normcase(INIT_OPTIONS_FILE):
        result.failed = True
        raise OSError(f"Refusing to redirect a file change to {destination} (project init options)")
    if rel_key == os.path.normcase(INTEGRATION_JSON):
        result.failed = True
        raise OSError(f"Refusing to redirect a file change to {destination} (integration state)")

    dest_identity = result.files.file_identity(destination) if result.files is not None else None

    def _check_manifest(key: str) -> None:
        try:
            manifest = IntegrationManifest.load(key, root)
        except FileNotFoundError:
            return
        for tracked in manifest.files:
            if os.path.normcase(tracked) == rel_key:
                result.failed = True
                raise OSError(f"Refusing to redirect a file change to {destination} tracked by {key}")
            if result.files is not None:
                try:
                    tracked_dest, tracked_id = result.files.resolved_file(root / tracked)
                except (OSError, ValueError):
                    continue
                if tracked_dest == destination or (
                    dest_identity is not None and tracked_id == dest_identity
                ):
                    result.failed = True
                    raise OSError(
                        f"Refusing to redirect a file change to {destination} tracked by {key}"
                    )

    _check_manifest("speckit")
    if relative_dest.parts and os.path.normcase(relative_dest.parts[0]) == ".specify":
        result.failed = True
        raise OSError(f"Refusing to redirect a file change to {destination} inside .specify")
    for key in installed_integration_keys(_read_integration_json(root)):
        if get_integration(key) is None:
            continue
        _check_manifest(key)


def prompt_destination_guard(root: Path, prompt_rel: Path):
    """Recheck FileHelper's actual destination immediately before publication."""
    result = _current.get()
    if result is None:
        return None

    def validate(destination: Path) -> None:
        try:
            _validate_destination(result, root, prompt_rel, destination)
        except (ValueError, OSError):
            result.failed = True
            raise

    return validate


def report_registration_error(agent: str, exc: Exception) -> None:
    """Report a skipped registration that would otherwise be silent.

    Path-policy refusals are reported by every command. Other skips, such as an
    agent that is not set up, are expected outside an explicit refresh.
    """
    if _current.get() is not None or isinstance(exc, FileHelperError):
        from .. import _print_cli_warning

        _print_cli_warning("register commands for", "integration", agent, exc)


def warn_or_report(
    message: str,
    target: str,
    *,
    phase: str = "register commands for",
    kind: str = "integration",
    stacklevel: int = 2,
) -> None:
    """Fail an explicit refresh with *message*; warn as usual for other commands."""
    if _current.get() is not None:
        from .. import _print_cli_warning

        _print_cli_warning(phase, kind, target, ValueError(message))
        return
    import warnings

    warnings.warn(message, stacklevel=stacklevel + 1)
