"""Operation-level tests for retained FileHelper directory owners."""

import errno
import os
import stat
from pathlib import Path

import pytest

from specify_cli import file_helper
from specify_cli.file_helper import (
    FileHelper, FileHelperError, PathEscapeError, SymlinkDeniedError,
    UnsupportedPathError, _ScopedDirectory,
)


def _configure_descriptors(monkeypatch, descriptors: bool) -> None:
    if descriptors:
        if not FileHelper._supports_scoped_descriptors():
            pytest.skip("directory descriptors are unavailable")
    else:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )


@pytest.mark.parametrize("descriptors", [False, True])
def test_scoped_directory_operations_and_handle_lifetime(tmp_path, monkeypatch, descriptors):
    _configure_descriptors(monkeypatch, descriptors)
    root = tmp_path / "project"
    root.mkdir()
    validations = []
    with FileHelper(root) as files:
        anchor = files._root_anchor
        with files._open_scoped_directory(
            ("runs",), create=True, readable=True,
        ) as runs:
            runs_fd = runs.fd
            runs.mkdir("run-1")
            assert runs.list_names() == ["run-1"]
            with runs.open_directory("run-1") as run:
                run_fd = run.fd
                with run.open_text("log", "w", encoding="utf-8") as stream:
                    stream.write("first\n")
                with run.open_text("log", "a", encoding="utf-8") as stream:
                    stream.write("second\n")
                with run.open_text("log", "r", encoding="utf-8") as stream:
                    assert stream.read() == "first\nsecond\n"
                run.atomic_write_text(
                    "state.json", lambda stream: stream.write('{"ok": true}'),
                    validate=validations.append,
                )
            with pytest.raises(FileHelperError, match="closed"):
                run.list_names()
            if run_fd is not None:
                with pytest.raises(OSError) as exc:
                    os.fstat(run_fd)
                assert exc.value.errno == errno.EBADF
        with pytest.raises(FileHelperError, match="closed"):
            runs.list_names()
        if runs_fd is not None:
            with pytest.raises(OSError) as exc:
                os.fstat(runs_fd)
            assert exc.value.errno == errno.EBADF
    if isinstance(anchor, int):
        with pytest.raises(OSError) as exc:
            os.fstat(anchor)
        assert exc.value.errno == errno.EBADF
    assert (root / "runs/run-1/state.json").read_text(encoding="utf-8") == '{"ok": true}'
    if descriptors:
        assert validations == []
    else:
        assert any(path.name == "state.json" for path in validations)


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\\b", "a\x00b"])
def test_scoped_directory_rejects_non_components(tmp_path, name):
    with FileHelper(tmp_path) as files:
        with pytest.raises(PathEscapeError):
            with files._open_scoped_directory(
                (name,), create=True, readable=False,
            ):
                pass


def test_scoped_directory_requires_nonempty_path(tmp_path):
    with FileHelper(tmp_path) as files:
        with pytest.raises(FileHelperError, match="path below the root"):
            with files._open_scoped_directory(
                (), create=False, readable=True,
            ):
                pass


def test_scoped_directory_cannot_outlive_file_helper(tmp_path):
    with FileHelper(tmp_path) as files:
        with files._open_scoped_directory(
            ("runs",), create=True, readable=True,
        ) as runs:
            files.close()
            with pytest.raises(FileHelperError, match="FileHelper is closed"):
                runs.list_names()


def test_scoped_directory_requires_deny_policy(tmp_path):
    with FileHelper(tmp_path, allow_symlinks=True) as files:
        with pytest.raises(FileHelperError, match="deny mode"):
            with files._open_scoped_directory(
                ("runs",), create=True, readable=False,
            ):
                pass
    assert not (tmp_path / "runs").exists()


