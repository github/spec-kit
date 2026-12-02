"""Owner-only directory creation: FileHelper.create_private_directory and private_mkdtemp."""

import os
import stat
import sys
import tempfile

import pytest

from specify_cli import _file_handles
from specify_cli import file_helper
from specify_cli.file_helper import (
    FileHelper, FileHelperError, PathEscapeError, SymlinkDeniedError, UnsupportedPathError,
    private_mkdtemp,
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


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX ownership")
def test_create_private_directory_removes_a_directory_owned_by_someone_else(tmp_path, monkeypatch):
    # A filesystem that maps ownership, simulated by a different caller uid.
    monkeypatch.setattr(file_helper.os, "geteuid", lambda: os.getuid() + 1)
    with FileHelper(tmp_path) as files, pytest.raises(PermissionError, match="owned by uid"):
        files.create_private_directory("private")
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


def _windows_access_denied():
    error = PermissionError(13, "Access is denied")
    error.winerror = 5
    return error


def test_private_mkdtemp_retries_a_name_windows_reports_as_access_denied(tmp_path, monkeypatch):
    # A directory pending deletion holds its name and answers access denied.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    real_create = FileHelper.create_private_directory
    attempts = []

    def create(self, path):
        attempts.append(path)
        if len(attempts) == 1:
            raise _windows_access_denied()
        return real_create(self, path)

    monkeypatch.setattr(FileHelper, "create_private_directory", create)
    created = private_mkdtemp(prefix="speckit-test-")
    assert len(attempts) == 2 and created == tmp_path / attempts[1]


def test_private_mkdtemp_raises_a_refusal_without_retrying(tmp_path, monkeypatch):
    # A refusal of the volume or the new directory is not a name collision.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    attempts = []

    def create(self, path):
        attempts.append(path)
        raise PermissionError(13, "volume does not keep access-control lists")

    monkeypatch.setattr(FileHelper, "create_private_directory", create)
    with pytest.raises(PermissionError, match="access-control lists"):
        private_mkdtemp(prefix="speckit-test-")
    assert len(attempts) == 1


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
