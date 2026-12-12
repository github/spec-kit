"""Public in-place byte rewrite, owner-only creation and stat on FileHelper."""

import errno
import os
import shutil
import stat
import subprocess
import sys
import types
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from specify_cli import _file_handles, file_helper
from specify_cli import file_helper as file_helper_module
from specify_cli.file_helper import (
    FileHelper, FileHelperError, SymlinkDeniedError, UnsupportedPathError,
)


REL = "parent/file"
# What open(O_NOFOLLOW | O_DIRECTORY) of a symlink raises: Linux/macOS, FreeBSD, NetBSD.
_NOFOLLOW_REFUSALS = {
    errno.ELOOP, errno.ENOTDIR, errno.EMLINK, getattr(errno, "EFTYPE", errno.ELOOP),
}


def _symlinks_available(tmp_path):
    probe = tmp_path / "probe"
    try:
        probe.symlink_to(tmp_path, target_is_directory=True)
        probe.unlink()
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlink creation unavailable: {exc}")


def _seed(tmp_path, content=b"0123456789"):
    path = tmp_path / REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


# stat


def test_stat_matches_the_entry(tmp_path):
    path = _seed(tmp_path)
    with FileHelper(tmp_path) as files:
        info = files.stat(REL)
    native = path.stat()
    assert (info.st_dev, info.st_ino, info.st_size) == (native.st_dev, native.st_ino, 10)
    assert stat.S_ISREG(info.st_mode)


def test_stat_reports_a_directory(tmp_path):
    _seed(tmp_path)
    with FileHelper(tmp_path) as files:
        assert stat.S_ISDIR(files.stat("parent").st_mode)


def test_stat_of_a_missing_entry_raises(tmp_path):
    with FileHelper(tmp_path) as files, pytest.raises(FileNotFoundError):
        files.stat("missing")


def test_stat_refuses_a_symlink_unless_allowed(tmp_path):
    _symlinks_available(tmp_path)
    path = _seed(tmp_path)
    (tmp_path / "link").symlink_to(path)
    with FileHelper(tmp_path) as files, pytest.raises(SymlinkDeniedError):
        files.stat("link")
    with FileHelper(tmp_path, allow_symlinks=True) as files:
        assert files.stat("link").st_ino == path.stat().st_ino


def test_stat_refuses_a_path_outside_the_root(tmp_path):
    with FileHelper(tmp_path) as files, pytest.raises(ValueError):
        files.stat("../outside")


# access and canonical_root


def test_access_grants_an_accessible_entry(tmp_path):
    _seed(tmp_path)
    with FileHelper(tmp_path) as files:
        assert files.access(REL, os.R_OK | os.W_OK)
        assert files.access("parent", os.X_OK)
        assert files.access(tmp_path, os.W_OK)


@pytest.mark.skipif(os.name == "nt", reason="the retained root handle withholds delete sharing")
def test_access_refuses_a_root_replaced_by_another_directory(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    with FileHelper(root) as files:
        root.rename(tmp_path / "moved")
        root.mkdir()
        with pytest.raises(FileHelperError):
            files.access(".", os.R_OK)


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions enforced for the current user",
)
def test_access_refuses_what_the_mode_denies(tmp_path):
    path = _seed(tmp_path)
    path.chmod(0o444)
    try:
        with FileHelper(tmp_path) as files:
            assert files.access(REL, os.R_OK)
            assert not files.access(REL, os.W_OK)
    finally:
        path.chmod(0o644)


@pytest.mark.skipif(os.name != "nt", reason="the read-only attribute is Windows-only")
def test_access_reports_the_windows_read_only_attribute(tmp_path):
    path = _seed(tmp_path)
    path.chmod(stat.S_IREAD)
    try:
        with FileHelper(tmp_path) as files:
            assert not files.access(REL, os.W_OK)
    finally:
        path.chmod(stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.skipif(os.name == "nt", reason="POSIX checks through the parent descriptor")
def test_access_makes_a_plain_faccessat(tmp_path, monkeypatch):
    # Without faccessat2, libc emulates AT_SYMLINK_NOFOLLOW from mode bits.
    _seed(tmp_path)
    calls = []
    real_access = os.access

    def access(path, mode, **kwargs):
        calls.append(kwargs)
        return real_access(path, mode, **kwargs)

    monkeypatch.setattr(os, "access", access)
    monkeypatch.setattr(os, "supports_dir_fd", os.supports_dir_fd | {access})
    monkeypatch.setattr(os, "supports_follow_symlinks", os.supports_follow_symlinks - {real_access})
    with FileHelper(tmp_path) as files:
        assert files.access(REL, os.R_OK)
    assert len(calls) == 1
    assert "dir_fd" in calls[0] and "follow_symlinks" not in calls[0]


def test_access_of_a_missing_entry_raises(tmp_path):
    with FileHelper(tmp_path) as files, pytest.raises(FileNotFoundError):
        files.access("missing", os.R_OK)


def test_access_refuses_a_symlink_unless_allowed(tmp_path):
    _symlinks_available(tmp_path)
    path = _seed(tmp_path)
    (tmp_path / "link").symlink_to(path)
    with FileHelper(tmp_path) as files, pytest.raises(SymlinkDeniedError):
        files.access("link", os.R_OK)
    with FileHelper(tmp_path, allow_symlinks=True) as files:
        assert files.access("link", os.R_OK)


def test_access_refuses_a_path_outside_the_root(tmp_path):
    with FileHelper(tmp_path) as files, pytest.raises(ValueError):
        files.access("../outside", os.R_OK)


def test_canonical_root_resolves_a_root_alias(tmp_path):
    _symlinks_available(tmp_path)
    real = tmp_path / "real"
    real.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    with FileHelper(alias) as files:
        assert files.root == alias
        assert files.canonical_root == real.resolve()


# open_rewrite


def test_open_rewrite_writes_in_place_without_truncating(tmp_path):
    path = _seed(tmp_path)
    inode = path.stat().st_ino
    with FileHelper(tmp_path) as files, files.open_rewrite(REL) as fd:
        assert os.lseek(fd, 0, os.SEEK_CUR) == 0
        assert os.fstat(fd).st_size == 10
        os.write(fd, b"ab\r\n")
    assert path.read_bytes() == b"ab\r\n456789"
    assert path.stat().st_ino == inode


def test_open_rewrite_keeps_the_mode(tmp_path):
    path = _seed(tmp_path)
    path.chmod(0o640)
    before = stat.S_IMODE(path.stat().st_mode)
    with FileHelper(tmp_path) as files, files.open_rewrite(REL) as fd:
        os.ftruncate(fd, 0)
        os.write(fd, b"new")
    assert path.read_bytes() == b"new"
    assert stat.S_IMODE(path.stat().st_mode) == before


@pytest.mark.skipif(os.name == "nt", reason="POSIX set-user-ID and set-group-ID bits")
def test_open_rewrite_leaves_setid_clearing_to_the_os(tmp_path):
    # POSIX lets a write by a process without privilege clear these bits. The
    # helper keeps that behaviour rather than restoring them: its result must
    # match a plain write to an identical file, with permission bits unchanged.
    path = _seed(tmp_path)
    control = tmp_path / "control"
    control.write_bytes(path.read_bytes())
    for target in (path, control):
        target.chmod(0o6750)
    before = stat.S_IMODE(path.stat().st_mode)
    if not before & (stat.S_ISUID | stat.S_ISGID):
        pytest.skip("The filesystem did not keep the set-user-ID or set-group-ID bit")
    assert stat.S_IMODE(control.stat().st_mode) == before

    fd = os.open(control, os.O_WRONLY)
    try:
        os.write(fd, b"new")
        os.ftruncate(fd, 3)
    finally:
        os.close(fd)
    with FileHelper(tmp_path) as files, files.open_rewrite(REL) as fd:
        FileHelper.rewrite_descriptor(fd, b"new")

    after = stat.S_IMODE(path.stat().st_mode)
    assert path.read_bytes() == b"new"
    assert after & 0o777 == before & 0o777
    assert after == stat.S_IMODE(control.stat().st_mode)


def test_open_rewrite_closes_the_descriptor(tmp_path):
    _seed(tmp_path)
    with FileHelper(tmp_path) as files:
        with files.open_rewrite(REL) as fd:
            pass
    with pytest.raises(OSError) as raised:
        os.fstat(fd)
    assert raised.value.errno == errno.EBADF


def test_open_rewrite_never_creates(tmp_path):
    (tmp_path / "parent").mkdir()
    with FileHelper(tmp_path) as files, pytest.raises(FileNotFoundError):
        with files.open_rewrite(REL):
            pass
    assert not (tmp_path / REL).exists()


def test_open_rewrite_does_not_create_a_leaf_removed_after_resolution(tmp_path, monkeypatch):
    path = _seed(tmp_path)
    original = FileHelper._overwrite_descriptor

    @contextmanager
    def remove_first(self, destination, **kwargs):
        path.unlink()
        with original(self, destination, **kwargs) as fd:
            yield fd

    monkeypatch.setattr(FileHelper, "_overwrite_descriptor", remove_first)
    with FileHelper(tmp_path) as files, pytest.raises(FileNotFoundError):
        with files.open_rewrite(REL):
            pass
    assert not path.exists()


def test_open_rewrite_refuses_a_directory(tmp_path):
    _seed(tmp_path)
    with FileHelper(tmp_path) as files, pytest.raises(UnsupportedPathError):
        with files.open_rewrite("parent"):
            pass


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX symlinks")
def test_open_rewrite_refuses_a_parent_swapped_for_a_symlink(tmp_path, monkeypatch):
    path = _seed(tmp_path, b"inside")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_bytes(b"outside")
    original = FileHelper._overwrite_descriptor

    @contextmanager
    def swap_first(self, destination, **kwargs):
        path.parent.rename(tmp_path / "moved")
        path.parent.symlink_to(outside, target_is_directory=True)
        with original(self, destination, **kwargs) as fd:
            yield fd

    monkeypatch.setattr(FileHelper, "_overwrite_descriptor", swap_first)
    with FileHelper(tmp_path) as files, pytest.raises(OSError) as raised:
        with files.open_rewrite(REL) as fd:
            os.write(fd, b"written")
    assert raised.value.errno in _NOFOLLOW_REFUSALS
    assert (outside / "file").read_bytes() == b"outside"


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX FIFOs")
def test_open_rewrite_refuses_a_fifo_without_blocking(tmp_path):
    (tmp_path / "parent").mkdir()
    os.mkfifo(tmp_path / REL)
    with FileHelper(tmp_path) as files, pytest.raises(UnsupportedPathError):
        with files.open_rewrite(REL):
            pass


def test_open_rewrite_refuses_a_symlinked_leaf_unless_allowed(tmp_path):
    _symlinks_available(tmp_path)
    path = _seed(tmp_path)
    (tmp_path / "link").symlink_to(path)
    with FileHelper(tmp_path) as files, pytest.raises(SymlinkDeniedError):
        with files.open_rewrite("link"):
            pass
    with FileHelper(tmp_path, allow_symlinks=True) as files, files.open_rewrite("link") as fd:
        os.write(fd, b"ab")
    assert (tmp_path / "link").is_symlink()
    assert path.read_bytes() == b"ab23456789"


# create_private_bytes


def test_create_private_bytes_creates_exclusively(tmp_path):
    (tmp_path / "parent").mkdir()
    with FileHelper(tmp_path) as files:
        files.create_private_bytes(REL, b"first")
        with pytest.raises(FileExistsError):
            files.create_private_bytes(REL, b"second")
    assert (tmp_path / REL).read_bytes() == b"first"


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_create_private_bytes_is_owner_only(tmp_path):
    (tmp_path / "parent").mkdir()
    with FileHelper(tmp_path) as files:
        files.create_private_bytes(REL, b"content")
    assert stat.S_IMODE((tmp_path / REL).stat().st_mode) & 0o077 == 0


@pytest.mark.skipif(os.name == "nt", reason="POSIX ownership")
def test_create_private_bytes_refuses_a_file_owned_by_another_user(tmp_path, monkeypatch):
    (tmp_path / "parent").mkdir()
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(tmp_path).st_uid + 1)
    with FileHelper(tmp_path) as files, pytest.raises(PermissionError) as raised:
        files.create_private_bytes(REL, b"private")
    assert "owned by uid" in str(raised.value)
    assert not (tmp_path / REL).exists()