@pytest.mark.skipif(not FileHelper._supports_scoped_descriptors(), reason="directory descriptors are unavailable")
def test_scoped_directory_closes_traversal_descriptor_on_open_failure(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    opened = []

    def fail(directory, name, flags, **kwargs):
        opened.append(directory.fd)
        raise OSError("open failed")

    with FileHelper(root) as files:
        monkeypatch.setattr(_ScopedDirectory, "_open", fail)
        with pytest.raises(OSError, match="open failed"):
            with files._open_scoped_directory(
                ("missing",), create=False, readable=False,
            ):
                pass
        assert len(opened) == 1
        with pytest.raises(OSError) as exc:
            os.fstat(opened[0])
        assert exc.value.errno == errno.EBADF


@pytest.mark.skipif(not FileHelper._supports_scoped_descriptors(), reason="directory descriptors are unavailable")
def test_scoped_directory_reuses_retained_root(tmp_path, monkeypatch):
    root = tmp_path / "project"
    (root / "runs").mkdir(parents=True)
    with FileHelper(root) as files:
        if not isinstance(files._root_anchor, int):
            pytest.skip("retained root descriptor is unavailable")
        original_dup = os.dup
        duplicated = []

        def record_dup(fd):
            duplicated.append(fd)
            return original_dup(fd)

        monkeypatch.setattr(os, "dup", record_dup)
        with files._open_scoped_directory(
            ("runs",), create=False, readable=True,
        ) as runs:
            assert runs.list_names() == []
        assert duplicated == [files._root_anchor]
        os.fstat(files._root_anchor)


@pytest.mark.skipif(not FileHelper._supports_scoped_descriptors(), reason="directory descriptors are unavailable")
def test_scoped_open_cannot_follow_link_even_with_unsafe_flags(tmp_path):
    root = tmp_path / "project"
    (root / "runs").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.write_text("unchanged", encoding="utf-8")
    try:
        (root / "runs/linked").symlink_to(outside)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"Symlink creation unavailable: {exc}")

    with FileHelper(root) as files:
        with files._open_scoped_directory(
            ("runs",), create=False, readable=False,
        ) as runs:
            with pytest.raises(OSError):
                runs._open("linked", os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    assert outside.read_text(encoding="utf-8") == "unchanged"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are unavailable")
def test_scoped_fallback_preflight_keeps_existing_special_file_behavior(tmp_path, monkeypatch):
    _configure_descriptors(monkeypatch, False)
    root = tmp_path / "project"
    (root / "runs").mkdir(parents=True)
    fifo = root / "runs/fifo"
    os.mkfifo(fifo)
    with FileHelper(root) as files:
        with files._open_scoped_directory(
            ("runs",), create=False, readable=True,
        ) as runs:
            runs._validate_fallback(fifo)
        with pytest.raises(UnsupportedPathError, match="Unsupported filesystem object"):
            files.read_bytes("runs/fifo")


@pytest.mark.parametrize("kind", ["file", "fifo"])
def test_scoped_fallback_reports_logical_path_for_non_directory_parent(tmp_path, monkeypatch, kind):
    if kind == "fifo" and not hasattr(os, "mkfifo"):
        pytest.skip("FIFOs are unavailable")
    _configure_descriptors(monkeypatch, False)
    root = tmp_path / "project"
    runs_path = root / "runs"
    runs_path.mkdir(parents=True)
    with FileHelper(root) as files:
        with files._open_scoped_directory(
            ("runs",), create=False, readable=True,
        ) as runs:
            runs_path.rename(root / "detached-runs")
            if kind == "fifo":
                os.mkfifo(runs_path)
            else:
                runs_path.write_text("not a directory", encoding="utf-8")
            with pytest.raises(NotADirectoryError) as error:
                runs.open_text("state.json", "r", encoding="utf-8")
            assert error.value.errno == errno.ENOTDIR
            assert error.value.filename == str(runs_path / "state.json")


@pytest.mark.parametrize("descriptors", [False, True])
def test_scoped_directory_atomic_failure_closes_and_cleans(tmp_path, monkeypatch, descriptors):
    _configure_descriptors(monkeypatch, descriptors)
    root = tmp_path / "project"
    root.mkdir()
    (root / "runs").mkdir()
    target = root / "runs/state.json"
    target.write_text("previous", encoding="utf-8")

    def fail(stream):
        stream.write("partial")
        raise OSError("write failed")

    with FileHelper(root) as files:
        with files._open_scoped_directory(
            ("runs",), create=False, readable=False,
        ) as runs:
            with pytest.raises(OSError, match="write failed"):
                runs.atomic_write_text("state.json", fail, validate=lambda path: None)
    assert target.read_text(encoding="utf-8") == "previous"
    assert list((root / "runs").iterdir()) == [target]


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits are required")
@pytest.mark.parametrize("descriptors", [False, True])
def test_scoped_atomic_mode_respects_umask(tmp_path, monkeypatch, descriptors):
    _configure_descriptors(monkeypatch, descriptors)
    root = tmp_path / "project"
    root.mkdir()
    (root / "runs").mkdir()
    with FileHelper(root) as files:
        with files._open_scoped_directory(
            ("runs",), create=False, readable=False,
        ) as runs:
            previous = os.umask(0o400)
            try:
                runs.atomic_write_text("state.json", lambda stream: stream.write("{}"), validate=lambda path: None)
            finally:
                os.umask(previous)
    assert stat.S_IMODE((root / "runs/state.json").stat().st_mode) == 0o200


def test_fallback_scoped_directory_rejects_symlinked_entries(tmp_path, monkeypatch):
    _configure_descriptors(monkeypatch, False)
    root = tmp_path / "project"
    runs_path = root / "runs"
    runs_path.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "state.json"
    target.write_text("unchanged", encoding="utf-8")
    try:
        (runs_path / "state.json").symlink_to(target)
        (runs_path / "linked-run").symlink_to(outside, target_is_directory=True)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"Symlink creation unavailable: {exc}")

    with FileHelper(root) as files:
        with files._open_scoped_directory(
            ("runs",), create=False, readable=True,
        ) as runs:
            with pytest.raises(SymlinkDeniedError):
                runs.open_text("state.json", "w", encoding="utf-8")
            with pytest.raises(SymlinkDeniedError):
                runs.atomic_write_text(
                    "state.json", lambda stream: stream.write("changed"),
                    validate=lambda path: None,
                )
            with pytest.raises(SymlinkDeniedError):
                runs.mkdir("linked-run")
            with pytest.raises(SymlinkDeniedError):
                with runs.open_directory("linked-run"):
                    pass
    assert target.read_text(encoding="utf-8") == "unchanged"


