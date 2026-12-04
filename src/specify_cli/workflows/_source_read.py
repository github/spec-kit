"""Invocation-owned source capabilities; logical paths never authorize reads."""

from __future__ import annotations

from contextlib import contextmanager
import errno
from functools import partial
import io
import os
from pathlib import Path
import stat
import threading

from specify_cli import _file_handles as native


def components(parts):
    if isinstance(parts, str):
        parts = (parts,)
    parts = tuple(parts)
    for name in parts:
        if (
            not isinstance(name, str)
            or not name
            or name in {".", ".."}
            or any(c in name for c in "/\\\x00:")
        ):
            raise ValueError(f"Invalid source component: {name!r}")
    return parts


class _Directory:
    def __init__(self, handle, close, parent=None, name=None):
        self.handle, self.release = handle, close
        self.parent, self.name = parent, name
        self.identity = native._directory_identity(handle)
        self.lock = threading.RLock()
        self.refs = 1


class SourceDir:
    """An explicit reference. Forks survive their caller; close is idempotent."""

    def __init__(self, shared, logical_path):
        self._shared = shared
        self.path = Path(logical_path)

    @classmethod
    def from_lease(cls, lease, logical_path=None):
        held = lease.borrow()
        try:
            return cls(
                _Directory(
                    held.handle,
                    held.close,
                    getattr(held, "parent_handle", None),
                    getattr(held, "name", None),
                ),
                logical_path or held.path,
            )
        except BaseException:
            held.close()
            raise

    @classmethod
    def from_handle(cls, handle, logical_path):
        """Duplicate bootstrap's POSIX handle without reopening its pathname."""
        if os.name == "nt":
            import _winapi

            process = _winapi.GetCurrentProcess()
            fd = _winapi.DuplicateHandle(
                process, handle, process, 0, False, _winapi.DUPLICATE_SAME_ACCESS
            )
            close = partial(_winapi.CloseHandle, fd)
        else:
            fd = os.dup(handle)
            close = partial(os.close, fd)
        try:
            if os.name != "nt":
                native._directory_cloexec(fd)
            return cls(_Directory(fd, close), logical_path)
        except BaseException:
            close()
            raise

    def detach(self):
        """Independent package lifetime, without retaining invocation owners."""
        with self._using() as held:
            result = SourceDir.from_handle(held.handle, self.path)
            try:
                if os.name == "nt" and held.parent is not None:
                    parent = SourceDir.from_handle(held.parent, self.path.parent)
                    close = result._shared.release
                    result._shared.parent = parent.handle
                    result._shared.name = held.name
                    result._shared.release = lambda: (close(), parent.close())
                return result
            except BaseException:
                result.close()
                raise

    def fork(self):
        shared = self._shared
        if shared is None:
            raise ValueError("Source reader is closed")
        with shared.lock:
            if self._shared is None:
                raise ValueError("Source reader is closed")
            shared.refs += 1
            return SourceDir(shared, self.path)

    borrow = fork

    @property
    def handle(self):
        if self._shared is None:
            raise ValueError("Source reader is closed")
        return self._shared.handle

    @property
    def identity(self):
        if self._shared is None:
            raise ValueError("Source reader is closed")
        return self._shared.identity

    @contextmanager
    def _using(self):
        held = self.fork()
        try:
            yield held._shared
        finally:
            held.close()

    def close(self):
        shared = self._shared
        if shared is not None:
            with shared.lock:
                if self._shared is None:
                    return
                self._shared = None
                shared.refs -= 1
                if not shared.refs:
                    shared.release()

    def __enter__(self):
        if self._shared is None:
            raise ValueError("Source reader is closed")
        return self

    def __exit__(self, *args):
        self.close()

    def child(self, name):
        components((name,))
        parent = self.fork()
        try:
            handle, close = native.source_child(parent._shared.handle, name)
            try:
                shared = _Directory(
                    handle,
                    lambda: (close(), parent.close()),
                    parent._shared.handle,
                    name,
                )
            except BaseException:
                close()
                raise
            return SourceDir(shared, self.path / name)
        except BaseException:
            parent.close()
            raise

    def descend(self, parts):
        current = self.fork()
        try:
            for name in components(parts):
                child = current.child(name)
                current.close()
                current = child
            return current
        except BaseException:
            current.close()
            raise

    def entries(self):
        with self._using() as held:
            return native.source_names(held.handle, held.parent, held.name, held.identity)

    def kind(self, parts=()):
        parts = components(parts)
        if not parts:
            with self._using():
                return "directory"
        try:
            with self.descend(parts[:-1]) as parent, parent._using() as held:
                mode = native.source_mode(held.handle, parts[-1])
                if stat.S_ISLNK(mode):
                    raise OSError(errno.ELOOP, "Source links are not allowed")
                return (
                    "directory"
                    if stat.S_ISDIR(mode)
                    else "file"
                    if stat.S_ISREG(mode)
                    else "other"
                )
        except FileNotFoundError:
            return None

    def read_bytes(self, parts):
        parts = components(parts)
        if not parts:
            raise IsADirectoryError(self.path)
        with self.descend(parts[:-1]) as parent, parent._using() as held:
            return native.source_bytes(held.handle, parts[-1])

    def read_text(self, parts, encoding="utf-8"):
        with io.TextIOWrapper(
            io.BytesIO(self.read_bytes(parts)), encoding=encoding
        ) as stream:
            return stream.read()
