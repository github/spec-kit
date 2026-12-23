"""Scoped filesystem operations; see design/file-helper.md for the contract."""

import codecs
import errno
import os
import secrets
import shutil
import stat
import sys
import tempfile
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from copy import copy
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path, PurePath, PureWindowsPath
from typing import TypeVar
from weakref import finalize

from specify_cli._file_handles import (
    _WindowsFileIdentity, _has_inherited_allow_entry, _has_replacement_allow_entry,
    _nfs4_acl_lets_others_replace, _nfs4_acl_opens,
    _windows_create_private_directory,
    _windows_create_private_fd, _windows_remove_directory_if_same,
    _windows_delete, _windows_directory_names, _windows_entry, _windows_file_id,
    _windows_handle, _windows_mode, _windows_overwrite_fd, _windows_readlink,
    _windows_reopen, _windows_stat, rename_noreplace, windows_read_fd,
)


_PathType = TypeVar("_PathType", bound=PurePath)
_DELETE_DIR_FD_SUPPORTED = (
    {os.open, os.stat, os.readlink, os.unlink, os.rmdir} <= os.supports_dir_fd
    and os.stat in os.supports_follow_symlinks
    and os.scandir in os.supports_fd
)
_DELETE_DIRECTORY_CACHE_SIZE = 8
# Wrapping os.open must not change the underlying platform capability.
_POSIX_OPEN = os.open
_NO_FOLLOW_UTIME = {"follow_symlinks": False} if os.utime in os.supports_follow_symlinks else {}
_NO_FOLLOW_CHMOD = {"follow_symlinks": False} if os.chmod in os.supports_follow_symlinks else {}


def futime(fd: int, *, ns: tuple[int, int]) -> None:
    """Set an open file's access and modification times through its descriptor.

    Raises ``OSError(ENOTSUP)`` where ``os.utime`` takes no descriptor
    (Windows); use ``FileHelper.utime`` there.
    """
    if os.utime not in os.supports_fd:
        raise OSError(errno.ENOTSUP, "Setting times through a descriptor is unsupported on this platform")
    os.utime(fd, ns=ns)


def private_mkdtemp(*, prefix: str) -> Path:
    """Create a directory under the system temp directory only the current user can open.

    Like ``tempfile.mkdtemp``, but the directory is created owner-only on every
    supported Python, including Windows versions whose ``mkdtemp`` leaves it
    with the temp directory's inherited access-control list.
    """
    return _private_mkdtemp(prefix, hold=False).path


def pinned_private_mkdtemp(*, prefix: str) -> "PinnedDirectory":
    """Like ``private_mkdtemp``, but keep the directory in place until released.

    On Windows the checked directory's handle is held, without delete sharing,
    so nothing can rename or replace it while paths inside it are used. On
    POSIX the temp parent is already one where no other user can replace it,
    and a descriptor on the directory is held so that, once it is removed, its
    inode cannot be reused by a directory later made at the name.
    """
    return _private_mkdtemp(prefix, hold=True)


@dataclass
class PinnedDirectory:
    """A private directory, and on Windows the handle that keeps it in place."""

    path: Path
    _handle: int | None = field(default=None, repr=False)
    _identity: _WindowsFileIdentity | None = field(default=None, repr=False)
    _created: os.stat_result | None = field(default=None, repr=False)
    _fd: int | None = field(default=None, repr=False)

    def _is_created_directory(self) -> bool:
        """Whether the name still leads to the POSIX directory created, not a later one.

        The descriptor held from creation keeps the created inode allocated
        even after its name is removed, so a directory made at the name later
        cannot share its device and inode numbers. Once released, nothing at
        the name counts as the directory created.
        """
        if self._created is None:
            return os.path.lexists(self.path)
        if self._fd is None:
            return False
        try:
            return os.path.samestat(self._created, os.lstat(self.path))
        except OSError:
            return False

    def __fspath__(self) -> str:
        return str(self.path)

    def release(self) -> None:
        """Stop holding the directory in place; it stays on disk."""
        handle, self._handle = self._handle, None
        if handle is not None:
            _close_windows_handle(handle)
        fd, self._fd = self._fd, None
        if fd is not None:
            os.close(fd)

    def remove(self) -> None:
        """Remove the directory, which must be empty by now, then release it.

        On Windows the pin is released first and the directory is removed only
        if what its name opens is still the directory pinned. A handle reopened
        from the pin, with read-attributes access only and full sharing, stays
        open across that handoff, so the directory's file ID cannot be freed
        and reused by a replacement before the check. Once released, the pin no
        longer says which directory is ours, so this refuses.
        """
        try:
            if self._identity is not None:
                if self._handle is None:
                    raise FileHelperError(
                        f"Released private directory is no longer pinned: {self.path}"
                    )
                keeper = _windows_reopen(self._handle, access=0x80, sharing=0x7)
                try:
                    self.release()
                    _windows_remove_directory_if_same(self.path, self._identity)
                finally:
                    _close_windows_handle(keeper)
            elif self._is_created_directory():
                os.rmdir(self.path)
        finally:
            self.release()

    def remove_tree(self) -> None:
        """Remove everything inside the directory, then the directory, and release it.

        On Windows the pin must still be held, so the walk can only reach the
        directory created; after ``release`` the name may lead elsewhere, and
        this refuses rather than empty whatever is there now.

        Entries keep whatever modes they were given, so a read-only one is made
        writable and its removal retried. Only real entries inside are changed:
        ``os.chmod`` follows a link to its target, and the directory's parent is
        the system temp directory. Failures removing entries are passed over;
        one removing the directory itself raises.
        """
        root = self.path
        if self._identity is not None and self._handle is None:
            raise FileHelperError(f"Released private directory is no longer pinned: {root}")

        def inside(path) -> bool:
            path = Path(path)
            return path == root or root in path.parents

        def writable_and_retry(function, path, _exc_info):
            try:
                if inside(path) and not os.path.islink(path):
                    os.chmod(path, stat.S_IRWXU)
                parent = os.path.dirname(path)
                if inside(parent):
                    os.chmod(parent, stat.S_IRWXU)
                if function in (os.unlink, os.remove, os.rmdir):
                    function(path)
            except OSError:
                pass

        try:
            try:
                if self._identity is None and not self._is_created_directory():
                    raise FileNotFoundError(errno.ENOENT, "Private directory was replaced", str(root))
                shutil.rmtree(root, onerror=writable_and_retry)
                # A directory rmtree could not open was made readable above; a
                # second pass removes what the first had to leave. On Windows
                # the pin keeps ``root`` itself, which ``remove`` then takes.
                # Only the directory created is retried: once it is gone, a
                # directory another process puts at the name is not ours.
                if self._is_created_directory():
                    shutil.rmtree(root, onerror=writable_and_retry)
            except OSError:
                pass
            self.remove()
        finally:
            self.release()


def _close_windows_handle(handle: int) -> None:
    from specify_cli._file_handles import _windows_api

    _windows_api().CloseHandle(handle)


def _private_mkdtemp(prefix: str, *, hold: bool) -> PinnedDirectory:
    if any(character in prefix for character in "/\\:\0"):
        raise PathEscapeError(f"Temporary directory prefix must be a name prefix: {prefix!r}")
    parent = _trusted_temp_parent(Path(tempfile.gettempdir()))
    with FileHelper(parent) as files:
        for _ in range(tempfile.TMP_MAX):
            name = f"{prefix}{secrets.token_hex(8)}"
            try:
                created = files._create_private_directory(name, hold=hold)
            except FileExistsError:
                continue
            # The directory was created under the helper's canonical root, so
            # return that spelling: a junction or link in the temp path could
            # be repointed later, while the canonical path cannot.
            path = files.canonical_root / name
            if created is None:
                return PinnedDirectory(path)
            if os.name == "nt":
                handle, identity = created
                return PinnedDirectory(path, handle, identity)
            # The descriptor checked on creation becomes the pin, so the
            # directory is never reopened by name after its checks.
            info, fd = created
            return PinnedDirectory(path, None, None, info, fd)
    raise FileExistsError(errno.EEXIST, "No usable temporary directory name found", str(parent))