def test_create_private_bytes_needs_an_existing_parent(tmp_path):
    with FileHelper(tmp_path) as files, pytest.raises(FileNotFoundError):
        files.create_private_bytes(REL, b"content")
    assert not (tmp_path / "parent").exists()


def test_create_private_bytes_refuses_a_dangling_link(tmp_path):
    _symlinks_available(tmp_path)
    (tmp_path / "parent").mkdir()
    (tmp_path / REL).symlink_to(tmp_path / "target")
    with FileHelper(tmp_path, allow_symlinks=True) as files, pytest.raises(FileExistsError):
        files.create_private_bytes(REL, b"content")
    assert not (tmp_path / "target").exists()


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX symlinks")
def test_create_private_bytes_refuses_a_symlinked_parent(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    (project / "parent").symlink_to(outside)
    with FileHelper(project) as files, pytest.raises(SymlinkDeniedError):
        files.create_private_bytes(REL, b"secret")
    assert not list(outside.iterdir())


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX symlinks")
def test_create_private_bytes_refuses_a_parent_swapped_for_a_symlink(tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    parent = tmp_path / "parent"
    parent.mkdir()
    original = FileHelper._creation_directory

    @contextmanager
    def swap_first(self, directory):
        parent.rename(tmp_path / "moved")
        parent.symlink_to(outside, target_is_directory=True)
        with original(self, directory) as anchored:
            yield anchored

    monkeypatch.setattr(FileHelper, "_creation_directory", swap_first)
    with FileHelper(tmp_path) as files, pytest.raises(OSError) as raised:
        files.create_private_bytes(REL, b"secret")
    assert raised.value.errno in _NOFOLLOW_REFUSALS
    assert not list(outside.iterdir())


@pytest.mark.skipif(os.name != "nt", reason="needs Windows junctions")
def test_create_private_bytes_refuses_a_junctioned_parent(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(project / "parent"), str(outside)],
        check=True, capture_output=True,
    )
    with FileHelper(project) as files, pytest.raises(UnsupportedPathError):
        files.create_private_bytes(REL, b"secret")
    assert not list(outside.iterdir())


@pytest.mark.skipif(os.name == "nt", reason="POSIX creation path")
@pytest.mark.parametrize("step", ["write", "fsync", "close"])
def test_posix_create_private_bytes_uses_one_descriptor_and_removes_a_partial_file(
    tmp_path, monkeypatch, step
):
    # Reopening the file by name could block on a FIFO swapped in for it.
    (tmp_path / "parent").mkdir()
    real_open, real_step = os.open, getattr(os, step)
    leaf: list[int] = []
    live: set[int] = set()

    def open_(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if os.fspath(path) == "file":
            leaf.append(fd)
            live.add(fd)
        return fd

    def fail(fd, *args):
        if fd not in live:
            return real_step(fd, *args)
        if step == "close":
            # Its number may be reused once closed.
            live.discard(fd)
            real_step(fd)
        raise OSError("disk full")

    monkeypatch.setattr(os, "open", open_)
    monkeypatch.setattr(os, step, fail)
    with FileHelper(tmp_path) as files, pytest.raises(OSError, match="disk full"):
        files.create_private_bytes(REL, b"content")
    monkeypatch.undo()
    assert len(leaf) == 1
    assert not (tmp_path / REL).exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX creation path")
def test_posix_create_private_bytes_keeps_a_replacement_it_did_not_create(tmp_path, monkeypatch):
    (tmp_path / "parent").mkdir()
    real_fsync = os.fsync

    def replace_then_fail(fd):
        if stat.S_ISREG(os.fstat(fd).st_mode):
            (tmp_path / REL).unlink()
            (tmp_path / REL).write_bytes(b"someone else's")
            raise OSError("disk full")
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", replace_then_fail)
    with FileHelper(tmp_path) as files, pytest.raises(OSError, match="disk full") as raised:
        files.create_private_bytes(REL, b"content")
    monkeypatch.undo()
    assert (tmp_path / REL).read_bytes() == b"someone else's"
    # The caller is told the name was left, rather than cleanup failing silently.
    assert any(
        "Left file" in note and "not removed" in note for note in raised.value.__notes__
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX creation path")
def test_posix_create_private_bytes_flushes_the_file_and_its_directory(tmp_path, monkeypatch):
    (tmp_path / "parent").mkdir()
    real_open, real_fsync, real_creation = os.open, os.fsync, FileHelper._creation_directory
    leaf: list[int] = []
    pinned: list[int] = []
    synced: list[tuple[int, bool]] = []

    def open_(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if os.fspath(path) == "file":
            leaf.append(fd)
        return fd

    @contextmanager
    def creation_directory(self, directory):
        with real_creation(self, directory) as anchored:
            pinned.append(anchored)
            yield anchored

    def fsync(fd):
        synced.append((fd, stat.S_ISDIR(os.fstat(fd).st_mode)))
        return real_fsync(fd)

    monkeypatch.setattr(os, "open", open_)
    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(FileHelper, "_creation_directory", creation_directory)
    with FileHelper(tmp_path) as files:
        files.create_private_bytes(REL, b"content")
    monkeypatch.undo()
    assert len(leaf) == 1 and (leaf[0], False) in synced
    # The pinned descriptor may be O_PATH, which fsync rejects, so a readable one is used.
    directories = [fd for fd, is_dir in synced if is_dir]
    assert len(directories) == 1 and directories[0] not in pinned
    assert (tmp_path / REL).read_bytes() == b"content"


@pytest.mark.skipif(os.name == "nt", reason="POSIX creation path")
def test_posix_create_private_bytes_succeeds_when_the_directory_cannot_be_flushed(
    tmp_path, monkeypatch
):
    (tmp_path / "parent").mkdir()
    real_fsync = os.fsync

    def fsync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EBADF, "Bad file descriptor")
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    with FileHelper(tmp_path) as files:
        files.create_private_bytes(REL, b"content")
    monkeypatch.undo()
    assert (tmp_path / REL).read_bytes() == b"content"


@pytest.mark.skipif(os.name != "nt", reason="Windows creation path")
def test_windows_create_private_bytes_removes_a_partial_file(tmp_path, monkeypatch):
    (tmp_path / "parent").mkdir()
    real_fsync = os.fsync
    created: list[int] = []
    real_create = _file_handles._windows_create_private_fd

    def create(path):
        fd = real_create(path)
        created.append(fd)
        return fd

    def fsync(fd):
        if fd in created:
            raise OSError("disk full")
        return real_fsync(fd)

    from specify_cli import file_helper

    monkeypatch.setattr(file_helper, "_windows_create_private_fd", create)
    monkeypatch.setattr(os, "fsync", fsync)
    with FileHelper(tmp_path) as files, pytest.raises(OSError, match="disk full"):
        files.create_private_bytes(REL, b"content")
    monkeypatch.undo()
    assert not (tmp_path / REL).exists()
    with FileHelper(tmp_path) as files:
        files.create_private_bytes(REL, b"content")
    assert (tmp_path / REL).read_bytes() == b"content"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows creation path")
def test_windows_create_private_bytes_leaves_no_file_if_no_descriptor_is_made(
    tmp_path, monkeypatch
):
    import msvcrt

    def fail(handle, flags):
        raise OSError("too many open files")

    (tmp_path / "parent").mkdir()
    monkeypatch.setattr(msvcrt, "open_osfhandle", fail)
    with FileHelper(tmp_path) as files, pytest.raises(OSError, match="too many open files"):
        files.create_private_bytes(REL, b"content")
    assert not (tmp_path / REL).exists()
    monkeypatch.undo()
    with FileHelper(tmp_path) as files:
        files.create_private_bytes(REL, b"content")
    assert (tmp_path / REL).read_bytes() == b"content"


def _simulate_windows_create(monkeypatch, calls, *, marked=True, volume_flags=0x8):
    """Fake the Windows calls ``_windows_create_private_fd`` makes, so it runs everywhere."""
    import ctypes

    class Attributes(ctypes.Structure):
        _fields_ = [("nLength", ctypes.c_ulong), ("descriptor", ctypes.c_void_p),
                    ("inherit", ctypes.c_int)]

    class Kernel:
        def CreateFileW(self, path, access, share, attributes, disposition, flags, template):
            calls.append(("CreateFileW", access, share, disposition))
            return 1234

        def GetVolumeInformationByHandleW(self, handle, *args):
            args[4]._obj.value = volume_flags  # lpFileSystemFlags
            return 1

        def SetFileInformationByHandle(self, handle, kind, info, size):
            calls.append(("SetFileInformationByHandle", handle, kind, bytes(info._obj)))
            if marked is None:
                raise ctypes.ArgumentError("bad argument")
            return int(marked)

        def CloseHandle(self, handle):
            calls.append(("CloseHandle", handle))
            return 1

        def LocalFree(self, pointer):
            return None

    class Advapi:
        def ConvertStringSecurityDescriptorToSecurityDescriptorW(self, *args):
            return 1

    def open_osfhandle(handle, flags):
        calls.append(("open_osfhandle", handle))
        raise OSError("too many open files")

    monkeypatch.setattr(
        _file_handles, "_windows_security_api", lambda: (Kernel(), Advapi(), Attributes)
    )
    monkeypatch.setattr(_file_handles, "_windows_owner_only_sddl", lambda: "O:S-1-0D:P")
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(ctypes, "WinError", lambda code=None: OSError(code, "denied"), raising=False)
    monkeypatch.setitem(sys.modules, "msvcrt", types.SimpleNamespace(open_osfhandle=open_osfhandle))
    monkeypatch.setattr(os, "O_BINARY", 0x8000, raising=False)


@pytest.mark.parametrize("marked", [True, False, None])
def test_windows_private_fd_removes_its_file_through_the_handle_if_no_descriptor_is_made(
    tmp_path, monkeypatch, marked
):
    # Simulates the Windows calls, so this runs everywhere; the test above
    # makes the real ones.
    calls = []
    _simulate_windows_create(monkeypatch, calls, marked=marked)
    with pytest.raises(OSError, match="too many open files") as raised:
        _file_handles._windows_create_private_fd(tmp_path / "file")
    delete, create_new = 0x00010000, 1
    access, share, disposition = calls[0][1:]
    assert access & delete and share == 0 and disposition == create_new
    # FileDispositionInfo with DeleteFile set, before the handle closes.
    assert calls[1:] == [
        ("open_osfhandle", 1234),
        ("SetFileInformationByHandle", 1234, 4, b"\x01"),
        ("CloseHandle", 1234),
    ]
    # If it cannot be marked, the error names the empty file so it can be deleted.
    noted = any(str(tmp_path / "file") in note for note in getattr(raised.value, "__notes__", []))
    assert noted is not bool(marked)


def test_windows_private_fd_refuses_a_volume_without_persistent_acls(tmp_path, monkeypatch):
    # FAT and exFAT accept the security descriptor but do not keep it.
    calls = []
    _simulate_windows_create(monkeypatch, calls, volume_flags=0)
    with pytest.raises(PermissionError, match="does not keep access-control lists"):
        _file_handles._windows_create_private_fd(tmp_path / "file")
    # Refused before a descriptor exists; the empty file is removed through its handle.
    assert [call[0] for call in calls] == [
        "CreateFileW", "SetFileInformationByHandle", "CloseHandle",
    ]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access-control lists")
def test_windows_create_private_bytes_sets_an_owner_only_protected_acl(tmp_path):
    (tmp_path / "parent").mkdir()
    with FileHelper(tmp_path) as files:
        files.create_private_bytes(REL, b"content")
    # A step's PowerShell 7 puts its own module paths in PSModulePath, and Windows
    # PowerShell then fails to load Microsoft.PowerShell.Security for Get-Acl.
    # Prefer pwsh, and let either shell rebuild its default module path.
    env = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
    # SDDL abbreviates well-known accounts (the built-in Administrator is "LA"),
    # so compare resolved SIDs rather than the descriptor string.
    script = (
        f"$acl = Get-Acl -LiteralPath '{str(tmp_path / REL).replace(chr(39), chr(39) * 2)}'; "
        "$sid = [System.Security.Principal.SecurityIdentifier]; "
        "$acl.GetOwner($sid).Value; "
        "$acl.AreAccessRulesProtected; "
        "$acl.GetAccessRules($true, $true, $sid) | ForEach-Object { "
        "\"$($_.IdentityReference.Value) $($_.AccessControlType) $($_.FileSystemRights)\" }"
    )
    result = subprocess.run(
        [shutil.which("pwsh") or "powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr
    owner, protected, *rules = result.stdout.strip().splitlines()
    sid = _file_handles._windows_current_user_sid()
    assert owner == sid
    assert protected == "True"
    assert rules == [f"{sid} Allow FullControl"]


# Review regressions


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX symlinks")
def test_stat_is_not_redirected_by_a_parent_swapped_after_resolution(tmp_path, monkeypatch):
    path = _seed(tmp_path, b"inside")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_bytes(b"outside, longer")
    original = FileHelper._posix_directory

    @contextmanager
    def swap_first(self, directory, **kwargs):
        path.parent.rename(tmp_path / "moved")
        path.parent.symlink_to(outside, target_is_directory=True)
        with original(self, directory, **kwargs) as anchored:
            yield anchored

    monkeypatch.setattr(FileHelper, "_posix_directory", swap_first)
    with FileHelper(tmp_path) as files, pytest.raises(OSError) as raised:
        files.stat(REL)
    assert raised.value.errno in _NOFOLLOW_REFUSALS


@pytest.mark.skipif(os.name == "nt", reason="POSIX anchors through parent descriptors")
def test_access_is_not_redirected_by_a_parent_swapped_after_resolution(tmp_path, monkeypatch):
    path = _seed(tmp_path, b"inside")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_bytes(b"outside")
    original = FileHelper._posix_directory

    @contextmanager
    def swap_first(self, directory, **kwargs):
        path.parent.rename(tmp_path / "moved")
        path.parent.symlink_to(outside, target_is_directory=True)
        with original(self, directory, **kwargs) as anchored:
            yield anchored

    monkeypatch.setattr(FileHelper, "_posix_directory", swap_first)
    with FileHelper(tmp_path) as files, pytest.raises(OSError) as raised:
        files.access(REL, os.R_OK)
    assert raised.value.errno in _NOFOLLOW_REFUSALS


@pytest.mark.skipif(os.name != "nt", reason="needs Windows junctions")
def test_access_is_not_redirected_by_a_parent_junctioned_after_resolution(tmp_path, monkeypatch):
    path = _seed(tmp_path, b"inside")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_bytes(b"outside")
    original = FileHelper._path

    def swap_after(self, *args, **kwargs):
        resolved = original(self, *args, **kwargs)
        path.parent.rename(tmp_path / "moved")
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(path.parent), str(outside)],
            check=True, capture_output=True,
        )
        return resolved

    monkeypatch.setattr(FileHelper, "_path", swap_after)
    with FileHelper(tmp_path) as files, pytest.raises(OSError) as raised:
        files.access(REL, os.R_OK)
    assert raised.value.errno == errno.ELOOP


@pytest.mark.skipif(os.name == "nt", reason="the retained root handle withholds delete sharing")
def test_access_of_a_missing_root_raises(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    with FileHelper(root) as files:
        root.rmdir()
        with pytest.raises(FileNotFoundError):
            files.access(".", os.R_OK)


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX symlinks")
def test_access_refuses_a_root_replaced_by_a_symlink(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    with FileHelper(root) as files:
        root.rename(tmp_path / "moved")
        root.symlink_to(other, target_is_directory=True)
        with pytest.raises(OSError) as raised:
            files.access(".", os.R_OK)
    assert raised.value.errno in _NOFOLLOW_REFUSALS


def test_access_of_the_root(tmp_path):
    with FileHelper(tmp_path) as files:
        assert files.access(".", os.R_OK)


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permission bits and an unprivileged user",
)
def test_access_of_a_readable_root_without_search_permission(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    with FileHelper(root) as files:
        root.chmod(0o444)
        try:
            assert files.access(".", os.R_OK) is os.access(root, os.R_OK)
            assert files.access(".", os.R_OK)
        finally:
            root.chmod(0o755)


def test_stat_of_the_root(tmp_path):
    with FileHelper(tmp_path) as files:
        assert files.stat(tmp_path).st_ino == tmp_path.stat().st_ino


@pytest.mark.skipif(os.name == "nt", reason="POSIX descriptors")
def test_open_rewrite_yields_a_blocking_descriptor(tmp_path):
    _seed(tmp_path)
    with FileHelper(tmp_path) as files, files.open_rewrite(REL) as fd:
        assert os.get_blocking(fd)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")
def test_create_private_bytes_refuses_a_directory_with_inheritable_acl_entries(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir()
    subprocess.run(
        ["chmod", "+a", "everyone allow read,file_inherit", str(parent)],
        check=True, capture_output=True,
    )
    (parent / "plain").write_bytes(b"")
    inherited = subprocess.run(
        ["ls", "-le", str(parent / "plain")], check=True, capture_output=True, text=True,
    ).stdout
    if "everyone" not in inherited:
        pytest.skip("filesystem did not apply the inheritable ACE")
    with FileHelper(tmp_path) as files, pytest.raises(PermissionError, match="inheritable ACL entries allow"):
        files.create_private_bytes(REL, b"secret")
    assert not (tmp_path / REL).exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_create_private_bytes_refuses_a_filesystem_that_ignores_the_mode(tmp_path, monkeypatch):
    (tmp_path / "parent").mkdir()
    real_fstat = os.fstat

    def fstat(fd):
        info = real_fstat(fd)
        if stat.S_ISREG(info.st_mode):
            values = list(info)
            values[0] = stat.S_IFREG | 0o777
            return os.stat_result(values)
        return info

    monkeypatch.setattr(os, "fstat", fstat)
    with FileHelper(tmp_path) as files, pytest.raises(PermissionError, match="owner-only"):
        files.create_private_bytes(REL, b"secret")
    monkeypatch.undo()
    assert not (tmp_path / REL).exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX creation path")
def test_posix_create_private_bytes_notes_a_partial_file_it_could_not_remove(
    tmp_path, monkeypatch
):
    (tmp_path / "parent").mkdir()
    real_fsync, real_unlink = os.fsync, os.unlink

    def fsync(fd):
        if stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.ENOSPC, "No space left")
        return real_fsync(fd)

    def unlink(path, *args, **kwargs):
        if os.fspath(path) == "file":
            raise PermissionError(errno.EACCES, "denied")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "unlink", unlink)
    with FileHelper(tmp_path) as files, pytest.raises(OSError, match="No space left") as raised:
        files.create_private_bytes(REL, b"content")
    monkeypatch.undo()
    assert any("Could not remove partial file" in note for note in raised.value.__notes__)
    assert (tmp_path / REL).exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX creation path")
def test_posix_create_private_bytes_never_removes_a_name_it_could_not_identify(
    tmp_path, monkeypatch
):
    (tmp_path / "parent").mkdir()
    real_fstat = os.fstat
    leaf: list[int] = []
    real_open = os.open

    def open_(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if os.fspath(path) == "file":
            leaf.append(fd)
        return fd

    def fstat(fd):
        if fd in leaf:
            raise OSError(errno.EIO, "fstat failed")
        return real_fstat(fd)

    monkeypatch.setattr(os, "open", open_)
    monkeypatch.setattr(os, "fstat", fstat)
    with FileHelper(tmp_path) as files, pytest.raises(OSError, match="fstat failed") as raised:
        files.create_private_bytes(REL, b"content")
    monkeypatch.undo()
    assert (tmp_path / REL).exists()
    assert any("delete it before retrying" in note for note in raised.value.__notes__)


@pytest.mark.skipif(os.name == "nt", reason="POSIX creation path")
@pytest.mark.parametrize("replaced", [False, True])
def test_posix_create_private_bytes_notes_a_partial_file_moved_before_cleanup(
    tmp_path, monkeypatch, replaced
):
    (tmp_path / "parent").mkdir()
    real_fsync = os.fsync

    def move_then_fail(fd):
        if stat.S_ISREG(os.fstat(fd).st_mode):
            (tmp_path / REL).rename(tmp_path / "parent" / "moved")
            if replaced:
                (tmp_path / REL).write_bytes(b"someone else's")
            raise OSError("disk full")
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", move_then_fail)
    with FileHelper(tmp_path) as files, pytest.raises(OSError, match="disk full") as raised:
        files.create_private_bytes(REL, b"content")
    monkeypatch.undo()
    notes = raised.value.__notes__
    # Neither case is a removal failure, and both say the partial file may remain.
    assert not any("Could not remove" in note for note in notes)
    assert any("may still exist" in note for note in notes)
    assert (tmp_path / "parent" / "moved").exists()
    if replaced:
        assert (tmp_path / REL).read_bytes() == b"someone else's"


@pytest.mark.skipif(os.name == "nt", reason="POSIX creation path")
def test_posix_create_private_bytes_reports_a_failed_close_of_the_last_descriptor(
    tmp_path, monkeypatch
):
    (tmp_path / "parent").mkdir()
    real_open, real_dup, real_close = os.open, os.dup, os.close
    leaf: list[int] = []
    duplicates: list[int] = []

    def open_(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if os.fspath(path) == "file":
            leaf.append(fd)
        return fd

    def dup(fd):
        copy_ = real_dup(fd)
        if fd in leaf:
            duplicates.append(copy_)
        return copy_

    def close(fd):
        real_close(fd)
        if fd in duplicates:
            duplicates.remove(fd)
            raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(os, "open", open_)
    monkeypatch.setattr(os, "dup", dup)
    monkeypatch.setattr(os, "close", close)
    with FileHelper(tmp_path) as files, pytest.raises(OSError, match="Input/output") as raised:
        files.create_private_bytes(REL, b"content")
    monkeypatch.undo()
    assert any("check its content" in note for note in raised.value.__notes__)
    # The write completed, so the file is left for the caller to inspect.
    assert (tmp_path / REL).read_bytes() == b"content"


@pytest.mark.skipif(os.name == "nt", reason="POSIX creation path")
def test_posix_create_private_bytes_keeps_the_write_error_when_close_also_fails(
    tmp_path, monkeypatch
):
    (tmp_path / "parent").mkdir()
    real_open, real_write, real_close = os.open, os.write, os.close
    leaf: list[int] = []

    def open_(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if os.fspath(path) == "file":
            leaf.append(fd)
        return fd

    def write(fd, data):
        if fd in leaf:
            raise OSError(errno.ENOSPC, "No space left")
        return real_write(fd, data)

    def close(fd):
        real_close(fd)
        if fd in leaf:
            leaf.remove(fd)
            raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(os, "open", open_)
    monkeypatch.setattr(os, "write", write)
    monkeypatch.setattr(os, "close", close)
    with FileHelper(tmp_path) as files, pytest.raises(OSError, match="No space left") as raised:
        files.create_private_bytes(REL, b"content")
    monkeypatch.undo()
    assert any("Could not close" in note for note in raised.value.__notes__)
    assert not (tmp_path / REL).exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")
def test_create_private_bytes_accepts_inherited_deny_only_acl_entries(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir()
    subprocess.run(
        ["chmod", "+a", "everyone deny delete,file_inherit", str(parent)],
        check=True, capture_output=True,
    )
    try:
        with FileHelper(tmp_path) as files:
            files.create_private_bytes(REL, b"secret")
        assert (tmp_path / REL).read_bytes() == b"secret"
    finally:
        subprocess.run(["chmod", "-RN", str(parent)], check=False, capture_output=True)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS F_FULLFSYNC")
@pytest.mark.parametrize(("code", "raises"), [(errno.ENOTSUP, False), (errno.EINVAL, False),
                                               (errno.EIO, True)])
def test_create_private_bytes_raises_only_real_full_fsync_errors(tmp_path, monkeypatch, code, raises):
    import fcntl

    (tmp_path / "parent").mkdir()
    real_fcntl = fcntl.fcntl

    def fail(fd, command, *args):
        if command == fcntl.F_FULLFSYNC and stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(code, os.strerror(code))
        return real_fcntl(fd, command, *args)

    monkeypatch.setattr(fcntl, "fcntl", fail)
    with FileHelper(tmp_path) as files:
        if raises:
            with pytest.raises(OSError) as raised:
                files.create_private_bytes(REL, b"content")
            assert raised.value.errno == code
        else:
            files.create_private_bytes(REL, b"content")
    monkeypatch.undo()
    assert (tmp_path / REL).exists() is not raises


def test_windows_create_private_notes_a_close_failure_after_a_complete_write(
    tmp_path, monkeypatch
):
    # Drives the Windows branch with a real descriptor so it runs everywhere.
    from specify_cli import file_helper

    target = tmp_path / "file"
    real_close = os.close
    opened: list[int] = []

    def create(path):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        opened.append(fd)
        return fd

    def close(fd):
        real_close(fd)
        if fd in opened:
            opened.remove(fd)
            raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(file_helper, "_windows_create_private_fd", create)
    monkeypatch.setattr(os, "close", close)
    with pytest.raises(OSError, match="Input/output error") as raised:
        FileHelper._windows_create_private(target, b"content")
    monkeypatch.undo()
    assert any("may need deleting" in note for note in raised.value.__notes__)
    assert target.read_bytes() == b"content"


@pytest.mark.skipif(os.name != "nt", reason="needs Windows junctions")
def test_stat_refuses_a_junctioned_parent(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_bytes(b"outside")
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(project / "parent"), str(outside)],
        check=True, capture_output=True,
    )
    with FileHelper(project) as files, pytest.raises(UnsupportedPathError):
        files.stat(REL)


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS named streams")
def test_windows_create_private_bytes_refuses_a_named_stream(tmp_path):
    # A stream shares its base file's security descriptor, so it cannot be owner-only.
    path = _seed(tmp_path, b"base")
    with FileHelper(tmp_path) as files, pytest.raises(FileHelperError):
        files.create_private_bytes(REL + ":backup", b"secret")
    assert path.read_bytes() == b"base"
    with pytest.raises(FileNotFoundError):
        open(f"{path}:backup", "rb").close()


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX symlinks")
def test_stat_does_not_follow_a_root_replaced_by_a_symlink(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    with FileHelper(root) as files:
        root.rename(tmp_path / "moved")
        root.symlink_to(other, target_is_directory=True)
        assert stat.S_ISLNK(files.stat(".").st_mode)


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX FIFOs")
def test_open_rewrite_refuses_a_nonregular_leaf_swapped_in_after_preflight(tmp_path, monkeypatch):
    # A FIFO with a reader opens for writing, so only the descriptor check can refuse it.
    path = _seed(tmp_path)
    real_open = os.open
    original = FileHelper._overwrite_descriptor
    leaf: list[int] = []
    readers: list[int] = []

    def open_(name, flags, *args, **kwargs):
        fd = real_open(name, flags, *args, **kwargs)
        if os.fspath(name) == "file":
            leaf.append(fd)
        return fd

    @contextmanager
    def swap_first(self, destination, **kwargs):
        path.unlink()
        os.mkfifo(path)
        readers.append(real_open(path, os.O_RDONLY | os.O_NONBLOCK))
        with original(self, destination, **kwargs) as fd:
            yield fd

    monkeypatch.setattr(os, "open", open_)
    monkeypatch.setattr(FileHelper, "_overwrite_descriptor", swap_first)
    entered = False
    try:
        with FileHelper(tmp_path) as files, pytest.raises(UnsupportedPathError):
            with files.open_rewrite(REL):
                entered = True
    finally:
        for fd in readers:
            os.close(fd)
    monkeypatch.undo()
    assert not entered
    assert len(leaf) == 1
    with pytest.raises(OSError) as raised:
        os.fstat(leaf[0])
    assert raised.value.errno == errno.EBADF


@pytest.mark.skipif(os.name == "nt", reason="POSIX creation path")
@pytest.mark.parametrize("step", ["write", "fsync", "close"])
def test_posix_create_private_bytes_keeps_the_inode_pinned_during_cleanup(
    tmp_path, monkeypatch, step
):
    # Once nothing holds the created inode its number can be reused, and a
    # replacement could then pass the identity check and be removed.
    (tmp_path / "parent").mkdir()
    real_open, real_dup, real_close, real_stat = os.open, os.dup, os.close, os.stat
    real_step = {"write": os.write, "fsync": os.fsync, "close": real_close}[step]
    pinned: set[int] = set()
    leaf: list[int] = []
    pinned_at_check: list[bool] = []

    def open_(name, flags, *args, **kwargs):
        fd = real_open(name, flags, *args, **kwargs)
        if os.fspath(name) == "file":
            leaf.append(fd)
            pinned.add(fd)
        return fd

    def dup(fd):
        copy = real_dup(fd)
        if fd in pinned:
            pinned.add(copy)
        return copy

    def close(fd):
        pinned.discard(fd)
        real_close(fd)
        if step == "close" and leaf and fd == leaf[0]:
            raise OSError("disk full")

    def fail(fd, *args):
        if leaf and fd == leaf[0]:
            raise OSError("disk full")
        return real_step(fd, *args)

    def stat_(name, *args, **kwargs):
        if os.fspath(name) == "file" and kwargs.get("dir_fd") is not None:
            pinned_at_check.append(bool(pinned))
        return real_stat(name, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_)
    monkeypatch.setattr(os, "dup", dup)
    monkeypatch.setattr(os, "stat", stat_)
    monkeypatch.setattr(os, "close", close)
    if step != "close":
        monkeypatch.setattr(os, step, fail)
    with FileHelper(tmp_path) as files, pytest.raises(OSError, match="disk full"):
        files.create_private_bytes(REL, b"content")
    monkeypatch.undo()
    assert pinned_at_check == [True]
    assert not (tmp_path / REL).exists()


def test_rewrite_descriptor_replaces_and_truncates_from_any_offset(tmp_path):
    target = tmp_path / "file.txt"
    target.write_bytes(b"a much longer original\n")
    inode = target.stat().st_ino
    with FileHelper(tmp_path) as helper, helper.open_rewrite("file.txt") as fd:
        os.lseek(fd, 0, os.SEEK_END)
        FileHelper.rewrite_descriptor(fd, b"short\n")
    assert target.read_bytes() == b"short\n"
    assert target.stat().st_ino == inode


def test_rewrite_descriptor_flushes_after_writing(tmp_path, monkeypatch):
    target = tmp_path / "file.txt"
    target.write_bytes(b"old\n")
    seen = []
    real_fsync = os.fsync

    def fsync(fd):
        seen.append(os.fstat(fd).st_size)
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    with FileHelper(tmp_path) as helper, helper.open_rewrite("file.txt") as fd:
        FileHelper.rewrite_descriptor(fd, b"newer\n")
    assert seen == [len(b"newer\n")]


def test_rewrite_descriptor_raises_when_a_write_makes_no_progress(tmp_path, monkeypatch):
    target = tmp_path / "file.txt"
    target.write_bytes(b"old\n")
    monkeypatch.setattr(os, "write", lambda fd, data: 0)
    with FileHelper(tmp_path) as helper, helper.open_rewrite("file.txt") as fd:
        with pytest.raises(OSError, match="no progress"):
            FileHelper.rewrite_descriptor(fd, b"new\n")


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS F_FULLFSYNC")
@pytest.mark.parametrize("code, raises", [(errno.ENOTSUP, False), (errno.EIO, True)])
def test_rewrite_descriptor_raises_only_real_full_fsync_errors(tmp_path, monkeypatch, code, raises):
    import fcntl

    target = tmp_path / "file.txt"
    target.write_bytes(b"old\n")
    real_fcntl = fcntl.fcntl

    def fail(fd, command, *args):
        if command == fcntl.F_FULLFSYNC:
            raise OSError(code, os.strerror(code))
        return real_fcntl(fd, command, *args)

    monkeypatch.setattr(fcntl, "fcntl", fail)
    with FileHelper(tmp_path) as helper, helper.open_rewrite("file.txt") as fd:
        if raises:
            with pytest.raises(OSError):
                FileHelper.rewrite_descriptor(fd, b"new\n")
        else:
            FileHelper.rewrite_descriptor(fd, b"new\n")
    if not raises:
        assert target.read_bytes() == b"new\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX append-mode descriptors")
def test_rewrite_descriptor_refuses_an_append_mode_descriptor(tmp_path):
    target = tmp_path / "file.txt"
    target.write_bytes(b"original bytes")
    fd = os.open(target, os.O_WRONLY | os.O_APPEND)
    try:
        with pytest.raises(OSError, match="append-mode"):
            FileHelper.rewrite_descriptor(fd, b"new")
    finally:
        os.close(fd)
    assert target.read_bytes() == b"original bytes"


def _short_writes(monkeypatch, fail_after=None):
    """Make ``os.write`` accept at most 3 bytes a call, optionally failing after some calls."""
    real_write = os.write
    calls = []

    def write(fd, data):
        calls.append(fd)
        if fail_after is not None and len(calls) > fail_after:
            raise OSError(errno.EIO, "I/O error")
        return real_write(fd, bytes(data[:3]))

    monkeypatch.setattr(os, "write", write)
    return calls


def test_rewrite_descriptor_retries_short_writes(tmp_path, monkeypatch):
    target = tmp_path / "file.txt"
    target.write_bytes(b"a much longer original\n")
    with FileHelper(tmp_path) as helper, helper.open_rewrite("file.txt") as fd:
        calls = _short_writes(monkeypatch)
        FileHelper.rewrite_descriptor(fd, b"replacement\n")
        monkeypatch.undo()
    assert len(calls) > 1
    assert target.read_bytes() == b"replacement\n"


@pytest.mark.parametrize("failure", [None, "parent", "leaf", "mode"])
def test_windows_stat_uses_parent_relative_lookup(tmp_path, monkeypatch, failure):
    path = _seed(tmp_path)
    expected = path.stat()
    pinned = []
    seen = []

    @contextmanager
    def pin(target, *, directory, parent=None, traverse=False):
        assert directory and traverse
        if parent is None:
            assert target == tmp_path.resolve()
            actual = target
        else:
            assert parent == len(pinned) + 10
            assert target.parts == (target.name,)
            actual = pinned[-1] / target
        if failure == "parent" and actual.name == "parent":
            raise OSError("injected parent failure")
        pinned.append(actual)
        seen.append(("dir", actual))
        try:
            yield len(pinned) + 10
        finally:
            assert pinned.pop() == actual

    @contextmanager
    def open_entry(parent, name):
        assert parent == 12 and name == "file"
        assert pinned == [tmp_path.resolve(), (tmp_path / "parent").resolve()]
        if failure == "leaf":
            raise OSError("injected leaf failure")
        seen.append(("entry", name))
        try:
            yield 99
        finally:
            seen.append(("close_entry", 99))

    def check_mode(handle, target):
        assert handle == 99 and target == path.resolve()
        if failure == "mode":
            raise UnsupportedPathError("injected reparse")
        return stat.S_IFREG

    def no_path_stat(*args, **kwargs):
        pytest.fail("Windows non-root stat must query the opened child handle, not pathname")

    files = FileHelper(tmp_path)
    monkeypatch.setattr(file_helper, "os", SimpleNamespace(**{**vars(os), "name": "nt", "stat": no_path_stat}))
    monkeypatch.setattr(file_helper, "_windows_handle", pin)
    monkeypatch.setattr(file_helper, "_windows_entry", open_entry)
    monkeypatch.setattr(FileHelper, "_windows_entry_mode", staticmethod(check_mode))
    monkeypatch.setattr(file_helper, "_windows_stat", lambda handle: expected if handle == 99 else None)

    with files:
        if failure == "mode":
            with pytest.raises(UnsupportedPathError, match="injected reparse"):
                files.stat(REL)
        elif failure:
            with pytest.raises(OSError, match="injected"):
                files.stat(REL)
        else:
            assert files.stat(REL) is expected
            assert seen == [
                ("dir", tmp_path.resolve()),
                ("dir", (tmp_path / "parent").resolve()),
                ("entry", "file"),
                ("close_entry", 99),
            ]
    assert pinned == []


@pytest.mark.parametrize("failure", [None, "parent", "leaf"])
def test_windows_open_rewrite_uses_parent_relative_lookup(tmp_path, monkeypatch, failure):
    path = _seed(tmp_path)
    pinned = []
    events = []

    @contextmanager
    def pin(target, *, directory, parent=None, traverse=False):
        assert directory and traverse
        if parent is None:
            assert target == tmp_path.resolve()
            actual = target
        else:
            assert parent == len(pinned) + 10
            assert target.parts == (target.name,)
            actual = pinned[-1] / target
        if failure == "parent" and actual.name == "parent":
            raise OSError("injected parent failure")
        pinned.append(actual)
        events.append(("pin", actual))
        try:
            yield len(pinned) + 10
        finally:
            assert pinned.pop() == actual
            events.append(("unpin", actual))

    @contextmanager
    def open_leaf(target, *, create=True, parent=None):
        assert create is False
        assert target == Path("file")
        assert parent == 12
        assert pinned == [tmp_path.resolve(), (tmp_path / "parent").resolve()]
        if failure == "leaf":
            raise OSError("injected leaf failure")
        fd = os.open(path, os.O_WRONLY)
        try:
            yield fd
        finally:
            os.close(fd)
            events.append(("close", target))

    files = FileHelper(tmp_path)
    monkeypatch.setattr(file_helper, "os", SimpleNamespace(**{**vars(os), "name": "nt"}))
    monkeypatch.setattr(file_helper, "_windows_handle", pin)
    monkeypatch.setattr(file_helper, "_windows_overwrite_fd", open_leaf)
    with files:
        if failure:
            with pytest.raises(OSError, match="injected"):
                with files.open_rewrite(REL):
                    pytest.fail("Failed open must not enter body")
        else:
            with files.open_rewrite(REL) as fd:
                FileHelper.rewrite_descriptor(fd, b"updated")
            assert path.read_bytes() == b"updated"
            assert events == [
                ("pin", tmp_path.resolve()),
                ("pin", (tmp_path / "parent").resolve()),
                ("close", Path("file")),
                ("unpin", (tmp_path / "parent").resolve()),
                ("unpin", tmp_path.resolve()),
            ]
    assert pinned == []


def test_create_private_bytes_retries_short_writes(tmp_path, monkeypatch):
    calls = _short_writes(monkeypatch)
    with FileHelper(tmp_path) as helper:
        helper.create_private_bytes("backup", b"private content\n")
    monkeypatch.undo()
    assert len(calls) > 1
    assert (tmp_path / "backup").read_bytes() == b"private content\n"


def test_create_private_bytes_removes_its_file_after_a_short_write_then_an_error(tmp_path, monkeypatch):
    _short_writes(monkeypatch, fail_after=1)
    with FileHelper(tmp_path) as helper:
        with pytest.raises(OSError, match="I/O error"):
            helper.create_private_bytes("backup", b"private content\n")
    monkeypatch.undo()
    assert not (tmp_path / "backup").exists()


# Windows access-control lists in access()


def test_windows_access_rights_map_each_mode_bit():
    assert _file_handles.windows_access_rights(os.F_OK) == 0
    assert _file_handles.windows_access_rights(os.R_OK) == 0x1
    assert _file_handles.windows_access_rights(os.W_OK) == 0x2 | 0x4
    assert _file_handles.windows_access_rights(os.X_OK) == 0x20
    assert _file_handles.windows_access_rights(os.R_OK | os.W_OK | os.X_OK) == 0x27


def _windows_open_failing(monkeypatch, error):
    """Make the DACL probe's open raise ``error``, recording what it was asked."""
    calls = []

    def open_child(parent, name, **kwargs):
        calls.append((parent, name, kwargs))
        raise error

    monkeypatch.setattr(_file_handles, "_open_windows_child", open_child)
    return calls


def _winerror(exc_type, code):
    error = exc_type(errno.EACCES, "refused")
    error.winerror = code
    return error


@pytest.mark.parametrize("code", [5, 19, 65])
def test_windows_grants_answers_false_when_the_open_is_refused(monkeypatch, code):
    # 5: access denied, 19: write-protected medium, 65: share denies the access.
    calls = _windows_open_failing(monkeypatch, _winerror(PermissionError, code))
    assert _file_handles.windows_grants(7, "leaf", 0x6) is False
    assert calls == [(7, "leaf", {
        "directory": None, "access": 0x6, "sharing": 0x7, "allow_reparse": True,
        "reopen": False, "synchronous": False,
    })]


def test_windows_grants_answers_true_for_a_sharing_violation(monkeypatch):
    _windows_open_failing(monkeypatch, _winerror(PermissionError, 32))
    assert _file_handles.windows_grants(7, "leaf", 0x6) is True


@pytest.mark.parametrize("code", [None, 2, 3])
def test_windows_grants_answers_false_for_an_entry_removed_meanwhile(monkeypatch, code):
    error = FileNotFoundError(errno.ENOENT, "gone")
    if code is not None:
        error.winerror = code
    _windows_open_failing(monkeypatch, error)
    assert _file_handles.windows_grants(7, "leaf", 0x1) is False


def test_windows_grants_raises_a_lost_share(monkeypatch):
    # ERROR_BAD_NETPATH also arrives as FileNotFoundError, but is not an answer.
    error = FileNotFoundError(errno.ENOENT, "The network path was not found")
    error.winerror = 53
    _windows_open_failing(monkeypatch, error)
    with pytest.raises(FileNotFoundError):
        _file_handles.windows_grants(7, "leaf", 0x1)


def test_windows_grants_raises_any_other_failure(monkeypatch):
    error = _winerror(OSError, 1450)  # ERROR_NO_SYSTEM_RESOURCES
    _windows_open_failing(monkeypatch, error)
    with pytest.raises(OSError) as raised:
        _file_handles.windows_grants(7, "leaf", 0x1)
    assert raised.value is error


def test_windows_grants_closes_the_probe_handle(monkeypatch):
    closed = []
    monkeypatch.setattr(_file_handles, "_open_windows_child", lambda *args, **kwargs: 99)
    monkeypatch.setattr(
        _file_handles, "_windows_api",
        lambda: types.SimpleNamespace(CloseHandle=closed.append),
    )
    assert _file_handles.windows_grants(7, "", 0x20) is True
    assert closed == [99]


def test_windows_grants_reopens_the_parent_for_an_empty_name(monkeypatch):
    calls = _windows_open_failing(monkeypatch, _winerror(PermissionError, 5))
    assert _file_handles.windows_grants(7, "", 0x6) is False
    assert calls[0][1] == "" and calls[0][2]["reopen"] is True


def test_open_windows_child_reopen_takes_no_name():
    with pytest.raises(ValueError, match="takes no name"):
        _file_handles._open_windows_child(
            7, "leaf", directory=None, access=0x80, sharing=0x7, reopen=True,
        )


@pytest.mark.parametrize(
    ("name", "reopen"), [("leaf", False), ("", True)], ids=["named-entry", "empty-name-reopen"],
)
def test_windows_grants_asks_the_native_open_for_exactly_the_rights(monkeypatch, name, reopen):
    import ctypes

    seen = {}
    closed = []

    def create(output, access, attributes, status, allocation, file_attributes,
               sharing, disposition, options, ea, ea_length):
        seen.update(
            access=access, root=attributes._obj.RootDirectory,
            attributes=attributes._obj.Attributes,
            name=attributes._obj.ObjectName.contents.Buffer,
            sharing=sharing, disposition=disposition, options=options,
        )
        output._obj.value = 88
        return 0

    monkeypatch.setattr(ctypes, "WinDLL", lambda *args: types.SimpleNamespace(
        NtCreateFile=create, RtlNtStatusToDosError=lambda status: pytest.fail("unexpected error"),
    ), raising=False)
    monkeypatch.setattr(
        _file_handles, "_windows_api", lambda: types.SimpleNamespace(CloseHandle=closed.append),
    )
    assert _file_handles.windows_grants(51, name, 0x2 | 0x4) is True
    # No SYNCHRONIZE (0x100000) and no synchronous I/O option (0x20): exactly the
    # rights, the entry itself (reparse point opened, not followed), shared fully.
    assert seen == {
        "access": 0x6, "root": 51, "attributes": 0x40, "name": name,
        "sharing": 0x7, "disposition": 1, "options": 0x00200000,
    }
    assert closed == [88]



@pytest.mark.parametrize(
    ("path", "parent", "expected"),
    [
        ("C:\\work\\root", None, {
            "root": None, "name": "\\??\\C:\\work\\root", "attributes": 0x40,
            "options": 0x00200000,
        }),
        ("\\\\server\\share\\root", None, {
            "root": None, "name": "\\??\\UNC\\server\\share\\root", "attributes": 0x40,
            "options": 0x00200000,
        }),
        ("child", 51, {
            "root": 51, "name": "child", "attributes": 0x1040, "options": 0x00200001,
        }),
    ],
    ids=["drive-root", "unc-root", "relative-child"],
)
def test_windows_probe_directory_asks_only_to_read_attributes(monkeypatch, path, parent, expected):
    import ctypes

    seen = {}
    closed = []

    def create(output, access, attributes, status, allocation, file_attributes,
               sharing, disposition, options, ea, ea_length):
        seen.update(
            access=access, root=attributes._obj.RootDirectory,
            attributes=attributes._obj.Attributes,
            name=attributes._obj.ObjectName.contents.Buffer,
            sharing=sharing, disposition=disposition, options=options,
        )
        output._obj.value = 88
        return 0

    monkeypatch.setattr(ctypes, "WinDLL", lambda *args: types.SimpleNamespace(
        NtCreateFile=create, RtlNtStatusToDosError=lambda status: pytest.fail("unexpected error"),
    ), raising=False)
    monkeypatch.setattr(
        _file_handles, "_windows_api", lambda: types.SimpleNamespace(CloseHandle=closed.append),
    )
    checked = []
    monkeypatch.setattr(
        _file_handles, "_check_windows_object",
        lambda handle, checked_path, *, directory: checked.append((handle, directory)),
    )
    with _file_handles.windows_probe_directory(path, parent=parent) as handle:
        assert handle == 88
    # FILE_READ_ATTRIBUTES alone: no traverse, no SYNCHRONIZE (0x100000) and no
    # synchronous I/O option (0x20). The leaf is opened as itself, shared fully.
    assert seen == {"access": 0x80, "sharing": 0x7, "disposition": 1, **expected}
    assert checked == [(88, True)]
    assert closed == [88]


def test_open_windows_child_absolute_requires_following_links():
    with pytest.raises(ValueError, match="follows the path's links"):
        _file_handles._open_windows_child(
            None, "C:\\root", directory=None, access=0x80, sharing=0x7,
        )
    with pytest.raises(ValueError, match="absolute Windows path"):
        _file_handles._open_windows_child(
            None, "relative", directory=None, access=0x80, sharing=0x7, allow_reparse=True,
        )

def _current_sid() -> str:
    return _file_handles._windows_current_user_sid()


@contextmanager
def _denied(path, rights):
    """Deny the current user ``rights`` (icacls letters) on ``path`` for the block."""
    sid = _current_sid()

    def icacls(*args):
        result = subprocess.run(
            ["icacls", str(path), *args], capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr

    icacls("/deny", f"*{sid}:({rights})")
    try:
        yield
    except BaseException:
        # A failed cleanup must not hide the test's own failure.
        subprocess.run(["icacls", str(path), "/remove:d", f"*{sid}"], capture_output=True, check=False)
        raise
    icacls("/remove:d", f"*{sid}")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access-control lists")
def test_access_reports_a_directory_whose_acl_denies_creating_entries(tmp_path):
    directory = tmp_path / "parent"
    directory.mkdir()
    with FileHelper(tmp_path) as files:
        assert files.access("parent", os.W_OK | os.X_OK)
        with _denied(directory, "WD,AD"):
            # The deny entry bites even for the elevated CI user.
            with pytest.raises(PermissionError):
                (directory / "new").write_bytes(b"x")
            with pytest.raises(PermissionError):
                (directory / "sub").mkdir()
            assert os.access(directory, os.W_OK)  # what access() used to answer
            assert not files.access("parent", os.W_OK)
            assert not files.access("parent", os.W_OK | os.X_OK)
            assert files.access("parent", os.R_OK | os.X_OK)
            assert files.access("parent", os.F_OK)
        assert files.access("parent", os.W_OK)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access-control lists")
def test_access_asks_only_for_the_rights_the_mode_stands_for(tmp_path):
    # Creating an entry needs no SYNCHRONIZE on the directory, so access() must
    # not ask for it either.
    directory = tmp_path / "parent"
    directory.mkdir()
    with FileHelper(tmp_path) as files, _denied(directory, "S"):
        (directory / "new").write_bytes(b"x")
        assert files.access("parent", os.W_OK | os.X_OK)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access-control lists")
def test_access_reports_a_file_whose_acl_denies_writing(tmp_path):
    path = _seed(tmp_path)
    with FileHelper(tmp_path) as files, _denied(path, "WD"):
        with pytest.raises(PermissionError):
            path.open("r+b").close()
        assert not files.access(REL, os.W_OK)
        assert files.access(REL, os.R_OK)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access-control lists")
@pytest.mark.parametrize(
    ("denied", "refused"),
    [
        ("WD", os.W_OK), ("AD", os.W_OK), ("RD", os.R_OK), ("X", os.X_OK),
    ],
)
def test_access_reports_a_directory_denying_a_single_right(tmp_path, denied, refused):
    directory = tmp_path / "parent"
    directory.mkdir()
    with FileHelper(tmp_path) as files, _denied(directory, denied):
        for mode in (os.R_OK, os.W_OK, os.X_OK):
            assert files.access("parent", mode) is (not mode & refused), (denied, mode)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access-control lists")
def test_access_reports_a_file_whose_acl_denies_reading(tmp_path):
    path = _seed(tmp_path)
    with FileHelper(tmp_path) as files, _denied(path, "RD"):
        assert not files.access(REL, os.R_OK)
        assert files.access(REL, os.W_OK)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing modes")
def test_access_reports_a_held_file_whose_acl_denies_writing(tmp_path):
    import _winapi

    path = _seed(tmp_path)
    with _denied(path, "WD"):
        # Held with no sharing at all, so a probe reaching the sharing check
        # would wrongly answer True; the DACL refusal must win.
        handle = _winapi.CreateFile(
            str(path), _winapi.GENERIC_READ, 0, 0, _winapi.OPEN_EXISTING, 0, 0,
        )
        try:
            with FileHelper(tmp_path) as files:
                assert not files.access(REL, os.W_OK)
                assert files.access(REL, os.R_OK)
        finally:
            _winapi.CloseHandle(handle)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access-control lists")
def test_access_reports_a_root_whose_acl_denies_creating_entries(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    with FileHelper(root) as files:
        assert files.access(".", os.W_OK)
        with _denied(root, "WD,AD"):
            assert not files.access(".", os.W_OK)
            assert files.access(".", os.R_OK)



@pytest.mark.skipif(sys.platform != "win32", reason="Windows access-control lists")
@pytest.mark.parametrize("denied", ["S", "X", "S,X"])
def test_access_of_a_root_denying_synchronize_or_traverse(tmp_path, denied):
    # Creating an entry needs neither right on the root, so pinning the root
    # must not ask for them.
    root = tmp_path / "root"
    root.mkdir()
    with FileHelper(root) as files, _denied(root, denied):
        (root / "new").write_bytes(b"x")
        assert files.access(".", os.W_OK)
        assert files.access(".", os.R_OK)
        assert files.access("new", os.R_OK | os.W_OK)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access-control lists")
@pytest.mark.parametrize("denied", ["S", "X", "S,X"])
def test_access_through_a_parent_denying_synchronize_or_traverse(tmp_path, denied):
    parent = tmp_path / "parent"
    child = parent / "child"
    child.mkdir(parents=True)
    with FileHelper(tmp_path) as files, _denied(parent, denied):
        (child / "new").write_bytes(b"x")
        assert files.access("parent/child", os.W_OK | os.X_OK)
        assert files.access("parent/child/new", os.W_OK)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file identities")
def test_access_refuses_a_root_replaced_by_another_directory_on_windows(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    with FileHelper(root) as files:
        # The probe pins the path it is given; point it at another directory.
        real = _file_handles.windows_probe_directory
        monkeypatch.setattr(
            file_helper_module, "windows_probe_directory",
            lambda path, *, parent=None: real(other if parent is None else path, parent=parent),
        )
        with pytest.raises(FileHelperError, match="Established root changed"):
            files.access(".", os.R_OK)


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 name normalization")
@pytest.mark.parametrize("spelling", ["file.", "file ", "parent./file"])
def test_access_answers_for_win32_spellings_the_walk_accepts(tmp_path, spelling):
    (tmp_path / "parent").mkdir()
    (tmp_path / "parent" / "file").write_bytes(b"x")
    (tmp_path / "file").write_bytes(b"x")
    with FileHelper(tmp_path) as files:
        assert files.access(spelling, os.R_OK | os.W_OK)

@pytest.mark.skipif(sys.platform != "win32", reason="Windows file identities")
def test_access_answers_for_the_pinned_parent_after_a_rename(tmp_path, monkeypatch):
    parent = tmp_path / "parent"
    parent.mkdir()
    (parent / "leaf").write_bytes(b"x")
    real = _file_handles.windows_probe_directory

    @contextmanager
    def rename_after_pinning(path, *, parent=None):
        with real(path, parent=parent) as handle:
            if parent is not None and str(path) == "parent":
                # The pin shares fully, so the directory can move; a read-only
                # leaf now sits at the old name.
                (tmp_path / "parent").rename(tmp_path / "moved")
                (tmp_path / "parent").mkdir()
                (tmp_path / "parent" / "leaf").write_bytes(b"y")
                (tmp_path / "parent" / "leaf").chmod(0o444)
            yield handle

    with FileHelper(tmp_path) as files:
        monkeypatch.setattr(file_helper_module, "windows_probe_directory", rename_after_pinning)
        try:
            assert files.access("parent/leaf", os.W_OK)
        finally:
            (tmp_path / "parent" / "leaf").chmod(0o666)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file identities")
def test_access_compares_a_legacy_root_identity_live(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    with FileHelper(root) as files:
        legacy = _file_handles._windows_file_id(files._windows_root_handle, kind="legacy64")
        object.__setattr__(files, "_windows_root_id", legacy)
        assert files.access(".", os.R_OK)
        real = _file_handles.windows_probe_directory
        monkeypatch.setattr(
            file_helper_module, "windows_probe_directory",
            lambda path, *, parent=None: real(other if parent is None else path, parent=parent),
        )
        with pytest.raises(FileHelperError, match="Established root changed"):
            files.access(".", os.R_OK)

@pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing modes")
def test_access_does_not_report_a_file_another_program_holds_open_as_denied(tmp_path):
    import _winapi

    path = _seed(tmp_path)
    # No sharing at all, as an editor or scanner holding the file can.
    handle = _winapi.CreateFile(
        str(path), _winapi.GENERIC_READ, 0, 0, _winapi.OPEN_EXISTING, 0, 0,
    )
    try:
        with FileHelper(tmp_path) as files:
            assert files.access(REL, os.W_OK)
    finally:
        _winapi.CloseHandle(handle)


@contextmanager
def _backup_and_restore_privileges():
    """Enable SeBackupPrivilege and SeRestorePrivilege on this process's token for the block."""
    import ctypes
    from ctypes import wintypes

    class Luid(ctypes.Structure):
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.LONG)]

    class LuidAndAttributes(ctypes.Structure):
        _fields_ = [("luid", Luid), ("attributes", wintypes.DWORD)]

    class TokenPrivileges(ctypes.Structure):
        _fields_ = [("count", wintypes.DWORD), ("privileges", LuidAndAttributes * 2)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.POINTER(Luid)]
    advapi.AdjustTokenPrivileges.argtypes = [
        wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(TokenPrivileges), wintypes.DWORD,
        ctypes.POINTER(TokenPrivileges), ctypes.POINTER(wintypes.DWORD),
    ]
    token = wintypes.HANDLE()
    assert advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x20 | 0x8, ctypes.byref(token))
    try:
        wanted = TokenPrivileges(2)
        for index, name in enumerate(("SeBackupPrivilege", "SeRestorePrivilege")):
            assert advapi.LookupPrivilegeValueW(None, name, ctypes.byref(wanted.privileges[index].luid))
            wanted.privileges[index].attributes = 0x2  # SE_PRIVILEGE_ENABLED
        previous = TokenPrivileges()
        size = wintypes.DWORD()
        ok = advapi.AdjustTokenPrivileges(
            token, False, ctypes.byref(wanted), ctypes.sizeof(previous),
            ctypes.byref(previous), ctypes.byref(size),
        )
        if not ok:
            pytest.skip("this account cannot enable backup and restore privileges")
        try:
            if ctypes.get_last_error() == 1300:  # ERROR_NOT_ALL_ASSIGNED: only one was enabled
                pytest.skip("this account cannot enable both backup and restore privileges")
            yield
        finally:
            advapi.AdjustTokenPrivileges(token, False, ctypes.byref(previous), 0, None, None)
    finally:
        kernel.CloseHandle(token)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows privileges")
def test_access_ignores_backup_privileges_a_real_create_would_not_use(tmp_path):
    import _winapi

    root = tmp_path / "root"
    root.mkdir()
    with FileHelper(root) as files, _denied(root, "WD,AD"), _backup_and_restore_privileges():
        # With the privileges enabled, an open with backup semantics skips the DACL...
        handle = _winapi.CreateFile(
            str(root), 0x2 | 0x4, 0x7, 0, _winapi.OPEN_EXISTING, 0x02000000, 0,
        )
        _winapi.CloseHandle(handle)
        # ...but creating an entry still fails, and access() agrees with it.
        with pytest.raises(PermissionError):
            (root / "new").write_bytes(b"x")
        assert not files.access(".", os.W_OK)
