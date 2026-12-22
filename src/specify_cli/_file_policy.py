"""Strict project configuration bootstrap and explicit FileHelper handoff."""

from __future__ import annotations

import json
import os
import posixpath
import stat
from pathlib import Path, PurePosixPath, PureWindowsPath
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


def path_within_root(candidate_path: str | Path, root: Path) -> bool:
    """Return True when *candidate_path* (or its resolved target) lies inside *root*.

    Fails closed (returns True) on unreadable or looping symlink chains so
    callers never treat an unresolvable path as outside the trust boundary.
    """
    raw = str(candidate_path)
    if not raw:
        return False
    if (
        os.name != "nt"
        and PureWindowsPath(raw).is_absolute()
        and not Path(raw).is_absolute()
    ):
        if (
            PureWindowsPath(str(root)).is_absolute()
            and not Path(str(root)).is_absolute()
        ):
            cand_win = PureWindowsPath(os.path.normcase(raw))
            base_win = PureWindowsPath(os.path.normcase(str(root)))
            return cand_win == base_win or cand_win.is_relative_to(base_win)
        return False

    cand = Path(raw)
    if not cand.is_absolute():
        cand = root / cand
    try:
        base_abs = root.absolute()
        cand_abs = cand.absolute()
        if cand_abs == base_abs or cand_abs.is_relative_to(base_abs):
            return True
    except (OSError, ValueError):
        pass
    try:
        base_res = root.resolve()
        cand_res = cand.resolve()
        if cand_res == base_res or cand_res.is_relative_to(base_res):
            return True
    except (OSError, RuntimeError, ValueError):
        return True
    return False


_MAX_SYMLINK_HOPS = 40


def is_dynamic_proc_path(candidate_path: str | Path) -> bool:
    """Return True for procfs/fd paths whose target can shift with subprocess cwd."""
    raw = str(candidate_path).replace("\\", "/")
    if os.name != "nt" and raw.startswith("//"):
        raw = "/" + raw.lstrip("/")
    normalized = posixpath.normpath(raw) if raw.startswith("/") else raw
    for text in (raw, normalized):
        parts = PurePosixPath(text).parts
        if len(parts) >= 3 and parts[0] == "/" and parts[1] == "proc":
            if (
                parts[2] in ("self", "thread-self")
                or "cwd" in parts[2:]
                or "fd" in parts[2:]
            ):
                return True
        if len(parts) >= 3 and parts[0] == "/" and parts[1] == "dev" and parts[2] == "fd":
            return True
    return False


def references_dynamic_proc_path(
    candidate_path: str | Path, base: Path | None = None
) -> bool:
    """Return True if *candidate_path* or any ancestor/intermediate link targets procfs/fd.

    Checks lexical paths, ancestor directory symlinks, and chained symlink
    targets up to ``_MAX_SYMLINK_HOPS`` without relying on ``Path.resolve()``
    in the parent process cwd (which can differ from a subprocess ``cwd``).
    Fails closed (returns True) on symlink loops or unreadable link metadata.
    """
    raw = str(candidate_path)
    if not raw:
        return False
    if is_dynamic_proc_path(raw):
        return True
    if (
        os.name != "nt"
        and PureWindowsPath(raw).is_absolute()
        and not Path(raw).is_absolute()
    ):
        return False

    cand = Path(raw)
    if not cand.is_absolute():
        anchor = base if base is not None else Path.cwd()
        cand = anchor / cand
    if is_dynamic_proc_path(cand):
        return True

    parts = list(cand.parts)
    if not parts:
        return False
    current = Path(parts[0])
    remaining = parts[1:]
    hops = 0

    while remaining:
        part = remaining.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            current = current.parent
            if is_dynamic_proc_path(current):
                return True
            continue
        current = current / part
        if is_dynamic_proc_path(current):
            return True
        try:
            st = os.lstat(current)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return True

        if stat.S_ISLNK(st.st_mode):
            hops += 1
            if hops > _MAX_SYMLINK_HOPS:
                return True
            try:
                target = os.readlink(current)
            except OSError:
                return True
            if is_dynamic_proc_path(target):
                return True
            target_path = Path(target)
            target_parts = list(target_path.parts)
            if target_path.is_absolute():
                if not target_parts:
                    return True
                current = Path(target_parts[0])
                remaining = target_parts[1:] + remaining
            else:
                current = current.parent
                remaining = target_parts + remaining
            if is_dynamic_proc_path(current):
                return True

    return False