def _trusted_temp_parent(parent: Path) -> Path:
    """Resolve a POSIX temp directory, refusing one where another user could replace our entries.

    The journal writes snapshots into, and later deletes, its directory by path.
    If another user could replace entries in the temp directory or any
    directory above it (see ``_require_unreplaceable_entries``), they could
    rename a different directory onto a component of that path, before or after
    the checks. The resolved path is returned, so no link can be repointed
    later. On macOS the temp directory's own extended ACL must have no allow
    entry at all, a deliberately conservative rule: an inheritable one would
    reach the new directory.
    """
    if os.name == "nt" or not hasattr(os, "geteuid"):
        return parent
    resolved = parent.resolve(strict=True)
    # Walk from the filesystem root down, each directory opened relative to the
    # one before it, so every component checked is the child of one already
    # trusted and a swap partway through cannot make the checks describe a
    # different tree from the path returned.
    chain = (*reversed(resolved.parents), resolved)
    above: int | None = None
    try:
        for directory in chain:
            subject = f"Refusing temp directory {resolved}: {directory}"
            # Search-only, so a directory without read permission (mode 0300)
            # opens; every check below reads this one descriptor.
            try:
                if above is None:
                    fd = os.open(directory, FileHelper._directory_flags())
                else:
                    fd = os.open(directory.name, FileHelper._directory_flags(), dir_fd=above)
            except PermissionError:
                if sys.platform == "darwin" or _has_search_only_open():
                    raise
                # Without O_PATH or O_SEARCH the open needs read permission, which a
                # search-only ancestor (a root-owned 0711 /home on such a BSD) withholds. Owner
                # and mode are then read by path; no ACL is inspected off macOS, and the walk
                # continues by path from here.
                _require_unreplaceable_entries(None, subject, os.stat(directory))
                if above is not None:
                    os.close(above)
                    above = None
                continue
            try:
                _require_unreplaceable_entries(fd, subject)
                if (
                    directory == resolved
                    and sys.platform == "darwin"
                    and _has_inherited_allow_entry(fd)
                ):
                    raise PermissionError(
                        errno.EACCES,
                        f"Refusing temp directory {resolved}: its ACL has allow entries, "
                        "which can let others replace entries in it",
                    )
            except BaseException:
                os.close(fd)
                raise
            if above is not None:
                os.close(above)
            above = fd
    finally:
        if above is not None:
            os.close(above)
    return resolved


def _has_search_only_open() -> bool:
    return bool(getattr(os, "O_PATH", 0) or getattr(os, "O_SEARCH", 0))


def _require_unreplaceable_entries(
    fd: int | None, subject: str, info: os.stat_result | None = None
) -> None:
    """Refuse a directory in which anyone but the caller or root could replace entries.

    That is one owned by another user, one group or others can write without
    the sticky bit, or, on macOS, one whose extended ACL has an allow entry
    granting delete, child-delete, ACL-write or ownership rights, whomever the
    entry names. The same rights in the NFSv4 ACL a Linux mount reports are
    refused, except child-delete under the sticky bit, unless they are the
    owner's. ACLs on other systems are not inspected. ``info``
    defaults to ``fd``'s ``fstat``; ``subject`` starts each error message.
    """
    if info is None:
        assert fd is not None
        info = os.fstat(fd)
    if hasattr(os, "geteuid") and info.st_uid not in (0, os.geteuid()):
        raise PermissionError(
            errno.EACCES,
            f"{subject} is owned by uid {info.st_uid}, who could replace entries in it",
        )
    writable = stat.S_IMODE(info.st_mode) & (stat.S_IWGRP | stat.S_IWOTH)
    if writable and not info.st_mode & stat.S_ISVTX:
        who = "others" if writable & stat.S_IWOTH else "its group"
        raise PermissionError(
            errno.EACCES,
            f"{subject} is writable by {who} and lacks the sticky bit, "
            "so they could replace entries in it",
        )
    if sys.platform == "darwin" and fd is not None and _has_replacement_allow_entry(fd):
        raise PermissionError(
            errno.EACCES,
            f"{subject} has ACL allow entries that let others remove, rename or "
            "re-permission entries in it",
        )
    if fd is not None and _nfs4_acl_lets_others_replace(
        fd, sticky=bool(info.st_mode & stat.S_ISVTX)
    ):
        raise PermissionError(
            errno.EACCES,
            f"{subject} has an NFSv4 ACL that lets others remove, rename or "
            "re-permission entries in it",
        )


def _remove_created(
    directory: int, name: str, created: os.stat_result | None, error: BaseException
) -> None:
    """Unlink ``name`` if it still has the created file's identity (best effort).

    A name that now holds a different file is left in place and named in a note
    on ``error``, so the caller learns that cleanup did not happen.
    """
    if created is None:
        error.add_note(f"Left {name}, which may be empty; delete it before retrying")
        return
    try:
        current = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        error.add_note(
            f"Found nothing at {name} to remove: the partial file was moved or deleted "
            "by another process and may still exist elsewhere"
        )
        return
    except OSError as cleanup_error:
        error.add_note(f"Could not remove partial file {name}: {cleanup_error}")
        return
    if (current.st_dev, current.st_ino) != (created.st_dev, created.st_ino):
        error.add_note(
            f"Left {name}: another writer replaced the partial file, so it was not removed; "
            "the partial file may still exist under another name"
        )
        return
    try:
        # Accepted residual race: POSIX has no unlink-if-inode, so a writer that
        # swaps the leaf between this stat and the unlink loses its file. Both
        # calls go through the same directory descriptor with nothing between
        # them, and the caller pins the created inode so its number cannot be
        # reused by a replacement that would then pass the check above.
        os.unlink(name, dir_fd=directory)
    except OSError as cleanup_error:
        error.add_note(f"Could not remove partial file {name}: {cleanup_error}")


def _require_owner_only(fd: int, info: os.stat_result, name: str) -> None:
    """Refuse a new, still-empty file or directory that someone other than its owner can open.

    Group or other mode bits mean the filesystem ignored the creation mode, and a
    different owner means it mapped ownership. On
    macOS, a parent's inheritable ACEs are added to a new file whatever its mode,
    and they cannot be withheld from a directory-relative create, so such a file
    is refused before any content reaches it. So is one whose NFSv4 ACL, as a
    Linux mount reports it, opens the content to anyone but the owner. ACLs on
    other POSIX systems, and rules a server applies without reporting them (an SMB
    share's, for example), are not inspected.
    """
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise PermissionError(
            errno.EACCES,
            f"Filesystem did not create {name} owner-only "
            f"(mode {stat.S_IMODE(info.st_mode):o})",
        )
    # A mapped or fixed-ownership filesystem can give the file to another user,
    # who could then read the private content however tight its mode is.
    if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
        raise PermissionError(
            errno.EACCES,
            f"Filesystem created {name} owned by uid {info.st_uid}, not the caller",
        )
    if sys.platform == "darwin" and _has_inherited_allow_entry(fd):
        raise PermissionError(
            errno.EACCES,
            f"Refusing {name}: its directory's inheritable ACL entries allow "
            "others access",
        )
    if _nfs4_acl_opens(fd, directory=stat.S_ISDIR(info.st_mode)):
        raise PermissionError(
            errno.EACCES, f"Refusing {name}: its NFSv4 ACL allows others access",
        )


def _restore_owner_mode(fd: int, info: os.stat_result) -> os.stat_result:
    """Give the owner back the read and write bits a restrictive umask withheld."""
    if stat.S_IMODE(info.st_mode) & 0o600 == 0o600 or info.st_uid != os.geteuid():
        return info
    os.fchmod(fd, 0o600)
    return os.fstat(fd)


def _require_owner_readable(directory: int, name: str) -> None:
    """Refuse a new file its owner cannot read back, whatever denies it."""
    effective = os.access in os.supports_effective_ids
    if not os.access(name, os.R_OK, dir_fd=directory, effective_ids=effective):
        raise PermissionError(
            errno.EACCES, f"Refusing to write {name}: its owner could not read it back",
        )


def _full_fsync(fd: int) -> None:
    """Flush to stable storage; macOS ``fsync`` alone leaves data in the drive cache."""
    os.fsync(fd)
    if sys.platform == "darwin":
        import fcntl

        try:
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
        except OSError as error:
            # Not every filesystem supports it, and fsync has already run.
            if error.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL, errno.ENOTTY):
                raise


def _write_all(fd: int, content: bytes) -> None:
    view = memoryview(content)
    while view:
        count = os.write(fd, view)
        if count == 0:
            raise OSError(errno.EIO, "Write made no progress")
        view = view[count:]


def _change_descriptor(fd: int, change: Callable[[int | str], None]) -> None:
    """Apply ``change`` (a bound ``os.chmod`` or ``os.utime``) to the open file ``fd``.

    Linux refuses both on an ``O_PATH`` descriptor; its ``/proc`` entry names the
    same file, as glibc's own ``fchmodat`` fallback uses. Without ``/proc`` this
    raises ``ENOTSUP``.
    """
    try:
        change(fd)
    except OSError as exc:
        if exc.errno != errno.EBADF or not sys.platform.startswith("linux"):
            raise
        try:
            change(f"/proc/self/fd/{fd}")
        except FileNotFoundError:
            raise OSError(
                errno.ENOTSUP, "Changing metadata through a path-only descriptor needs /proc"
            ) from exc


def _strip_extended_length_prefix(path: _PathType) -> _PathType:
    """Normalize Windows extended drive/UNC spellings for comparison only."""
    raw = str(path)
    if raw.lower().startswith("\\\\?\\unc\\"):
        return type(path)("\\\\" + raw[len("\\\\?\\UNC\\"):])
    if raw.startswith("\\\\?\\"):
        return type(path)(raw[len("\\\\?\\"):])
    return path


