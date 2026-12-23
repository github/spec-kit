"""Public read descriptor, times and mode on FileHelper."""

import errno
import os
import stat
import sys
from contextlib import contextmanager

import pytest

from specify_cli.file_helper import FileHelper, SymlinkDeniedError, UnsupportedPathError, futime


REL = "parent/file"


def _seed(tmp_path, content=b"0123456789"):
    path = tmp_path / REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _link_or_skip(link, target):
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlink creation unavailable: {exc}")


def test_open_read_yields_a_blocking_descriptor_on_the_file(tmp_path):
    path = _seed(tmp_path)
    with FileHelper(tmp_path) as files, files.open_read(REL) as fd:
        assert os.path.samestat(os.fstat(fd), path.stat())
        if os.name != "nt":
            assert os.get_blocking(fd)
        assert os.read(fd, 100) == b"0123456789"
    with pytest.raises(OSError):
        os.fstat(fd)


def test_open_read_refuses_a_directory_and_a_missing_file(tmp_path):
    (tmp_path / "parent").mkdir()
    with FileHelper(tmp_path) as files:
        with pytest.raises(UnsupportedPathError):
            with files.open_read("parent"):
                pass
        with pytest.raises(FileNotFoundError):
            with files.open_read(REL):
                pass


def test_open_read_refuses_a_leaf_link(tmp_path):
    _seed(tmp_path)
    _link_or_skip(tmp_path / "parent" / "link", tmp_path / REL)
    with FileHelper(tmp_path) as files, pytest.raises(SymlinkDeniedError):
        with files.open_read("parent/link"):
            pass


@pytest.mark.skipif(os.name == "nt", reason="POSIX anchors through parent descriptors")
def test_open_read_is_not_redirected_by_a_leaf_swapped_for_a_link(tmp_path, monkeypatch):
    _seed(tmp_path, b"inside")
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    original = FileHelper._posix_directory

    @contextmanager
    def swap_first(self, directory, **kwargs):
        (tmp_path / REL).unlink()
        (tmp_path / REL).symlink_to(outside)
        with original(self, directory, **kwargs) as anchored:
            yield anchored

    monkeypatch.setattr(FileHelper, "_posix_directory", swap_first)
    with FileHelper(tmp_path) as files, pytest.raises(OSError):
        with files.open_read(REL):
            pass


def test_utime_sets_both_times(tmp_path):
    path = _seed(tmp_path)
    with FileHelper(tmp_path) as files:
        files.utime(REL, ns=(1_000_000_000, 2_000_000_000))
    info = path.stat()
    assert (info.st_atime_ns, info.st_mtime_ns) == (1_000_000_000, 2_000_000_000)


def test_utime_and_chmod_refuse_a_leaf_link(tmp_path):
    target = _seed(tmp_path)
    _link_or_skip(tmp_path / "parent" / "link", target)
    before = target.stat()
    with FileHelper(tmp_path) as files:
        with pytest.raises(SymlinkDeniedError):
            files.utime("parent/link", ns=(1_000_000_000, 1_000_000_000))
        with pytest.raises(SymlinkDeniedError):
            files.chmod("parent/link", 0o600)
    assert target.stat().st_mtime_ns == before.st_mtime_ns
    assert target.stat().st_mode == before.st_mode


@pytest.mark.skipif(os.name == "nt", reason="POSIX anchors through parent descriptors")
@pytest.mark.parametrize("operation", ["utime", "chmod"])
def test_metadata_is_not_redirected_by_a_leaf_swapped_for_a_link(tmp_path, monkeypatch, operation):
    _seed(tmp_path)
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    outside.chmod(0o644)
    before = outside.stat()
    original = FileHelper._posix_directory

    @contextmanager
    def swap_first(self, directory, **kwargs):
        (tmp_path / REL).unlink()
        (tmp_path / REL).symlink_to(outside)
        with original(self, directory, **kwargs) as anchored:
            yield anchored

    monkeypatch.setattr(FileHelper, "_posix_directory", swap_first)
    with FileHelper(tmp_path) as files:
        try:
            if operation == "utime":
                files.utime(REL, ns=(1_000_000_000, 1_000_000_000))
            else:
                files.chmod(REL, 0o600)
        except (OSError, SymlinkDeniedError):
            pass
    after = outside.stat()
    assert after.st_mtime_ns == before.st_mtime_ns
    assert stat.S_IMODE(after.st_mode) == 0o644


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_chmod_sets_the_mode(tmp_path):
    path = _seed(tmp_path)
    path.chmod(0o644)
    with FileHelper(tmp_path) as files:
        files.chmod(REL, 0o600)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux has no no-follow fchmodat")
