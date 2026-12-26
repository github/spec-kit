"""Strict project configuration bootstrap and explicit FileHelper handoff."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any, NoReturn

from ._init_options import INIT_OPTIONS_FILE
from .file_helper import FileHelper, FileHelperError


class ProjectPolicyError(ValueError):
    """The project configuration cannot safely supply a filesystem policy."""


def _validate_options(options: Any) -> dict[str, Any]:
    if not isinstance(options, dict):
        raise ProjectPolicyError(f"{INIT_OPTIONS_FILE} must contain a JSON object")
    if "allow_symlinks" in options and type(options["allow_symlinks"]) is not bool:
        raise ProjectPolicyError(
            f"{INIT_OPTIONS_FILE}: allow_symlinks must be a JSON boolean (true or false)"
        )
    return options


def _reject_json_constant(value: str) -> NoReturn:
    raise ValueError(f"Non-JSON numeric constant: {value}")


def read_project_options(project_root: Path) -> dict[str, Any]:
    """Read without following configuration links; only absence defaults."""
    try:
        files = FileHelper(project_root)
    except (OSError, FileHelperError, RuntimeError) as exc:
        raise ProjectPolicyError(
            f"Cannot establish project root for {INIT_OPTIONS_FILE}: {exc}"
        ) from exc
    try:
        with files:
            text = files.read_text(INIT_OPTIONS_FILE)
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, FileHelperError) as exc:
        raise ProjectPolicyError(
            f"Cannot read {INIT_OPTIONS_FILE}: {exc}. "
            "Ensure the configuration hierarchy is non-symlinked and readable."
        ) from exc
    try:
        options = json.loads(text, parse_constant=_reject_json_constant)
    except (ValueError, RecursionError) as exc:
        raise ProjectPolicyError(
            f"Invalid JSON in {INIT_OPTIONS_FILE}: {exc}. Repair the configuration."
        ) from exc
    return _validate_options(options)


def project_files(project_root: Path) -> FileHelper:
    """Resolve current policy afresh and return an immutable operation owner."""
    options = read_project_options(project_root)
    try:
        return FileHelper(project_root, allow_symlinks=options.get("allow_symlinks", False))
    except (OSError, FileHelperError, RuntimeError) as exc:
        raise ProjectPolicyError(f"Cannot establish project filesystem boundary: {exc}") from exc


def save_project_options(project_root: Path, options: dict[str, Any]) -> None:
    """Persist with deny-mode bootstrap and legacy metadata/text I/O behavior."""
    _validate_options(options)
    try:
        content = json.dumps(
            options, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False
        ) + "\n"
    except (TypeError, ValueError, RecursionError) as exc:
        raise ProjectPolicyError(f"Cannot encode {INIT_OPTIONS_FILE} as JSON: {exc}") from exc
    try:
        with FileHelper(project_root) as files:
            # Validate the entire destination before creating even .specify.
            try:
                files.read_text(INIT_OPTIONS_FILE)
            except FileNotFoundError:
                pass
            from .integrations._file_changes import after_file_change, before_file_change

            destination = project_root / INIT_OPTIONS_FILE
            before_file_change(destination)
            files.mkdir(".specify", exist_ok=True)
            files.overwrite_text(INIT_OPTIONS_FILE, content)
            after_file_change(destination)
    except (OSError, UnicodeError, FileHelperError, RuntimeError) as exc:
        raise ProjectPolicyError(
            f"Cannot write {INIT_OPTIONS_FILE}: {exc}. "
            "Ensure the configuration hierarchy is non-symlinked and writable."
        ) from exc


def _existing_init_parent(target: Path) -> Path:
    ancestor = target.parent
    while not ancestor.exists() and not ancestor.is_symlink():
        ancestor = ancestor.parent
    return ancestor


def _validate_init_traversal(target: Path) -> None:
    # Windows presence probes can fold missing/../existing before filesystem access.
    for index, part in enumerate(target.parts):
        if part != "..":
            continue
        prefix = Path(*target.parts[:index])
        try:
            is_directory = stat.S_ISDIR(prefix.stat().st_mode)
        except FileNotFoundError as exc:
            raise FileHelperError(
                f"Parent traversal requires an existing directory before '..': {prefix}"
            ) from exc
        if not is_directory:
            raise FileHelperError(
                f"Parent traversal requires an existing directory before '..': {prefix}"
            )


def preflight_init_root(target: Path) -> Path:
    """Validate original init spelling and policy before project preparation."""
    target = target.absolute()
    try:
        _validate_init_traversal(target)
        if target.exists() or target.is_symlink():
            read_project_options(target)
        else:
            with FileHelper(_existing_init_parent(target)) as files:
                try:
                    files.read_bytes(target)
                except FileNotFoundError:
                    pass
        return target.resolve()
    except (OSError, FileHelperError, RuntimeError) as exc:
        raise ProjectPolicyError(
            f"Cannot establish init project root {target}: {exc}"
        ) from exc


def prepare_init_root(target: Path) -> Path:
    """Create a missing init root beneath its nearest existing trusted parent.

    Existing explicit root aliases are trusted just like FileHelper roots.
    For new roots, deny traversal below the nearest existing directory.
    """
    target = target.absolute()
    _validate_init_traversal(target)
    if target.exists() or target.is_symlink():
        with FileHelper(target):
            pass
        return target
    with FileHelper(_existing_init_parent(target)) as files:
        files.mkdir(target, parents=True, exist_ok=True)
    return target


def user_lock_root() -> Path:
    """Return a private per-user directory for locks that must not touch a project.

    It lives in the temporary directory: a lock file inside the project would
    survive a rolled-back operation, and a ``.specify`` directory in the user's
    home would look like a project. Raises ``OSError`` if the directory belongs
    to someone else, who could otherwise hold the lock forever.
    """
    uid = os.getuid() if hasattr(os, "getuid") else None
    root = Path(tempfile.gettempdir()).resolve() / f"specify-cli-{'user' if uid is None else uid}"
    for directory in (root, root / ".specify"):
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            pass
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or uid is not None and (
            info.st_uid != uid or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        ):
            raise OSError(f"Refusing to use lock directory not private to this user: {directory}")
    return root


def resolve_link(path: Path) -> Path | None:
    """Return where the link at *path* finally points, or None if it is not a link.

    The result is unconfined, so callers must check it before using it.
    """
    try:
        return path.resolve() if path.is_symlink() else None
    except (OSError, RuntimeError):
        return None


def link_text(path: Path) -> str | None:
    """Return the target stored in the link at *path*, or None if it is not a link.

    Unlike :func:`resolve_link`, this also describes a dangling link exactly.
    """
    try:
        return os.readlink(path) if path.is_symlink() else None
    except OSError:
        return None


def remove_empty_directory(path: Path) -> None:
    """Remove a directory, failing if it is a file, a link, or not empty."""
    path.rmdir()


def is_absent(path: Path) -> bool:
    """Whether nothing is at *path*, not even a dangling link."""
    return not os.path.lexists(path)


def restore_link(path: Path, text: str) -> None:
    """Recreate a file link that :func:`link_text` described, even if it dangles."""
    path.symlink_to(text)