def _windows_extended_path(path: _PathType) -> _PathType:
    raw = str(path)
    if raw.startswith("\\\\?\\"):
        return path
    if raw.startswith("\\\\"):
        return type(path)("\\\\?\\UNC\\" + raw[2:])
    return type(path)("\\\\?\\" + raw)


class FileHelperError(ValueError):
    """An operation violates the scoped filesystem contract."""


class SymlinkDeniedError(FileHelperError):
    """An accessed symlink requires explicit traversal permission."""


class PathEscapeError(FileHelperError):
    """An accessed path is outside the established root."""


class UnsupportedPathError(FileHelperError):
    """An accessed object cannot be used by the requested operation."""


class _SpecialFileError(UnsupportedPathError):
    """An entry is neither a directory, regular file, nor symlink."""


@dataclass(frozen=True)
class _WindowsDirectory:
    path: Path
    handle: int


@dataclass
class _WalkDirectories:
    root: Path
    root_handle: int | _WindowsDirectory
    flags: int
    resources: ExitStack
    opened: dict[Path, _WindowsDirectory] = field(default_factory=dict)
    current: tuple[Path, int] | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        if isinstance(self.root_handle, int):
            self.resources.callback(self._release_current)

    def _release_current(self) -> None:
        current, self.current = self.current, None
        if current is not None:
            os.close(current[1])

    def _posix_directory(self, path: Path, root_fd: int) -> int:
        current_path, parent = self.current or (self.root, root_fd)
        if path == current_path:
            return parent
        if path.parent != current_path:
            # Re-anchor jumps, including "..", rather than following a moved
            # directory's physical parent outside the retained root.
            self._release_current()
            current_path, parent = self.root, root_fd
        for part in path.relative_to(current_path).parts:
            child = os.open(part, self.flags, dir_fd=parent)
            previous = self.current
            current_path = current_path / part
            self.current = (current_path, child)
            if previous is not None:
                os.close(previous[1])
            parent = child
        return parent

    def directory(self, path: Path) -> int | _WindowsDirectory:
        path.relative_to(self.root)
        if isinstance(self.root_handle, int):
            return self._posix_directory(path, self.root_handle)
        if path == self.root:
            return self.root_handle
        if path not in self.opened:
            parent = self.directory(path.parent)
            if not isinstance(parent, _WindowsDirectory):
                raise FileHelperError("Expected a native Windows directory")
            try:
                handle = self.resources.enter_context(_windows_handle(
                    Path(path.name), directory=True, parent=parent.handle
                ))
            except OSError as exc:
                if exc.errno == errno.EINVAL and getattr(exc, "winerror", None) is None:
                    raise NotADirectoryError(
                        errno.ENOTDIR, "Expected a directory", str(path)
                    ) from exc
                raise
            self.opened[path] = _WindowsDirectory(path, handle)
        return self.opened[path]


@dataclass(frozen=True)
class _DeletionEntry:
    path: Path
    directory: bool
    children: tuple["_DeletionEntry", ...] = ()


@dataclass
class _DeletionDirectories:
    root: Path
    root_fd: int
    flags: int
    resources: ExitStack
    opened: OrderedDict[Path, int] = field(default_factory=OrderedDict)

    def __post_init__(self) -> None:
        self.resources.callback(self.close)

    def close(self) -> None:
        while self.opened:
            _, fd = self.opened.popitem()
            os.close(fd)

    def discard(self, path: Path) -> None:
        fd = self.opened.pop(path, None)
        if fd is not None:
            os.close(fd)

    def directory(self, path: Path) -> int:
        path.relative_to(self.root)
        ancestor = path
        suffix = []
        while ancestor != self.root and ancestor not in self.opened:
            suffix.append(ancestor.name)
            ancestor = ancestor.parent
        parent = self.root_fd if ancestor == self.root else self.opened[ancestor]
        if ancestor in self.opened:
            self.opened.move_to_end(ancestor)
        for name in reversed(suffix):
            child = os.open(name, self.flags, dir_fd=parent)
            ancestor = ancestor / name
            self.opened[ancestor] = child
            if len(self.opened) > _DELETE_DIRECTORY_CACHE_SIZE:
                _, oldest = self.opened.popitem(last=False)
                os.close(oldest)
            parent = child
        return parent