def test_scoped_directory_rejects_mismatched_logical_root(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    with FileHelper(root) as files:
        with pytest.raises(PathEscapeError, match="does not match"):
            with files._open_scoped_directory(
                ("runs",), create=True, readable=False,
                logical_root=tmp_path / "outside",
            ):
                pass
    assert not (tmp_path / "outside").exists()


@pytest.mark.parametrize("descriptors", [False, True])
def test_scoped_atomic_write_text_mode_and_errors(tmp_path, monkeypatch, descriptors):
    _configure_descriptors(monkeypatch, descriptors)
    root = tmp_path / "project"
    root.mkdir()
    (root / "runs").mkdir()
    target = root / "runs/workflow.yml"
    target.write_text("original\n", encoding="utf-8")

    with FileHelper(root) as files:
        with files._open_scoped_directory(
            ("runs",), create=False, readable=False,
        ) as runs:
            with pytest.raises(UnicodeEncodeError):
                runs.atomic_write_text(
                    "workflow.yml",
                    lambda stream: stream.write("\ud800"),
                    validate=lambda path: None,
                    mode=0o666,
                    errors="strict",
                )
            assert target.read_text(encoding="utf-8") == "original\n"
            assert list((root / "runs").iterdir()) == [target]

            runs.atomic_write_text(
                "escaped.txt",
                lambda stream: stream.write("\ud800"),
                validate=lambda path: None,
            )
            assert (root / "runs/escaped.txt").read_text(encoding="utf-8") == "\\ud800"

            if os.name == "posix":
                previous = os.umask(0o022)
                try:
                    runs.atomic_write_text(
                        "workflow.yml",
                        lambda stream: stream.write("updated\n"),
                        validate=lambda path: None,
                        mode=0o666,
                        errors="strict",
                    )
                    runs.atomic_write_text(
                        "state.json",
                        lambda stream: stream.write("{}"),
                        validate=lambda path: None,
                    )
                finally:
                    os.umask(previous)
                assert stat.S_IMODE(target.stat().st_mode) == 0o644
                assert stat.S_IMODE((root / "runs/state.json").stat().st_mode) == 0o600
                assert target.read_text(encoding="utf-8") == "updated\n"


@pytest.mark.parametrize("root_kind", ["alias", "relative"])
@pytest.mark.parametrize("leaf_kind", ["file", "fifo"])
def test_scoped_fallback_mkdir_reports_logical_root_path(
    tmp_path, monkeypatch, root_kind, leaf_kind
):
    if leaf_kind == "fifo" and not hasattr(os, "mkfifo"):
        pytest.skip("FIFOs are unavailable")
    _configure_descriptors(monkeypatch, False)

    if root_kind == "alias":
        probe = tmp_path / ".symlink-probe"
        try:
            probe.symlink_to(tmp_path, target_is_directory=True)
            probe.unlink()
        except (NotImplementedError, OSError):
            pytest.skip("symlinks are unavailable")
        real_root = tmp_path / "real" / "project"
        real_root.mkdir(parents=True)
        (tmp_path / "var").symlink_to(tmp_path / "real", target_is_directory=True)
        logical_root = tmp_path / "var" / "project"
    else:
        (tmp_path / "relative-project").mkdir()
        monkeypatch.chdir(tmp_path)
        logical_root = Path("relative-project")

    runs = logical_root / ".specify/workflows/runs"
    runs.parent.mkdir(parents=True)
    if leaf_kind == "fifo":
        os.mkfifo(runs)
    else:
        runs.write_text("not a directory", encoding="utf-8")

    with FileHelper(logical_root) as files:
        with pytest.raises(FileExistsError) as error:
            with files._open_scoped_directory(
                (".specify", "workflows", "runs"),
                create=True,
                readable=False,
                logical_root=logical_root,
            ):
                pass
    assert error.value.errno == errno.EEXIST
    assert error.value.filename == str(runs)


def test_scoped_directory_open_text_allows_wrapped_os_open(tmp_path, monkeypatch):
    if not FileHelper._supports_scoped_descriptors():
        pytest.skip("directory descriptors are unavailable")
    root = tmp_path / "project"
    (root / "runs").mkdir(parents=True)
    original_open = os.open
    recorded_opens = []

    def recording_open(*args, **kwargs):
        recorded_opens.append((args, kwargs.get("dir_fd")))
        return original_open(*args, **kwargs)

    monkeypatch.setattr(os, "open", recording_open)
    assert FileHelper._supports_scoped_descriptors() is True

    with FileHelper(root) as files:
        with files._open_scoped_directory(
            ("runs",), create=False, readable=False,
        ) as runs:
            with runs.open_text("log.jsonl", "a", encoding="utf-8") as stream:
                stream.write("entry\n")
            with runs.open_text("log.jsonl", "r", encoding="utf-8") as stream:
                content = stream.read()

    assert content == "entry\n"
    assert any(dir_fd is not None for _, dir_fd in recorded_opens)


@pytest.mark.parametrize("descriptors", [False, True])
def test_scoped_atomic_write_text_uses_short_staging_names_and_retries_collisions(
    tmp_path, monkeypatch, descriptors
):
    _configure_descriptors(monkeypatch, descriptors)
    root = tmp_path / "project"
    (root / "runs").mkdir(parents=True)
    existing = root / "runs/.inputs.json.00000000.tmp"
    existing.write_text("keep", encoding="utf-8")

    sizes = []
    tokens = iter(["00000000", "11111111"])

    def fake_token_hex(nbytes):
        sizes.append(nbytes)
        return next(tokens)

    monkeypatch.setattr(file_helper.secrets, "token_hex", fake_token_hex)

    original_open = os.open
    staged_names = []

    def recording_open(path, *args, **kwargs):
        if str(path).endswith(".tmp"):
            staged_names.append(Path(path).name)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", recording_open)

    with FileHelper(root) as files:
        with files._open_scoped_directory(
            ("runs",), create=False, readable=False,
        ) as runs:
            runs.atomic_write_text(
                "inputs.json",
                lambda stream: stream.write('{"ok": true}'),
                validate=lambda path: None,
            )

    assert sizes == [4, 4]
    assert staged_names == [
        ".inputs.json.00000000.tmp",
        ".inputs.json.11111111.tmp",
    ]
    assert len(staged_names[-1]) == 25
    assert 220 + 1 + len(staged_names[-1]) < 260
    assert existing.read_text(encoding="utf-8") == "keep"
    assert (root / "runs/inputs.json").read_text(encoding="utf-8") == '{"ok": true}'
    assert set((root / "runs").iterdir()) == {existing, root / "runs/inputs.json"}


@pytest.mark.parametrize("descriptors", [False, True])
def test_scoped_atomic_write_text_collision_exhaustion_preserves_entries(
    tmp_path, monkeypatch, descriptors
):
    _configure_descriptors(monkeypatch, descriptors)
    root = tmp_path / "project"
    (root / "runs").mkdir(parents=True)
    existing = root / "runs/.state.json.00000000.tmp"
    existing.write_text("keep", encoding="utf-8")
    target = root / "runs/state.json"
    target.write_text("old", encoding="utf-8")

    monkeypatch.setattr(file_helper.secrets, "token_hex", lambda _: "00000000")

    with FileHelper(root) as files:
        with files._open_scoped_directory(
            ("runs",), create=False, readable=False,
        ) as runs:
            with pytest.raises(FileExistsError) as exc:
                runs.atomic_write_text(
                    "state.json",
                    lambda stream: stream.write("new"),
                    validate=lambda path: None,
                )

    assert exc.value.errno == errno.EEXIST
    assert existing.read_text(encoding="utf-8") == "keep"
    assert target.read_text(encoding="utf-8") == "old"
    assert set((root / "runs").iterdir()) == {existing, target}


def test_scoped_directory_owns_descriptor_capability_probe(tmp_path, monkeypatch):
    import inspect
    from specify_cli.workflows.engine import RunState

    assert "descriptor_access" not in inspect.signature(
        FileHelper._open_scoped_directory
    ).parameters
    assert not hasattr(RunState, "_supports_descriptor_access")

    root = tmp_path / "project"
    root.mkdir()
    if FileHelper._supports_scoped_descriptors():
        with FileHelper(root) as files:
            with files._open_scoped_directory(
                ("runs",), create=True, readable=True
            ) as runs:
                assert runs.fd is not None

    monkeypatch.setattr(os, "supports_dir_fd", set())
    assert FileHelper._supports_scoped_descriptors() is False
    with FileHelper(root) as files:
        with files._open_scoped_directory(
            ("runs",), create=True, readable=True
        ) as runs:
            assert runs.fd is None


@pytest.mark.skipif(not FileHelper._supports_scoped_descriptors(), reason="directory descriptors are unavailable")
def test_scoped_directory_without_root_anchor_ignores_alias_swap_and_rejects_root_replacement(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(file_helper, "_DELETE_DIR_FD_SUPPORTED", False)
    real_parent = tmp_path / "real"
    real_project = real_parent / "project"
    (real_project / "runs").mkdir(parents=True)
    (real_project / "runs/marker.txt").write_text("inside", encoding="utf-8")

    outside = tmp_path / "outside"
    (outside / "project/runs").mkdir(parents=True)
    (outside / "project/runs/marker.txt").write_text("outside", encoding="utf-8")

    alias = tmp_path / "alias"
    try:
        alias.symlink_to(real_parent, target_is_directory=True)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"Symlink creation unavailable: {exc}")

    # 1. Alias swap after construction stays anchored to the canonical root.
    with FileHelper(alias / "project") as files:
        assert files._root_anchor is None
        alias.unlink()
        alias.symlink_to(outside, target_is_directory=True)
        with files._open_scoped_directory(
            ("runs",), create=False, readable=True, logical_root=alias / "project"
        ) as runs:
            with runs.open_text("marker.txt", "r", encoding="utf-8") as stream:
                assert stream.read() == "inside"

    # 2. Root symlink replacement after construction fails with O_NOFOLLOW.
    project = tmp_path / "direct-project"
    (project / "runs").mkdir(parents=True)
    (project / "runs/marker.txt").write_text("inside", encoding="utf-8")
    with FileHelper(project) as files:
        assert files._root_anchor is None
        project.rename(tmp_path / "detached-direct")
        project.symlink_to(outside / "project", target_is_directory=True)
        with pytest.raises(OSError) as exc_info:
            with files._open_scoped_directory(("runs",), create=False, readable=True):
                pass
        assert exc_info.value.errno in (
            errno.ELOOP, errno.ENOTDIR, getattr(errno, "EMLINK", errno.ELOOP),
        )
        assert exc_info.value.filename == str(project)

    # 3. Canonical root replacement beneath an alias reports the logical root.
    alias_project = alias / "project"
    alias.unlink()
    alias.symlink_to(real_parent, target_is_directory=True)
    with FileHelper(alias_project) as files:
        assert files._root_anchor is None
        real_project.rename(tmp_path / "detached-real-project")
        real_project.symlink_to(outside / "project", target_is_directory=True)
        with pytest.raises(OSError) as alias_exc:
            with files._open_scoped_directory(
                ("runs",), create=False, readable=True, logical_root=alias_project
            ):
                pass
        assert alias_exc.value.errno in (
            errno.ELOOP, errno.ENOTDIR, getattr(errno, "EMLINK", errno.ELOOP),
        )
        assert alias_exc.value.filename == str(alias_project)

    # 4. Canonical ancestor symlink replacement fails samestat verification and closes fd.
    ancestor = tmp_path / "ancestor"
    anchored_project = ancestor / "project"
    (anchored_project / "runs").mkdir(parents=True)
    original_open = os.open
    opened = []

    def tracking_open(path, *args, **kwargs):
        fd = original_open(path, *args, **kwargs)
        if kwargs.get("dir_fd") is None:
            opened.append(fd)
        return fd

    monkeypatch.setattr(os, "open", tracking_open)
    with FileHelper(anchored_project) as files:
        assert files._root_anchor is None
        ancestor.rename(tmp_path / "detached-ancestor")
        ancestor.symlink_to(outside, target_is_directory=True)
        with pytest.raises(FileHelperError, match="Established root changed"):
            with files._open_scoped_directory(("runs",), create=False, readable=True):
                pass
    assert len(opened) == 1
    with pytest.raises(OSError) as closed_exc:
        os.fstat(opened[0])
    assert closed_exc.value.errno == errno.EBADF
    assert (outside / "project/runs/marker.txt").read_text(encoding="utf-8") == "outside"


@pytest.mark.parametrize("wrapped_name", ["open", "rename", "unlink", "mkdir", "listdir"])
def test_scoped_descriptors_probe_preserves_support_when_posix_functions_are_wrapped(
    tmp_path, monkeypatch, wrapped_name
):
    if not FileHelper._supports_scoped_descriptors():
        pytest.skip("directory descriptors are unavailable")

    original = getattr(os, wrapped_name)
    calls = []

    def wrapper(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(os, wrapped_name, wrapper)
    assert FileHelper._supports_scoped_descriptors() is True

    root = tmp_path / "project"
    root.mkdir()
    with FileHelper(root) as files:
        with files._open_scoped_directory(
            ("runs",), create=True, readable=True
        ) as runs:
            assert runs.fd is not None
            runs.mkdir("run-1")
            assert runs.list_names() == ["run-1"]
            with runs.open_directory("run-1") as run:
                run.atomic_write_text(
                    "state.json",
                    lambda stream: stream.write('{"ok": true}'),
                    validate=lambda path: None,
                )
                with pytest.raises(RuntimeError, match="abort"):
                    run.atomic_write_text(
                        "failed.json",
                        lambda stream: (_ for _ in ()).throw(RuntimeError("abort")),
                        validate=lambda path: None,
                    )

    if wrapped_name == "open":
        assert any(kwargs.get("dir_fd") is not None for _, kwargs in calls)
    elif wrapped_name == "rename":
        assert any(
            kwargs.get("src_dir_fd") is not None and kwargs.get("dst_dir_fd") is not None
            for _, kwargs in calls
        )
    elif wrapped_name in ("unlink", "mkdir"):
        assert any(kwargs.get("dir_fd") is not None for _, kwargs in calls)
    else:
        assert any(args and isinstance(args[0], int) for args, _ in calls)
