"""Owner-only directory creation: FileHelper.create_private_directory and private_mkdtemp."""

import errno
import os
import re
import stat
import struct
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from specify_cli import _file_handles
from specify_cli import file_helper
from specify_cli.file_helper import (
    FileHelper, FileHelperError, PathEscapeError, SymlinkDeniedError, UnsupportedPathError,
    pinned_private_mkdtemp, private_mkdtemp,
)
from tests._windows_acl import grant_everyone_inheritable_read, windows_acl

@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_create_private_directory_is_owner_only_on_posix(tmp_path):
    old = os.umask(0)
    try:
        with FileHelper(tmp_path) as files:
            files.create_private_directory("private")
    finally:
        os.umask(old)
    info = (tmp_path / "private").stat()
    assert stat.S_ISDIR(info.st_mode)
    assert stat.S_IMODE(info.st_mode) == 0o700
    assert info.st_uid == os.geteuid()


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_create_private_directory_removes_a_directory_that_came_out_shared(tmp_path, monkeypatch):
    # A filesystem that ignores the creation mode, simulated after the fact.
    real_mkdir = os.mkdir

    def shared_mkdir(name, mode=0o777, *, dir_fd=None):
        real_mkdir(name, mode, dir_fd=dir_fd)
        os.chmod(name, 0o755, dir_fd=dir_fd)

    monkeypatch.setattr(file_helper.os, "mkdir", shared_mkdir)
    with FileHelper(tmp_path) as files, pytest.raises(PermissionError, match="owner-only"):
        files.create_private_directory("private")
    assert not (tmp_path / "private").exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS reads the temp directory's ACL")
def test_private_mkdtemp_accepts_a_temp_dir_that_cannot_be_read(tmp_path, monkeypatch):
    unreadable = tmp_path / "unreadable"
    unreadable.mkdir()
    unreadable.chmod(0o300)
    monkeypatch.setattr(tempfile, "tempdir", str(unreadable))
    try:
        created = private_mkdtemp(prefix="speckit-test-")
        assert created.parent == unreadable.resolve()
    finally:
        unreadable.chmod(0o700)


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX ownership")
def test_create_private_directory_removes_a_directory_owned_by_someone_else(tmp_path, monkeypatch):
    # A filesystem that maps ownership, simulated on the new directory only, so
    # the parent still passes its own ownership check.
    real_stat = os.stat
    mapped = []

    def mapped_stat(name, *args, dir_fd=None, **kwargs):
        info = real_stat(name, *args, dir_fd=dir_fd, **kwargs)
        if name == "private" and dir_fd is not None:
            fields = list(info)
            fields[4] = info.st_uid + 1  # st_uid
            mapped.append(name)
            return os.stat_result(fields)
        return info

    monkeypatch.setattr(file_helper.os, "stat", mapped_stat)
    with FileHelper(tmp_path) as files, pytest.raises(
        PermissionError, match="Filesystem created private owned by uid"
    ):
        files.create_private_directory("private")
    assert mapped
    assert not (tmp_path / "private").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory descriptors")