@dataclass(frozen=True)
class FileHelper:
    """Own operations beneath one trusted root with an immutable link policy.

    Relative operation paths are relative to ``root``, not the process cwd.
    The root itself is a trusted alias boundary, resolved once on construction.
    """

    root: Path
    allow_symlinks: bool = False
    _canonical_root: Path = field(init=False, repr=False)
    _root_stat: os.stat_result = field(init=False, repr=False, compare=False)
    _root_anchor: int | Path | None = field(init=False, repr=False, compare=False)
    _root_anchor_error: OSError | None = field(init=False, repr=False, compare=False)
    _windows_root_id: _WindowsFileIdentity | None = field(init=False, repr=False, compare=False)
    _windows_root_handle: int | None = field(init=False, repr=False, compare=False)
    _root_cleanup: finalize = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        root = Path(self.root).absolute()
        canonical = root.resolve(strict=True)
        root_stat = canonical.stat()
        if not stat.S_ISDIR(root_stat.st_mode):
            raise NotADirectoryError(root)
        object.__setattr__(self, "root", root)
        object.__setattr__(self, "_canonical_root", canonical)
        object.__setattr__(self, "_root_stat", root_stat)
        with ExitStack() as resources:
            anchor: int | Path | None = None
            anchor_error: OSError | None = None
            windows_root_id: _WindowsFileIdentity | None = None
            windows_root_handle: int | None = None
            if os.name == "nt":
                with ExitStack() as reference:
                    try:
                        handle = reference.enter_context(
                            _windows_handle(canonical, directory=True, pin=False)
                        )
                        self._check_deletion_root(_windows_stat(handle))
                        windows_root_id = _windows_file_id(handle)
                    except OSError as exc:
                        # Other operations do not require deletion's handle capability.
                        exc.__traceback__ = None
                        anchor_error = exc
                    else:
                        self._check_deletion_root(canonical.stat())
                        resources.enter_context(reference.pop_all())
                        anchor = canonical
                        windows_root_handle = handle
            elif (
                _DELETE_DIR_FD_SUPPORTED
                and getattr(os, "O_NOFOLLOW", 0)
                and getattr(os, "O_DIRECTORY", 0)
            ):
                anchor = os.open(canonical, self._directory_flags())
                resources.callback(os.close, anchor)
                self._check_deletion_root(os.fstat(anchor))
            object.__setattr__(self, "_root_anchor", anchor)
            object.__setattr__(self, "_root_anchor_error", anchor_error)
            object.__setattr__(self, "_windows_root_id", windows_root_id)
            object.__setattr__(self, "_windows_root_handle", windows_root_handle)
            object.__setattr__(self, "_root_cleanup", finalize(self, resources.pop_all().close))

    def close(self) -> None:
        """Release retained root handles; closing more than once is harmless."""
        self._root_cleanup()

    def _require_open(self) -> None:
        if not self._root_cleanup.alive:
            raise FileHelperError("FileHelper is closed")

    def __enter__(self) -> "FileHelper":
        self._require_open()
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _parts(self, path: PurePath) -> tuple[str, ...]:
        original = path
        if isinstance(path, PureWindowsPath):
            path = _strip_extended_length_prefix(path)
        if not path.is_absolute():
            if original.anchor or path.anchor:
                raise PathEscapeError(f"Rooted-relative, drive-relative, or device path is not permitted: {original}")
            return path.parts
        for root in (self.root, self._canonical_root):
            if isinstance(root, PureWindowsPath):
                root = _strip_extended_length_prefix(root)
            try:
                return path.relative_to(root).parts
            except ValueError:
                continue
        raise PathEscapeError(f"Path is outside root {self.root}: {original}")

    @staticmethod
    def _entry_mode(path: Path, *, dir_fd: int | None = None) -> int:
        entry = (
            path.lstat() if dir_fd is None
            else os.stat(path.name, dir_fd=dir_fd, follow_symlinks=False)
        )
        if (
            getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            and not stat.S_ISLNK(entry.st_mode)
        ):
            raise UnsupportedPathError(
                f"Unsupported Windows reparse point (including directory junctions): {path}"
            )
        return entry.st_mode

    def _walk(
        self,
        parts: tuple[str, ...],
        *,
        allow_missing: bool = False,
        follow_leaf: bool = True,
        links: tuple[Path, ...] = (),
        directories: _WalkDirectories | None = None,
    ) -> Path:
        current = self._canonical_root
        for index, part in enumerate(parts):
            directory = directories.directory(current) if directories is not None else None
            directory_fd = directory if isinstance(directory, int) else None
            if directories is None and not current.is_dir():
                if not (allow_missing and not current.exists()):
                    raise NotADirectoryError(current)
            if part == "..":
                if current == self._canonical_root:
                    raise PathEscapeError(f"Symlink target escapes root {self.root}")
                current = current.parent
                continue
            candidate = current / part
            try:
                mode = self._deletion_entry_mode(candidate, parent=directory) if (
                    isinstance(directory, _WindowsDirectory)
                ) else self._entry_mode(candidate, dir_fd=directory_fd)
            except FileNotFoundError:
                if not allow_missing:
                    raise
                current = candidate
                continue
            if stat.S_ISLNK(mode):
                if not self.allow_symlinks:
                    raise SymlinkDeniedError(
                        f"Refusing symlink {candidate}; explicitly allow symlinks "
                        "on this FileHelper to use supported contained targets"
                    )
                if not follow_leaf and index == len(parts) - 1:
                    return candidate
                if candidate in links or len(links) >= 40:
                    raise UnsupportedPathError(f"Symlink cycle or excessive chain: {candidate}")
                if isinstance(directory, _WindowsDirectory):
                    with _windows_entry(directory.handle, part) as handle:
                        target = Path(_windows_readlink(handle))
                elif directory_fd is None:
                    target = Path(os.readlink(candidate))
                else:
                    target = Path(os.readlink(part, dir_fd=directory_fd))
                target_parts = self._parts(target)
                if not target.is_absolute():
                    target_parts = current.relative_to(self._canonical_root).parts + target_parts
                # Resolve the link target strictly, even when creating a new child.
                current = self._walk(
                    target_parts, links=links + (candidate,), directories=directories
                )
            elif stat.S_ISDIR(mode) or stat.S_ISREG(mode):
                current = candidate
            else:
                raise _SpecialFileError(f"Unsupported filesystem object: {candidate}")
        return current

    def _path(
        self, path: Path | str, *, allow_missing: bool = False, follow_leaf: bool = True,
        root_handle: int | _WindowsDirectory | None = None,
    ) -> Path:
        self._require_open()
        original = Path(path)
        parts = self._parts(original)
        if ".." in parts:
            raise PathEscapeError(f"Parent traversal is not an operation path: {original}")
        with ExitStack() as resources:
            directories = (
                _WalkDirectories(
                    self._canonical_root, root_handle,
                    0 if isinstance(root_handle, _WindowsDirectory) else self._directory_flags(), resources,
                )
                if root_handle is not None else None
            )
            return self._walk(
                parts, allow_missing=allow_missing, follow_leaf=follow_leaf, directories=directories
            )

    @staticmethod
    def _require_file(path: Path) -> None:
        if not stat.S_ISREG(path.stat().st_mode):
            raise UnsupportedPathError(f"Expected a regular file: {path}")

    @staticmethod
    def _require_directory(path: Path) -> None:
        if not stat.S_ISDIR(path.stat().st_mode):
            raise NotADirectoryError(path)

    def _windows_parent(self, stack: ExitStack, directory: Path) -> int:
        """Pin each resolved directory from the root using parent-relative handles."""
        parent = stack.enter_context(_windows_handle(
            self._canonical_root, directory=True, traverse=True,
        ))
        for part in directory.relative_to(self._canonical_root).parts:
            parent = stack.enter_context(_windows_handle(
                Path(part), directory=True, parent=parent, traverse=True,
            ))
        return parent

    @property
    def canonical_root(self) -> Path:
        """``root`` with OS and link aliases resolved, as fixed on construction."""
        return self._canonical_root

    def access(self, path: Path | str, mode: int) -> bool:
        """Return whether ``os.access`` grants ``mode`` on an existing entry.

        The entry is found and anchored as ``stat`` finds it, so a leaf link is
        refused or resolved by the normal policy walk; a leaf swapped for a link
        after that walk is followed. Like ``os.access``, the answer uses the
        real user and group ids on POSIX; on Windows it reflects only existence
        and the read-only attribute, not the DACL. It is advisory: act through a
        descriptor and handle its errors. On POSIX the root is checked by path
        after confirming it is still the established root, so a root swapped for
        a link in between can be answered for its target. On Windows the root is
        compared with the identity retained on construction, which still permits
        renaming it.
        """
        destination = self._path(path)
        if os.name == "nt":
            # Pin the hierarchy as ``stat`` does; Windows ``os.access`` has no ``dir_fd``.
            # The root's own handle refuses a root since replaced by a reparse point.
            with ExitStack() as stack:
                if destination == self._canonical_root:
                    handle = stack.enter_context(_windows_handle(
                        self._canonical_root, directory=True, traverse=True,
                    ))
                    self._require_established_windows_root(handle)
                else:
                    self._windows_parent(stack, destination.parent)
                return os.access(destination, mode)
        unsupported = "Anchored access check is unsupported on this platform"
        if os.access not in os.supports_dir_fd:
            raise OSError(errno.ENOTSUP, unsupported)
        if destination == self._canonical_root:
            # Check the entry itself, not ``.`` under a descriptor, which would also
            # need search permission. A missing root raises; one replaced by a link
            # or another directory is refused rather than followed.
            current = os.stat(destination, follow_symlinks=False)
            if stat.S_ISLNK(current.st_mode):
                raise OSError(errno.ELOOP, "The root was replaced by a link", str(destination))
            if not os.path.samestat(self._root_stat, current):
                raise FileHelperError(f"Established root changed: {destination}")
            return os.access(destination, mode)
        with self._posix_directory(destination.parent, unsupported_message=unsupported) as directory:
            # No ``follow_symlinks=False``: the walk already handled a leaf link,
            # and without ``faccessat2`` libc emulates that flag from mode bits.
            return os.access(destination.name, mode, dir_fd=directory)

    def _require_established_windows_root(self, handle: int) -> None:
        """Refuse a root renamed away and replaced since construction."""
        reference, identity = self._windows_root_handle, self._windows_root_id
        if reference is not None and identity is not None:
            same = (
                _windows_file_id(handle, kind=identity.kind)
                == _windows_file_id(reference, kind=identity.kind)
            )
        else:
            same = os.path.samestat(self._root_stat, _windows_stat(handle))
        if not same:
            raise FileHelperError(f"Established root changed: {self._canonical_root}")

    def stat(self, path: Path | str) -> os.stat_result:
        """Return the metadata of an existing entry, resolving only allowed links.

        The leaf is queried relative to its parent directory once that directory
        is opened through the anchored hierarchy (``dir_fd`` on POSIX, parent
        handle on Windows), so a parent swapped after that open cannot redirect
        the lookup.
        """
        destination = self._path(path)
        if destination == self._canonical_root:
            return os.stat(destination, follow_symlinks=False)
        if os.name == "nt":
            with ExitStack() as stack:
                parent = self._windows_parent(stack, destination.parent)
                with _windows_entry(parent, destination.name) as handle:
                    self._windows_entry_mode(handle, destination)
                    return _windows_stat(handle)
        unsupported = "Anchored stat is unsupported on this platform"
        if os.stat not in os.supports_dir_fd or os.stat not in os.supports_follow_symlinks:
            raise OSError(errno.ENOTSUP, unsupported)
        with self._posix_directory(destination.parent, unsupported_message=unsupported) as directory:
            return os.stat(destination.name, dir_fd=directory, follow_symlinks=False)

    def directory_exists(self, path: Path | str) -> bool:
        """Return False for absence only; reject wrong types and forbidden paths."""
        try:
            directory = self._path(path)
        except FileNotFoundError:
            return False
        except _SpecialFileError as exc:
            raise NotADirectoryError(str(exc)) from exc
        self._require_directory(directory)
        return True

    def mkdir(
        self, path: Path | str, *, parents: bool = False, exist_ok: bool = False
    ) -> None:
        """Create a directory, preflighting the entire requested hierarchy."""
        destination = self._path(path, allow_missing=True)
        destination.mkdir(parents=parents, exist_ok=exist_ok)

    def iterdir(
        self, path: Path | str, *, select: Callable[[str], bool] | None = None,
    ) -> tuple[Path, ...]:
        """Enumerate immediate entries, validating only names selected by the caller."""
        requested = Path(path)
        destination = self._path(requested)
        self._require_directory(destination)
        returned_parent = requested if requested.is_absolute() else self.root / requested
        entries = []
        with os.scandir(destination) as iterator:
            names = sorted(entry.name for entry in iterator)
        for name in names:
            if select is not None and not select(name):
                continue
            candidate = destination / name
            mode = self._entry_mode(candidate)
            if stat.S_ISLNK(mode):
                if not self.allow_symlinks:
                    raise SymlinkDeniedError(f"Refusing to enumerate symlink: {candidate}")
                self._path(candidate)
            elif not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                raise UnsupportedPathError(f"Unsupported filesystem object: {candidate}")
            entries.append(returned_parent / name)
        return tuple(entries)

    def move_noreplace(self, source: Path | str, destination: Path | str) -> None:
        """Atomically move a staged file or directory without clobbering a destination."""
        source_path = self._path(source, follow_leaf=False)
        source_mode = self._entry_mode(source_path)
        if not (stat.S_ISREG(source_mode) or stat.S_ISDIR(source_mode)):
            raise UnsupportedPathError(
                f"Unsupported filesystem object: {source_path}"
            )

        destination_path = self._path(
            destination, allow_missing=True, follow_leaf=False
        )
        try:
            self._entry_mode(destination_path)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError(
                errno.EEXIST, os.strerror(errno.EEXIST), str(destination_path)
            )
        rename_noreplace(source_path, destination_path)

    @contextmanager
    def temporary_directory(
        self, parent: Path | str, *, prefix: str = "speckit-"
    ) -> Iterator[Path]:
        """Create and clean up a staging directory beneath an existing in-root parent."""
        if any(character in prefix for character in "/\\:\0"):
            raise PathEscapeError(f"Temporary directory prefix must be a name prefix: {prefix!r}")
        requested = Path(parent)
        parent_path = self._path(requested)
        self._require_directory(parent_path)
        staging = Path(tempfile.mkdtemp(prefix=prefix, dir=parent_path))
        returned_parent = requested if requested.is_absolute() else self.root / requested

        def cleanup() -> None:
            try:
                self._entry_mode(staging)
            except FileNotFoundError:
                return
            self.delete(staging, recursive=True)

        try:
            yield returned_parent / staging.name
        except BaseException as body_error:
            try:
                cleanup()
            except BaseException as cleanup_error:
                body_error.add_note(f"Could not clean up staging directory {staging}: {cleanup_error}")
            raise
        else:
            cleanup()

    def read_bytes(self, path: Path | str) -> bytes:
        with self.open_read(path) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
            return stream.read()

    @contextmanager
    def open_read(self, path: Path | str) -> Iterator[int]:
        """Yield a blocking binary read descriptor on an existing regular file.

        The helper closes the descriptor on exit, so the caller must not close it;
        ``os.dup`` it to keep the file open longer.
        """
        destination = self._path(path)
        self._require_file(destination)
        with ExitStack() as stack:
            if os.name == "nt":
                parent = self._windows_parent(stack, destination.parent)
                handle = stack.enter_context(_windows_handle(
                    Path(destination.name), directory=False, parent=parent,
                ))
                fd = stack.enter_context(windows_read_fd(handle))
            else:
                unsupported = "Safe scoped reads are unsupported on this platform"
                if not getattr(os, "O_NONBLOCK", 0):
                    raise OSError(errno.ENOTSUP, unsupported)
                with self._posix_directory(destination.parent, unsupported_message=unsupported) as parent:
                    fd = os.open(
                        destination.name,
                        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0),
                        dir_fd=parent,
                    )
                    stack.callback(os.close, fd)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise UnsupportedPathError(f"Expected a regular file: {destination}")
            if os.name != "nt":
                # Opened non-blocking only so a FIFO swapped in cannot hang the open.
                os.set_blocking(fd, True)
            yield fd

    def read_text(self, path: Path | str, *, encoding: str = "utf-8") -> str:
        return self.read_bytes(path).decode(encoding)

    @contextmanager
    def _posix_directory(self, directory: Path, *, unsupported_message: str) -> Iterator[int]:
        """Walk an already policy-resolved parent with bounded descriptor ownership."""
        parts = directory.relative_to(self._canonical_root).parts
        if not (
            getattr(os, "O_NOFOLLOW", 0)
            and getattr(os, "O_DIRECTORY", 0)
            and _POSIX_OPEN in os.supports_dir_fd
        ):
            raise OSError(errno.ENOTSUP, unsupported_message)
        flags = self._directory_flags()
        parent = os.open(self._canonical_root, flags)
        try:
            for part in parts:
                child = os.open(part, flags, dir_fd=parent)
                os.close(parent)
                parent = child
            yield parent
        finally:
            os.close(parent)

    @contextmanager
    def _creation_directory(self, directory: Path) -> Iterator[int | Path]:
        """Anchor an already policy-resolved parent without following new links."""
        if os.name == "nt":
            parts = directory.relative_to(self._canonical_root).parts
            with ExitStack() as stack:
                current = self._canonical_root
                # Traverse rather than list access: creating an entry needs no
                # listing, and FILE_TRAVERSE still takes part in sharing checks.
                stack.enter_context(_windows_handle(current, directory=True, traverse=True))
                for part in parts:
                    current = current / part
                    stack.enter_context(_windows_handle(current, directory=True, traverse=True))
                yield current
            return

        with self._posix_directory(
            directory, unsupported_message="Anchored file creation is unsupported on this platform",
        ) as parent:
            yield parent

    def create_bytes(self, path: Path | str, content: bytes, *, mode: int = 0o644) -> None:
        """Exclusively create a file; never overwrite an existing entry."""
        destination = self._path(path, allow_missing=True, follow_leaf=False)
        try:
            self._entry_mode(destination)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(destination))
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_NOFOLLOW", 0)
        with self._creation_directory(destination.parent) as directory:
            if isinstance(directory, Path):
                fd = os.open(directory / destination.name, flags, mode)
            else:
                fd = os.open(destination.name, flags, mode, dir_fd=directory)
            try:
                stream = os.fdopen(fd, "wb")
            except BaseException:
                os.close(fd)
                raise
            with stream:
                stream.write(content)

    def create_text(
        self, path: Path | str, content: str, *, encoding: str = "utf-8", mode: int = 0o644
    ) -> None:
        self.create_bytes(path, content.encode(encoding), mode=mode)

    def create_private_bytes(self, path: Path | str, content: bytes) -> os.stat_result:
        """Exclusively create a file only the current user can open, flushed to disk.

        Owner-only access is checked before any content is written on Linux, macOS
        and Windows, as far as the filesystem reports it: rules that a network
        server applies without reporting them, and ACLs on other POSIX systems,
        are outside the guarantee. The owner can read the file whatever the umask.

        Returns the file's metadata, read through the descriptor that wrote it, so
        a caller can later tell it from an entry that replaced it.

        A failure after creation removes the file this call created, best effort:
        the name is unlinked only if it still has the created file's identity, but
        that check is not atomic with the unlink, so a file another process swaps
        in between the two can be removed instead. The exception is a failed final
        close after the content was written and flushed: it raises, but leaves the
        file in place and names it in a note, so inspect it before retrying.
        """
        if os.name == "nt" and ":" in Path(path).name:
            # A named NTFS stream shares its base file's security descriptor, so
            # the owner-only descriptor would not apply to it.
            raise UnsupportedPathError(f"Refusing to create a named stream: {path}")
        destination = self._path(path, allow_missing=True, follow_leaf=False)
        try:
            self._entry_mode(destination)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(destination))
        with self._creation_directory(destination.parent) as directory:
            if isinstance(directory, Path):
                return self._windows_create_private(directory / destination.name, content)
            else:
                return self._posix_create_private(directory, destination.name, content)

    def create_private_directory(self, path: Path | str) -> None:
        """Exclusively create a directory only the current user can open.

        Parents must exist. On POSIX a parent in which anyone but the caller or
        root could rename entries (another owner, group or other write without
        the sticky bit, such as ``0775``, or a macOS ACL granting it) is refused
        with ``PermissionError`` before anything is created. On Windows its protected access-control list is
        inherited by everything later created inside; on POSIX others cannot
        search it, whatever modes its entries have. A directory that comes out
        open to others is removed and refused.
        """
        self._create_private_directory(path)

    def _create_private_directory(
        self, path: Path | str, *, hold: bool = False
    ) -> tuple[int, _WindowsFileIdentity] | tuple[os.stat_result, int] | None:
        """``create_private_directory``; with ``hold``, also return what pins the directory.

        That is the handle and identity on Windows, and on POSIX the directory's
        metadata and the descriptor its checks were made through.
        """
        if os.name == "nt" and ":" in Path(path).name:
            raise UnsupportedPathError(f"Refusing to create a named stream: {path}")
        destination = self._path(path, allow_missing=True, follow_leaf=False)
        try:
            self._entry_mode(destination)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(destination))
        with self._creation_directory(destination.parent) as directory:
            if isinstance(directory, Path):
                return _windows_create_private_directory(directory / destination.name, hold=hold)
            # mkdir returns no handle on what it made, so a directory renamed
            # onto the name before the checks after it would pass them. Only a
            # parent in which no one else can rename entries rules that out.
            _require_unreplaceable_entries(
                directory, f"Refusing to create {destination}: its parent {destination.parent}"
            )
            return self._posix_create_private_directory(directory, destination.name, hold=hold)

    @staticmethod
    def _posix_create_private_directory(
        directory: int, name: str, *, hold: bool = False
    ) -> tuple[os.stat_result, int] | None:
        """Make ``name`` owner-only; with ``hold``, return its metadata and checked descriptor."""
        os.mkdir(name, 0o700, dir_fd=directory)
        created: os.stat_result | None = None
        fd = -1
        try:
            created = os.stat(name, dir_fd=directory, follow_symlinks=False)
            # Search or path-only access, so a umask that strips read from the
            # new directory (a private ``0300``) does not fail the check.
            fd = os.open(name, FileHelper._directory_flags(), dir_fd=directory)
            if not os.path.samestat(os.fstat(fd), created):
                raise FileHelperError(f"Another process replaced the new directory {name}")
            _require_owner_only(fd, created, name)
            if hold:
                held, fd = fd, -1
                return created, held
            return None
        except BaseException as error:
            # Only the directory this call made is removed; rmdir refuses one
            # that already holds entries.
            try:
                if created is None:
                    error.add_note(f"Left {name}, which may be empty; delete it before retrying")
                elif os.path.samestat(os.stat(name, dir_fd=directory, follow_symlinks=False), created):
                    os.rmdir(name, dir_fd=directory)
                else:
                    error.add_note(f"Left {name}: another process replaced the new directory")
            except OSError as cleanup_error:
                error.add_note(f"Could not remove empty directory {name}: {cleanup_error}")
            raise
        finally:
            if fd >= 0:
                os.close(fd)

    @staticmethod
    def _posix_create_private(directory: int, name: str, content: bytes) -> os.stat_result:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_CLOEXEC", 0)
        fd = os.open(name, flags, 0o600, dir_fd=directory)
        created: os.stat_result | None = None
        pin: int | None = None
        try:
            created = os.fstat(fd)
            # Holds the created inode until any cleanup is done, even if the final
            # close releases ``fd``, so a replacement cannot reuse its number and
            # pass the identity check.
            pin = os.dup(fd)
            _require_owner_only(fd, _restore_owner_mode(fd, created), name)
            _require_owner_readable(directory, name)
            _write_all(fd, content)
            _full_fsync(fd)
            finished = os.fstat(fd)
            closing, fd = fd, -1
            os.close(closing)
        except BaseException as error:
            try:
                _remove_created(directory, name, created, error)
            finally:
                for descriptor in (fd, -1 if pin is None else pin):
                    if descriptor >= 0:
                        try:
                            os.close(descriptor)
                        except OSError as close_error:
                            error.add_note(f"Could not close {name}: {close_error}")
            raise
        # The duplicate is now the file's last descriptor, so its close is the
        # one that reports a deferred write error (NFS, for example).
        try:
            os.close(pin)
        except OSError as close_error:
            close_error.add_note(
                f"Wrote and flushed {name}, but closing it failed; check its content "
                "before relying on it"
            )
            raise
        # Best effort: the anchor may be O_PATH or search-only, which fsync rejects.
        try:
            parent = os.open(
                ".", os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0),
                dir_fd=directory,
            )
        except OSError:
            return finished
        try:
            _full_fsync(parent)
        except OSError:
            pass
        finally:
            try:
                os.close(parent)
            except OSError:
                pass
        return finished

    @staticmethod
    def _windows_create_private(path: Path, content: bytes) -> os.stat_result:
        fd = _windows_create_private_fd(path)
        try:
            _write_all(fd, content)
            _full_fsync(fd)
            finished = os.fstat(fd)
        except BaseException as error:
            import msvcrt

            # The handle shares nothing, so it can only name the created file.
            try:
                _windows_delete(msvcrt.get_osfhandle(fd))
            except Exception as cleanup_error:
                error.add_note(f"Could not remove partial file {path}: {cleanup_error}")
            try:
                os.close(fd)
            except OSError as close_error:
                error.add_note(f"Could not close {path}: {close_error}")
            raise
        try:
            os.close(fd)
        except OSError as error:
            # The handle is gone, so it can no longer remove the file.
            error.add_note(f"{path} was written and flushed but may need deleting before a retry")
            raise
        return finished

    def write_bytes(self, path: Path | str, content: bytes, *, mode: int = 0o644) -> None:
        """Atomically create/replace a file, preserving any allowed leaf link."""
        destination = self._path(path, allow_missing=True)
        if destination.exists():
            self._require_file(destination)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with ExitStack() as staging:
            fd, stage, parent_fd = self._open_atomic_stage(destination, flags, mode, staging)
            published = False
            try:
                try:
                    with os.fdopen(fd, "wb", closefd=False) as stream:
                        stream.write(content)
                    if parent_fd is not None:
                        os.fchmod(fd, mode)
                finally:
                    os.close(fd)
                if parent_fd is None:
                    stage.chmod(mode)
                if self._path(path, allow_missing=True) != destination:
                    raise FileHelperError(f"Destination changed during write: {path}")
                if parent_fd is None:
                    os.replace(stage, destination)
                else:
                    os.replace(stage, destination, src_dir_fd=parent_fd)
                published = True
            finally:
                if not published:
                    self._unlink_atomic_stage(stage, parent_fd)

    def _open_atomic_stage(
        self, destination: Path, flags: int, mode: int, staging: ExitStack,
    ) -> tuple[int, Path, int | None]:
        mode &= 0o600
        extended_parent = None
        for _ in range(10):
            name = f".{secrets.token_hex(8)}.tmp"
            if name == destination.name.rstrip(" .").casefold():
                continue
            stage = (extended_parent or destination.parent) / name
            try:
                return os.open(stage, flags, mode), stage, None
            except FileExistsError:
                continue
            except OSError as exc:
                # The Windows CRT can report an overlong path as ENOENT.
                length_error = exc.errno == errno.ENAMETOOLONG or (
                    os.name == "nt" and exc.errno == errno.ENOENT
                )
                if not length_error or len(name) <= len(destination.name):
                    raise
                if os.name == "nt":
                    if extended_parent is not None or not destination.parent.is_dir():
                        raise
                    parent_info = destination.parent.stat()
                    # Keep file-only ACL inheritance and avoid requiring directory creation rights.
                    extended_parent = _windows_extended_path(destination.parent)
                    # The extended spelling bypasses Win32 name normalization.
                    if not os.path.samestat(parent_info, extended_parent.stat()):
                        raise FileHelperError(
                            f"Extended staging path does not match destination parent: {destination.parent}"
                        )
                    continue
                if not {os.rename, os.unlink} <= os.supports_dir_fd:
                    raise
            break
        else:
            raise FileExistsError(errno.EEXIST, "Could not allocate a staging file", str(destination))

        # A parent-relative sibling keeps direct inheritance and avoids the
        # absolute path limit without shrinking the name to the leaf budget.
        parent = staging.enter_context(self._posix_directory(
            destination.parent, unsupported_message="Directory-relative staging is unsupported",
        ))
        for _ in range(10):
            name = "." + secrets.token_hex(7)[:13]  # POSIX minimum NAME_MAX is 14.
            if name == destination.name.rstrip(" .").casefold():
                continue
            stage = Path(name)
            try:
                return os.open(stage, flags, mode, dir_fd=parent), stage, parent
            except FileExistsError:
                continue
        raise FileExistsError(errno.EEXIST, "Could not allocate a staging file", str(destination))

    @staticmethod
    def _unlink_atomic_stage(stage: Path, parent: int | None) -> None:
        if parent is not None:
            try:
                os.unlink(stage, dir_fd=parent)
            except FileNotFoundError:
                pass
            return
        try:
            stage.unlink(missing_ok=True)
        except PermissionError:
            if os.name != "nt":
                raise
            mode = stat.S_IMODE(stage.stat().st_mode)
            if mode & stat.S_IWRITE:
                raise
            stage.chmod(mode | stat.S_IWRITE)
            try:
                stage.unlink(missing_ok=True)
            except OSError as exc:
                try:
                    stage.chmod(mode)
                except OSError as restore_error:
                    exc.add_note(f"Could not restore atomic stage permissions: {restore_error}")
                raise

    def write_text(
        self, path: Path | str, content: str, *, encoding: str = "utf-8", mode: int = 0o644
    ) -> None:
        self.write_bytes(path, content.encode(encoding), mode=mode)

    def overwrite_text(
        self, path: Path | str, content: str, *, encoding: str = "utf-8"
    ) -> None:
        """Non-atomic text upsert preserving existing inode and native text I/O."""
        destination = self._path(path, allow_missing=True)
        if destination.exists():
            self._require_file(destination)
        codecs.lookup(encoding)
        with self._overwrite_descriptor(destination) as fd:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise UnsupportedPathError(f"Expected a regular file: {destination}")
            os.ftruncate(fd, 0)
            with os.fdopen(fd, "w", encoding=encoding, closefd=False) as stream:
                stream.write(content)

    @contextmanager
    def open_rewrite(self, path: Path | str) -> Iterator[int]:
        """Yield a blocking binary write descriptor on an existing regular file, untruncated.

        The descriptor starts at offset 0 and the helper closes it on exit, so the
        caller must not close it (wrap it with ``os.fdopen(fd, "wb", closefd=False)``).
        The caller owns writing, truncating and flushing; owner, permission bits
        and links are unchanged. On POSIX, the caller's write or truncate may clear
        the set-user-ID and set-group-ID bits, as any unprivileged write does; the
        helper keeps that behaviour and does not restore them.
        """
        destination = self._path(path)
        self._require_file(destination)
        with self._overwrite_descriptor(destination, create=False) as fd:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise UnsupportedPathError(f"Expected a regular file: {destination}")
            if os.name != "nt":
                # Opened non-blocking only so a FIFO swapped in cannot hang the open.
                os.set_blocking(fd, True)
            yield fd

    @staticmethod
    def rewrite_descriptor(fd: int, content: bytes) -> None:
        """Replace everything in the open file ``fd`` with ``content``, flushed to disk.

        Intended only for a descriptor from ``open_rewrite``; where ``fd``
        came from is not checked. It writes from offset 0 whatever the current
        offset, truncates after writing (so the old bytes' space is reused
        rather than freed first), then ``fsync``s, adding
        ``F_FULLFSYNC`` on macOS where the filesystem supports it: the same
        write and flush that ``create_private_bytes`` uses. On POSIX
        only, an append-mode descriptor is refused before anything is written,
        since its writes ignore the seek and the truncate would then cut them
        off; Windows has no such check. On POSIX the write may clear the
        set-user-ID and set-group-ID bits; they are not restored. A failure
        can leave partial content; restoring it is the caller's job.
        """
        if os.name != "nt":
            import fcntl

            if fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_APPEND:
                raise OSError(errno.EINVAL, "Refusing to rewrite through an append-mode descriptor")
        os.lseek(fd, 0, os.SEEK_SET)
        _write_all(fd, content)
        os.ftruncate(fd, len(content))
        _full_fsync(fd)

    @contextmanager
    def _overwrite_descriptor(self, destination: Path, *, create: bool = True) -> Iterator[int]:
        """Anchor the resolved hierarchy before opening a non-truncating leaf."""
        with ExitStack() as stack:
            if os.name == "nt":
                if not create:
                    if destination == self._canonical_root:
                        raise UnsupportedPathError(f"Expected a regular file: {destination}")
                    parent = self._windows_parent(stack, destination.parent)
                    yield stack.enter_context(
                        _windows_overwrite_fd(Path(destination.name), create=False, parent=parent)
                    )
                    return
                parts = destination.relative_to(self._canonical_root).parts
                current = self._canonical_root
                stack.enter_context(_windows_handle(current, directory=True))
                for part in parts[:-1]:
                    current = current / part
                    stack.enter_context(_windows_handle(current, directory=True))
                yield stack.enter_context(_windows_overwrite_fd(destination, create=create))
                return

            unsupported = "Scoped text overwrite is unsupported on this platform"
            if not getattr(os, "O_NONBLOCK", 0):
                raise OSError(errno.ENOTSUP, unsupported)
            with self._posix_directory(destination.parent, unsupported_message=unsupported) as parent:
                flags = (
                    os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
                    | (os.O_CREAT if create else 0)
                )
                fd = os.open(destination.name, flags, 0o666, dir_fd=parent)
                try:
                    yield fd
                finally:
                    os.close(fd)

    def utime(self, path: Path | str, *, ns: tuple[int, int]) -> None:
        """Set an existing entry's access and modification times, in nanoseconds.

        The entry is found as ``stat`` finds it and set without following a leaf
        link swapped in after that walk (POSIX ``utimensat`` relative to the
        anchored parent). Windows pins the parent hierarchy and sets the times by
        path, without following a leaf reparse point where Python supports that.
        A regular file renamed over the leaf after the walk still gets the times;
        callers holding a verified descriptor should use ``futime``. The root
        itself is changed only while its path still names the root the helper was
        built on, and on POSIX through the descriptor pinned at construction.
        """
        destination = self._path(path)
        if destination == self._canonical_root:
            with self._pinned_root() as root:
                if isinstance(root, Path):
                    os.utime(root, ns=ns, **_NO_FOLLOW_UTIME)
                    return
                if os.utime not in os.supports_fd:
                    raise OSError(errno.ENOTSUP, "Descriptor-based utime is unsupported on this platform")
                _change_descriptor(root, partial(os.utime, ns=ns))
            return
        if os.name == "nt":
            with self._windows_parents(destination):
                os.utime(destination, ns=ns, **_NO_FOLLOW_UTIME)
            return
        unsupported = "Anchored utime is unsupported on this platform"
        if os.utime not in os.supports_dir_fd or os.utime not in os.supports_follow_symlinks:
            raise OSError(errno.ENOTSUP, unsupported)
        with self._posix_directory(destination.parent, unsupported_message=unsupported) as directory:
            os.utime(destination.name, ns=ns, dir_fd=directory, follow_symlinks=False)

    def chmod(self, path: Path | str, mode: int) -> None:
        """Set an existing entry's permission bits, without following a leaf link.

        Where the platform has no no-follow ``fchmodat`` (Linux), the leaf is
        opened ``O_PATH`` without following a link, checked, and changed through
        that descriptor, so a link swapped in at any point is refused or ignored,
        never followed. Without ``O_PATH`` or ``/proc`` the call fails with
        ``ENOTSUP`` rather than use the name. The root itself is changed through
        the descriptor pinned at construction, without read access, and only
        while its path still names the root the helper was built on. Windows pins
        the parent hierarchy (or the root) and sets the mode by path,
        which only toggles the read-only attribute, without following a leaf
        reparse point where Python supports that (3.13 and later). Prefer
        ``os.fchmod`` on an open descriptor where it exists.
        """
        destination = self._path(path)
        if destination == self._canonical_root:
            with self._pinned_root() as root:
                if isinstance(root, Path):
                    os.chmod(root, mode, **_NO_FOLLOW_CHMOD)
                else:
                    _change_descriptor(root, partial(os.chmod, mode=mode))
            return
        if os.name == "nt":
            with self._windows_parents(destination):
                os.chmod(destination, mode, **_NO_FOLLOW_CHMOD)
            return
        unsupported = "Anchored chmod is unsupported on this platform"
        no_follow = os.chmod in os.supports_dir_fd and os.chmod in os.supports_follow_symlinks
        path_only = getattr(os, "O_PATH", 0)
        if not no_follow and not path_only:
            raise OSError(errno.ENOTSUP, unsupported)
        with self._posix_directory(destination.parent, unsupported_message=unsupported) as directory:
            if no_follow:
                os.chmod(destination.name, mode, dir_fd=directory, follow_symlinks=False)
                return
            # O_PATH needs no permission on the file itself, like native chmod.
            leaf = os.open(
                destination.name, path_only | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), dir_fd=directory,
            )
            try:
                kind = os.fstat(leaf).st_mode
                if stat.S_ISLNK(kind):
                    raise SymlinkDeniedError(f"Refusing to change the mode of a link: {destination}")
                if not (stat.S_ISREG(kind) or stat.S_ISDIR(kind)):
                    raise UnsupportedPathError(f"Unsupported filesystem object: {destination}")
                _change_descriptor(leaf, partial(os.chmod, mode=mode))
            finally:
                os.close(leaf)

    @contextmanager
    def _pinned_root(self) -> Iterator[int | Path]:
        """Yield the established root to change its own metadata through.

        A root renamed and replaced by a link or another directory since the
        helper was built is refused, never changed. POSIX yields the root
        descriptor pinned at construction (search-only or ``O_PATH``), so like
        the native calls a change needs no read or search access to the root.
        Windows yields the path, while a handle verified to be the established
        root keeps it from being renamed or replaced.
        """
        self._require_open()
        changed = f"Established root changed: {self.root}"
        with ExitStack() as resources:
            if os.name == "nt":
                handle = resources.enter_context(
                    _windows_handle(self._canonical_root, directory=True, traverse=True)
                )
                if not os.path.samestat(self._root_stat, _windows_stat(handle)):
                    raise FileHelperError(changed)
                yield self._canonical_root
                return
            if not os.path.samestat(self._root_stat, os.lstat(self._canonical_root)):
                raise FileHelperError(changed)
            descriptor = self._root_anchor
            if not isinstance(descriptor, int):
                descriptor = os.open(self._canonical_root, self._directory_flags())
                resources.callback(os.close, descriptor)
                if not os.path.samestat(self._root_stat, os.fstat(descriptor)):
                    raise FileHelperError(changed)
            yield descriptor

    @contextmanager
    def _windows_parents(self, destination: Path) -> Iterator[None]:
        """Pin the Windows directory handles from the root to ``destination``'s parent."""
        parts = destination.relative_to(self._canonical_root).parts
        with ExitStack() as stack:
            parent = stack.enter_context(_windows_handle(
                self._canonical_root, directory=True, traverse=True,
            ))
            for part in parts[:-1]:
                parent = stack.enter_context(_windows_handle(
                    Path(part), directory=True, parent=parent, traverse=True,
                ))
            yield

    def symlink(self, target: Path | str, path: Path | str) -> None:
        """Create a link to an existing contained regular file or directory.

        Relative targets use the link's parent, matching ``Path.symlink_to``.
        """
        if not self.allow_symlinks:
            raise SymlinkDeniedError("Symlink creation requires explicit allow_symlinks=True")
        destination = self._path(path, allow_missing=True, follow_leaf=False)
        target = Path(target)
        target_parts = self._parts(target)
        if not target.is_absolute():
            target_parts = destination.parent.relative_to(self._canonical_root).parts + target_parts
        resolved = self._walk(target_parts)
        destination.symlink_to(target, target_is_directory=resolved.is_dir())

    @staticmethod
    def _directory_flags() -> int:
        access = getattr(os, "O_PATH", 0) or getattr(os, "O_SEARCH", 0)
        if not access:
            # Some older Python builds omit Darwin's native search-only flag.
            access = (0x40000000 | os.O_DIRECTORY) if sys.platform == "darwin" else os.O_RDONLY
        return access | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)

    def _check_deletion_root(self, current: os.stat_result) -> None:
        if not os.path.samestat(self._root_stat, current):
            raise FileHelperError(f"Established root changed during deletion: {self.root}")

    @contextmanager
    def _deletion_root(self) -> Iterator[int | _WindowsDirectory]:
        """Borrow the root pinned when this helper was established."""
        self._require_open()
        if self._root_anchor is None:
            if self._root_anchor_error is not None:
                error = copy(self._root_anchor_error)
                # OSError's copy protocol omits its native Windows error slot.
                if hasattr(self._root_anchor_error, "winerror"):
                    error.winerror = self._root_anchor_error.winerror
                raise error
            raise OSError(errno.ENOTSUP, "Handle-based deletion is unsupported on this platform")
        if isinstance(self._root_anchor, Path):
            reference = self._windows_root_handle
            identity = self._windows_root_id
            if reference is None or identity is None:
                raise FileHelperError("Missing retained Windows root identity")
            with ExitStack() as resources:
                for ancestor in reversed(self._root_anchor.parents):
                    resources.enter_context(_windows_handle(ancestor, directory=True))
                handle = resources.enter_context(
                    _windows_handle(self._root_anchor, directory=True)
                )
                selected = _windows_file_id(handle, kind=identity.kind)
                retained = _windows_file_id(reference, kind=identity.kind)
                if selected != retained:
                    raise FileHelperError(f"Established root changed during deletion: {self.root}")
                yield _WindowsDirectory(self._canonical_root, handle)
        else:
            self._check_deletion_root(self._canonical_root.stat())
            yield self._root_anchor

    @contextmanager
    def _child_deletion_directory(
        self, parent: int | _WindowsDirectory, name: str, *, readable: bool = False
    ) -> Iterator[int | _WindowsDirectory]:
        if isinstance(parent, _WindowsDirectory):
            with _windows_handle(
                Path(name), directory=True, parent=parent.handle
            ) as handle:
                yield _WindowsDirectory(parent.path / name, handle)
            return
        flags = (
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
            if readable else self._directory_flags()
        )
        child = os.open(name, flags, dir_fd=parent)
        try:
            yield child
        finally:
            os.close(child)

    @contextmanager
    def _deletion_directory(
        self, path: Path, *, root: int | _WindowsDirectory
    ) -> Iterator[int | _WindowsDirectory]:
        parts = path.relative_to(self._canonical_root).parts
        if isinstance(root, int):
            with ExitStack() as resources:
                directories = _WalkDirectories(
                    self._canonical_root, root, self._directory_flags(), resources
                )
                yield directories.directory(path)
            return
        with ExitStack() as resources:
            parent = root
            for part in parts:
                parent = resources.enter_context(self._child_deletion_directory(parent, part))
            yield parent

    @staticmethod
    def _windows_entry_mode(handle: int, path: Path) -> int:
        try:
            return _windows_mode(handle)
        except OSError as exc:
            if exc.errno == errno.ELOOP and getattr(exc, "winerror", None) is None:
                raise UnsupportedPathError(f"Unsupported Windows reparse point: {path}") from exc
            raise

    def _deletion_entry_mode(self, path: Path, *, parent: int | _WindowsDirectory) -> int:
        if isinstance(parent, _WindowsDirectory):
            with _windows_entry(parent.handle, path.name) as handle:
                return self._windows_entry_mode(handle, path)
        return self._entry_mode(path, dir_fd=parent)

    def _deletion_kind(self, path: Path, mode: int) -> bool:
        if stat.S_ISLNK(mode):
            if not self.allow_symlinks:
                raise SymlinkDeniedError(f"Refusing to delete symlink: {path}")
            return False
        if stat.S_ISREG(mode):
            return False
        if not stat.S_ISDIR(mode):
            raise UnsupportedPathError(f"Unsupported filesystem object: {path}")
        return True

    def _deletion_plan(
        self, path: Path, *, recursive: bool, parent: int | _WindowsDirectory
    ) -> _DeletionEntry:
        if isinstance(parent, int):
            return self._posix_deletion_plan(path, recursive=recursive, parent=parent)
        directory = self._deletion_kind(path, self._deletion_entry_mode(path, parent=parent))
        children: tuple[_DeletionEntry, ...] = ()
        if directory and recursive:
            with self._child_deletion_directory(parent, path.name, readable=True) as child_directory:
                if not isinstance(child_directory, _WindowsDirectory):
                    raise FileHelperError("Expected a native Windows directory")
                names = sorted(_windows_directory_names(child_directory.handle))
                child_plans = []
                for name in names:
                    child_plans.append(
                        self._deletion_plan(path / name, recursive=True, parent=child_directory)
                    )
                children = tuple(child_plans)
        return _DeletionEntry(path, directory, children)

    def _posix_deletion_plan(
        self, path: Path, *, recursive: bool, parent: int
    ) -> _DeletionEntry:
        pending: list[tuple[Path, list[str] | None]] = [(path, None)]
        completed: dict[Path, _DeletionEntry] = {}
        with ExitStack() as resources:
            directories = _DeletionDirectories(
                path.parent, parent, self._directory_flags(), resources
            )
            while pending:
                entry, children = pending.pop()
                if children is not None:
                    completed[entry] = _DeletionEntry(
                        entry, True, tuple(completed.pop(entry / name) for name in children)
                    )
                    continue
                entry_parent = directories.directory(entry.parent)
                directory = self._deletion_kind(
                    entry, self._deletion_entry_mode(entry, parent=entry_parent)
                )
                if not (directory and recursive):
                    completed[entry] = _DeletionEntry(entry, directory)
                    continue
                with self._child_deletion_directory(
                    entry_parent, entry.name, readable=True
                ) as readable:
                    with os.scandir(readable) as entries:
                        names = sorted(child.name for child in entries)
                pending.append((entry, names))
                for name in reversed(names):
                    pending.append((entry / name, None))
        return completed[path]

    def _delete_plan(self, entry: _DeletionEntry, *, parent: int | _WindowsDirectory) -> None:
        if isinstance(parent, int):
            self._posix_delete_plan(entry, parent=parent)
            return
        with _windows_entry(parent.handle, entry.path.name, deleting=True) as handle:
            directory = self._deletion_kind(
                entry.path, self._windows_entry_mode(handle, entry.path)
            )
            if directory != entry.directory:
                raise FileHelperError(f"Destination changed during deletion: {entry.path}")
            if directory and entry.children:
                child_directory = _WindowsDirectory(entry.path, handle)
                for child in entry.children:
                    self._delete_plan(child, parent=child_directory)
            _windows_delete(handle)

    def _posix_delete_plan(self, entry: _DeletionEntry, *, parent: int) -> None:
        pending = [(entry, False)]
        with ExitStack() as resources:
            # Do not reuse preflight handles: parent replacements must be checked
            # afresh before any removal.
            directories = _DeletionDirectories(
                entry.path.parent, parent, self._directory_flags(), resources
            )
            while pending:
                selected, ready = pending.pop()
                selected_parent = directories.directory(selected.path.parent)
                directory = self._deletion_kind(
                    selected.path,
                    self._deletion_entry_mode(selected.path, parent=selected_parent),
                )
                if directory != selected.directory:
                    raise FileHelperError(f"Destination changed during deletion: {selected.path}")
                if directory and selected.children and not ready:
                    pending.append((selected, True))
                    for child in reversed(selected.children):
                        pending.append((child, False))
                    continue
                if directory:
                    os.rmdir(selected.path.name, dir_fd=selected_parent)
                    directories.discard(selected.path)
                else:
                    os.unlink(selected.path.name, dir_fd=selected_parent)

    def delete(self, path: Path | str, *, recursive: bool = False) -> None:
        """Delete an entry; recursive deletion never follows descendant links."""
        with self._deletion_root() as root:
            destination = self._path(path, follow_leaf=False, root_handle=root)
            if destination == self._canonical_root:
                raise FileHelperError(f"Refusing to delete the established root: {self.root}")
            with self._deletion_directory(destination.parent, root=root) as parent:
                plan = self._deletion_plan(destination, recursive=recursive, parent=parent)
                self._delete_plan(plan, parent=parent)