@pytest.mark.parametrize("mode", [0o600, 0o000])
def test_chmod_on_linux_needs_no_access_to_the_file(tmp_path, mode):
    path = _seed(tmp_path)
    path.chmod(0o000)
    with FileHelper(tmp_path) as files:
        files.chmod(REL, mode)
    assert stat.S_IMODE(path.stat().st_mode) == mode


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux has no no-follow fchmodat")
@pytest.mark.parametrize("moment", ["before-open", "after-check"])
def test_chmod_is_not_redirected_by_a_leaf_swapped_after_the_walk(tmp_path, monkeypatch, moment):
    """The file changed is the one opened and checked, whatever its name points to by then."""
    path = _seed(tmp_path)
    path.chmod(0o644)
    moved = tmp_path / "moved"
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    outside.chmod(0o644)
    real_open, real_chmod = os.open, os.chmod
    swapped = []

    def swap():
        if not swapped:
            swapped.append(True)
            path.rename(moved)
            path.symlink_to(outside)

    def opening(name, *args, **kwargs):
        if name == "file" and moment == "before-open":
            swap()
        return real_open(name, *args, **kwargs)

    def changing(*args, **kwargs):
        # After every check, right before the mode is changed.
        swap()
        return real_chmod(*args, **kwargs)

    monkeypatch.setattr(os, "open", opening)
    monkeypatch.setattr(os, "chmod", changing)
    monkeypatch.setattr(
        os, "supports_dir_fd", os.supports_dir_fd | {opening, changing},
    )
    with FileHelper(tmp_path) as files:
        if moment == "before-open":
            with pytest.raises(SymlinkDeniedError):
                files.chmod(REL, 0o600)
        else:
            files.chmod(REL, 0o600)
    assert swapped
    assert stat.S_IMODE(outside.stat().st_mode) == 0o644
    assert stat.S_IMODE(moved.stat().st_mode) == (0o644 if moment == "before-open" else 0o600)


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_chmod_refuses_a_leaf_where_no_safe_backend_exists(tmp_path, monkeypatch):
    path = _seed(tmp_path)
    path.chmod(0o644)
    monkeypatch.setattr(os, "supports_follow_symlinks", os.supports_follow_symlinks - {os.chmod})
    monkeypatch.delattr(os, "O_PATH", raising=False)
    with FileHelper(tmp_path) as files, pytest.raises(OSError) as raised:
        files.chmod(REL, 0o600)
    assert raised.value.errno == errno.ENOTSUP
    assert stat.S_IMODE(path.stat().st_mode) == 0o644


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux changes it through /proc")
def test_chmod_refuses_a_leaf_when_proc_is_unavailable(tmp_path, monkeypatch):
    path = _seed(tmp_path)
    path.chmod(0o644)
    real_chmod = os.chmod

    def without_proc(name, *args, **kwargs):
        if str(name).startswith("/proc/"):
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", name)
        return real_chmod(name, *args, **kwargs)

    monkeypatch.setattr(os, "chmod", without_proc)
    monkeypatch.setattr(os, "supports_dir_fd", os.supports_dir_fd | {without_proc})
    with FileHelper(tmp_path) as files, pytest.raises(OSError) as raised:
        files.chmod(REL, 0o600)
    assert raised.value.errno == errno.ENOTSUP
    assert stat.S_IMODE(path.stat().st_mode) == 0o644


@pytest.mark.skipif(os.name != "nt", reason="Windows read-only attribute")
def test_windows_chmod_toggles_read_only(tmp_path):
    path = _seed(tmp_path)
    with FileHelper(tmp_path) as files:
        files.chmod(REL, stat.S_IREAD)
        assert not path.stat().st_mode & stat.S_IWRITE
        files.chmod(REL, stat.S_IREAD | stat.S_IWRITE)
    assert path.stat().st_mode & stat.S_IWRITE


