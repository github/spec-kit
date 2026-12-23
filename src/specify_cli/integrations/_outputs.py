"""Record generated agent outputs so an explicit refresh can recognize edits.

Extension and preset registration writes agent files that integration manifests
do not track. While a registration runs, ``_file_changes`` reports every file it
writes here, and the SHA-256 of each one is kept in a project-local record.
Refresh replaces an existing output only if it still matches that proof.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from ..file_helper import FileHelper, FileHelperError

REGISTERED_OUTPUTS_FILE = ".specify/integrations/registered-outputs.json"


@dataclass
class OutputRecord:
    root: Path
    hashes: dict[str, str] = field(default_factory=dict)


_current: ContextVar[OutputRecord | None] = ContextVar("registered_outputs", default=None)


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _project_roots(root: Path) -> tuple[Path, ...]:
    """Return the spellings under which a path may be inside the project."""
    absolute = Path(os.path.abspath(root))
    try:
        with FileHelper(absolute) as files:
            return absolute, files.canonical_root
    except OSError:
        return (absolute,)


def output_key(root: Path, path: Path) -> str | None:
    """Return the record key of an agent output, or None if *path* is not one.

    Keys are project-relative, or start with ``~/`` for home-scoped agents.
    Spec Kit's own state below ``.specify`` is not an agent output.
    """
    absolute = Path(os.path.abspath(path))
    for base in _project_roots(root):
        if absolute.is_relative_to(base):
            relative = absolute.relative_to(base)
            if not relative.parts or os.path.normcase(relative.parts[0]) == ".specify":
                return None
            return relative.as_posix()
    home = Path(os.path.abspath(Path.home()))
    if absolute.is_relative_to(home) and absolute != home:
        return f"~/{absolute.relative_to(home).as_posix()}"
    return None


def _base(root: Path, path: Path) -> Path:
    """Return the trusted tree that contains *path*: the project or the home."""
    absolute = Path(os.path.abspath(path))
    if any(absolute.is_relative_to(base) for base in _project_roots(root)):
        return root
    return Path.home()


def read_output(root: Path, path: Path) -> bytes | None:
    """Read a contained regular file, or return None if it is absent or unreadable."""
    try:
        with FileHelper(_base(root, path), allow_symlinks=True) as files:
            return files.read_bytes(Path(os.path.abspath(path)))
    except (OSError, FileHelperError):
        return None


def _valid_hashes(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        key: item for key, item in value.items() if isinstance(key, str) and isinstance(item, str)
    }


def load_output_hashes(root: Path) -> dict[str, str]:
    """Load the valid records. A missing or malformed file proves nothing."""
    try:
        with FileHelper(root) as files:
            data = json.loads(files.read_text(REGISTERED_OUTPUTS_FILE))
    except (OSError, ValueError, RecursionError):
        return {}
    return _valid_hashes(data.get("outputs")) if isinstance(data, dict) else {}


def _save(record: OutputRecord) -> None:
    from ._file_changes import changing_file

    outputs = {
        key: value for key, value in sorted(record.hashes.items())
        if read_output(
            record.root,
            Path.home() / key[2:] if key.startswith("~/") else record.root / key,
        ) is not None
    }
    if outputs == load_output_hashes(record.root):
        return
    path = record.root / REGISTERED_OUTPUTS_FILE
    with changing_file(path), FileHelper(record.root) as files:
        files.mkdir(Path(REGISTERED_OUTPUTS_FILE).parent, parents=True, exist_ok=True)
        files.write_text(
            REGISTERED_OUTPUTS_FILE,
            json.dumps({"version": 1, "outputs": outputs}, indent=2) + "\n",
        )


def restore_output_hashes(root: Path, hashes: dict[str, str]) -> None:
    """Put back the records that match files restored by a rolled-back operation."""
    try:
        _save(OutputRecord(Path(os.path.abspath(root)), dict(hashes)))
    except (OSError, ValueError) as exc:
        from .. import _print_cli_warning

        _print_cli_warning("restore records of", "generated outputs", None, exc)


@contextmanager
def recording_outputs(root: Path) -> Iterator[None]:
    """Record every agent output written in this scope, saving once at the end.

    Completed writes are saved even if the operation fails, because they stay
    on disk unless an enclosing transaction rolls both back.
    """
    root = Path(os.path.abspath(root))
    current = _current.get()
    if current is not None and current.root == root:
        yield
        return
    record = OutputRecord(root, load_output_hashes(root))
    before = dict(record.hashes)
    token = _current.set(record)
    try:
        yield
    finally:
        _current.reset(token)
        if record.hashes != before:
            try:
                _save(record)
            except (OSError, ValueError) as exc:
                from .. import _print_cli_warning

                _print_cli_warning("record", "generated outputs", None, exc)


def output_changed(path: Path) -> None:
    """Record the current bytes of a file that registration wrote or removed."""
    record = _current.get()
    if record is None:
        return
    key = output_key(record.root, path)
    if key is None:
        return
    content = read_output(record.root, path)
    if content is None:
        record.hashes.pop(key, None)
    else:
        record.hashes[key] = digest(content)


def recorded_hash(root: Path, key: str) -> str | None:
    record = _current.get()
    hashes = record.hashes if record is not None else load_output_hashes(root)
    return hashes.get(key)


def _link_target(files: FileHelper, path: Path) -> Path | None:
    """Return what *path* resolves to if its last component is a contained link."""
    lexical = files.change_destination(path, removal=True)
    target, _ = files.resolved_file(path)
    return target if target != lexical else None


def link_output(path: Path, target: Path) -> None:
    """Link a generated output to *target*, below their nearest common directory."""
    from ._file_changes import changing_file

    path, target = Path(os.path.abspath(path)), Path(os.path.abspath(target))
    relative = os.path.relpath(target, path.parent)
    root = Path(os.path.commonpath([path, target]))
    with changing_file(path), FileHelper(root, allow_symlinks=True) as files:
        files.symlink(relative, path)


@contextmanager
def undo_failed_write(root: Path, path: Path) -> Iterator[None]:
    """Restore *path* if writing it fails, and remove directories made for it.

    A failed output is not recorded, so a truncated file or an empty directory
    left here would look user-owned to the next attempt.
    """
    from ._file_changes import unlink, write_bytes

    path = Path(os.path.abspath(path))
    base = _base(root, path)
    previous: bytes | None = None
    linked: Path | None = None
    absent = False
    created: list[Path] = []
    with suppress(OSError, FileHelperError), FileHelper(base, allow_symlinks=True) as files:
        linked = _link_target(files, path)
        if linked is None:
            try:
                previous = files.read_bytes(path)
            except FileNotFoundError:
                absent = True
        for parent in path.parents:
            if files.directory_exists(parent):
                break
            created.append(parent)
    try:
        yield
    except Exception:
        # Best effort: report the original failure, not a cleanup error.
        with suppress(Exception):
            if previous is not None:
                if read_output(root, path) != previous:
                    write_bytes(path, previous)
            elif absent:
                unlink(path, missing_ok=True)
            elif linked is not None:
                with FileHelper(base, allow_symlinks=True) as files:
                    intact = _link_target(files, path) == linked
                if not intact:
                    unlink(path, missing_ok=True)
                    link_output(path, linked)
        with suppress(OSError, FileHelperError), FileHelper(base, allow_symlinks=True) as files:
            for directory in created:
                files.delete(directory)
        raise
