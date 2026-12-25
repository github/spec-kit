"""Observe integration-owned writes only while a lifecycle transaction is active."""

from __future__ import annotations

import errno
import os
import secrets
import stat
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from pathlib import Path

file_change_observer: ContextVar[Callable[[Path, bool, bool], None] | None] = ContextVar(
    "integration_file_change_observer", default=None
)
directory_creation_observer: ContextVar[Callable[[Path], None] | None] = ContextVar(
    "integration_directory_creation_observer", default=None
)
_replaced_files: ContextVar[dict[Path, bytes] | None] = ContextVar(
    "integration_replaced_files", default=None
)


def remember_replaced_file(path: Path, content: bytes) -> None:
    """Note what *path* holds if writing *content* would replace something else."""
    replaced = _replaced_files.get()
    if replaced is None or path in replaced or not path.is_file():
        return
    current = path.read_bytes()
    if current != content:
        replaced[path] = current


@contextmanager
def keep_existing_files(project_root: Path):
    """Put back files that held other content before being generated again.

    The manifest keeps the hash of the generated content, so a restored file
    counts as modified: ``upgrade`` asks for ``--force`` and ``uninstall``
    preserves it. Yields a list that holds the restored paths on exit.
    """
    replaced: dict[Path, bytes] = {}
    kept: list[str] = []
    token = _replaced_files.set(replaced)
    try:
        yield kept
    finally:
        _replaced_files.reset(token)
        for path, original in replaced.items():
            if path.is_file() and path.read_bytes() != original:
                before_file_change(path)
                path.write_bytes(original)
                after_file_change(path)
                kept.append(path.relative_to(project_root).as_posix())


def make_directories(path: Path) -> None:
    """``path.mkdir(parents=True, exist_ok=True)`` that reports each directory it creates.

    Only directories this call's own ``mkdir()`` created are reported, so a
    failed operation's rollback can remove them without touching one that
    appeared from elsewhere in the meantime.
    """
    observer = directory_creation_observer.get()
    if observer is None:
        path.mkdir(parents=True, exist_ok=True)
        return
    path = path.absolute()
    missing = []
    for candidate in (path, *path.parents):
        if candidate.is_dir():
            break
        missing.append(candidate)
    for candidate in reversed(missing):
        try:
            candidate.mkdir()
        except FileExistsError:
            if not candidate.is_dir():
                raise
            continue
        observer(candidate)


def directory_created(path: Path) -> None:
    """Report a directory the caller's own ``mkdir()`` just created, so rollback can remove it."""
    observer = directory_creation_observer.get()
    if observer is not None:
        observer(path)


def before_file_change(path: Path, *, removal: bool = False) -> None:
    observer = file_change_observer.get()
    if observer is not None:
        observer(path, True, removal)


def after_file_change(path: Path) -> None:
    observer = file_change_observer.get()
    if observer is not None:
        observer(path, False, False)


@contextmanager
def changing_file(path: Path, *, removal: bool = False):
    """Journal a host mutation without claiming the file for uninstall."""
    before_file_change(path, removal=removal)
    yield
    after_file_change(path)


def write_text(path: Path, content: str, *, encoding: str = "utf-8", errors: str | None = None) -> int:
    with changing_file(path):
        return path.write_text(content, encoding=encoding, errors=errors)


def write_bytes(path: Path, content: bytes) -> int:
    with changing_file(path):
        return path.write_bytes(content)


def atomic_write_bytes(
    path: Path,
    content: bytes,
    mode: int,
    *,
    exact: bool = False,
    before_replace: Callable[[], None] | None = None,
) -> None:
    """Publish *content* at *path* atomically, created with *mode* from the start.

    The bytes go to an exclusively created sibling file whose creation mode is
    *mode*, so the process umask can only narrow it, then replace *path*. No
    reader ever sees the content under a wider mode, and none sees a partial
    write. With ``exact`` the file is finally chmodded to exactly *mode*,
    ignoring the umask, as a restore of a saved mode needs.

    The temporary name is fixed-length: one derived from the destination would
    overflow the filesystem's component limit for long but valid file names.
    ``before_replace`` runs last, so a caller can re-check the destination
    right before it is replaced. This does no journaling; callers wrap it.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    temp = path.with_name(f".{secrets.token_hex(8)}.tmp")
    fd = os.open(temp, flags, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        if exact:
            temp.chmod(mode)
        if before_replace is not None:
            before_replace()
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def unlink(path: Path, *, missing_ok: bool = False) -> None:
    with changing_file(path, removal=True):
        path.unlink(missing_ok=missing_ok)


def unlink_in_directory(path: Path, *, root: Path) -> None:
    """Remove a generated file and its empty parent beneath a trusted root."""
    directory = path.absolute().parent
    root = root.absolute()
    try:
        relative = directory.relative_to(root)
    except ValueError:
        return
    if not relative.parts or ".." in relative.parts:
        return
    if (
        getattr(os, "O_DIRECTORY", 0)
        and getattr(os, "O_NOFOLLOW", 0)
        and {os.open, os.unlink, os.rmdir, os.stat} <= os.supports_dir_fd
        and os.listdir in os.supports_fd
    ):
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        with ExitStack() as stack:
            try:
                parent_fd = os.open(root, flags & ~os.O_NOFOLLOW)
                stack.callback(os.close, parent_fd)
                for part in relative.parts[:-1]:
                    parent_fd = os.open(part, flags, dir_fd=parent_fd)
                    stack.callback(os.close, parent_fd)
                directory_fd = os.open(directory.name, flags, dir_fd=parent_fd)
                stack.callback(os.close, directory_fd)
            except OSError as exc:
                if exc.errno not in (errno.ENOENT, errno.ELOOP, errno.ENOTDIR):
                    raise
                return
            with changing_file(path, removal=True):
                try:
                    os.unlink(path.name, dir_fd=directory_fd)
                except FileNotFoundError:
                    pass

            def same_directory() -> bool:
                return os.path.samestat(
                    os.fstat(directory_fd),
                    os.stat(directory.name, dir_fd=parent_fd, follow_symlinks=False),
                )

            try:
                empty = not os.listdir(directory_fd) and same_directory()
            except (FileNotFoundError, NotADirectoryError):
                return
            if empty:
                before_file_change(path.parent, removal=True)
                try:
                    if not same_directory():
                        return
                    os.rmdir(directory.name, dir_fd=parent_fd)
                except OSError as exc:
                    if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT, errno.ENOTDIR):
                        raise
                    return
                after_file_change(path.parent)
        return

    # Without dir_fd (notably Windows), re-check before each path-based
    # deletion. This narrows, but cannot eliminate, concurrent swap races.
    def safe_directory() -> os.stat_result | None:
        parent = root
        for part in relative.parts:
            parent = parent / part
            try:
                info = parent.lstat()
            except OSError as exc:
                if exc.errno not in (errno.ENOENT, errno.ELOOP, errno.ENOTDIR):
                    raise
                return None
            if not stat.S_ISDIR(info.st_mode) or (
                getattr(info, "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                return None
        return info

    original = safe_directory()
    if original is None:
        return
    with changing_file(path, removal=True):
        if safe_directory() is None:
            return
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    try:
        empty = not any(directory.iterdir())
    except OSError as exc:
        if exc.errno not in (errno.ENOENT, errno.ELOOP, errno.ENOTDIR):
            raise
        return
    if empty:
        before_file_change(path.parent, removal=True)
        current = safe_directory()
        if current is None or not os.path.samestat(original, current):
            return
        try:
            directory.rmdir()
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT, errno.ENOTDIR):
                raise
            return
        after_file_change(path.parent)