def test_create_private_directory_leaves_a_directory_swapped_in_after_creation(tmp_path, monkeypatch):
    real_open = os.open

    def swap_then_open(name, flags, *args, dir_fd=None, **kwargs):
        if name == "private" and dir_fd is not None:
            os.rename("private", "moved", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            os.mkdir("private", 0o700, dir_fd=dir_fd)
        return real_open(name, flags, *args, dir_fd=dir_fd, **kwargs)

    monkeypatch.setattr(file_helper.os, "open", swap_then_open)
    with FileHelper(tmp_path) as files, pytest.raises(FileHelperError, match="replaced") as raised:
        files.create_private_directory("private")
    # The directory now at the name is not the one created, so it is left.
    assert (tmp_path / "private").is_dir() and (tmp_path / "moved").is_dir()
    assert any("another process replaced" in note for note in raised.value.__notes__)


def _fake_nfs4_mount(monkeypatch, acl_of, *, proc=True):
    """Fake a Linux NFSv4 mount: ``acl_of(stat_result)`` gives a directory's grant or None.

    ``fgetxattr`` rejects a descriptor opened search-only, as Linux does for ``O_PATH``.
    Returns the ``/proc`` paths asked for.
    """
    real_open, real_close = os.open, os.close
    search_only, asked = set(), []

    def open_(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if flags == FileHelper._directory_flags():
            search_only.add(fd)
        return fd

    def close(fd):
        search_only.discard(fd)
        real_close(fd)

    def getxattr(target, name):
        assert name == "system.nfs4_acl"
        if isinstance(target, str):
            asked.append(target)
            if not proc:
                raise FileNotFoundError(errno.ENOENT, "No such file or directory", target)
            target = int(target.removeprefix("/proc/self/fd/"))
        elif target in search_only:
            raise OSError(errno.EBADF, "Bad file descriptor")
        grant = acl_of(os.fstat(target))
        if grant is None:
            raise OSError(errno.ENODATA, "No data available")
        flags, mask, who = grant
        padding = b"\0" * (-len(who) % 4)
        return struct.pack(">5I", 1, 0, flags, mask, len(who)) + who + padding

    monkeypatch.setattr(os, "open", open_)
    monkeypatch.setattr(os, "close", close)
    monkeypatch.setattr(os, "getxattr", getxattr, raising=False)
    return asked


_BOB = b"bob@example.com"


@pytest.mark.skipif(os.name == "nt", reason="POSIX creation path")
@pytest.mark.parametrize(
    "mask, refused",
    # List, search, delete entries, move it away; then attributes and ACL reads only.
    [(0x1, True), (0x20, True), (0x40, True), (0x10000, True), (0x120080, False)],
)
def test_create_private_directory_refuses_an_nfs4_acl_open_to_others(
    tmp_path, monkeypatch, mask, refused
):
    parent = os.stat(tmp_path).st_ino
    # Without ``/proc``: a readable directory's ACL does not depend on it.
    asked = _fake_nfs4_mount(
        monkeypatch, lambda info: None if info.st_ino == parent else (0, mask, _BOB), proc=False,
    )
    with FileHelper(tmp_path) as files:
        if refused:
            with pytest.raises(PermissionError, match="NFSv4 ACL allows others access"):
                files.create_private_directory("private")
        else:
            files.create_private_directory("private")
    assert (tmp_path / "private").exists() is not refused
    assert asked == []


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.name == "nt", reason="POSIX modes")
def test_create_private_directory_reads_a_search_only_directory_s_nfs4_acl_through_proc(
    tmp_path, monkeypatch
):
    if os.geteuid() == 0:
        pytest.skip("root reads any directory")
    parent = os.stat(tmp_path).st_ino
    asked = _fake_nfs4_mount(
        monkeypatch, lambda info: None if info.st_ino == parent else (0, 0x1, _BOB),
    )
    old = os.umask(0o400)
    try:
        with FileHelper(tmp_path) as files, pytest.raises(PermissionError, match="NFSv4 ACL"):
            files.create_private_directory("private")
    finally:
        os.umask(old)
    assert len(asked) == 1
    assert not (tmp_path / "private").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX creation path")
@pytest.mark.parametrize(
    "mode, flags, mask, who, refused",
    [
        (0o700, 0, 0x40, _BOB, True),
        (0o700, 0, 0x10000, _BOB, True),
        (0o700, 0, 0x40000, _BOB, True),
        (0o700, 0, 0x80000, _BOB, True),
        (0o1777, 0, 0x40000, _BOB, True),
        (0o1777, 0, 0x67, b"EVERYONE@", False),  # what mode 1777 itself grants
        (0o700, 0, 0x26, _BOB, False),  # adding entries replaces none
        (0o700, 0x9, 0x40, _BOB, False),  # inherit-only
        (0o700, 0, 0xD0040, b"OWNER@", False),
    ],
)
@pytest.mark.parametrize("where", ["parent", "temp-ancestor"])
def test_an_nfs4_acl_that_lets_others_replace_entries_is_refused(
    tmp_path, monkeypatch, where, mode, flags, mask, who, refused
):
    directory = tmp_path / "shared"
    directory.mkdir()
    directory.chmod(mode)
    target = directory.stat().st_ino
    (directory / "tmp").mkdir(mode=0o700)
    _fake_nfs4_mount(
        monkeypatch, lambda info: (flags, mask, who) if info.st_ino == target else None,
    )

    def create():
        if where == "parent":
            with FileHelper(directory) as files:
                files.create_private_directory("private")
        else:
            monkeypatch.setattr(tempfile, "tempdir", str(directory / "tmp"))
            file_helper.private_mkdtemp(prefix="speckit-")

    if refused:
        with pytest.raises(PermissionError, match="NFSv4 ACL that lets others"):
            create()
    else:
        create()
    made = [*directory.glob("private"), *(directory / "tmp").iterdir()]
    assert bool(made) is not refused


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.name == "nt", reason="POSIX modes")
def test_create_private_directory_survives_a_umask_that_strips_read(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root reads any directory")
    old = os.umask(0o400)
    try:
        with FileHelper(tmp_path) as files:
            files.create_private_directory("private")
    finally:
        os.umask(old)
    assert stat.S_IMODE((tmp_path / "private").stat().st_mode) == 0o300
    (tmp_path / "private").chmod(0o700)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")
def test_create_private_directory_refuses_a_parent_with_inheritable_allow_entries(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    subprocess.run(
        ["chmod", "+a", "everyone allow list,search,directory_inherit", str(parent)],
        check=True, capture_output=True,
    )
    probe = parent / "probe"
    probe.mkdir()
    if "everyone" not in subprocess.run(
        ["ls", "-lde", str(probe)], check=True, capture_output=True, text=True,
    ).stdout:
        pytest.skip("filesystem did not apply the inheritable ACE")
    probe.rmdir()
    try:
        with FileHelper(parent) as files, pytest.raises(
            PermissionError, match="inheritable ACL entries allow"
        ):
            files.create_private_directory("private")
        # The refused directory is removed, not left open to others.
        assert not (parent / "private").exists()
    finally:
        subprocess.run(["chmod", "-RN", str(parent)], check=False, capture_output=True)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")
def test_create_private_directory_accepts_inherited_deny_only_entries(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    subprocess.run(
        ["chmod", "+a", "everyone deny delete,directory_inherit", str(parent)],
        check=True, capture_output=True,
    )
    try:
        with FileHelper(parent) as files:
            files.create_private_directory("private")
        assert (parent / "private").is_dir()
    finally:
        subprocess.run(["chmod", "-RN", str(parent)], check=False, capture_output=True)


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
@pytest.mark.parametrize("mode", [0o777, 0o775])
def test_create_private_directory_refuses_a_parent_others_could_swap_entries_in(
    tmp_path, monkeypatch, mode
):
    # Someone who can rename entries in the parent swaps a directory the caller
    # already owns onto the new name before it is first checked. Validation
    # cannot tell the two apart, so such a parent is refused before mkdir.
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(mode)
    decoy = shared / "decoy"
    decoy.mkdir(mode=0o700)
    real_mkdir = os.mkdir

    def mkdir_then_swap(name, mode=0o777, *, dir_fd=None):
        real_mkdir(name, mode, dir_fd=dir_fd)
        os.rename(name, "moved", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        os.rename("decoy", name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)

    monkeypatch.setattr(file_helper.os, "mkdir", mkdir_then_swap)
    who = "others" if mode & 0o002 else "its group"
    with FileHelper(tmp_path) as files, pytest.raises(
        PermissionError, match=f"its parent {re.escape(str(shared))}.*writable by {who}.*sticky bit"
    ):
        files.create_private_directory("shared/private")
    assert sorted(entry.name for entry in shared.iterdir()) == ["decoy"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_create_private_directory_accepts_a_sticky_shared_parent(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o1777)
    with FileHelper(tmp_path) as files:
        files.create_private_directory("shared/private")
    assert stat.S_IMODE((shared / "private").stat().st_mode) == 0o700


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")
def test_create_private_directory_refuses_a_parent_whose_acl_lets_others_replace_entries(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    # Not inheritable, so the new directory itself would carry no ACL.
    subprocess.run(
        ["chmod", "+a", "everyone allow add_subdirectory,delete_child", str(parent)],
        check=True, capture_output=True,
    )
    try:
        with FileHelper(tmp_path) as files, pytest.raises(PermissionError, match="ACL"):
            files.create_private_directory("parent/private")
        assert not any(parent.iterdir())
    finally:
        subprocess.run(["chmod", "-RN", str(parent)], check=False, capture_output=True)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows handles")
def test_windows_private_directory_refuses_an_existing_name(tmp_path):
    (tmp_path / "private").mkdir()
    with pytest.raises(FileExistsError):
        _file_handles._windows_create_private_directory(tmp_path / "private")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows handles")
def test_windows_private_directory_holds_the_directory_it_created(tmp_path):
    handle, identity = _file_handles._windows_create_private_directory(
        tmp_path / "private", hold=True
    )
    try:
        assert _file_handles._windows_file_id(handle) == identity
        with _file_handles._windows_handle(tmp_path / "private", directory=True, pin=False) as by_name:
            assert _file_handles._windows_file_id(by_name) == identity
    finally:
        _file_handles._windows_api().CloseHandle(handle)
    _file_handles._windows_remove_directory_if_same(tmp_path / "private", identity)
    assert not (tmp_path / "private").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file identities")
def test_windows_remove_directory_if_same_leaves_a_replacement(tmp_path):
    handle, identity = _file_handles._windows_create_private_directory(
        tmp_path / "private", hold=True
    )
    _file_handles._windows_api().CloseHandle(handle)
    (tmp_path / "private").rename(tmp_path / "moved")
    (tmp_path / "private").mkdir()
    with pytest.raises(FileHelperError, match="taken its name"):
        _file_handles._windows_remove_directory_if_same(tmp_path / "private", identity)
    assert (tmp_path / "private").is_dir()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access-control lists")
def test_windows_owner_only_check_agrees_with_the_reported_protection(tmp_path, monkeypatch):
    # Create from a descriptor without the protected flag, then ask the check
    # and Get-Acl about the same directory: refused exactly when not protected.
    sid = _file_handles._windows_current_user_sid()
    monkeypatch.setattr(
        _file_handles, "_windows_private_directory_sddl", lambda: f"O:{sid}D:(A;OICI;FA;;;{sid})",
    )
    monkeypatch.setattr(_file_handles, "_require_windows_owner_only", lambda handle, path: None)
    handle, _ = _file_handles._windows_create_private_directory(tmp_path / "private", hold=True)
    monkeypatch.undo()
    try:
        _, protected, _ = windows_acl(tmp_path / "private")
        try:
            _file_handles._require_windows_owner_only(handle, tmp_path / "private")
        except PermissionError as error:
            assert not protected, error
        else:
            assert protected
    finally:
        _file_handles._windows_api().CloseHandle(handle)
        (tmp_path / "private").rmdir()


def test_create_private_directory_refuses_a_dangling_link(tmp_path):
    try:
        (tmp_path / "link").symlink_to(tmp_path / "missing", target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlink creation unavailable: {exc}")
    with FileHelper(tmp_path, allow_symlinks=True) as files, pytest.raises(FileExistsError):
        files.create_private_directory("link")
    assert not (tmp_path / "missing").exists()


def test_create_private_directory_refuses_a_symlinked_parent_by_default(tmp_path):
    (tmp_path / "real").mkdir()
    try:
        (tmp_path / "alias").symlink_to(tmp_path / "real", target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlink creation unavailable: {exc}")
    with FileHelper(tmp_path) as files, pytest.raises(SymlinkDeniedError):
        files.create_private_directory("alias/private")
    assert not (tmp_path / "real" / "private").exists()


def test_create_private_directory_refuses_an_existing_entry(tmp_path):
    (tmp_path / "taken").mkdir()
    (tmp_path / "file").write_text("x", encoding="utf-8")
    with FileHelper(tmp_path) as files:
        for name in ("taken", "file"):
            with pytest.raises(FileExistsError):
                files.create_private_directory(name)
    assert (tmp_path / "file").read_text(encoding="utf-8") == "x"


def test_create_private_directory_needs_its_parent(tmp_path):
    with FileHelper(tmp_path) as files, pytest.raises(FileNotFoundError):
        files.create_private_directory("missing/private")


def test_create_private_directory_refuses_to_escape_the_root(tmp_path):
    (tmp_path / "root").mkdir()
    with FileHelper(tmp_path / "root") as files, pytest.raises(PathEscapeError):
        files.create_private_directory("../outside")
    assert not (tmp_path / "outside").exists()


@pytest.mark.skipif(os.name != "nt", reason="NTFS named streams")
def test_create_private_directory_refuses_a_named_stream(tmp_path):
    (tmp_path / "base").mkdir()
    with FileHelper(tmp_path) as files, pytest.raises(UnsupportedPathError):
        files.create_private_directory("base:stream")


def test_private_mkdtemp_creates_a_new_directory_in_the_temp_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    first = private_mkdtemp(prefix="speckit-test-")
    second = private_mkdtemp(prefix="speckit-test-")
    assert first != second
    for created in (first, second):
        assert created.parent == tmp_path
        assert created.name.startswith("speckit-test-")
        assert created.is_dir() and not any(created.iterdir())
        if os.name != "nt":
            assert stat.S_IMODE(created.stat().st_mode) == 0o700


def test_private_mkdtemp_skips_a_taken_name(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    names = iter(["taken", "free"])
    monkeypatch.setattr(file_helper.secrets, "token_hex", lambda _size: next(names))
    (tmp_path / "speckit-test-taken").mkdir()
    assert private_mkdtemp(prefix="speckit-test-") == tmp_path / "speckit-test-free"


def test_private_mkdtemp_raises_a_refusal_without_retrying(tmp_path, monkeypatch):
    # A refusal of the volume or the new directory is not a name collision.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    attempts = []

    def create(self, path, *, hold=False):
        attempts.append(path)
        error = PermissionError(13, "volume does not keep access-control lists")
        error.winerror = 5
        raise error

    monkeypatch.setattr(FileHelper, "_create_private_directory", create)
    with pytest.raises(PermissionError, match="access-control lists"):
        private_mkdtemp(prefix="speckit-test-")
    assert len(attempts) == 1



@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
@pytest.mark.parametrize("mode", [0o777, 0o770])
def test_private_mkdtemp_refuses_a_parent_others_can_write_without_the_sticky_bit(
    tmp_path, monkeypatch, mode
):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(mode)
    monkeypatch.setattr(tempfile, "tempdir", str(shared))
    with pytest.raises(PermissionError, match="sticky bit"):
        private_mkdtemp(prefix="speckit-test-")
    assert not any(shared.iterdir())


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_private_mkdtemp_accepts_a_sticky_shared_parent(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o1777)
    monkeypatch.setattr(tempfile, "tempdir", str(shared))
    created = private_mkdtemp(prefix="speckit-test-")
    assert created.parent == shared


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX ownership")
def test_private_mkdtemp_refuses_a_parent_another_user_owns(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    real_fstat = os.fstat
    temp = os.stat(tmp_path)
    other = os.geteuid() + 1 or 1

    def fstat_as_other(fd):
        info = real_fstat(fd)
        if os.path.samestat(info, temp):
            values = list(info)
            values[stat.ST_UID] = other
            return os.stat_result(values)
        return info

    monkeypatch.setattr(file_helper.os, "fstat", fstat_as_other)
    with pytest.raises(PermissionError, match=f"uid {other}"):
        private_mkdtemp(prefix="speckit-test-")
    assert not any(tmp_path.iterdir())


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX ownership")
def test_private_mkdtemp_refuses_an_ancestor_another_user_owns(tmp_path, monkeypatch):
    temp = tmp_path / "T"
    temp.mkdir(mode=0o700)
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    real_fstat = os.fstat
    ancestor = os.stat(tmp_path)
    other = os.geteuid() + 1 or 1

    def fstat_as_other(fd):
        info = real_fstat(fd)
        if os.path.samestat(info, ancestor):
            values = list(info)
            values[stat.ST_UID] = other
            return os.stat_result(values)
        return info

    monkeypatch.setattr(file_helper.os, "fstat", fstat_as_other)
    with pytest.raises(PermissionError, match=f"{re.escape(str(tmp_path.resolve()))} is owned by uid {other}"):
        private_mkdtemp(prefix="speckit-test-")
    assert not any(temp.iterdir())


@pytest.mark.parametrize("prefix", ["a/b", "a\\b", "c:", "nul\0"])
def test_private_mkdtemp_refuses_a_prefix_that_is_not_a_name(prefix):
    with pytest.raises(PathEscapeError):
        private_mkdtemp(prefix=prefix)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access-control lists")
def test_private_mkdtemp_is_owner_only_on_windows_under_a_shared_temp_dir(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir()
    grant_everyone_inheritable_read(shared)
    monkeypatch.setattr(tempfile, "tempdir", str(shared))
    created = private_mkdtemp(prefix="speckit-test-")
    sid = _file_handles._windows_current_user_sid()

    owner, protected, rules = windows_acl(created)
    assert owner == sid
    assert protected
    assert rules == [f"{sid} Allow FullControl"]

    # Entries created inside by ordinary calls inherit only the owner's entry.
    (created / "nested").mkdir()
    (created / "nested" / "file").write_bytes(b"content")
    for entry in (created / "nested", created / "nested" / "file"):
        _, _, rules = windows_acl(entry)
        assert rules == [f"{sid} Allow FullControl"], entry


@pytest.mark.skipif(sys.platform != "win32", reason="Windows volume flags")
def test_windows_private_directory_refuses_a_volume_without_persistent_acls(tmp_path, monkeypatch):
    # FAT and exFAT accept the security descriptor but do not keep it.
    kernel, advapi, attributes = _file_handles._windows_security_api()

    class NoPersistentAcls:
        def __getattr__(self, name):
            return getattr(kernel, name)

        @staticmethod
        def GetVolumeInformationByHandleW(*args):
            return True  # flags stay 0

    monkeypatch.setattr(
        _file_handles, "_windows_security_api", lambda: (NoPersistentAcls(), advapi, attributes),
    )
    with pytest.raises(PermissionError, match="does not keep access-control lists"):
        _file_handles._windows_create_private_directory(tmp_path / "private")
    assert not (tmp_path / "private").exists()


def test_pinned_private_mkdtemp_removes_its_empty_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    pin = pinned_private_mkdtemp(prefix="speckit-test-")
    assert pin.path.parent == tmp_path and pin.path.is_dir()
    if os.name != "nt":
        assert stat.S_IMODE(pin.path.stat().st_mode) == 0o700
    pin.remove()
    assert not pin.path.exists()
    pin.release()  # releasing again is harmless


def test_pinned_private_mkdtemp_release_keeps_the_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    pin = pinned_private_mkdtemp(prefix="speckit-test-")
    pin.release()
    assert pin.path.is_dir()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing modes")
def test_pinned_private_mkdtemp_cannot_be_renamed_or_removed_while_held(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    pin = pinned_private_mkdtemp(prefix="speckit-test-")
    try:
        # Entries inside are created and removed as usual.
        (pin.path / "nested").mkdir()
        (pin.path / "nested" / "file").write_bytes(b"content")
        with pytest.raises(PermissionError):
            pin.path.rename(tmp_path / "moved")
        with pytest.raises(OSError):
            pin.path.rmdir()
        # FileHelper's own pins withhold delete sharing; the pin must not stop them.
        with FileHelper(pin.path) as files:
            files.create_bytes("nested/helper", b"made")
            assert files.read_bytes("nested/helper") == b"made"
            files.delete("nested/helper")
        (pin.path / "nested" / "file").unlink()
        (pin.path / "nested").rmdir()
        assert pin.path.is_dir()
    finally:
        pin.remove()
    assert not pin.path.exists()
    assert not (tmp_path / "moved").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access-control lists")
@pytest.mark.parametrize(
    "sddl",
    [
        "O:{sid}D:P(A;OICI;FA;;;{sid})(A;OICI;FR;;;WD)",  # also allows Everyone
        "O:{sid}D:P(A;;FA;;;{sid})",  # nothing inside inherits it
        "O:{sid}D:P(A;CI;FA;;;{sid})",  # files inside do not inherit it
        "O:{sid}D:P(A;OICINP;FA;;;{sid})",  # only the first level inherits it
    ],
    ids=["allows-everyone", "not-inherited", "directories-only", "no-propagate"],
)
def test_windows_private_directory_refuses_and_removes_one_open_to_others(
    tmp_path, monkeypatch, sddl
):
    sid = _file_handles._windows_current_user_sid()
    monkeypatch.setattr(
        _file_handles, "_windows_private_directory_sddl", lambda: sddl.format(sid=sid),
    )
    with FileHelper(tmp_path) as files, pytest.raises(PermissionError, match="Refusing"):
        files.create_private_directory("private")
    assert not (tmp_path / "private").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access-control lists")
def test_windows_private_directory_accepts_a_deny_entry(tmp_path, monkeypatch):
    sid = _file_handles._windows_current_user_sid()
    monkeypatch.setattr(
        _file_handles, "_windows_private_directory_sddl",
        lambda: f"O:{sid}D:P(D;;WO;;;WD)(A;OICI;FA;;;{sid})",
    )
    with FileHelper(tmp_path) as files:
        files.create_private_directory("private")
    assert (tmp_path / "private").is_dir()


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_private_mkdtemp_returns_the_resolved_temp_dir(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(tempfile, "tempdir", str(alias))
    created = private_mkdtemp(prefix="speckit-test-")
    assert created.parent == real.resolve()


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_private_mkdtemp_refuses_a_temp_dir_under_a_replaceable_ancestor(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    inner = shared / "inner"
    inner.mkdir(mode=0o700)
    monkeypatch.setattr(tempfile, "tempdir", str(inner))
    with pytest.raises(PermissionError, match="sticky bit"):
        private_mkdtemp(prefix="speckit-test-")
    assert not any(inner.iterdir())


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")
def test_private_mkdtemp_refuses_a_temp_dir_whose_acl_allows_others(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o700)
    subprocess.run(
        ["chmod", "+a", "everyone allow add_file,add_subdirectory,delete_child", str(shared)],
        check=True,
    )
    monkeypatch.setattr(tempfile, "tempdir", str(shared))
    with pytest.raises(PermissionError, match="ACL"):
        private_mkdtemp(prefix="speckit-test-")
    assert not any(shared.iterdir())


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")
def test_private_mkdtemp_refuses_a_temp_dir_with_any_allow_entry(tmp_path, monkeypatch):
    # No replacement right, but anything created in it is checked against it.
    temp = tmp_path / "T"
    temp.mkdir(mode=0o700)
    subprocess.run(["chmod", "+a", "everyone allow list,search", str(temp)], check=True)
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    try:
        with pytest.raises(PermissionError, match="its ACL has allow entries"):
            private_mkdtemp(prefix="speckit-test-")
        assert not any(temp.iterdir())
    finally:
        subprocess.run(["chmod", "-RN", str(temp)], check=False, capture_output=True)


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_private_mkdtemp_reads_an_unopenable_ancestor_by_path_without_search_only_opens(
    tmp_path, monkeypatch
):
    if os.geteuid() == 0:
        pytest.skip("root opens any directory")
    ancestor = tmp_path / "home"
    ancestor.mkdir(mode=0o700)
    temp = ancestor / "T"
    temp.mkdir(mode=0o700)
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    monkeypatch.setattr(file_helper.sys, "platform", "openbsd")
    monkeypatch.setattr(file_helper, "_has_search_only_open", lambda: False)
    real_open = os.open
    unopenable = os.stat(ancestor)
    refused = []

    def refuse_ancestor(path, flags, *args, **kwargs):
        try:
            target = os.stat(path, dir_fd=kwargs.get("dir_fd"))
        except OSError:
            target = None
        if target is not None and os.path.samestat(target, unopenable):
            refused.append(path)
            raise PermissionError(errno.EACCES, "read permission denied", str(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(file_helper.os, "open", refuse_ancestor)
    assert private_mkdtemp(prefix="speckit-test-").parent == temp.resolve()
    assert refused, "the walk never tried to open the unopenable ancestor"
    ancestor.chmod(0o777)
    with pytest.raises(PermissionError, match="writable by others"):
        private_mkdtemp(prefix="speckit-test-")


def _ancestor_with_ace(tmp_path, ace, *, ancestor_mode=0o700):
    """A temp dir whose parent alone carries ``ace``, not inheritable, so the temp dir has none."""
    ancestor = tmp_path / "ancestor"
    ancestor.mkdir(mode=0o700)
    subprocess.run(["chmod", "+a", ace, str(ancestor)], check=True, capture_output=True)
    temp = ancestor / "T"
    temp.mkdir(mode=0o700)
    assert "everyone" not in subprocess.run(
        ["ls", "-lde", str(temp)], check=True, capture_output=True, text=True,
    ).stdout
    ancestor.chmod(ancestor_mode)
    return ancestor, temp


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")
@pytest.mark.parametrize("rights", [
    "add_subdirectory,delete_child", "delete_child", "delete", "writesecurity", "chown",
])
def test_private_mkdtemp_refuses_an_ancestor_whose_acl_lets_others_replace_entries(
    tmp_path, monkeypatch, rights
):
    ancestor, temp = _ancestor_with_ace(tmp_path, f"everyone allow {rights}")
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    try:
        with pytest.raises(PermissionError, match=f"{re.escape(str(ancestor.resolve()))}.*ACL"):
            private_mkdtemp(prefix="speckit-test-")
        assert not any(temp.iterdir())
    finally:
        subprocess.run(["chmod", "-RN", str(ancestor)], check=False, capture_output=True)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")
@pytest.mark.parametrize("ace", [
    # The entry macOS puts on every home directory and ~/Library.
    "everyone deny delete",
    "everyone allow list,search,readattr,readextattr,readsecurity",
    # Adding entries cannot replace one already there.
    "everyone allow add_file,add_subdirectory",
    # Grants nothing on the ancestor itself, and the temp dir does not inherit it.
    "everyone allow delete_child,file_inherit,only_inherit",
])
def test_private_mkdtemp_accepts_an_ancestor_whose_acl_grants_no_replacement(
    tmp_path, monkeypatch, ace
):
    # Search-only (0300), so the ancestor's ACL must be read without listing it.
    ancestor, temp = _ancestor_with_ace(tmp_path, ace, ancestor_mode=0o300)
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    try:
        created = private_mkdtemp(prefix="speckit-test-")
        assert created.parent == temp.resolve()
    finally:
        ancestor.chmod(0o700)
        subprocess.run(["chmod", "-RN", str(ancestor)], check=False, capture_output=True)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")
def test_private_mkdtemp_accepts_the_real_temp_dir():
    created = private_mkdtemp(prefix="speckit-test-")
    try:
        assert str(created.parent) == os.path.realpath(tempfile.gettempdir())
    finally:
        created.rmdir()


def test_private_mkdtemp_returns_the_canonical_path_of_what_it_created(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(real, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        subprocess.run(["cmd", "/c", "mklink", "/J", str(alias), str(real)], check=True,
                       capture_output=True)
    monkeypatch.setattr(tempfile, "tempdir", str(alias))
    pin = pinned_private_mkdtemp(prefix="speckit-test-")
    try:
        assert pin.path.parent == real.resolve()
        assert pin.path.is_dir()
    finally:
        pin.remove()


def test_pinned_private_mkdtemp_remove_tree_removes_read_only_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    pin = pinned_private_mkdtemp(prefix="speckit-test-")
    (pin.path / "nested").mkdir()
    (pin.path / "nested" / "file").write_bytes(b"content")
    (pin.path / "nested" / "file").chmod(0o444)
    pin.remove_tree()
    assert not pin.path.exists()
    assert not any(tmp_path.iterdir())


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX directory names")
def test_pinned_remove_tree_leaves_a_directory_created_at_the_vacated_name(tmp_path, monkeypatch):
    # On Linux the replacement made right after the first walk would usually
    # get the freed inode, and so the created directory's device and inode,
    # unless the pin keeps that inode allocated.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    pin = pinned_private_mkdtemp(prefix="speckit-test-")
    real_rmtree = file_helper.shutil.rmtree

    def rmtree_then_race(path, *args, **kwargs):
        real_rmtree(path, *args, **kwargs)
        pin.path.mkdir()
        (pin.path / "unrelated").write_bytes(b"keep")

    monkeypatch.setattr(file_helper.shutil, "rmtree", rmtree_then_race)
    pin.remove_tree()
    assert (pin.path / "unrelated").read_bytes() == b"keep"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows pins hold the name")
def test_pinned_remove_tree_leaves_a_directory_swapped_in_before_the_first_walk(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    pin = pinned_private_mkdtemp(prefix="speckit-test-")
    pin.path.rename(tmp_path / "moved")
    pin.path.mkdir()
    (pin.path / "unrelated").write_bytes(b"keep")
    pin.remove_tree()
    assert (pin.path / "unrelated").read_bytes() == b"keep"
    assert (tmp_path / "moved").is_dir()


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory descriptors")
@pytest.mark.parametrize("call", ["open", "fstat"])
@pytest.mark.parametrize("failing", [1, 2])
def test_pinned_private_mkdtemp_leaves_nothing_when_pinning_fails(
    tmp_path, monkeypatch, call, failing
):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    real = getattr(os, call)
    seen = []

    def created():
        return [entry for entry in tmp_path.iterdir() if entry.name.startswith("speckit-test-")]

    def is_new_directory(target):
        if call == "open":
            return os.path.basename(os.fspath(target)).startswith("speckit-test-")
        info = real(target)
        return any(os.path.samestat(info, os.lstat(entry)) for entry in created())

    def fail_once(target, *args, **kwargs):
        if is_new_directory(target):
            seen.append(target)
            if len(seen) == failing:
                raise OSError(errno.EMFILE, "Too many open files")
        return real(target, *args, **kwargs)

    monkeypatch.setattr(file_helper.os, call, fail_once)
    try:
        pin = pinned_private_mkdtemp(prefix="speckit-test-")
    except OSError as error:
        assert error.errno == errno.EMFILE
        assert created() == []
    else:
        # The checked descriptor is the pin: the directory is not reopened by name.
        monkeypatch.setattr(file_helper.os, call, real)
        pin.remove()
        assert created() == []


def test_pinned_directory_release_closes_its_descriptor(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    pin = pinned_private_mkdtemp(prefix="speckit-test-")
    pin.release()
    assert pin._fd is None and pin._handle is None
    pin.release()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX temp ancestors")
def test_private_mkdtemp_checks_temp_ancestors_from_the_root_down(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    checked = []
    real_check = file_helper._require_unreplaceable_entries

    def record(fd, subject, info=None):
        checked.append(subject.rsplit(": ", 1)[1])
        return real_check(fd, subject, info)

    monkeypatch.setattr(file_helper, "_require_unreplaceable_entries", record)
    file_helper.private_mkdtemp(prefix="speckit-test-")
    resolved = tmp_path.resolve()
    assert checked[: len(resolved.parents) + 1] == [
        str(p) for p in (*reversed(resolved.parents), resolved)
    ]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows pins")
def test_pinned_remove_tree_after_release_leaves_a_replacement(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    pin = pinned_private_mkdtemp(prefix="speckit-test-")
    path = pin.path
    pin.release()
    path.rename(tmp_path / "moved")
    path.mkdir()
    (path / "unrelated").write_bytes(b"keep")
    with pytest.raises(FileHelperError, match="no longer pinned"):
        pin.remove_tree()
    assert (path / "unrelated").read_bytes() == b"keep"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows pins")
def test_windows_private_directory_refuses_a_replacement_before_pinning(tmp_path, monkeypatch):
    path = tmp_path / "private"
    real_pin = _file_handles._windows_pin_directory

    def swap_then_pin(parent, target, identity):
        path.rename(tmp_path / "moved")
        path.mkdir()
        (path / "unrelated").write_bytes(b"keep")
        return real_pin(parent, target, identity)

    monkeypatch.setattr(_file_handles, "_windows_pin_directory", swap_then_pin)
    with pytest.raises(FileHelperError, match="replaced") as raised:
        _file_handles._windows_create_private_directory(path, hold=True)
    assert any("Left" in note for note in raised.value.__notes__)
    assert (path / "unrelated").read_bytes() == b"keep"
    # No pin survives the refusal: the replacement can still be renamed.
    path.rename(tmp_path / "renamed")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows pins")
def test_windows_private_directory_removes_its_directory_when_pinning_fails(tmp_path, monkeypatch):
    def refuse(parent, target, identity):
        raise PermissionError(13, "pin refused")

    monkeypatch.setattr(_file_handles, "_windows_pin_directory", refuse)
    with pytest.raises(PermissionError, match="pin refused"):
        _file_handles._windows_create_private_directory(tmp_path / "private", hold=True)
    assert not (tmp_path / "private").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows pins")
def test_windows_private_directory_removes_its_directory_when_identity_fails(tmp_path, monkeypatch):
    def refuse(handle, kind=None):
        raise PermissionError(13, "identity refused")

    monkeypatch.setattr(_file_handles, "_windows_file_id", refuse)
    with pytest.raises(PermissionError, match="identity refused"):
        _file_handles._windows_create_private_directory(tmp_path / "private", hold=True)
    monkeypatch.undo()
    assert not (tmp_path / "private").exists()


@pytest.mark.parametrize("pinned", [True, False])
def test_windows_private_directory_keeps_the_created_object_open_until_pinned(
    tmp_path, monkeypatch, pinned
):
    # Closing the creating handle before the pin opens would free the file ID
    # for reuse by a replacement, so a handle reopened from the creating one
    # must stay open across the handoff, and be closed only after the pin.
    events = []
    identity = object()
    path = tmp_path / "private"

    @contextmanager
    def parent_handle(target, *, directory, pin=True, **kwargs):
        assert target == tmp_path and directory and not pin
        yield "parent"

    def reopen(handle, *, access, sharing):
        assert handle == "created"
        assert not access & _file_handles._DELETE
        assert sharing & 0x4  # FILE_SHARE_DELETE: neither the pin nor cleanup is blocked.
        events.append("open keeper")
        return "keeper"

    def pin(parent, target, expected):
        assert (parent, target, expected) == ("parent", path, identity)
        events.append("pin")
        if not pinned:
            raise PermissionError(13, "pin refused")
        return "pin"

    kernel = SimpleNamespace(
        CloseHandle=lambda handle: events.append(f"close {handle}"),
        LocalFree=lambda descriptor: None,
    )
    advapi = SimpleNamespace(
        ConvertStringSecurityDescriptorToSecurityDescriptorW=lambda *args: True,
    )
    monkeypatch.setattr(_file_handles, "_windows_security_api", lambda: (kernel, advapi, None))
    monkeypatch.setattr(_file_handles, "_windows_private_directory_sddl", lambda: "D:P")
    monkeypatch.setattr(_file_handles, "_windows_handle", parent_handle)
    monkeypatch.setattr(_file_handles, "_create_windows_directory", lambda *args: "created")
    monkeypatch.setattr(_file_handles, "_require_persistent_acls", lambda *args: None)
    monkeypatch.setattr(_file_handles, "_require_windows_owner_only", lambda *args: None)
    monkeypatch.setattr(_file_handles, "_windows_file_id", lambda handle, kind=None: identity)
    monkeypatch.setattr(_file_handles, "_windows_reopen", reopen)
    monkeypatch.setattr(_file_handles, "_windows_pin_directory", pin)
    monkeypatch.setattr(
        _file_handles, "_windows_remove_directory_if_same",
        lambda target, expected: events.append("remove"),
    )

    if pinned:
        assert _file_handles._windows_create_private_directory(path, hold=True) == ("pin", identity)
        assert events == ["open keeper", "close created", "pin", "close keeper"]
    else:
        with pytest.raises(PermissionError, match="pin refused"):
            _file_handles._windows_create_private_directory(path, hold=True)
        assert events == ["open keeper", "close created", "pin", "remove", "close keeper"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows handles")
def test_windows_private_directory_pins_while_a_handle_on_the_created_object_is_open(
    tmp_path, monkeypatch
):
    path = tmp_path / "private"
    real_reopen = _file_handles._windows_reopen
    real_pin = _file_handles._windows_pin_directory
    keepers = []

    def record_reopen(handle, *, access, sharing):
        keepers.append(real_reopen(handle, access=access, sharing=sharing))
        return keepers[-1]

    def pin_with_keeper(parent, target, identity):
        # The keeper is open on the created directory itself while the pin opens.
        assert _file_handles._windows_file_id(keepers[-1], kind=identity.kind) == identity
        return real_pin(parent, target, identity)

    monkeypatch.setattr(_file_handles, "_windows_reopen", record_reopen)
    monkeypatch.setattr(_file_handles, "_windows_pin_directory", pin_with_keeper)
    handle, identity = _file_handles._windows_create_private_directory(path, hold=True)
    try:
        assert len(keepers) == 1
        assert _file_handles._windows_file_id(handle) == identity
    finally:
        _file_handles._windows_api().CloseHandle(handle)
    _file_handles._windows_remove_directory_if_same(path, identity)
    assert not path.exists()


@pytest.mark.parametrize("removed", [True, False])
def test_windows_pinned_remove_keeps_the_directory_open_until_the_check(
    tmp_path, monkeypatch, removed
):
    # Closing the pin before the identity-checked reopen would free the file ID
    # for reuse by a replacement, so a handle reopened from the pin must stay
    # open across the handoff, and be closed only after the removal.
    events = []
    identity = object()
    path = tmp_path / "private"

    def reopen(handle, *, access, sharing):
        assert handle == "pin"
        assert access == 0x80  # FILE_READ_ATTRIBUTES only, no DELETE.
        assert sharing & 0x4  # FILE_SHARE_DELETE: the removal is not blocked.
        events.append("open keeper")
        return "keeper"

    def remove_if_same(target, expected):
        assert (target, expected) == (path, identity)
        events.append("remove")
        if not removed:
            raise FileHelperError(f"Left {target}: another directory has taken its name")

    monkeypatch.setattr(file_helper, "_windows_reopen", reopen)
    monkeypatch.setattr(file_helper, "_close_windows_handle", lambda handle: events.append(f"close {handle}"))
    monkeypatch.setattr(file_helper, "_windows_remove_directory_if_same", remove_if_same)
    pin = file_helper.PinnedDirectory(path, _handle="pin", _identity=identity)
    if removed:
        pin.remove()
    else:
        with pytest.raises(FileHelperError, match="taken its name"):
            pin.remove()
    assert events == ["open keeper", "close pin", "remove", "close keeper"]
    assert pin._handle is None


def test_windows_pinned_remove_refuses_once_released(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("a released pin must not reopen or remove anything")

    monkeypatch.setattr(file_helper, "_windows_reopen", unexpected)
    monkeypatch.setattr(file_helper, "_windows_remove_directory_if_same", unexpected)
    pin = file_helper.PinnedDirectory(tmp_path / "private", _handle=None, _identity=object())
    with pytest.raises(FileHelperError, match="no longer pinned"):
        pin.remove()


def test_windows_creation_directory_pins_parents_without_listing_access(tmp_path, monkeypatch):
    (tmp_path / "a" / "b").mkdir(parents=True)
    opened = []

    @contextmanager
    def handle(path, *, directory, pin=True, parent=None, traverse=False):
        # A parent that allows creation and traversal but denies listing.
        if not traverse:
            raise PermissionError(13, "listing denied", str(path))
        opened.append(path)
        yield 1

    with FileHelper(tmp_path) as files:
        root = files._canonical_root
        monkeypatch.setattr(file_helper, "os", SimpleNamespace(**{**vars(os), "name": "nt"}))
        monkeypatch.setattr(file_helper, "_windows_handle", handle)
        with files._creation_directory(root / "a" / "b") as directory:
            assert directory == root / "a" / "b"
    assert opened == [root, root / "a", root / "a" / "b"]