def test_utime_and_chmod_accept_the_root(tmp_path):
    with FileHelper(tmp_path) as files:
        files.utime(".", ns=(1_000_000_000, 2_000_000_000))
        if os.name != "nt":
            files.chmod(".", 0o750)
    assert tmp_path.stat().st_mtime_ns == 2_000_000_000
    if os.name != "nt":
        assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o750


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
@pytest.mark.parametrize("locked", [0o300, 0o200, 0o000])
def test_chmod_restores_a_root_it_cannot_read(tmp_path, locked):
    root = tmp_path / "root"
    root.mkdir()
    try:
        with FileHelper(root) as files:
            files.chmod(".", locked)
            assert stat.S_IMODE(root.stat().st_mode) == locked
            files.chmod(".", 0o700)
        assert stat.S_IMODE(root.stat().st_mode) == 0o700
    finally:
        root.chmod(0o700)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks and modes")
@pytest.mark.parametrize("replacement", ["symlink", "directory"])
def test_chmod_of_a_replaced_root_changes_nothing(tmp_path, monkeypatch, replacement):
    from specify_cli import file_helper

    # As on Linux, which has no no-follow chmod to fall back on.
    monkeypatch.setattr(file_helper, "_NO_FOLLOW_CHMOD", {})
    root = tmp_path / "root"
    root.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    target.chmod(0o755)
    with FileHelper(root) as files:
        root.rename(tmp_path / "moved")
        if replacement == "symlink":
            root.symlink_to(target, target_is_directory=True)
        else:
            root.mkdir()
            root.chmod(0o755)
        with pytest.raises((OSError, ValueError)):
            files.chmod(".", 0o700)
    assert stat.S_IMODE(target.stat().st_mode) == 0o755
    if replacement == "directory":
        assert stat.S_IMODE(root.stat().st_mode) == 0o755


@pytest.mark.parametrize("replacement", ["symlink", "directory"])
def test_utime_of_a_replaced_root_changes_nothing(tmp_path, replacement):
    root = tmp_path / "root"
    root.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    moved = tmp_path / "moved"
    with FileHelper(root) as files:
        root.rename(moved)
        if replacement == "symlink":
            try:
                root.symlink_to(target, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                pytest.skip(f"Symlink creation unavailable: {exc}")
        else:
            root.mkdir()
        before = [path.stat().st_mtime_ns for path in (root, target, moved)]
        with pytest.raises((OSError, ValueError)):
            files.utime(".", ns=(1_000_000_000, 1_000_000_000))
    assert [path.stat().st_mtime_ns for path in (root, target, moved)] == before


@pytest.mark.skipif(os.name != "nt", reason="Windows read-only attribute")
def test_windows_chmod_of_a_replaced_root_changes_nothing(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    with FileHelper(root) as files:
        root.rename(tmp_path / "moved")
        root.mkdir()
        with pytest.raises((OSError, ValueError)):
            files.chmod(".", stat.S_IREAD)
    assert root.stat().st_mode & stat.S_IWRITE


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_utime_accepts_a_root_it_cannot_search(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    try:
        with FileHelper(root) as files:
            root.chmod(0o000)
            files.utime(".", ns=(1_000_000_000, 2_000_000_000))
        assert root.stat().st_mtime_ns == 2_000_000_000
    finally:
        root.chmod(0o700)


@pytest.mark.skipif(os.utime not in os.supports_fd, reason="no descriptor form of utime")
def test_futime_sets_times_through_the_descriptor(tmp_path):
    path = _seed(tmp_path)
    with FileHelper(tmp_path) as files, files.open_read(REL) as fd:
        futime(fd, ns=(1_000_000_000, 2_000_000_000))
    assert path.stat().st_mtime_ns == 2_000_000_000


def test_futime_refuses_where_descriptors_are_unsupported(tmp_path, monkeypatch):
    path = _seed(tmp_path)
    monkeypatch.setattr(os, "supports_fd", os.supports_fd - {os.utime})
    with path.open("rb") as stream, pytest.raises(OSError, match="unsupported"):
        futime(stream.fileno(), ns=(1_000_000_000, 1_000_000_000))
