"""Ownership and native Windows evidence for shared handle primitives."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
import ctypes
from ctypes import wintypes
import errno
import gc
import os
import stat
from pathlib import Path
import sys
import subprocess
import struct
from types import SimpleNamespace
import weakref

import pytest

from specify_cli import _file_handles, file_helper
from specify_cli import _file_handles as handles
from specify_cli._file_handles import (
    _WindowsFileIdentity,
    _windows_file_id,
    _windows_handle,
    _windows_stat,
)
from specify_cli.file_helper import FileHelper, UnsupportedPathError


@pytest.mark.skipif(os.name == "nt", reason="POSIX acquisition/descriptor fault injection")
@pytest.mark.parametrize("failure", ["open", "metadata", "nonregular", "wrapper", "close", "body", None])
def test_source_stream_descriptor_ownership(tmp_path, monkeypatch, failure):
    path = tmp_path / "asset"
    path.write_bytes(b"header\nrest")
    parent = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    opened, closed = [], []
    real_open, real_close, real_fstat = os.open, os.close, os.fstat

    def acquire(name, flags, **kwargs):
        assert name == "asset" and kwargs == {"dir_fd": parent}
        assert flags & os.O_NOFOLLOW and flags & os.O_NONBLOCK
        if failure == "open":
            raise OSError(errno.EMFILE, "injected acquisition failure")
        fd = real_open(name, flags, **kwargs)
        opened.append(fd)
        return fd

    def metadata(fd):
        if failure in {"metadata", "close"}:
            raise OSError("injected metadata failure")
        if failure == "nonregular":
            return SimpleNamespace(st_mode=stat.S_IFIFO)
        return real_fstat(fd)

    def close(fd):
        closed.append(fd)
        real_close(fd)
        if failure == "close":
            raise OSError("injected close failure")

    monkeypatch.setattr(handles, "os", SimpleNamespace(
        name="posix", open=acquire, close=close, fstat=metadata,
        O_RDONLY=os.O_RDONLY, O_NOFOLLOW=os.O_NOFOLLOW,
        O_NONBLOCK=os.O_NONBLOCK, O_CLOEXEC=os.O_CLOEXEC,
    ))
    try:
        if failure in {"open", "metadata", "nonregular", "wrapper", "close"}:
            with pytest.raises((OSError, LookupError)):
                handles.source_open(parent, "asset", encoding="missing-codec" if failure == "wrapper" else None)
        else:
            stream = handles.source_open(parent, "asset", "rb", 0)
            try:
                with stream:
                    assert stream.read(6) == b"header"
                    if failure == "body":
                        raise RuntimeError("injected body failure")
            except RuntimeError:
                assert failure == "body"
            stream.close()
        assert len(closed) == (1 if failure in {"metadata", "nonregular", "close"} else 0)
        assert len(opened) == (0 if failure == "open" else 1)
        for fd in opened:
            with pytest.raises(OSError):
                real_fstat(fd)
    finally:
        real_close(parent)


@pytest.mark.skipif(os.name == "nt", reason="POSIX fd doubles; native Windows coverage is separate")
@pytest.mark.parametrize("failure", [None, "mode", "nonregular", "duplicate", "crt", "native-close", "wrapper"])
def test_source_stream_windows_transfer_ownership(tmp_path, monkeypatch, failure):
    path = tmp_path / "asset"
    path.write_bytes(b"selected")
    original, duplicates, native_closes = [], [], []
    real_close = os.close

    def acquire(parent, name, **kwargs):
        assert parent == 42 and name == "asset"
        assert kwargs == {"directory": False, "access": 0x81, "sharing": 0x7}
        fd = os.open(path, os.O_RDONLY)
        original.append(fd)
        return fd

    def mode(fd):
        if failure == "mode":
            raise OSError("injected mode failure")
        return stat.S_IFIFO if failure == "nonregular" else os.fstat(fd).st_mode

    def duplicate(process, handle, target, access, inherit, options):
        assert (process, handle, target, access, inherit, options) == (7, original[-1], 7, 0, False, 2)
        if failure == "duplicate":
            raise OSError("injected duplicate failure")
        fd = os.dup(handle)
        duplicates.append(fd)
        return fd

    def convert(fd, flags):
        assert fd == duplicates[-1] and flags == 0x8000
        if failure == "crt":
            raise OSError("injected CRT failure")
        return fd

    def native_close(fd):
        native_closes.append(fd)
        real_close(fd)
        if failure == "native-close" and fd in original:
            raise OSError("injected native close failure")

    api = SimpleNamespace(GetCurrentProcess=lambda: 7, DuplicateHandle=duplicate,
                          DUPLICATE_SAME_ACCESS=2, CloseHandle=native_close)
    monkeypatch.setitem(sys.modules, "_winapi", api)
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(open_osfhandle=convert))
    monkeypatch.setattr(handles, "os", SimpleNamespace(name="nt", O_RDONLY=0, O_BINARY=0x8000, close=real_close))
    monkeypatch.setattr(handles, "_open_windows_child", acquire)
    monkeypatch.setattr(handles, "_windows_mode", mode)
    monkeypatch.setattr(handles, "_windows_api", lambda: api)
    if failure:
        with pytest.raises((OSError, LookupError)):
            handles.source_open(42, "asset", encoding="missing-codec" if failure == "wrapper" else None)
    else:
        with handles.source_open(42, "asset", "rb", 0) as first, handles.source_open(42, "asset", "rb", 0) as second:
            assert first.read(3) == b"sel" and second.tell() == 0
            assert not os.get_inheritable(first.fileno())
            assert second.read() == b"selected"
    assert native_closes == (duplicates + original if failure == "crt" else original)
    for fd in set(original + duplicates):
        with pytest.raises(OSError):
            os.fstat(fd)


@pytest.mark.skipif(os.name != "nt", reason="Native Windows anchored stream handles")
def test_native_windows_source_stream_lifetime(tmp_path):
    from tests.workflows.subprocess_support import selected

    (tmp_path / "asset").write_bytes(b"selected")
    with selected(tmp_path) as source:
        first = source.open("asset", "rb", buffering=0)
        second = source.open("asset", "rb", buffering=0)
    with first, second:
        assert first.read(3) == b"sel" and second.tell() == 0
        assert second.read() == b"selected"


def test_source_stream_failed_close_does_not_retry_reused_descriptor(tmp_path):
    from tests.workflows.subprocess_support import selected

    path = tmp_path / "asset"
    path.write_bytes(b"selected")
    with selected(tmp_path) as source:
        stream = source.open("asset", "rb", buffering=0)
    fd = stream.fileno()
    os.close(fd)  # This test owns the stream and injects EBADF on its close.
    with pytest.raises(OSError) as error:
        stream.close()
    assert error.value.errno == errno.EBADF and stream.closed
    replacement = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    if replacement != fd:
        os.dup2(replacement, fd)
        os.close(replacement)
    try:
        stream.close()
        assert os.read(fd, 8) == b"selected"
    finally:
        os.close(fd)


@pytest.fixture
def windows_snapshot_io(tmp_path, monkeypatch):
    """Run the production native-open/CRT pipeline on real retained POSIX fds."""
    if os.name == "nt":
        pytest.skip("POSIX descriptor doubles; separate native Windows cases below")
    parent = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    selected = tmp_path / "workflow.yml"
    selected.write_bytes(b"original snapshot with trailing bytes")
    model = SimpleNamespace(
        parent=parent, path=selected, events=[], closes=[], owned={},
        failure=None, error=None, on_open=lambda: None,
    )

    def boundary(name):
        model.events.append(name)
        if model.failure == name:
            raise model.error

    def create(output, access, attributes, status, allocation, attrs, sharing, disposition, options, ea, length):
        boundary("open")
        attributes = attributes._obj
        assert attributes.RootDirectory == parent
        assert attributes.ObjectName.contents.Buffer == "workflow.yml"
        assert attributes.Attributes == 0x1040  # case insensitive, no reparse
        assert not attributes.SecurityDescriptor and not attributes.SecurityQualityOfService
        assert access == 0x40100080  # GENERIC_WRITE, attributes, SYNCHRONIZE
        assert sharing == 0x3 and disposition == 3  # no delete share; OPEN_IF
        assert options == 0x200060  # no-follow, non-directory, synchronous
        assert not allocation and attrs == 0 and not ea and length == 0
        boundary("sharing")
        fd = os.open("workflow.yml", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o666, dir_fd=parent)
        model.owned["original"] = fd
        output._obj.value = fd
        model.on_open()
        return 0

    monkeypatch.setattr(ctypes, "WinDLL", lambda name: SimpleNamespace(
        NtCreateFile=create, RtlNtStatusToDosError=lambda value: value,
    ) if name == "ntdll" else pytest.fail("unexpected native library"), raising=False)

    def mode(handle):
        boundary("mode")
        assert handle == model.owned["original"]
        return os.fstat(handle).st_mode

    def duplicate(source_process, handle, target_process, access, inherit, options):
        boundary("duplicate")
        assert source_process == target_process == 42
        assert handle == model.owned["original"]
        assert access == 0 and inherit is False and options == 2
        fd = os.dup(handle)
        assert not os.get_inheritable(fd)
        model.owned["duplicate"] = fd
        return fd

    def transfer(handle, flags):
        boundary("crt")
        if model.failure == "duplicate-close":
            raise RuntimeError("fixture CRT transfer failure")
        assert handle == model.owned["duplicate"]
        assert flags == os.O_WRONLY | 0x8000
        model.owned["fd"] = handle
        return handle

    def native_close(handle):
        role = "original" if handle == model.owned["original"] else "duplicate"
        model.closes.append(role)
        os.close(handle)
        boundary("native-close" if role == "original" else "duplicate-close")

    def fd_close(fd):
        assert fd == model.owned["fd"]
        model.closes.append("fd")
        os.close(fd)
        boundary("fd-close")

    def seek(fd, offset, whence):
        boundary("seek")
        assert fd == model.owned["fd"] and offset == 0 and whence == os.SEEK_SET
        return os.lseek(fd, offset, whence)

    def truncate(fd, size):
        boundary("truncate")
        assert fd == model.owned["fd"] and size == 0
        os.ftruncate(fd, size)

    original_writer = handles.borrowed_text_writer

    @contextmanager
    def writer(fd, **kwargs):
        boundary("wrapper")
        assert kwargs == {"errors": "backslashreplace"}
        with original_writer(fd, **kwargs) as stream:
            class ObservedWriter:
                def write(self, content):
                    if model.failure == "write":
                        stream.write(content[:2])
                        stream.flush()
                    boundary("write")
                    return stream.write(content)

                def flush(self):
                    stream.flush()
                    boundary("flush")

            yield ObservedWriter()
        boundary("wrapper-close")

    def forbidden(*args, **kwargs):
        pytest.fail("Windows snapshot used a temporary, pathname fallback, or rename")

    monkeypatch.setattr(handles, "os", SimpleNamespace(**{
        **vars(os), "O_BINARY": 0x8000, "close": fd_close, "lseek": seek, "ftruncate": truncate,
    }))
    monkeypatch.setattr(handles, "_windows_mode", mode)
    monkeypatch.setattr(handles, "_windows_api", lambda: SimpleNamespace(CloseHandle=native_close))

    def process():
        boundary("process")
        return 42

    monkeypatch.setitem(sys.modules, "_winapi", SimpleNamespace(
        GetCurrentProcess=process, DuplicateHandle=duplicate, DUPLICATE_SAME_ACCESS=2, CloseHandle=native_close,
    ))
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(open_osfhandle=transfer))
    monkeypatch.setattr(handles, "borrowed_text_writer", writer)
    for name in ("_windows_rename_relative", "_windows_overwrite_fd", "_windows_creation_attributes", "_windows_delete"):
        monkeypatch.setattr(handles, name, forbidden)
    monkeypatch.setattr(handles.secrets, "token_hex", forbidden)
    try:
        yield model
    finally:
        # Verify the borrowed directory remains live; release only test ownership.
        os.fstat(parent)
        os.close(parent)


@pytest.mark.parametrize("fresh", [False, True])
@pytest.mark.parametrize("exchange", [False, True])
def test_windows_snapshot_pipeline_writes_selected_object(windows_snapshot_io, fresh, exchange):
    model = windows_snapshot_io
    if fresh:
        model.path.unlink()  # only this fixture's freshly created leaf
    retained = model.path.with_name("retained")
    if exchange:
        def swap():
            model.path.rename(retained)
            model.path.write_bytes(b"replacement")
        model.on_open = swap
    handles._write_windows_snapshot(model.parent, "审阅\udcff\n")
    assert (retained if exchange else model.path).read_bytes() == "审阅\\udcff\n".encode()
    if exchange:
        assert model.path.read_bytes() == b"replacement"
    assert model.events == [
        "open", "sharing", "mode", "process", "duplicate", "crt", "wrapper", "seek", "truncate",
        "write", "flush", "wrapper-close", "fd-close", "native-close",
    ]
    assert model.closes == ["fd", "original"]
    assert {p.name for p in model.path.parent.iterdir()} == ({"workflow.yml", "retained"} if exchange else {"workflow.yml"})


@pytest.mark.parametrize("interrupt", [False, True])
@pytest.mark.parametrize("failure", [
    "open", "sharing", "mode", "process", "duplicate", "crt", "wrapper", "seek", "truncate",
    "write", "flush", "wrapper-close", "fd-close", "native-close", "duplicate-close",
])
def test_windows_snapshot_pipeline_failure_ownership(windows_snapshot_io, failure, interrupt):
    model = windows_snapshot_io
    before = model.path.read_bytes()
    error = KeyboardInterrupt("snapshot boundary") if interrupt else OSError("snapshot boundary")
    model.failure, model.error = failure, error
    with pytest.raises(type(error)) as caught:
        handles._write_windows_snapshot(model.parent, "new snapshot")
    assert caught.value is error
    if failure == "duplicate-close":
        assert isinstance(caught.value.__context__, RuntimeError)
    stages = ["open", "sharing", "mode", "process", "duplicate", "crt", "wrapper", "seek", "truncate", "write", "flush"]
    if failure in stages[:9] or failure == "duplicate-close":
        assert model.path.read_bytes() == before
    elif failure == "write":
        assert model.path.read_bytes() == b"ne"  # published non-atomic failure behavior
    else:
        assert model.path.read_bytes() == b"new snapshot"
    expected = [] if failure in {"open", "sharing"} else ["original"]
    if failure in {"crt", "duplicate-close"}:
        expected.insert(0, "duplicate")
    elif "fd" in model.owned:
        expected.insert(0, "fd")
    assert model.closes == expected
    for fd in set(model.owned.values()):
        with pytest.raises(OSError) as closed:
            os.fstat(fd)
        assert closed.value.errno == errno.EBADF
    assert list(model.path.parent.iterdir()) == [model.path]


def test_windows_snapshot_real_wrapper_construction_failure(windows_snapshot_io, monkeypatch):
    model = windows_snapshot_io
    before = model.path.read_bytes()
    original = os.fdopen

    def partial(fd, *args, **kwargs):
        assert kwargs["closefd"] is False
        kwargs["encoding"] = "spec-kit-missing-codec"
        return original(fd, *args, **kwargs)

    monkeypatch.setattr(handles.os, "fdopen", partial)
    with pytest.raises(LookupError):
        handles._write_windows_snapshot(model.parent, "forbidden")
    gc.collect()
    assert model.path.read_bytes() == before
    assert "seek" not in model.events and "truncate" not in model.events
    assert model.closes == ["fd", "original"]


@pytest.mark.parametrize("role", ["fd", "original"])
def test_windows_snapshot_close_error_never_retries_reused_number(windows_snapshot_io, monkeypatch, role):
    model = windows_snapshot_io
    model.failure, model.error = ("fd-close" if role == "fd" else "native-close"), OSError("close failed")
    sentinel = []
    api = handles._windows_api()
    original = handles.os.close if role == "fd" else api.CloseHandle

    def closing(fd):
        try:
            return original(fd)
        except OSError:
            if fd == model.owned[role]:
                reused = os.open(os.devnull, os.O_WRONLY)
                assert reused == fd
                sentinel.append((reused, os.fstat(reused)))
            raise

    if role == "fd":
        monkeypatch.setattr(handles.os, "close", closing)
    else:
        monkeypatch.setattr(handles, "_windows_api", lambda: SimpleNamespace(CloseHandle=closing))
    try:
        with pytest.raises(OSError, match="close failed"):
            handles._write_windows_snapshot(model.parent, "written")
        assert model.path.read_bytes() == b"written"
        assert model.closes == ["fd", "original"]
        assert len(sentinel) == 1
        gc.collect()
        assert os.path.samestat(os.fstat(sentinel[0][0]), sentinel[0][1])
    finally:
        for fd, _ in sentinel:
            os.close(fd)


@pytest.mark.parametrize("mode", [stat.S_IFDIR, stat.S_IFLNK, stat.S_IFIFO])
def test_windows_snapshot_pipeline_refuses_nonregular_before_mutation(windows_snapshot_io, monkeypatch, mode):
    model = windows_snapshot_io
    before = model.path.read_bytes()
    monkeypatch.setattr(handles, "_windows_mode", lambda handle: mode)
    with pytest.raises(OSError, match="regular"):
        handles._write_windows_snapshot(model.parent, "forbidden")
    assert model.path.read_bytes() == before
    assert model.events == ["open", "sharing", "native-close"]
    assert model.closes == ["original"]


@pytest.mark.parametrize("platform", ["posix", "nt"])
def test_explicit_snapshot_dispatch_and_closed_refusal(tmp_path, monkeypatch, platform):
    with handles.RunArtifacts(tmp_path, "dispatch", create=True) as owner:
        calls = []
        with monkeypatch.context() as patch:
            patch.setattr(handles, "os", SimpleNamespace(**{**vars(os), "name": platform}))
            patch.setattr(handles, "_write_windows_snapshot", lambda parent, content: calls.append((parent, content)))
            patch.setattr(owner, "write_text", lambda *args, **kwargs: calls.append((args, kwargs)))
            owner.write_snapshot("snapshot")
            assert calls == ([(owner.handle, "snapshot")] if platform == "nt" else [
                (("workflow.yml", "snapshot"), {"mode": 0o666, "preserve_posix_mode": True}),
            ])
        owner.write_text("state.json", "{}")
        owner.append_text("log.jsonl", "first\n")
        owner.append_text("log.jsonl", "second\n")
        assert owner.read_text("state.json") == "{}"
        assert owner.read_text("log.jsonl") == "first\nsecond\n"
    with pytest.raises(ValueError, match="closed"):
        owner.write_snapshot("closed")


def _native_snapshot_security(handle):
    """Read the real object's DACL/control and ACE flags, without SDDL normalization."""
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    get = api.GetKernelObjectSecurity
    get.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    get.restype = wintypes.BOOL
    needed = wintypes.DWORD()
    get(handle, 4, None, 0, ctypes.byref(needed))
    assert needed.value, ctypes.get_last_error()
    descriptor = ctypes.create_string_buffer(needed.value)
    if not get(handle, 4, descriptor, len(descriptor), ctypes.byref(needed)):
        raise ctypes.WinError(ctypes.get_last_error())
    control, revision = ctypes.c_uint16(), wintypes.DWORD()
    query_control = api.GetSecurityDescriptorControl
    query_control.argtypes = [wintypes.LPVOID, ctypes.POINTER(ctypes.c_uint16), ctypes.POINTER(wintypes.DWORD)]
    query_control.restype = wintypes.BOOL
    assert query_control(descriptor, ctypes.byref(control), ctypes.byref(revision))
    present, defaulted, acl = wintypes.BOOL(), wintypes.BOOL(), ctypes.c_void_p()
    query_dacl = api.GetSecurityDescriptorDacl
    query_dacl.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL)]
    query_dacl.restype = wintypes.BOOL
    assert query_dacl(descriptor, ctypes.byref(present), ctypes.byref(acl), ctypes.byref(defaulted))
    assert present.value and acl.value
    header = ctypes.string_at(acl, 8)
    size, count = struct.unpack_from("<HH", header, 2)
    dacl = ctypes.string_at(acl, size)
    flags, offset = [], 8
    for _ in range(count):
        _, ace_flags, ace_size = struct.unpack_from("<BBH", dacl, offset)
        flags.append(ace_flags)
        offset += ace_size
    return descriptor.raw, control.value, dacl, flags


@pytest.fixture
def native_snapshot_security():
    if os.name != "nt":
        pytest.skip("Native Windows snapshot DACL behavior required")

    @contextmanager
    def secured(project, run_id):
        with handles.RunArtifacts(project, run_id, create=True) as owner:
            leaf = owner.path / "workflow.yml"
            if not leaf.exists():
                leaf.write_text("original snapshot", encoding="utf-8")
            # This parent is deliberately broader than the protected child.
            subprocess.run(["icacls", str(owner.path), "/grant", "*S-1-1-0:(OI)(CI)(M)"], check=True, capture_output=True)
            control = handles._open_windows_child(
                owner.handle, "workflow.yml", directory=False, access=0x60000, sharing=0x7,
            )
            before = _native_snapshot_security(control)
            try:
                yield owner, leaf, control
            finally:
                # Keep restoration authority in this test-owned handle, even
                # when the tested leaf subsequently denies WRITE_DAC.
                api = ctypes.WinDLL("advapi32", use_last_error=True)
                restore = api.SetKernelObjectSecurity
                restore.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID]
                restore.restype = wintypes.BOOL
                descriptor = ctypes.create_string_buffer(before[0])
                protection = 0x80000000 if before[1] & 0x1000 else 0x20000000
                try:
                    if not restore(control, 4 | protection, descriptor):
                        raise ctypes.WinError(ctypes.get_last_error())
                finally:
                    handles._windows_api().CloseHandle(control)

    return secured


@pytest.mark.skipif(os.name != "nt", reason="Native Windows snapshot DACL preservation")
@pytest.mark.parametrize("through_engine", [False, True])
@pytest.mark.parametrize("security_rights", [True, False])
def test_native_windows_snapshot_preserves_protected_dacl(
    tmp_path, monkeypatch, native_snapshot_security, through_engine, security_rights,
):
    from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine

    workflow = WorkflowEngine(tmp_path)
    original = WorkflowDefinition({"workflow": {"id": "native", "name": "Original"}, "steps": []})
    workflow.execute(original, run_id="native")
    with native_snapshot_security(tmp_path, "native") as (owner, leaf, control):
        user = subprocess.check_output(["whoami"], text=True).strip()
        subprocess.run(["icacls", str(leaf), "/inheritance:r", "/grant:r", f"{user}:(M)"], check=True, capture_output=True)
        if not security_rights:
            # OWNER RIGHTS suppresses implicit owner WRITE_DAC; M supplies data
            # writes but no security-setting authority. The retained fixture
            # handle is used only to restore the DACL after the observation.
            subprocess.run(["icacls", str(leaf), "/grant", "*S-1-3-4:(RC)"], check=True, capture_output=True)
            with pytest.raises(PermissionError):
                denied = handles._open_windows_child(owner.handle, "workflow.yml", directory=False, access=0x40000, sharing=0x7)
                handles._windows_api().CloseHandle(denied)
        before = _native_snapshot_security(control)
        identity = handles._windows_file_id(control)
        assert before[1] & 0x1000 and not any(flag & 0x10 for flag in before[3])
        files = {p.name for p in owner.path.iterdir()}
        original_writer = handles.borrowed_text_writer

        @contextmanager
        def observe(*args, **kwargs):
            import msvcrt
            if handles._windows_file_id(msvcrt.get_osfhandle(args[0])) == identity:
                assert {p.name for p in owner.path.iterdir()} == files
            with original_writer(*args, **kwargs) as stream:
                yield stream

        monkeypatch.setattr(handles, "borrowed_text_writer", observe)
        if through_engine:
            state = workflow.execute(WorkflowDefinition({
                "workflow": {"id": "native", "name": "Updated 审阅"}, "steps": [],
            }), run_id="native")
            assert state.load_definition().name == "Updated 审阅"
            assert state._artifacts.handle is None
        else:
            owner.write_snapshot("updated 审阅\n")
            assert leaf.read_text(encoding="utf-8") == "updated 审阅\n"
        after = _native_snapshot_security(control)
        assert after[:3] == before[:3]
        assert handles._windows_file_id(control) == identity
        assert {p.name for p in owner.path.iterdir()} == files
        # The snapshot-specific no-delete pin is released on completion.
        leaf.rename(owner.path / "released.yml")


@pytest.mark.skipif(os.name != "nt", reason="Native Windows snapshot write authorization")
def test_native_windows_snapshot_denial_has_no_later_effects(tmp_path, monkeypatch, native_snapshot_security):
    from specify_cli.workflows.engine import RunState, WorkflowDefinition, WorkflowEngine

    workflow = WorkflowEngine(tmp_path)
    observed = []
    enter = handles.RunArtifacts.__enter__

    def entered(owner):
        result = enter(owner)
        observed.append(owner)
        return result

    monkeypatch.setattr(handles.RunArtifacts, "__enter__", entered)
    definition = WorkflowDefinition({"workflow": {"id": "native", "name": "Original"}, "steps": []})
    workflow.execute(definition, run_id="native")
    with native_snapshot_security(tmp_path, "native") as (owner, leaf, control):
        subprocess.run(["icacls", str(leaf), "/deny", "*S-1-1-0:(WD)"], check=True, capture_output=True)
        before = {p.name: p.read_bytes() for p in owner.path.iterdir()}
        security = _native_snapshot_security(control)
        with pytest.raises(PermissionError):
            with leaf.open("w", encoding="utf-8"):
                pytest.fail("ordinary in-place write must be denied")
        sibling = owner.path / "parent-write-control"
        sibling.write_text("parent permits creation and deletion")
        sibling.unlink()  # only this fresh control leaf

        def forbidden(*args, **kwargs):
            pytest.fail("snapshot denial reached a later checkpoint, log, or step")

        monkeypatch.setattr(RunState, "save", forbidden)
        monkeypatch.setattr(RunState, "append_log", forbidden)
        monkeypatch.setattr(workflow, "_execute_steps", forbidden)
        with pytest.raises(PermissionError):
            workflow.execute(definition, run_id="native")
        assert {p.name: p.read_bytes() for p in owner.path.iterdir()} == before
        assert _native_snapshot_security(control)[:3] == security[:3]
        assert observed[-1].handle is None
        assert workflow._execution_state.get() is None


@pytest.mark.skipif(os.name != "nt", reason="Native Windows fresh snapshot inheritance")
def test_native_windows_fresh_snapshot_inherits_parent(tmp_path):
    with handles.RunArtifacts(tmp_path, "fresh", create=True) as owner:
        subprocess.run(["icacls", str(owner.path), "/grant", "*S-1-1-0:(OI)(CI)(M)"], check=True, capture_output=True)
        owner.write_snapshot("fresh 审阅\n")
        assert owner.read_snapshot() == "fresh 审阅\n"
        control = handles._open_windows_child(owner.handle, "workflow.yml", directory=False, access=0x20000, sharing=0x7)
        try:
            security = _native_snapshot_security(control)
            assert not security[1] & 0x1000
            assert any(flag & 0x10 for flag in security[3])
        finally:
            handles._windows_api().CloseHandle(control)
        assert {p.name for p in owner.path.iterdir()} == {"workflow.yml"}


@pytest.mark.skipif(os.name != "nt", reason="Native Windows snapshot leaf selection")
@pytest.mark.parametrize("kind", ["readonly", "directory", "symlink", "junction"])
def test_native_windows_snapshot_refuses_invalid_leaf(tmp_path, kind):
    from tests.workflows.test_subprocess_composition import symlink_or_skip

    target = tmp_path / "target"
    target.write_bytes(b"outside unchanged")
    with handles.RunArtifacts(tmp_path, "invalid", create=True) as owner:
        leaf = owner.path / "workflow.yml"
        if kind == "readonly":
            leaf.write_bytes(b"readonly unchanged")
            leaf.chmod(stat.S_IREAD)
        elif kind == "directory":
            leaf.mkdir()
        elif kind == "symlink":
            symlink_or_skip(leaf, target)
        else:
            import _winapi
            outside = tmp_path / "outside-directory"
            outside.mkdir()
            (outside / "sentinel").write_bytes(b"directory unchanged")
            _winapi.CreateJunction(str(outside), str(leaf))
        try:
            with pytest.raises(OSError):
                owner.write_snapshot("forbidden")
            assert target.read_bytes() == b"outside unchanged"
            assert {p.name for p in owner.path.iterdir()} == {"workflow.yml"}
            if kind == "readonly":
                assert leaf.read_bytes() == b"readonly unchanged"
            elif kind == "junction":
                assert (outside / "sentinel").read_bytes() == b"directory unchanged"
        finally:
            if kind == "readonly":
                leaf.chmod(stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.skipif(os.name != "nt", reason="Native Windows retained snapshot pins")
@pytest.mark.parametrize("level", ["project", "run", "leaf"])
@pytest.mark.parametrize("barrier", ["captured", "wrapper"])
@pytest.mark.parametrize("failure", [False, True])
def test_native_windows_snapshot_exchange_and_pin_release(tmp_path, monkeypatch, artifact_resources, level, barrier, failure):
    project = tmp_path / "project"
    project.mkdir()
    attempted = []
    with handles.RunArtifacts(project, "pins", create=True) as owner:
        leaf = owner.path / "workflow.yml"
        leaf.write_text("original", encoding="utf-8")
        selected = {"project": project, "run": owner.path, "leaf": leaf}[level]
        moved = tmp_path / "moved"
        original_open, original_writer = handles._open_windows_child, handles.borrowed_text_writer

        def exchange():
            with pytest.raises(OSError):
                selected.rename(moved)
            attempted.append(True)
            assert not moved.exists()

        def opening(parent, name, **kwargs):
            handle = original_open(parent, name, **kwargs)
            if name == "workflow.yml":
                try:
                    if barrier == "captured":
                        exchange()
                except BaseException:
                    handles._windows_api().CloseHandle(handle)
                    raise
            return handle

        @contextmanager
        def writer(*args, **kwargs):
            with original_writer(*args, **kwargs) as stream:
                if barrier == "wrapper":
                    exchange()
                if failure:
                    raise OSError("fixture pre-truncation failure")
                yield stream

        with monkeypatch.context() as patch:
            patch.setattr(handles, "_open_windows_child", opening)
            patch.setattr(handles, "borrowed_text_writer", writer)
            if failure:
                with pytest.raises(OSError, match="pre-truncation"):
                    owner.write_snapshot("updated")
            else:
                owner.write_snapshot("updated")
        assert attempted == [True]
        assert leaf.read_text(encoding="utf-8") == ("original" if failure else "updated")
        assert {p.name for p in owner.path.iterdir()} == {"workflow.yml"}
        if level == "leaf":
            selected.rename(moved)
    if level != "leaf":
        selected.rename(moved)
    assert moved.exists()
    assert artifact_resources and all(record["closes"] == 1 for record in artifact_resources)


@pytest.mark.parametrize("body_failure", [False, True])
def test_borrowed_text_writer_keeps_raw_descriptor(tmp_path, body_failure):
    fd = os.open(tmp_path / "borrowed", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        identity = os.fstat(fd)
        expected = (
            pytest.raises(RuntimeError, match="body failed")
            if body_failure
            else nullcontext()
        )
        with expected:
            with handles.borrowed_text_writer(fd) as stream:
                stream.write("你好")
                if body_failure:
                    raise RuntimeError("body failed")
        assert stream.closed
        assert os.path.samestat(os.fstat(fd), identity)
        os.lseek(fd, 0, os.SEEK_SET)
        assert os.read(fd, 100) == "你好".encode("utf-8")
    finally:
        os.close(fd)
    sentinel = os.open(tmp_path / "sentinel", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if sentinel != fd:
            os.dup2(sentinel, fd)
        identity = os.fstat(fd)
        del stream
        gc.collect()
        assert os.path.samestat(os.fstat(fd), identity)
    finally:
        if sentinel != fd:
            os.close(fd)
        os.close(sentinel)


def test_borrowed_writer_real_partial_io_open_construction(tmp_path):
    # A fresh child contains the audit hook. The owning control proves this
    # codec failure occurs after raw construction, not before opening the fd.
    result = _stdio_child(
        """
import gc, io
events = []
sys.addaudithook(lambda event, args: events.append(args[0]) if event == 'open' else None)
for borrowed in (False, True):
    fd = os.open(sys.argv[2], os.O_CREAT | os.O_RDWR, 0o600)
    identity = os.fstat(fd)
    try:
        if borrowed:
            with handles.borrowed_text_writer(fd, encoding='spec-kit-missing-codec'):
                raise AssertionError('construction should fail')
        else:
            io.open(fd, 'w', encoding='spec-kit-missing-codec', closefd=True)
    except LookupError:
        pass
    else:
        raise AssertionError('codec lookup unexpectedly succeeded')
    assert fd in events, events
    events.clear()
    gc.collect()
    if borrowed:
        assert os.path.samestat(os.fstat(fd), identity)
        os.close(fd)
    else:
        try: os.fstat(fd)
        except OSError: pass
        else: raise AssertionError('owning partial construction did not close')
""",
        str(tmp_path / "partial"),
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")


@pytest.mark.parametrize("kind", ["same", "alias", "different", "file", "missing"])
def test_installation_directory_identity_uses_os_objects(tmp_path, kind):
    from tests.workflows.test_subprocess_composition import symlink_or_skip

    expected = tmp_path / "expected"
    expected.mkdir()
    actual = expected
    if kind == "alias":
        actual = tmp_path / "alias"
        symlink_or_skip(actual, expected, directory=True)
    elif kind == "different":
        actual = tmp_path / "different"
        actual.mkdir()
    elif kind == "file":
        actual = tmp_path / "file"
        actual.write_text("file")
        expected = actual
    elif kind == "missing":
        actual = tmp_path / "missing"
    assert handles.installation_directory_exists(actual) == (
        kind not in {"file", "missing"}
    )
    if kind == "missing":
        with pytest.raises(FileNotFoundError):
            handles.same_installation_directory(actual, expected)
    else:
        assert handles.same_installation_directory(actual, expected) == (
            kind != "file" and os.path.samefile(actual, expected)
        )


def test_installation_directory_errors_remain_native(tmp_path, monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError("metadata denied")

    monkeypatch.setattr(Path, "stat", denied)
    monkeypatch.setattr(Path, "is_dir", denied)
    for operation in (
        lambda: handles.installation_directory_exists(tmp_path),
        lambda: handles.same_installation_directory(tmp_path, tmp_path),
    ):
        with pytest.raises(PermissionError, match="metadata denied"):
            operation()


def _stdio_child(code, *args, input=b"controller input"):
    bootstrap = Path(handles.__file__).parent / "workflows/_subprocess_bootstrap.py"
    load = """
import importlib.util, os, sys
class ApplicationGuard:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith('specify_cli') or fullname in {'yaml', 'typer', 'rich', '_ctypes'}:
            raise AssertionError('application/native dependency imported before stdio: ' + fullname)
sys.meta_path.insert(0, ApplicationGuard())
spec = importlib.util.spec_from_file_location('owned_bootstrap', sys.argv[1])
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)
handles = bootstrap._load_handles()
assert 'specify_cli' not in sys.modules
"""
    return subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", load + code, str(bootstrap), *args],
        input=input,
        capture_output=True,
        timeout=15,
    )


@pytest.mark.parametrize("outcome", ["normal", "error", "cancel", "closed"])
def test_worker_stdio_owns_only_its_resources_in_real_child(outcome):
    result = _stdio_child(
        """
import errno, io, stat
from types import SimpleNamespace
previous = sys.stdin, sys.stdout, sys.stderr
stderr_identity = os.fstat(2)
pipe_fds, closes = [], []
def pipe():
    pair = os.pipe(); pipe_fds.extend(pair); return pair
def close(fd):
    closes.append(fd); os.close(fd)
model = SimpleNamespace(**vars(os))
model.pipe, model.close = pipe, close
handles.os = model
reused = None
try:
    with handles.worker_stdio() as control:
        incoming_fd, outgoing_fd = control.incoming.fileno(), control.outgoing.fileno()
        assert not os.get_inheritable(incoming_fd) and not os.get_inheritable(outgoing_fd)
        assert isinstance(control.incoming, io.FileIO) and isinstance(control.outgoing, io.FileIO)
        assert control.incoming.read() == b'controller input'
        assert not stat.S_ISCHR(os.fstat(0).st_mode), 'workload stdin is a character device'
        assert not os.isatty(0) and not sys.stdin.isatty()
        assert os.read(0, 1) == b''
        assert sys.stdin.read() == ''
        assert len(pipe_fds) == 2 and all(closes.count(fd) == 1 for fd in pipe_fds)
        for fd in pipe_fds:
            try: os.fstat(fd)
            except OSError as error: assert error.errno == errno.EBADF
            else: raise AssertionError('temporary EOF endpoint leaked')
        temporary_reuse = os.open(os.devnull, os.O_RDONLY)
        assert temporary_reuse in pipe_fds
        assert all(stream.encoding == 'utf-8' for stream in (sys.stdin, sys.stdout, sys.stderr))
        assert sys.stdout.line_buffering and sys.stderr.line_buffering
        control.outgoing.write(b'CONTROL')
        print('python-out')
        print('python-err', file=sys.stderr)
        os.write(1, b'native-out\\n')
        os.write(2, b'native-err\\n')
        if sys.argv[2] == 'error': raise RuntimeError('body failure')
        if sys.argv[2] == 'cancel': raise KeyboardInterrupt
        if sys.argv[2] == 'closed':
            control.incoming.close()
            reused = os.open(os.devnull, os.O_RDONLY)
            assert reused == incoming_fd
            control.outgoing.close()
except BaseException as error:
    assert (sys.argv[2] == 'error' and isinstance(error, RuntimeError)) or (sys.argv[2] == 'cancel' and isinstance(error, KeyboardInterrupt))
assert (sys.stdin, sys.stdout, sys.stderr) == previous
assert all(not stream.closed for stream in previous)
assert os.path.samestat(os.fstat(2), stderr_identity)
assert control.incoming.closed and control.outgoing.closed
assert all(closes.count(fd) == 1 for fd in pipe_fds)
os.fstat(temporary_reuse)
os.close(temporary_reuse)
for fd in (incoming_fd, outgoing_fd):
    if fd == reused: continue
    try: os.fstat(fd)
    except OSError as error: assert error.errno == errno.EBADF
    else: raise AssertionError('owned descriptor leaked')
if reused is not None:
    os.fstat(reused)
    os.close(reused)
for fd in (0, 1, 2): os.fstat(fd)
assert sys.stdin.read() == ''
print('after-context')
""",
        outcome,
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert result.stdout == b"CONTROL"
    for text in (
        b"python-out",
        b"python-err",
        b"native-out",
        b"native-err",
        b"after-context",
    ):
        assert text in result.stderr


def test_worker_stdio_helper_inherits_noninteractive_eof():
    result = _stdio_child(
        """
import subprocess
with handles.worker_stdio() as control:
    assert control.incoming.read() == b'controller input'
    helper = subprocess.run(
        [sys.executable, '-I', '-S', '-B', '-c',
         "import os, stat, sys; "
         "assert not stat.S_ISCHR(os.fstat(0).st_mode), 'helper stdin is a character device'; "
         "assert not os.isatty(0) and not sys.stdin.isatty(); "
         "assert os.read(0, 1) == b''; assert sys.stdin.read() == ''; "
         "print('helper-eof'); os.write(2, b'helper-stderr')"],
        timeout=5,
    )
    assert helper.returncode == 0, helper.returncode
    control.outgoing.write(b'CONTROL')
"""
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert result.stdout == b"CONTROL"
    assert b"helper-eof" in result.stderr and b"helper-stderr" in result.stderr


@pytest.mark.parametrize(
    "failure",
    [
        "dup-first",
        "dup-second",
        "inherit-first",
        "inherit-second",
        "fdopen-first",
        "fdopen-second",
        "pipe-create",
        "pipe-writer-close",
        "eof-dup",
        "pipe-reader-close",
        "diagnostic-dup",
        "text-stdin",
        "text-stdout",
        "text-stderr",
        "binary",
    ],
)
def test_worker_stdio_partial_initialization_closes_owned_descriptors(failure):
    result = _stdio_child(
        """
import builtins, errno
from types import SimpleNamespace
failure = sys.argv[2]
previous = sys.stdin, sys.stdout, sys.stderr
owned, calls, pipe_fds, closes = [], {}, [], []
reused = None
standard = [os.fstat(fd) for fd in (0, 1, 2)]
original = {name: getattr(os, name) for name in ('dup', 'set_inheritable', 'fdopen', 'pipe', 'close', 'dup2')}
real_open = builtins.open
primary = OSError(errno.EIO, 'injected setup failure')
def tick(name):
    calls[name] = calls.get(name, 0) + 1
    return calls[name]
def fail(): raise primary
def dup(fd):
    index = tick('dup')
    if failure == ('dup-first' if index == 1 else 'dup-second'): fail()
    value = original['dup'](fd); owned.append(value); return value
def inherit(fd, value):
    index = tick('inherit')
    if failure == ('inherit-first' if index == 1 else 'inherit-second'): fail()
    return original['set_inheritable'](fd, value)
def fdopen(fd, *args, **kwargs):
    index = tick('fdopen')
    if failure == ('fdopen-first' if index == 1 else 'fdopen-second'): fail()
    return original['fdopen'](fd, *args, **kwargs)
def pipe():
    if failure == 'pipe-create': fail()
    pair = original['pipe'](); owned.extend(pair); pipe_fds.extend(pair); return pair
def close(fd):
    global reused
    if fd in pipe_fds: closes.append(fd)
    original['close'](fd)
    if pipe_fds and failure == ('pipe-reader-close' if fd == pipe_fds[0] else 'pipe-writer-close'):
        # Model a completed close that reports failure, then reuse its number.
        # Cleanup must not retry that uncertain numeric descriptor.
        reused = os.open(os.devnull, os.O_RDONLY)
        assert reused == fd
        fail()
def dup2(source, target):
    if failure == ('eof-dup' if target == 0 else 'diagnostic-dup'): fail()
    return original['dup2'](source, target)
def text(fd, *args, **kwargs):
    if failure == {0: 'text-stdin', 1: 'text-stdout', 2: 'text-stderr'}[fd]: fail()
    return real_open(fd, *args, **kwargs)
model = SimpleNamespace(**vars(os))
model.dup, model.set_inheritable, model.fdopen = dup, inherit, fdopen
model.pipe, model.close, model.dup2 = pipe, close, dup2
handles.os = model
handles.open = text
if failure == 'binary':
    model.name, model.O_BINARY = 'nt', 0x8000
    sys.modules['msvcrt'] = SimpleNamespace(setmode=lambda *args: fail())
try:
    with handles.worker_stdio(): raise AssertionError('setup must fail')
except OSError as error:
    assert error is primary
assert (sys.stdin, sys.stdout, sys.stderr) == previous
assert all(not stream.closed for stream in previous)
assert all(closes.count(fd) == 1 for fd in pipe_fds), closes
for fd in owned:
    if fd == reused: continue
    try: os.fstat(fd)
    except OSError as error: assert error.errno == errno.EBADF
    else: raise AssertionError('partial setup leaked descriptor')
for fd in (0, 1, 2): os.fstat(fd)
assert os.path.samestat(os.fstat(2), standard[2])
if failure in {'dup-first', 'dup-second', 'inherit-first', 'inherit-second', 'fdopen-first', 'fdopen-second', 'binary', 'pipe-create', 'pipe-writer-close', 'eof-dup'}:
    assert all(os.path.samestat(os.fstat(fd), standard[fd]) for fd in (0, 1, 2))
else:
    assert not os.isatty(0) and os.read(0, 1) == b''
if reused is not None:
    os.fstat(reused)
    os.close(reused)
""",
        failure,
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert result.stdout == b""


@pytest.mark.parametrize("fd", [0, 1, 2])
def test_worker_stdio_closed_standard_descriptor_fails_before_duplication(fd):
    result = _stdio_child(
        """
import errno
os.close(int(sys.argv[2]))
def forbidden(*args): raise AssertionError('must validate before allocating')
handles.os.dup = forbidden
try:
    with handles.worker_stdio(): raise AssertionError('closed stdio accepted')
except OSError as error:
    assert error.errno == errno.EBADF
""",
        str(fd),
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")


def test_worker_stdio_windows_binary_mode_model():
    result = _stdio_child("""
from types import SimpleNamespace
model = SimpleNamespace(**vars(os))
model.name, model.O_BINARY = 'nt', 0x8000
handles.os = model
binary = []
sys.modules['msvcrt'] = SimpleNamespace(setmode=lambda fd, mode: binary.append((fd, mode)))
with handles.worker_stdio() as control:
    assert binary == [(control.incoming.fileno(), 0x8000), (control.outgoing.fileno(), 0x8000)]
    assert all(not os.get_inheritable(fd) for fd, mode in binary)
    control.outgoing.write(b'binary')
""")
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert result.stdout == b"binary"


@pytest.mark.parametrize("directory", [False, True])
@pytest.mark.parametrize("pin", [False, True])
@pytest.mark.parametrize(
    "outcome",
    [
        "success",
        "reparse",
        "wrong-type",
        "query-failure",
        "body-failure",
        "open-failure",
    ],
)
def test_windows_handle_flags_validation_and_cleanup(
    monkeypatch, directory, pin, outcome
):
    calls = []

    def create(*args):
        calls.append(("open", args))
        return ctypes.c_void_p(-1).value if outcome == "open-failure" else 123

    def info(handle, kind, buffer, size):
        assert handle == 123 and kind == 9
        attributes = 0x10 if directory else 0
        if outcome == "reparse":
            attributes |= 0x400
        if outcome == "wrong-type":
            attributes ^= 0x10
        buffer._obj.attributes = attributes
        return outcome != "query-failure"

    def close(handle):
        calls.append(("close", handle))
        return True

    # Real ctypes functions accept signature attributes; plain Python functions
    # do too, allowing this contract to run without loading a Windows DLL.
    kernel = SimpleNamespace(
        CreateFileW=create, GetFileInformationByHandleEx=info, CloseHandle=close
    )
    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: kernel, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(
        ctypes,
        "WinError",
        lambda code: PermissionError(code, "handle denied"),
        raising=False,
    )

    def use():
        with _windows_handle(Path("selected"), directory=directory, pin=pin) as handle:
            assert handle == 123
            assert calls == [calls[0]]
            if outcome == "body-failure":
                raise RuntimeError("body failed")

    if outcome == "success":
        use()
    elif outcome == "body-failure":
        with pytest.raises(RuntimeError, match="body failed"):
            use()
    else:
        with pytest.raises(OSError) as exc:
            use()
        if outcome in ("reparse", "wrong-type"):
            assert exc.value.errno == (
                errno.ELOOP if outcome == "reparse" else errno.EINVAL
            )
    args = calls[0][1]
    assert args == (
        "selected",
        (0x81 if directory else 0x80000000) if pin else 0x80,
        0x3 if pin else 0x7,
        None,
        3,
        0x00200000 | 0x02000000,
        None,
    )
    assert calls[1:] == ([] if outcome == "open-failure" else [("close", 123)])


@pytest.mark.parametrize("failure", [False, True])
def test_windows_file_identity_uses_full_volume_and_file_id(monkeypatch, failure):
    def info(handle, kind, buffer, size):
        assert handle == 0x1FFFFFFFF and kind == 18 and size == 24
        buffer._obj.volume = 0x1FFFFFFFF
        buffer._obj.file_id[:] = bytes(range(16))
        return not failure

    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        lambda *args, **kwargs: SimpleNamespace(GetFileInformationByHandleEx=info),
        raising=False,
    )
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(
        ctypes,
        "WinError",
        lambda code: PermissionError(code, "identity denied"),
        raising=False,
    )
    if failure:
        with pytest.raises(PermissionError, match="identity denied"):
            _windows_file_id(0x1FFFFFFFF)
    else:
        assert _windows_file_id(0x1FFFFFFFF) == _WindowsFileIdentity(
            "fileid128", 0x1FFFFFFFF, bytes(range(16))
        )
    assert info.argtypes == [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    assert info.restype is wintypes.BOOL


@pytest.fixture
def identity_kernel(monkeypatch):
    state = SimpleNamespace(
        extended_error=87,
        legacy_error=0,
        last_error=0,
        filesystem="FAT32",
        volume=0xABCDEF12,
        index=0x123456789ABCDEF,
        zero_extended=False,
    )
    calls = []

    def extended(handle, kind, output, size):
        assert handle == 0x1FFFFFFFF and kind == 18 and size == 24
        calls.append("extended")
        if state.extended_error:
            state.last_error = state.extended_error
            return False
        output._obj.volume = state.volume
        output._obj.file_id[:] = bytes(16) if state.zero_extended else bytes(range(16))
        return True

    def legacy(handle, output):
        assert handle == 0x1FFFFFFFF
        assert ctypes.sizeof(output._obj) == 52
        calls.append("legacy")
        if state.legacy_error:
            state.last_error = state.legacy_error
            return False
        output._obj.volume = state.volume
        output._obj.index_high = state.index >> 32
        output._obj.index_low = state.index & 0xFFFFFFFF
        return True

    def native_error(code):
        error = OSError(
            errno.EACCES if code == 5 else errno.ENOTSUP, f"native error {code}"
        )
        error.winerror = code
        return error

    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        lambda *args, **kwargs: SimpleNamespace(
            GetFileInformationByHandleEx=extended,
            GetFileInformationByHandle=legacy,
        ),
        raising=False,
    )
    monkeypatch.setattr(
        ctypes, "get_last_error", lambda: state.last_error, raising=False
    )
    monkeypatch.setattr(ctypes, "WinError", native_error, raising=False)
    monkeypatch.setattr(
        handles, "_windows_filesystem", lambda _: state.filesystem, raising=False
    )
    return state, calls


@pytest.mark.parametrize("unsupported", [1, 50, 87])
@pytest.mark.parametrize("filesystem", ["FAT", "FAT32", "exFAT", "NTFS"])
def test_windows_identity_falls_back_only_for_supported_legacy_filesystems(
    identity_kernel, unsupported, filesystem
):
    state, calls = identity_kernel
    state.extended_error = unsupported
    state.filesystem = filesystem
    identity = _windows_file_id(0x1FFFFFFFF)
    assert identity.kind == "legacy64"
    assert identity.volume == state.volume
    assert identity.file_id == state.index.to_bytes(8, "little")
    assert calls == ["extended", "legacy"]


@pytest.mark.parametrize("error_code", [5, 6, 32])
def test_windows_identity_does_not_hide_unrelated_native_errors(
    identity_kernel, error_code
):
    state, calls = identity_kernel
    state.extended_error = error_code
    with pytest.raises(OSError) as raised:
        _windows_file_id(0x1FFFFFFFF)
    assert raised.value.winerror == error_code
    assert calls == ["extended"]


@pytest.mark.parametrize("filesystem", ["ReFS", "unknown"])
def test_windows_identity_rejects_unreliable_legacy_scheme(identity_kernel, filesystem):
    state, calls = identity_kernel
    state.filesystem = filesystem
    with pytest.raises(OSError, match="legacy.*identity"):
        _windows_file_id(0x1FFFFFFFF)
    assert calls == ["extended"]


@pytest.mark.parametrize("scheme", ["legacy64", "fileid128"])
def test_windows_identity_uses_selected_scheme_without_renegotiating(
    identity_kernel, scheme
):
    state, calls = identity_kernel
    state.extended_error = 0
    identity = _windows_file_id(0x1FFFFFFFF, kind=scheme)
    assert identity.kind == scheme
    assert calls == (["legacy"] if scheme == "legacy64" else ["extended"])


def test_windows_identity_selected_extended_scheme_does_not_downgrade(identity_kernel):
    state, calls = identity_kernel
    with pytest.raises(OSError) as raised:
        _windows_file_id(0x1FFFFFFFF, kind="fileid128")
    assert raised.value.winerror == state.extended_error
    assert calls == ["extended"]


@pytest.mark.parametrize("invalid", [False, True])
def test_windows_filesystem_query_is_handle_relative_and_preserves_abi(
    monkeypatch, invalid
):
    from specify_cli import _windows_abi as abi

    def query(handle, status, output, size, kind):
        assert handle == 0x1FFFFFFFF and size == 536 and kind == 5
        assert isinstance(status._obj, abi._IoStatusBlock)
        name = "exFAT".encode("utf-16-le")
        output._obj.name_length = 1 if invalid else len(name)
        ctypes.memmove(output._obj.name, name, len(name))
        return 0

    def dos_error(status):
        pytest.fail("A successful native query must not query an error")

    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        lambda *args: SimpleNamespace(
            NtQueryVolumeInformationFile=query,
            RtlNtStatusToDosError=dos_error,
        ),
        raising=False,
    )
    if invalid:
        with pytest.raises(OSError, match="Invalid filesystem name"):
            handles._windows_filesystem(0x1FFFFFFFF)
    else:
        assert handles._windows_filesystem(0x1FFFFFFFF) == "exFAT"
    assert query.argtypes == [
        wintypes.HANDLE,
        abi._IoStatusBlockPointer,
        wintypes.LPVOID,
        ctypes.c_uint32,
        ctypes.c_int,
    ]
    assert query.restype is ctypes.c_int32


def test_windows_filesystem_query_preserves_native_failure(monkeypatch):
    def query(*args):
        return -1

    def dos_error(status):
        assert status == -1
        return 5

    def win_error(code):
        assert code == 5
        error = PermissionError("volume query denied")
        error.winerror = code
        return error

    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        lambda *args: SimpleNamespace(
            NtQueryVolumeInformationFile=query,
            RtlNtStatusToDosError=dos_error,
        ),
        raising=False,
    )
    monkeypatch.setattr(ctypes, "WinError", win_error, raising=False)
    with pytest.raises(PermissionError, match="volume query denied"):
        handles._windows_filesystem(123)


def test_windows_identity_zero_extended_id_uses_reliable_legacy_identity(
    identity_kernel,
):
    state, calls = identity_kernel
    state.extended_error = 0
    state.zero_extended = True
    identity = _windows_file_id(0x1FFFFFFFF)
    assert identity.kind == "legacy64"
    assert calls == ["extended", "legacy"]


def test_windows_identity_zero_legacy_id_is_not_accepted(identity_kernel):
    state, calls = identity_kernel
    state.index = 0
    with pytest.raises(OSError, match="identity"):
        _windows_file_id(0x1FFFFFFFF)
    assert calls == ["extended", "legacy"]


def test_windows_identity_legacy_query_error_remains_native(identity_kernel):
    state, _ = identity_kernel
    state.legacy_error = 5
    with pytest.raises(OSError) as raised:
        _windows_file_id(0x1FFFFFFFF)
    assert raised.value.winerror == 5


@pytest.mark.parametrize("failure", [None, "duplicate", "convert", "stat"])
def test_windows_stat_preserves_borrowed_handle_and_closes_duplicate(
    tmp_path, monkeypatch, failure
):
    expected = tmp_path.stat()
    closed = []

    def duplicate(source_process, handle, target_process, access, inherit, options):
        assert source_process == target_process == 0x1FFFFFFFF
        assert handle == 0x2FFFFFFFF
        assert access == 0 and inherit is False and options == 2
        if failure == "duplicate":
            raise OSError("duplicate failed")
        return 456

    def convert(handle, flags):
        assert handle == 456 and flags == 128
        if failure == "convert":
            raise OSError("convert failed")
        return 789

    def fstat(fd):
        assert fd == 789
        if failure == "stat":
            raise OSError("stat failed")
        return expected

    monkeypatch.setitem(
        sys.modules,
        "_winapi",
        SimpleNamespace(
            GetCurrentProcess=lambda: 0x1FFFFFFFF,
            DuplicateHandle=duplicate,
            DUPLICATE_SAME_ACCESS=2,
            CloseHandle=lambda handle: closed.append(("handle", handle)),
        ),
    )
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(open_osfhandle=convert))
    monkeypatch.setattr(
        handles,
        "os",
        SimpleNamespace(
            O_RDONLY=0,
            O_NOINHERIT=128,
            fstat=fstat,
            close=lambda fd: closed.append(("fd", fd)),
        ),
    )
    if failure:
        with pytest.raises(OSError, match=f"{failure} failed"):
            _windows_stat(0x2FFFFFFFF)
    else:
        assert _windows_stat(0x2FFFFFFFF) is expected
    assert (
        closed
        == {
            None: [("fd", 789)],
            "duplicate": [],
            "convert": [("handle", 456)],
            "stat": [("fd", 789)],
        }[failure]
    )


@pytest.mark.skipif(os.name != "nt", reason="Native Windows directory-handle metadata")
def test_native_windows_stat_matches_path_metadata_without_closing_reference(tmp_path):
    with _windows_handle(tmp_path, directory=True, pin=False) as handle:
        identity = _windows_file_id(handle)
        assert os.path.samestat(tmp_path.stat(), _windows_stat(handle))
        assert _windows_file_id(handle) == identity


@pytest.mark.skipif(os.name != "nt", reason="Native Windows legacy identity APIs")
@pytest.mark.parametrize("recursive", [False, True])
@pytest.mark.parametrize("allow", [False, True])
def test_native_windows_delete_uses_legacy_identity_when_extended_query_is_unsupported(
    tmp_path, monkeypatch, recursive, allow
):
    parent = tmp_path / "tree/nested"
    parent.mkdir(parents=True)
    (parent / "victim").write_text("selected")
    native = handles._windows_api()
    win_dll = ctypes.WinDLL
    extended_queries = []

    def query(handle, kind, output, size):
        if kind == 18:
            extended_queries.append(handle)
            ctypes.set_last_error(87)
            return False
        return native.GetFileInformationByHandleEx(handle, kind, output, size)

    kernel = SimpleNamespace(
        CreateFileW=native.CreateFileW,
        CloseHandle=native.CloseHandle,
        GetFileInformationByHandleEx=query,
        GetFileInformationByHandle=native.GetFileInformationByHandle,
        SetFileInformationByHandle=native.SetFileInformationByHandle,
        DeviceIoControl=native.DeviceIoControl,
    )

    def load(name, *args, **kwargs):
        return kernel if name == "kernel32" else win_dll(name, *args, **kwargs)

    monkeypatch.setattr(ctypes, "WinDLL", load)
    with FileHelper(tmp_path, allow_symlinks=allow) as files:
        assert files._windows_root_id is not None
        assert files._windows_root_id.kind == "legacy64"
        files.delete("tree" if recursive else "tree/nested/victim", recursive=recursive)
    assert len(extended_queries) == 1
    assert not (parent / "victim").exists()


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX startup must not require Windows ctypes support"
)
@pytest.mark.parametrize("operation", ["help", "files"])
def test_posix_usage_without_optional_ctypes(tmp_path, operation):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys

class NoCtypes:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "_ctypes":
            raise ModuleNotFoundError("optional _ctypes unavailable", name="_ctypes")

for name in tuple(sys.modules):
    if name == "_ctypes" or name == "ctypes" or name.startswith("ctypes."):
        sys.modules.pop(name)
sys.meta_path.insert(0, NoCtypes())

if sys.argv[1] == "help":
    from specify_cli import main
    sys.argv = ["specify", "--help"]
    main()
else:
    from pathlib import Path
    from specify_cli.file_helper import FileHelper

    root = Path(sys.argv[2])
    for allow in (False, True):
        files = FileHelper(root, allow_symlinks=allow)
        files.mkdir("nested")
        files.create_text("nested/file", "inside")
        assert files.read_text("nested/file") == "inside"
        files.write_text("nested/file", "updated")
        if allow:
            files.symlink("file", "nested/alias")
            assert files.read_text("nested/alias") == "updated"
        files.delete("nested", recursive=True)
    assert "specify_cli._windows_abi" not in sys.modules
    assert "_ctypes" not in sys.modules
""",
            operation,
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    if operation == "help":
        assert "Usage" in result.stdout


@pytest.mark.parametrize("failure", [None, "duplicate", "convert", "body"])
def test_windows_read_fd_duplicates_and_closes_only_its_owned_handle(
    tmp_path, monkeypatch, failure
):
    selected = tmp_path / "file"
    selected.write_bytes(b"inside")
    original = os.open(selected, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    duplicates = []
    closed_handles = []

    def duplicate(source_process, handle, target_process, access, inherit, options):
        assert (source_process, handle, target_process, access, inherit, options) == (
            7,
            original,
            7,
            0,
            False,
            2,
        )
        if failure == "duplicate":
            raise OSError("injected duplicate failure")
        fd = os.dup(handle)
        duplicates.append(fd)
        return fd

    def convert(handle, flags):
        assert handle == duplicates[-1]
        assert flags == 0x8000
        if failure == "convert":
            raise OSError("injected conversion failure")
        return handle

    def close(handle):
        closed_handles.append(handle)
        os.close(handle)

    monkeypatch.setitem(
        sys.modules,
        "_winapi",
        SimpleNamespace(
            GetCurrentProcess=lambda: 7,
            DuplicateHandle=duplicate,
            DUPLICATE_SAME_ACCESS=2,
            CloseHandle=close,
        ),
    )
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(open_osfhandle=convert))
    monkeypatch.setattr(
        _file_handles,
        "os",
        SimpleNamespace(
            O_RDONLY=0,
            O_BINARY=0x8000,
            close=os.close,
        ),
    )
    try:
        if failure:
            with pytest.raises(OSError, match="injected"):
                with _file_handles.windows_read_fd(original):
                    raise OSError("injected body failure")
        else:
            with _file_handles.windows_read_fd(original) as fd:
                assert os.read(fd, 6) == b"inside"
                assert not os.get_inheritable(fd)
        assert closed_handles == (duplicates if failure == "convert" else [])
        assert os.fstat(original).st_size == 6
        for fd in duplicates:
            with pytest.raises(OSError):
                os.fstat(fd)
    finally:
        os.close(original)


def _set_windows_symlink_reparse(
    path: Path,
    target: Path,
    *,
    junction: bool = False,
    access: int = 0x40000000,
) -> None:
    import ctypes
    from ctypes import wintypes
    import _winapi

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    control = kernel.DeviceIoControl
    control.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    control.restype = wintypes.BOOL
    template = target.with_name("reparse-template")
    if junction:
        _winapi.CreateJunction(str(target), str(template))
    else:
        template.symlink_to(target)
    try:
        buffer = ctypes.create_string_buffer(16 * 1024)
        returned = wintypes.DWORD()
        source = _winapi.CreateFile(str(template), 0, 0x7, 0, 3, 0x02200000, 0)
        try:
            if not control(
                source,
                0x900A8,
                None,
                0,
                buffer,
                len(buffer),
                ctypes.byref(returned),
                None,
            ):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            _winapi.CloseHandle(source)
        handle = _winapi.CreateFile(str(path), access, 0x7, 0, 3, 0x02200000, 0)
        try:
            if not control(
                handle,
                0x900A4,
                buffer,
                returned.value,
                None,
                0,
                ctypes.byref(returned),
                None,
            ):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            _winapi.CloseHandle(handle)
    finally:
        if junction:
            template.rmdir()
        else:
            template.unlink()


@pytest.mark.parametrize("failure", [None, "get", "set"])
@pytest.mark.parametrize("junction", [False, True])
def test_reparse_fixture_copies_native_buffer_and_cleans_up(
    tmp_path, monkeypatch, failure, junction
):
    import ctypes
    from ctypes import wintypes

    target = tmp_path / "outside"
    target.write_bytes(b"outside")
    if not junction:
        probe = tmp_path / "probe"
        try:
            probe.symlink_to(target)
        except (NotImplementedError, OSError) as exc:
            pytest.skip(f"Symlink creation unavailable: {exc}")
        probe.unlink()
    opened = []
    closed = []
    payload = b"OS-generated reparse buffer"

    def create(path, access, sharing, security, disposition, flags, template):
        assert (sharing, security, disposition, flags, template) == (
            7,
            0,
            3,
            0x02200000,
            0,
        )
        assert access == (0 if not opened else 0x100 if junction else 0x40000000)
        opened.append(len(opened) + 1)
        return opened[-1]

    class Control:
        def __call__(
            self,
            handle,
            code,
            source,
            source_size,
            destination,
            size,
            returned,
            overlapped,
        ):
            if code == 0x900A8:
                assert handle == 1 and source is None and source_size == 0
                if failure == "get":
                    return False
                ctypes.memmove(destination, payload, len(payload))
                ctypes.cast(returned, ctypes.POINTER(wintypes.DWORD))[0] = len(payload)
            else:
                assert code == 0x900A4 and handle == 2
                assert ctypes.string_at(source, source_size) == payload
                if failure == "set":
                    return False
            return True

    monkeypatch.setitem(
        sys.modules,
        "_winapi",
        SimpleNamespace(
            CreateFile=create,
            CloseHandle=closed.append,
            CreateJunction=lambda target, path: Path(path).mkdir(),
        ),
    )
    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        lambda *args, **kwargs: SimpleNamespace(DeviceIoControl=Control()),
        raising=False,
    )
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(
        ctypes,
        "WinError",
        lambda code: OSError("injected native failure"),
        raising=False,
    )
    if failure:
        with pytest.raises(OSError, match="injected native failure"):
            _set_windows_symlink_reparse(
                tmp_path / "file",
                target,
                junction=junction,
                access=0x100 if junction else 0x40000000,
            )
    else:
        _set_windows_symlink_reparse(
            tmp_path / "file",
            target,
            junction=junction,
            access=0x100 if junction else 0x40000000,
        )
    assert closed == opened
    assert not (tmp_path / "reparse-template").is_symlink()
    assert not (tmp_path / "reparse-template").exists()


@pytest.mark.skipif(os.name != "nt", reason="Native Windows reparse changes required")
@pytest.mark.parametrize("allow", [False, True])
def test_windows_read_never_reopens_leaf_after_in_place_reparse_change(
    tmp_path, monkeypatch, allow
):
    root = tmp_path / "project"
    root.mkdir()
    selected = root / "file"
    selected.write_bytes(b"")
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    changed = False

    @contextmanager
    def change_after_validation(path, **kwargs):
        nonlocal changed
        with _file_handles._windows_handle(path, **kwargs) as handle:
            if not kwargs["directory"]:
                try:
                    _set_windows_symlink_reparse(selected, outside)
                except OSError as exc:
                    if exc.winerror in (50, 1314):
                        pytest.skip(f"Symlink reparse updates unavailable: {exc}")
                    raise
                assert selected.read_bytes() == b"outside"
                changed = True
            yield handle

    monkeypatch.setattr(file_helper, "_windows_handle", change_after_validation)
    try:
        content = FileHelper(root, allow_symlinks=allow).read_bytes(selected)
    except UnsupportedPathError:
        pass
    else:
        assert content == b""
    assert changed


@pytest.mark.skipif(os.name != "nt", reason="Native Windows sharing semantics required")
def test_windows_traversal_pin_allows_writes_but_prevents_rename(tmp_path):
    import _winapi

    def writable_handle():
        return _winapi.CreateFile(str(tmp_path), 0x40000000, 0x7, 0, 3, 0x02200000, 0)

    _winapi.CloseHandle(writable_handle())
    with _file_handles._windows_handle(tmp_path, directory=True, traverse=True):
        _winapi.CloseHandle(writable_handle())
        with pytest.raises(OSError) as error:
            tmp_path.rename(tmp_path.with_name(tmp_path.name + "-renamed"))
        assert error.value.winerror == 32
    _winapi.CloseHandle(writable_handle())


@pytest.fixture
def runtime_probe(monkeypatch):
    root = Path("runtime")
    events = []

    @contextmanager
    def temporary_directory(*, prefix):
        assert prefix == "specify-mode-"
        events.append("temporary")
        try:
            yield str(root)
        finally:
            events.append("cleanup")

    @contextmanager
    def pin(path, *, directory):
        assert path == root and directory
        events.append("pin")
        try:
            yield 1
        finally:
            events.append("unpin")

    monkeypatch.setattr(
        _file_handles,
        "tempfile",
        SimpleNamespace(TemporaryDirectory=temporary_directory),
        raising=False,
    )
    monkeypatch.setattr(_file_handles, "_windows_handle", pin)
    return root, events


@pytest.fixture
def kernel(monkeypatch):
    calls = []
    closed = []
    state = SimpleNamespace(attributes=0, query_ok=True, handle=123, handles=None)

    def umask(value):
        raise AssertionError("Handle operations must not change the process mask")

    def create(*args):
        calls.append(args)
        return state.handles.pop(0) if state.handles is not None else state.handle

    def query(handle, info_class, output, size):
        assert handle == 123 and info_class == 9
        output._obj.attributes = state.attributes
        return state.query_ok

    api = SimpleNamespace(
        CreateFileW=create,
        GetFileInformationByHandleEx=query,
        CloseHandle=closed.append,
    )
    monkeypatch.setattr(_file_handles, "_windows_api", lambda: api)
    monkeypatch.setattr(
        _file_handles, "os", SimpleNamespace(**{**vars(os), "umask": umask})
    )
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(
        ctypes, "WinError", lambda code: OSError(code, "native error"), raising=False
    )
    return state, calls, closed


@pytest.mark.parametrize("directory", [False, True])
def test_read_handle_retains_existing_access_and_sharing(kernel, directory):
    state, calls, closed = kernel
    state.attributes = 0x10 if directory else 0
    with _file_handles._windows_handle(Path("path"), directory=directory) as handle:
        assert handle == 123
        assert closed == []
        assert calls == [
            ("path", 0x81 if directory else 0x80000000, 0x3, None, 3, 0x02200000, None)
        ]
    assert closed == [123]


@pytest.mark.parametrize("options", [{"overwrite": True}, {"create_attributes": 0}])
def test_relative_read_handles_reject_mutating_modes(options):
    with pytest.raises(ValueError, match="Relative Windows handle opens"):
        _file_handles._open_windows_handle(
            Path("file"), directory=False, parent=51, **options
        )


@pytest.mark.parametrize("mask", [0, 0o200, 0o400, 0o600])
@pytest.mark.parametrize("query_ok", [False, True])
def test_existing_windows_overwrite_does_not_query_creation_mask(
    kernel, monkeypatch, mask, query_ok
):
    state, calls, closed = kernel
    state.query_ok = query_ok

    def umask(value):
        raise AssertionError(
            f"Existing-file open must not query or change mask {mask:o}"
        )

    monkeypatch.setattr(_file_handles, "os", SimpleNamespace(umask=umask))
    if query_ok:
        handle = _file_handles._open_windows_handle(
            Path("path"), directory=False, overwrite=True
        )
        assert handle == 123
    else:
        with pytest.raises(OSError):
            _file_handles._open_windows_handle(
                Path("path"), directory=False, overwrite=True
            )
    assert calls == [("path", 0x40000080, 0x3, None, 3, 0x02200000, None)]
    assert closed == ([] if query_ok else [123])


@pytest.mark.parametrize("failure", ["reparse", "directory", "query", "open"])
def test_windows_overwrite_handle_checks_before_transfer(kernel, failure):
    state, calls, closed = kernel
    if failure == "reparse":
        state.attributes = 0x400
    elif failure == "directory":
        state.attributes = 0x10
    elif failure == "query":
        state.query_ok = False
    else:
        state.handle = wintypes.HANDLE(-1).value
    with pytest.raises(OSError):
        _file_handles._open_windows_handle(
            Path("path"), directory=False, overwrite=True
        )
    assert calls == [("path", 0x40000080, 0x3, None, 3, 0x02200000, None)]
    assert closed == ([] if failure == "open" else [123])


@pytest.mark.parametrize("failure", [None, "convert", "body"])
def test_overwrite_descriptor_ownership_and_binary_mode(kernel, monkeypatch, failure):
    state, calls, closed_handles = kernel
    closed_fds = []

    def convert(handle, flags):
        assert handle == state.handle
        assert flags == os.O_WRONLY | 0x8000
        if failure == "convert":
            raise OSError("conversion failed")
        return 42

    def unexpected_probe():
        raise AssertionError(
            "Existing-file overwrites must not probe creation attributes"
        )

    monkeypatch.setattr(_file_handles, "_windows_creation_attributes", unexpected_probe)
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(open_osfhandle=convert))
    monkeypatch.setattr(
        _file_handles,
        "os",
        SimpleNamespace(
            O_WRONLY=os.O_WRONLY,
            O_BINARY=0x8000,
            close=closed_fds.append,
        ),
    )

    def run():
        with _file_handles._windows_overwrite_fd(Path("path")) as fd:
            assert fd == 42
            assert closed_handles == closed_fds == []
            if failure == "body":
                raise OSError("body failed")

    if failure:
        with pytest.raises(OSError, match="failed"):
            run()
    else:
        run()
    assert calls[0][4] == 3  # OPEN_EXISTING, never CREATE_ALWAYS.
    assert closed_handles == ([123] if failure == "convert" else [])
    assert closed_fds == ([] if failure == "convert" else [42])


@pytest.mark.parametrize("mask", [0, 0o200, 0o400, 0o600])
@pytest.mark.parametrize("body_failure", [False, True])
def test_windows_creation_probe_uses_crt_mask_without_changing_it(
    monkeypatch, runtime_probe, mask, body_failure
):
    runtime, events = runtime_probe
    created = []
    closed_fds = []
    chmods = []
    removed = []

    def create(path, flags, mode):
        created.append((path, flags, mode))
        return 42

    def umask(value):
        raise AssertionError("Creation must let the CRT apply the mask")

    def inspect(fd):
        assert fd == 42
        if body_failure:
            raise OSError("query failed")
        return SimpleNamespace(st_mode=0o666 & ~mask)

    monkeypatch.setattr(
        _file_handles,
        "os",
        SimpleNamespace(
            **{
                **vars(os),
                "O_BINARY": 0x8000,
                "open": create,
                "close": closed_fds.append,
                "umask": umask,
                "fstat": inspect,
                "chmod": lambda path, mode: chmods.append((path, mode)),
                "unlink": removed.append,
            }
        ),
    )
    monkeypatch.setattr(
        _file_handles.secrets, "token_hex", lambda size: "a" * (size * 2)
    )
    probe = runtime / f".specify-mode-{'a' * 32}.tmp"
    if body_failure:
        with pytest.raises(OSError, match="query failed"):
            _file_handles._windows_creation_attributes()
    else:
        assert _file_handles._windows_creation_attributes() == (
            0x1 if mask & 0o200 else 0
        )
    assert created == [(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | 0x8000, 0o666)]
    assert chmods == [(probe, 0o600)]
    assert removed == [probe]
    assert closed_fds == [42]
    assert events == ["temporary", "pin", "unpin", "cleanup"]


@pytest.mark.parametrize("attributes", [0, 0x1])
@pytest.mark.parametrize("body_failure", [False, True])
def test_missing_windows_leaf_uses_native_no_follow_creation(
    kernel, monkeypatch, attributes, body_failure
):
    state, calls, closed_handles = kernel
    state.handles = [wintypes.HANDLE(-1).value, 123]
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 2)
    closed_fds = []
    probes = []

    def probe():
        probes.append(True)
        return attributes

    monkeypatch.setattr(_file_handles, "_windows_creation_attributes", probe)
    monkeypatch.setattr(_file_handles.os, "O_BINARY", 0x8000, raising=False)
    monkeypatch.setattr(_file_handles.os, "close", closed_fds.append)
    monkeypatch.setitem(
        sys.modules, "msvcrt", SimpleNamespace(open_osfhandle=lambda handle, flags: 42)
    )

    def write():
        with _file_handles._windows_overwrite_fd(Path("parent/new")) as fd:
            assert fd == 42
            if body_failure:
                raise OSError("write failed")

    if body_failure:
        with pytest.raises(OSError, match="write failed"):
            write()
    else:
        write()
    assert probes == [True]
    assert calls[0][4] == 3
    assert calls[1][4:6] == (1, 0x02200000 | attributes)
    assert closed_handles == []
    assert closed_fds == [42]


@pytest.mark.parametrize("error", [FileExistsError, PermissionError, FileNotFoundError])
def test_windows_native_creation_errors_propagate_without_retry(
    kernel, monkeypatch, error
):
    _, _, closed_handles = kernel
    attempted = []

    def open_handle(path, **kwargs):
        attempted.append(kwargs)
        if len(attempted) == 1:
            raise FileNotFoundError("missing")
        raise error("creation failed")

    monkeypatch.setattr(_file_handles, "_open_windows_handle", open_handle)
    monkeypatch.setattr(_file_handles, "_windows_creation_attributes", lambda: 0)
    with pytest.raises(error, match="creation failed"):
        with _file_handles._windows_overwrite_fd(Path("new")):
            pytest.fail("A failed creation yielded a descriptor")
    assert attempted == [
        {"directory": False, "overwrite": True},
        {"directory": False, "overwrite": True, "create_attributes": 0},
    ]
    assert closed_handles == []


def test_concurrent_windows_overwrites_do_not_query_process_mask(kernel, monkeypatch):
    _, calls, closed_handles = kernel
    closed = []
    monkeypatch.setitem(
        sys.modules, "msvcrt", SimpleNamespace(open_osfhandle=lambda handle, flags: 42)
    )
    monkeypatch.setattr(_file_handles.os, "O_BINARY", 0x8000, raising=False)
    monkeypatch.setattr(_file_handles.os, "close", closed.append)

    def overwrite(name):
        with _file_handles._windows_overwrite_fd(Path(name)) as fd:
            assert fd == 42

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(overwrite, ("first", "second")))
    assert {call[0] for call in calls} == {"first", "second"}
    assert len(calls) == 2
    assert all(call[4] == 3 and not call[5] & 0x1 for call in calls)
    assert closed_handles == []
    assert closed == [42, 42]


def test_missing_windows_leaf_does_not_require_project_delete_rights(
    kernel, runtime_probe, monkeypatch
):
    state, calls, closed_handles = kernel
    state.handles = [wintypes.HANDLE(-1).value, 123]
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 2)
    runtime, events = runtime_probe
    created = []
    deleted = []
    closed = []

    def create(path, flags, mode):
        created.append(Path(path))
        return 100

    def unlink(path):
        path = Path(path)
        if path.parent == Path("project"):
            raise PermissionError("Project grants creation but not deletion")
        deleted.append(path)

    monkeypatch.setattr(
        _file_handles,
        "os",
        SimpleNamespace(
            **{
                **vars(os),
                "O_BINARY": 0x8000,
                "open": create,
                "fstat": lambda fd: SimpleNamespace(st_mode=0o666),
                "chmod": lambda path, mode: None,
                "unlink": unlink,
                "close": closed.append,
            }
        ),
    )
    monkeypatch.setitem(
        sys.modules, "msvcrt", SimpleNamespace(open_osfhandle=lambda handle, flags: 42)
    )
    with _file_handles._windows_overwrite_fd(Path("project/new")) as fd:
        assert fd == 42
    assert len(created) == 1 and created[0].parent == runtime
    assert deleted == created
    assert events == ["temporary", "pin", "unpin", "cleanup"]
    assert closed == [100, 42]
    assert closed_handles == []
    assert calls[1][4] == 1


@pytest.mark.parametrize(
    "directory,traverse", [(False, False), (True, False), (True, True)]
)
def test_windows_handle_declares_complete_createfile_prototype(
    tmp_path, monkeypatch, directory, traverse
):
    closed = []

    def create(*args):
        assert create.argtypes == [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        assert create.restype is wintypes.HANDLE
        assert args == (
            str(tmp_path),
            (0x80 | (0x20 if traverse else 0x1)) if directory else 0x80000000,
            0x3,
            None,
            3,
            0x00200000 | 0x02000000,
            None,
        )
        return 123

    def info(handle, info_class, buffer, size):
        assert handle == 123 and info_class == 9
        assert size == 2 * ctypes.sizeof(wintypes.DWORD)
        attributes = ctypes.cast(buffer, ctypes.POINTER(wintypes.DWORD))
        attributes[0] = 0x10 if directory else 0
        return True

    def close(handle):
        closed.append(handle)
        return True

    def load_kernel(name, *, use_last_error):
        assert name == "kernel32" and use_last_error
        return SimpleNamespace(
            CreateFileW=create, GetFileInformationByHandleEx=info, CloseHandle=close
        )

    monkeypatch.setattr(ctypes, "WinDLL", load_kernel, raising=False)
    with _windows_handle(tmp_path, directory=directory, traverse=traverse) as handle:
        assert handle == 123
        assert closed == []
    assert closed == [123]


@pytest.mark.parametrize("directory", [False, True])
@pytest.mark.parametrize(
    "failure", [None, "status", "reparse", "type", "info", "empty"]
)
@pytest.mark.parametrize(
    "child_name", ["caf\u00e9", "face \U0001f600", "surrogate\ud800"]
)
def test_windows_child_open_is_relative_and_closes_handles(
    monkeypatch, directory, failure, child_name
):
    closed = []
    abi_types = {
        role: set()
        for role in (
            "name",
            "attributes",
            "status_value",
            "status",
            "name_pointer",
            "attributes_pointer",
            "status_pointer",
        )
    }

    def create_path(*args):
        pytest.fail("A child must not be opened by absolute pathname")

    def create_child(
        output,
        access,
        attributes,
        status,
        allocation,
        file_attributes,
        sharing,
        disposition,
        options,
        ea,
        ea_length,
    ):
        assert create_child.restype is ctypes.c_int32
        attributes = attributes._obj
        declarations = (
            type(attributes.ObjectName.contents),
            type(attributes),
            type(status._obj.Value),
            type(status._obj),
            type(attributes.ObjectName),
            create_child.argtypes[2],
            create_child.argtypes[3],
        )
        for role, declaration in zip(abi_types, declarations):
            abi_types[role].add(weakref.ref(declaration))
        assert attributes.Length == ctypes.sizeof(type(attributes))
        assert attributes.RootDirectory == 51
        assert attributes.Attributes == 0x1040
        assert attributes.SecurityDescriptor is None
        assert attributes.SecurityQualityOfService is None
        name = attributes.ObjectName.contents
        length = len(child_name.encode("utf-16-le", errors="surrogatepass"))
        assert (name.Buffer, name.Length, name.MaximumLength) == (
            child_name,
            length,
            length + 2,
        )
        assert access == (0x1000A0 if directory else 0x80100000)
        assert sharing == 3 and disposition == 1
        assert options == (0x200021 if directory else 0x200060)
        assert (
            allocation is None
            and file_attributes == 0
            and ea is None
            and ea_length == 0
        )
        assert ctypes.sizeof(status._obj) == 2 * ctypes.sizeof(ctypes.c_void_p)
        if failure == "status":
            return -1073741790
        if failure != "empty":
            output._obj.value = 77
        return 0

    def info(handle, info_class, buffer, size):
        assert handle == 77 and info_class == 9
        attributes = ctypes.cast(buffer, ctypes.POINTER(wintypes.DWORD))
        attributes[0] = 0x10 if directory else 0
        if failure == "reparse":
            attributes[0] |= 0x400
        if failure == "type":
            attributes[0] ^= 0x10
        return failure != "info"

    def close(handle):
        closed.append(handle)
        return True

    def error(status):
        assert status == -1073741790
        return 5

    def load(name, **kwargs):
        if name == "ntdll":
            return SimpleNamespace(
                NtCreateFile=create_child, RtlNtStatusToDosError=error
            )
        assert name == "kernel32" and kwargs == {"use_last_error": True}
        return SimpleNamespace(
            CreateFileW=create_path,
            GetFileInformationByHandleEx=info,
            CloseHandle=close,
        )

    monkeypatch.setattr(ctypes, "WinDLL", load, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(
        ctypes,
        "WinError",
        lambda code: PermissionError(errno.EACCES, "native denied"),
        raising=False,
    )
    for iteration in range(32):
        if failure:
            with pytest.raises(OSError):
                with _windows_handle(
                    Path(child_name), directory=directory, traverse=directory, parent=51
                ):
                    pytest.fail("A failing native open must not yield a handle")
        else:
            with _windows_handle(
                Path(child_name), directory=directory, traverse=directory, parent=51
            ) as handle:
                assert handle == 77 and len(closed) == iteration
    assert closed == ([] if failure in ("status", "empty") else [77] * 32)
    gc.collect()
    assert {
        role: len(declarations) for role, declarations in abi_types.items()
    } == dict.fromkeys(abi_types, 1)


@pytest.mark.skipif(os.name != "nt", reason="Native Windows synchronous directory I/O")
@pytest.mark.parametrize("traverse", [False, True])
def test_native_windows_relative_directory_handle_has_synchronous_mode(
    tmp_path, traverse
):
    from specify_cli import _windows_abi as abi

    directory = tmp_path / "directory"
    directory.mkdir()
    (directory / "file").write_text("selected")
    native = ctypes.WinDLL("ntdll")
    query = native.NtQueryInformationFile
    query.argtypes = [
        wintypes.HANDLE,
        abi._IoStatusBlockPointer,
        wintypes.LPVOID,
        ctypes.c_uint32,
        ctypes.c_int,
    ]
    query.restype = ctypes.c_int32
    status = abi._IoStatusBlock()
    mode = ctypes.c_uint32()
    with _windows_handle(tmp_path, directory=True) as parent:
        with _windows_handle(
            Path("directory"),
            directory=True,
            parent=parent,
            traverse=traverse,
        ) as child:
            result = query(child, ctypes.byref(status), ctypes.byref(mode), 4, 16)
            assert result == 0
            assert mode.value & 0x20  # FILE_SYNCHRONOUS_IO_NONALERT.
            if not traverse:
                assert handles._windows_directory_names(child) == ["file"]


@pytest.mark.skipif(
    os.name != "nt", reason="Native Windows repeated-read lifetime regression"
)
@pytest.mark.parametrize("allow", [False, True])
def test_repeated_windows_reads_do_not_accumulate_abi_types(tmp_path, allow):
    root = tmp_path / "project"
    selected = root / "nested/file"
    selected.parent.mkdir(parents=True)
    selected.write_bytes(b"inside")
    files = FileHelper(root, allow_symlinks=allow)
    abi_modules = {_file_handles.__name__, f"{_file_handles.__package__}._windows_abi"}

    def live_abi_types():
        return {
            weakref.ref(obj)
            for obj in gc.get_objects()
            if isinstance(obj, type) and getattr(obj, "__module__", None) in abi_modules
        }

    for _ in range(32):
        assert files.read_bytes("nested/file") == b"inside"
    gc.collect()
    baseline = live_abi_types()
    assert baseline
    for _ in range(256):
        assert files.read_bytes("nested/file") == b"inside"
    gc.collect()
    assert live_abi_types() == baseline


@pytest.mark.parametrize(
    "name",
    [
        "",
        ".",
        "..",
        "../file",
        "dir/file",
        "dir\\file",
        "C:outside",
        "C:\\outside",
        "\0",
    ],
)
def test_windows_child_open_rejects_non_component_names(name):
    with pytest.raises(ValueError, match="single relative"):
        _file_handles._open_windows_child(
            51, name, directory=False, access=0, sharing=3
        )


def test_windows_child_open_rejects_oversized_unicode_name():
    with pytest.raises(OSError) as error:
        _file_handles._open_windows_child(
            51, "a" * 32767, directory=False, access=0, sharing=3
        )
    assert error.value.errno == errno.ENAMETOOLONG


@pytest.mark.parametrize("deleting", [False, True])
@pytest.mark.parametrize("body_failure", [False, True])
def test_windows_entry_open_uses_native_parent_and_closes_its_handle(
    monkeypatch, deleting, body_failure
):
    closed = []

    def create(
        output,
        access,
        attributes,
        status,
        allocation,
        file_attributes,
        sharing,
        disposition,
        options,
        ea,
        ea_length,
    ):
        assert access == 0x100080 | (0x10000 if deleting else 0)
        assert attributes._obj.RootDirectory == 51
        assert attributes._obj.Attributes == 0x40
        assert attributes._obj.ObjectName.contents.Buffer == "entry"
        assert sharing == 7 and disposition == 1 and options == 0x200020
        output._obj.value = 77
        return 0

    def dos_error(status):
        pytest.fail("A successful native open must not query an error")

    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        lambda *args: SimpleNamespace(
            NtCreateFile=create,
            RtlNtStatusToDosError=dos_error,
        ),
        raising=False,
    )
    monkeypatch.setattr(
        handles, "_windows_api", lambda: SimpleNamespace(CloseHandle=closed.append)
    )
    expected = (
        pytest.raises(RuntimeError, match="body failed")
        if body_failure
        else nullcontext()
    )
    with expected:
        with handles._windows_entry(51, "entry", deleting=deleting) as handle:
            assert handle == 77 and not closed
            if body_failure:
                raise RuntimeError("body failed")
    assert closed == [77]


@pytest.mark.parametrize(
    ("attributes", "tag", "mode"),
    [(0, 0, stat.S_IFREG), (0x10, 0, stat.S_IFDIR), (0x400, 0xA000000C, stat.S_IFLNK)],
)
def test_windows_mode_queries_the_opened_object(monkeypatch, attributes, tag, mode):
    def query(handle, kind, output, size):
        assert handle == 51 and kind == 9 and size == 8
        output._obj.attributes = attributes
        output._obj.tag = tag
        return True

    monkeypatch.setattr(
        handles,
        "_windows_api",
        lambda: SimpleNamespace(
            GetFileInformationByHandleEx=query,
        ),
    )
    assert handles._windows_mode(51) == mode


def test_windows_mode_rejects_non_symlink_reparse_points(monkeypatch):
    def query(handle, kind, output, size):
        output._obj.attributes = 0x410
        output._obj.tag = 0xA0000003
        return True

    monkeypatch.setattr(
        handles,
        "_windows_api",
        lambda: SimpleNamespace(
            GetFileInformationByHandleEx=query,
        ),
    )
    with pytest.raises(OSError, match="Unsupported Windows reparse"):
        handles._windows_mode(51)


@pytest.mark.parametrize(
    "target", ["directory/../caf\u00e9", "name\ud800", "\\??\\C:\\target"]
)
def test_windows_readlink_reads_the_opened_reparse_buffer(monkeypatch, target):
    encoded = target.encode("utf-16-le", errors="surrogatepass")
    relative = not target.startswith("\\??\\")
    data = (
        struct.pack(
            "<IHHHHHHI",
            0xA000000C,
            12 + len(encoded),
            0,
            0,
            len(encoded),
            0,
            0,
            int(relative),
        )
        + encoded
    )

    def control(
        handle, code, source, source_size, destination, size, returned, overlapped
    ):
        assert handle == 51 and code == 0x900A8
        assert source is None and source_size == 0 and size == 16384
        ctypes.memmove(destination, data, len(data))
        returned._obj.value = len(data)
        return True

    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        lambda *args, **kwargs: SimpleNamespace(
            DeviceIoControl=control,
        ),
        raising=False,
    )
    expected = target if relative else "\\\\?\\" + target[4:]
    assert handles._windows_readlink(51) == expected


@pytest.mark.parametrize("failure", ["short", "offset", "size", "tag", "flags", "nul"])
def test_windows_readlink_rejects_invalid_native_data(monkeypatch, failure):
    encoded = ("bad\0target" if failure == "nul" else "target").encode("utf-16-le")
    data = (
        struct.pack(
            "<IHHHHHHI",
            0 if failure == "tag" else 0xA000000C,
            12 + len(encoded),
            0,
            999 if failure == "offset" else 0,
            999 if failure == "size" else len(encoded),
            0,
            0,
            2 if failure == "flags" else 1,
        )
        + encoded
    )
    if failure == "short":
        data = data[:5]

    def control(
        handle, code, source, source_size, destination, size, returned, overlapped
    ):
        ctypes.memmove(destination, data, len(data))
        returned._obj.value = len(data)
        return True

    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        lambda *args, **kwargs: SimpleNamespace(
            DeviceIoControl=control,
        ),
        raising=False,
    )
    with pytest.raises(OSError):
        handles._windows_readlink(51)


def _directory_buffer(names):
    result = bytearray()
    for index, name in enumerate(names):
        encoded = name.encode("utf-16-le", errors="surrogatepass")
        length = (68 + len(encoded) + 7) // 8 * 8
        record = bytearray(length)
        struct.pack_into("<I", record, 0, length if index + 1 < len(names) else 0)
        struct.pack_into("<I", record, 60, len(encoded))
        record[68 : 68 + len(encoded)] = encoded
        result.extend(record)
    return bytes(result)


def test_windows_directory_names_enumerates_handle_pages_and_preserves_unicode(
    monkeypatch,
):
    pages = [
        _directory_buffer([".", "..", "caf\u00e9"]),
        _directory_buffer(["name\ud800"]),
    ]
    calls = []

    def query(handle, kind, buffer, size):
        assert handle == 51 and size == 131072
        calls.append(kind)
        if not pages:
            return False
        page = pages.pop(0)
        ctypes.memmove(buffer, page, len(page))
        return True

    monkeypatch.setattr(
        handles,
        "_windows_api",
        lambda: SimpleNamespace(GetFileInformationByHandleEx=query),
    )
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 18, raising=False)
    assert handles._windows_directory_names(51) == ["caf\u00e9", "name\ud800"]
    assert calls == [15, 14, 14]


@pytest.mark.parametrize("failure", ["name", "length", "offset"])
def test_windows_directory_names_rejects_invalid_native_data(monkeypatch, failure):
    data = bytearray(_directory_buffer(["bad/name" if failure == "name" else "name"]))
    if failure == "length":
        struct.pack_into("<I", data, 60, 999999)
    elif failure == "offset":
        struct.pack_into("<I", data, 0, 1)

    def query(handle, kind, buffer, size):
        ctypes.memmove(buffer, bytes(data), len(data))
        return True

    monkeypatch.setattr(
        handles,
        "_windows_api",
        lambda: SimpleNamespace(GetFileInformationByHandleEx=query),
    )
    with pytest.raises(OSError):
        handles._windows_directory_names(51)


@pytest.mark.parametrize("operation", ["mode", "readlink", "directory_names"])
def test_windows_native_metadata_failures_are_not_success_shaped(
    monkeypatch, operation
):
    def failed(*args):
        return False

    def win_error(code):
        assert code == 5
        error = PermissionError("native metadata denied")
        error.winerror = code
        return error

    monkeypatch.setattr(
        handles,
        "_windows_api",
        lambda: SimpleNamespace(
            GetFileInformationByHandleEx=failed,
        ),
    )
    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        lambda *args, **kwargs: SimpleNamespace(
            DeviceIoControl=failed,
        ),
        raising=False,
    )
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(ctypes, "WinError", win_error, raising=False)
    with pytest.raises(PermissionError, match="native metadata denied"):
        getattr(handles, f"_windows_{operation}")(51)


@pytest.mark.parametrize("failure", [False, True])
def test_windows_delete_marks_the_opened_handle_without_a_path(monkeypatch, failure):
    def dispose(handle, kind, buffer, size):
        assert handle == 51 and kind == 4 and size == 4 and buffer._obj.value == 1
        return not failure

    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        lambda *args, **kwargs: SimpleNamespace(
            SetFileInformationByHandle=dispose,
        ),
        raising=False,
    )
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(
        ctypes, "WinError", lambda code: PermissionError("delete denied"), raising=False
    )
    if failure:
        with pytest.raises(PermissionError, match="delete denied"):
            handles._windows_delete(51)
    else:
        handles._windows_delete(51)
    assert dispose.argtypes == [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]


@pytest.mark.skipif(
    os.name != "nt", reason="Native Windows attribute-only junction changes required"
)
@pytest.mark.parametrize("allow", [False, True])
@pytest.mark.parametrize("level", ["root", "parent"])
def test_windows_read_anchors_children_after_attribute_only_junction_change(
    tmp_path, monkeypatch, allow, level
):
    root = tmp_path / "project"
    root.mkdir()
    root = root.resolve()
    directory = root / "directory"
    directory.mkdir()
    selected = directory / "file"
    selected.write_bytes(b"inside")
    outside = tmp_path / "outside"
    outside_directory = outside / "directory" if level == "root" else outside
    outside_directory.mkdir(parents=True)
    (outside_directory / "file").write_bytes(b"outside")
    locations = {}
    changed = False

    @contextmanager
    def exchange(path, **kwargs):
        nonlocal changed
        parent = kwargs.get("parent")
        actual = path if parent is None else locations[parent] / path
        with _file_handles._windows_handle(path, **kwargs) as handle:
            locations[handle] = actual
            try:
                if kwargs["directory"] and actual == (
                    root if level == "root" else directory
                ):
                    displaced = directory if level == "root" else selected
                    displaced.rename(tmp_path / "retained")
                    _set_windows_symlink_reparse(
                        actual, outside, junction=True, access=0x100
                    )
                    changed = True
                    # The former full-path open follows this same converted parent.
                    with _windows_handle(selected, directory=False) as old_handle:
                        with _file_handles.windows_read_fd(old_handle) as fd:
                            assert os.read(fd, 7) == b"outside"
                yield handle
            finally:
                locations.pop(handle)

    monkeypatch.setattr(file_helper, "_windows_handle", exchange)
    try:
        content = FileHelper(root, allow_symlinks=allow).read_bytes(selected)
    except (OSError, ValueError):
        pass
    else:
        assert content == b"inside"
    assert changed


@pytest.mark.skipif(
    os.name != "nt", reason="Native Windows attribute-only junction changes required"
)
@pytest.mark.parametrize("allow", [False, True])
@pytest.mark.parametrize(
    ("level", "recursive", "boundary"),
    [
        ("parent", False, "preflight"),
        ("root", True, "preflight"),
        ("parent", False, "removal"),
        ("root", True, "removal"),
        ("parent", True, "enumeration"),
    ],
)
def test_windows_delete_anchors_operations_after_attribute_only_junction_change(
    tmp_path, monkeypatch, allow, level, recursive, boundary
):
    root = tmp_path / "project"
    directory = root / "directory"
    directory.mkdir(parents=True)
    selected = directory / "file"
    selected.write_bytes(b"inside")
    outside = tmp_path / "outside"
    outside_directory = outside / "directory" if level == "root" else outside
    outside_directory.mkdir(parents=True)
    (outside_directory / "file").write_bytes(b"outside")
    locations = {}
    changed = False
    target = directory if recursive else selected
    original_plan = FileHelper._deletion_plan

    def convert():
        nonlocal changed
        affected = root if level == "root" else directory
        displaced = directory if level == "root" else selected
        displaced.rename(tmp_path / "retained")
        _set_windows_symlink_reparse(affected, outside, junction=True, access=0x100)
        changed = True
        assert (outside_directory / "file").read_bytes() == b"outside"

    @contextmanager
    def pin(path, **kwargs):
        parent = kwargs.get("parent")
        actual = path if parent is None else locations[parent] / path
        with _file_handles._windows_handle(path, **kwargs) as handle:
            locations[handle] = actual
            try:
                yield handle
            finally:
                del locations[handle]

    @contextmanager
    def entry(parent, name, *, deleting=False):
        actual = locations[parent] / name
        with _file_handles._windows_entry(parent, name, deleting=deleting) as handle:
            locations[handle] = actual
            try:
                if (
                    boundary == "removal"
                    and deleting
                    and actual == target
                    and not changed
                ):
                    convert()
                yield handle
            finally:
                del locations[handle]

    def plan(self, path, **kwargs):
        result = original_plan(self, path, **kwargs)
        if boundary == "preflight" and path == target and not changed:
            convert()
        return result

    def names(handle):
        if boundary == "enumeration" and locations[handle] == directory and not changed:
            convert()
        return _file_handles._windows_directory_names(handle)

    monkeypatch.setattr(file_helper, "_windows_handle", pin)
    monkeypatch.setattr(file_helper, "_windows_entry", entry)
    monkeypatch.setattr(file_helper, "_windows_directory_names", names)
    monkeypatch.setattr(FileHelper, "_deletion_plan", plan)
    with FileHelper(root, allow_symlinks=allow) as files:
        try:
            files.delete(target, recursive=recursive)
        except (OSError, ValueError):
            assert changed
    assert changed
    assert (outside_directory / "file").read_bytes() == b"outside"
    assert not locations


@pytest.mark.skipif(os.name != "nt", reason="Native Windows ACL semantics required")
@pytest.mark.parametrize("restricted", ["root", "parent"])
@pytest.mark.parametrize("allow", [False, True])
def test_windows_reads_do_not_require_folder_listing(tmp_path, restricted, allow):
    from specify_cli._file_policy import read_project_options

    root = tmp_path / "project"
    directory = root / ".specify"
    directory.mkdir(parents=True)
    selected = directory / "init-options.json"
    payload = b'{"allow_symlinks": false}'
    selected.write_bytes(payload)
    limited = root if restricted == "root" else directory
    subprocess.run(
        ["icacls", str(limited), "/deny", "*S-1-1-0:(RD)"],
        check=True,
        capture_output=True,
    )
    try:
        assert selected.read_bytes() == payload
        with pytest.raises(PermissionError):
            list(limited.iterdir())
        with pytest.raises(PermissionError):
            with _windows_handle(limited, directory=True):
                pytest.fail("The former listing-mode pin must be denied by this ACL")
        assert FileHelper(root, allow_symlinks=allow).read_bytes(selected) == payload
        assert read_project_options(root)["allow_symlinks"] is False
    finally:
        subprocess.run(
            ["icacls", str(limited), "/remove:d", "*S-1-1-0"],
            check=True,
            capture_output=True,
        )


@pytest.mark.parametrize("tail", ["missing/../child", "file/../child", "link/../child"])
def test_lifecycle_owned_directory_checks_before_parent(tmp_path, tail):
    (tmp_path / "child").mkdir()
    (tmp_path / "file").write_text("file")
    from tests.workflows.test_subprocess_composition import symlink_or_skip

    symlink_or_skip(tmp_path / "link", tmp_path / "child", directory=True)
    with pytest.raises((OSError, ValueError)):
        handles._OwnedDirectory(tmp_path / tail)
    with handles._OwnedDirectory(tmp_path / "child/../child") as owner:
        assert owner.path == tmp_path / "child"
        assert owner.identity
    assert owner.handle is None


def test_lifecycle_owned_directory_replacement_and_cleanup(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    with handles._OwnedDirectory(root) as owner:
        identity = owner.identity
        if os.name == "nt":
            with pytest.raises(OSError):
                root.rename(tmp_path / "old")
        else:
            fd = owner.handle
            root.rename(tmp_path / "old")
            root.mkdir()
            with pytest.raises(ValueError, match="identity changed"):
                handles._OwnedDirectory(root, identity)
            assert os.fstat(fd).st_ino == identity["inode"]
    if os.name != "nt":
        with pytest.raises(OSError):
            os.fstat(fd)


@pytest.mark.parametrize(
    "value",
    [
        {},
        {"platform": "posix", "scheme": "devino", "device": True, "inode": 1},
        {"platform": "posix", "scheme": "devino", "device": 1, "inode": 0},
        {"platform": "posix", "scheme": "devino", "device": 1, "inode": 2, "ctime": 3},
        {
            "platform": "windows",
            "scheme": "fileid128",
            "volume": 1,
            "file_id": "ab" * 8,
        },
        {"platform": "windows", "scheme": "legacy64", "volume": 1, "file_id": "00" * 8},
    ],
)
def test_lifecycle_directory_identity_strict(value):
    with pytest.raises(ValueError):
        handles._check_directory_identity(value)


@pytest.mark.parametrize("failure", ["wrapper", "write", "replace"])
def test_retained_run_artifact_failure_cleans_only_owned_temporary(tmp_path, monkeypatch, failure):
    import json

    root = tmp_path.resolve()
    with handles.RunArtifacts(root, "test-run", create=True) as artifacts:
        artifacts.write_text("state.json", '{"original": true}')
        parent = root / ".specify/workflows/runs/test-run"
        original = (parent / "state.json").read_bytes()
        with monkeypatch.context() as patch:
            if failure == "wrapper":
                def fail(*args, **kwargs):
                    raise OSError("fixture wrapper failure")
                patch.setattr(handles.os, "fdopen", fail)
            elif failure == "write":
                from contextlib import contextmanager

                @contextmanager
                def fail(*args, **kwargs):
                    class Broken:
                        def write(self, content):
                            raise OSError("fixture write failure")
                    yield Broken()
                patch.setattr(handles, "borrowed_text_writer", fail)
            else:
                def fail(*args, **kwargs):
                    raise OSError("fixture replace failure")
                patch.setattr(handles, "_windows_rename_relative", fail) if os.name == "nt" else patch.setattr(handles.os, "replace", fail)
            with pytest.raises(OSError, match="fixture"):
                artifacts.write_text("state.json", json.dumps({"new": True}))
        assert (parent / "state.json").read_bytes() == original
        assert {p.name for p in parent.iterdir()} == {"state.json"}
        artifacts.append_text("log.jsonl", "first\n")
        artifacts.append_text("log.jsonl", "second\n")
        assert artifacts.read_text("log.jsonl") == "first\nsecond\n"
    with pytest.raises(ValueError, match="closed"):
        artifacts.write_text("state.json", "closed")


@pytest.fixture
def artifact_resources(monkeypatch):
    """Count callback and stream releases, checking real descriptor closure."""
    from threading import RLock, local

    resources = []
    original_stack = handles.ExitStack
    original_open, original_source_open = os.open, handles.source_open
    descriptor_close, descriptor_stat = os.close, os.fstat
    lock, acquiring = RLock(), local()

    def assert_closed(fd):
        with pytest.raises(OSError) as error:
            descriptor_stat(fd)
        assert error.value.errno == errno.EBADF

    def stream_released(records):
        for record in records:
            if record["closes"] == 0:
                assert_closed(record["fd"])
                record["closes"] += 1

    def opening(*args, **kwargs):
        # Keep other inspection threads from reusing an fd between its real
        # close and the EBADF observation. Reads themselves stay concurrent.
        with lock:
            return original_open(*args, **kwargs)

    class TrackedStack(original_stack):
        def callback(self, callback, /, *args, **kwargs):
            record = {"closes": 0}
            resources.append(record)
            fd = args[0] if callback is descriptor_close else None
            if fd is not None:
                descriptor_stat(fd)  # The registered resource really is live.
                record["fd"] = fd
                if getattr(acquiring, "records", None) is not None:
                    acquiring.records.append(record)

            def release():
                with lock:
                    record["closes"] += 1
                    try:
                        return callback(*args, **kwargs)
                    finally:
                        if fd is not None:
                            assert_closed(fd)

            super().callback(release)
            return callback

    class TrackedStream:
        def __init__(self, stream, records):
            self.stream, self.records = stream, records

        def __getattr__(self, name):
            return getattr(self.stream, name)

        def __enter__(self):
            return self.stream.__enter__()

        def __exit__(self, *exc):
            with lock:
                try:
                    return self.stream.__exit__(*exc)
                finally:
                    assert self.stream.closed
                    stream_released(self.records)

        def close(self):
            with lock:
                try:
                    return self.stream.close()
                finally:
                    assert self.stream.closed
                    stream_released(self.records)

    def source_open(*args, **kwargs):
        with lock:
            records = []
            previous = getattr(acquiring, "records", None)
            acquiring.records = records
            try:
                stream = original_source_open(*args, **kwargs)
            except BaseException:
                # io.open also owns cleanup if text-wrapper construction fails.
                stream_released(records)
                raise
            finally:
                acquiring.records = previous
            assert len(records) == 1 and records[0]["fd"] == stream.fileno()
            return TrackedStream(stream, records)

    monkeypatch.setattr(handles, "ExitStack", TrackedStack)
    monkeypatch.setattr(handles.os, "open", opening)
    monkeypatch.setattr(handles, "source_open", source_open)
    return resources


@pytest.mark.parametrize("failure", [None, "body", "read", "wrapper"])
def test_artifact_resources_observe_stream_transfer(tmp_path, artifact_resources, failure):
    with handles.RunArtifacts(tmp_path, "observer", create=True) as owner:
        owner.write_text("workflow.yml", "审阅\n")
        count = len(artifact_resources)
        if failure == "wrapper":
            with pytest.raises(LookupError):
                handles.source_open(owner.handle, "workflow.yml", encoding="missing-codec")
        else:
            stream = handles.source_open(owner.handle, "workflow.yml", encoding="ascii" if failure == "read" else "utf-8")
            record = artifact_resources[-1]
            fd = stream.fileno()
            assert record["closes"] == 0 and record["fd"] == fd
            assert stat.S_ISREG(os.fstat(fd).st_mode)
            with pytest.raises(RuntimeError if failure == "body" else UnicodeDecodeError) if failure else nullcontext():
                with stream as reader:
                    assert reader.read() == "审阅\n"
                    if failure == "body":
                        raise RuntimeError("fixture stream body failed")
            with pytest.raises(OSError) as error:
                os.fstat(fd)
            assert error.value.errno == errno.EBADF
            replacement = os.open(owner.path / "workflow.yml", os.O_RDONLY | getattr(os, "O_BINARY", 0))
            if replacement != fd:
                os.dup2(replacement, fd)
                os.close(replacement)
            try:
                stream.close()  # Idempotent close cannot close a reused fd.
                assert os.read(fd, 100) == "审阅\n".encode()
            finally:
                os.close(fd)
        assert len(artifact_resources) == count + 1
        assert artifact_resources[-1]["closes"] == 1
    assert all(record["closes"] == 1 for record in artifact_resources)


@pytest.mark.skipif(os.name == "nt", reason="POSIX retained-owner snapshot mode contract")
@pytest.mark.parametrize("exchange", ["project", "run"])
@pytest.mark.parametrize("barrier", ["before-stat", "after-stat"])
def test_snapshot_mode_and_replacement_share_retained_owner(
    tmp_path, monkeypatch, artifact_resources, exchange, barrier,
):
    project = tmp_path / "project"
    project.mkdir()
    with handles.RunArtifacts(project, "snapshot", create=True) as owner:
        owner.write_text("workflow.yml", "original\n")
        (owner.path / "workflow.yml").chmod(0o600)
        selected = project if exchange == "project" else owner.path
        moved = tmp_path / "selected"
        original_stat = os.stat
        metadata = []

        def exchange_paths():
            selected.rename(moved)
            owner.path.mkdir(parents=True)
            replacement = owner.path / "workflow.yml"
            replacement.write_text("replacement\n")
            replacement.chmod(0o644)

        def reading_mode(name, *args, **kwargs):
            if name == "workflow.yml" and kwargs.get("dir_fd") == owner.handle:
                assert kwargs.get("follow_symlinks") is False
                metadata.append(owner.handle)
                if barrier == "before-stat":
                    exchange_paths()
                result = original_stat(name, *args, **kwargs)
                if barrier == "after-stat":
                    exchange_paths()
                return result
            return original_stat(name, *args, **kwargs)

        monkeypatch.setattr(handles.os, "stat", reading_mode)
        owner.write_text("workflow.yml", "selected\n", mode=0o666, preserve_posix_mode=True)
        assert metadata == [owner.handle]
        retained_run = moved / ".specify/workflows/runs/snapshot" if exchange == "project" else moved
        assert (retained_run / "workflow.yml").read_text() == "selected\n"
        assert stat.S_IMODE((retained_run / "workflow.yml").stat().st_mode) == 0o600
        assert (owner.path / "workflow.yml").read_text() == "replacement\n"
        assert stat.S_IMODE((owner.path / "workflow.yml").stat().st_mode) == 0o644
        assert not list(retained_run.glob(".*.tmp"))
        assert not list(owner.path.glob(".*.tmp"))
    assert artifact_resources and all(r["closes"] == 1 for r in artifact_resources)


@pytest.mark.skipif(os.name == "nt", reason="POSIX metadata failures must not weaken snapshot mode")
@pytest.mark.parametrize("error", [PermissionError, NotImplementedError])
def test_snapshot_mode_metadata_failure_has_no_fallback(tmp_path, monkeypatch, error):
    with handles.RunArtifacts(tmp_path, "snapshot", create=True) as owner:
        owner.write_text("workflow.yml", "original\n")
        before = (owner.path / "workflow.yml").read_bytes()

        def unavailable(*args):
            raise error("fixture mode metadata unavailable")

        monkeypatch.setattr(handles, "source_mode", unavailable)
        with pytest.raises(error, match="fixture mode metadata unavailable"):
            owner.write_text("workflow.yml", "forbidden\n", mode=0o666, preserve_posix_mode=True)
        assert list(owner.path.iterdir()) == [owner.path / "workflow.yml"]
        assert (owner.path / "workflow.yml").read_bytes() == before
        assert stat.S_IMODE((owner.path / "workflow.yml").stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX no-follow snapshot metadata")
@pytest.mark.parametrize("kind", ["directory", "symlink", "fifo"])
def test_snapshot_mode_rejects_nonregular_metadata(tmp_path, kind):
    with handles.RunArtifacts(tmp_path, "snapshot", create=True) as owner:
        path = owner.path / "workflow.yml"
        target = tmp_path / "untouched"
        target.write_text("untouched\n")
        if kind == "directory":
            path.mkdir()
        elif kind == "symlink":
            path.symlink_to(target)
        else:
            os.mkfifo(path)
        with pytest.raises(OSError, match="regular file"):
            owner.write_text("workflow.yml", "forbidden\n", mode=0o666, preserve_posix_mode=True)
        assert list(owner.path.iterdir()) == [path]
        assert target.read_text() == "untouched\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX private JSON and append mode control")
def test_snapshot_mode_does_not_change_json_or_append_modes(tmp_path):
    previous_mask = os.umask(0o022)
    try:
        with handles.RunArtifacts(tmp_path, "snapshot", create=True) as owner:
            for name in ("state.json", "inputs.json"):
                owner.write_text(name, "first\n")
                (owner.path / name).chmod(0o644)
                owner.write_text(name, "second\n")
                assert stat.S_IMODE((owner.path / name).stat().st_mode) == 0o600
            owner.append_text("log.jsonl", "first\n")
            (owner.path / "log.jsonl").chmod(0o640)
            owner.append_text("log.jsonl", "second\n")
            assert owner.read_text("log.jsonl") == "first\nsecond\n"
            assert stat.S_IMODE((owner.path / "log.jsonl").stat().st_mode) == 0o640
            owner.append_text("fresh-log.jsonl", "fresh\n")
            assert stat.S_IMODE((owner.path / "fresh-log.jsonl").stat().st_mode) == 0o644
    finally:
        os.umask(previous_mask)


@pytest.mark.parametrize("leaf", ["state.json", "inputs.json"])
def test_owned_json_target_borrows_without_paths_or_resources(tmp_path, artifact_resources, leaf):
    from dataclasses import FrozenInstanceError
    from specify_cli.workflows.engine import RunState, _OwnedJSONWriteTarget

    with handles.RunArtifacts(tmp_path, "target", create=True) as owner:
        count = len(artifact_resources)
        target = _OwnedJSONWriteTarget(owner, leaf)
        assert len(artifact_resources) == count
        assert target.owner is owner and target.name == leaf
        with pytest.raises(FrozenInstanceError):
            target.name = "other.json"
        with pytest.raises(TypeError):
            os.fspath(target)
        assert not hasattr(target, "close")
        RunState._atomic_write_json(target, {"value": "original"})
        selected_handle = owner.handle
    assert all(r["closes"] == 1 for r in artifact_resources)
    before = (owner.path / leaf).read_bytes()
    sentinel = os.open(tmp_path / "sentinel", os.O_CREAT | os.O_RDWR, 0o600)
    reused = sentinel
    try:
        if os.name != "nt" and sentinel != selected_handle:
            os.dup2(sentinel, selected_handle)
            reused = selected_handle
        identity = os.fstat(reused)
        with pytest.raises(ValueError, match="closed"):
            RunState._atomic_write_json(target, {"value": "forbidden"})
        assert os.path.samestat(os.fstat(reused), identity)
        assert (owner.path / leaf).read_bytes() == before
    finally:
        if reused != sentinel:
            os.close(reused)
        os.close(sentinel)
    assert all(r["closes"] == 1 for r in artifact_resources)


@pytest.mark.parametrize("name", ["workflow.yml", "../state.json", "", "STATE.json", Path("state.json"), None])
def test_owned_json_target_rejects_non_json_leaves(tmp_path, name):
    from specify_cli.workflows.engine import _OwnedJSONWriteTarget

    with handles.RunArtifacts(tmp_path, "target", create=True) as owner:
        with pytest.raises(ValueError, match="artifact name"):
            _OwnedJSONWriteTarget(owner, name)
        assert not list(owner.path.iterdir())
    with pytest.raises(TypeError, match="artifact owner"):
        _OwnedJSONWriteTarget(object(), "state.json")


@pytest.mark.parametrize("create", [False, True])
@pytest.mark.parametrize("bootstrap", [False, True])
def test_run_artifact_project_bootstrap_requires_separate_permission(tmp_path, create, bootstrap):
    project = tmp_path / "missing/nested/project"
    if create and bootstrap:
        with handles.RunArtifacts(project, "target", create=create, bootstrap_project=bootstrap) as owner:
            assert owner.handle is not None
            assert not list(owner.path.iterdir())
    else:
        with pytest.raises(FileNotFoundError):
            handles.RunArtifacts(project, "target", create=create, bootstrap_project=bootstrap)
    assert project.exists() is bootstrap
    if not create:
        assert not (project / ".specify").exists()


@pytest.mark.parametrize("capture", ["project", "run"])
def test_run_artifact_snapshot_failed_capture(
    tmp_path, monkeypatch, artifact_resources, capture,
):
    identity = handles._directory_identity
    calls = []

    def identify(handle, expected=None):
        calls.append(handle)
        if len(calls) == (1 if capture == "project" else 2):
            raise OSError(errno.ENOTSUP, "fixture identity unavailable")
        return identity(handle, expected)

    monkeypatch.setattr(handles, "_directory_identity", identify)
    owner = handles.RunArtifacts.__new__(handles.RunArtifacts)
    with pytest.raises(OSError, match="fixture identity unavailable"):
        owner.__init__(tmp_path, "snapshot", create=True)
    assert owner.handle is None
    assert owner._snapshot_selection is None
    assert artifact_resources
    assert all(r["closes"] == 1 for r in artifact_resources)
    count = len(artifact_resources)
    with pytest.raises(ValueError, match="not captured"):
        owner.read_snapshot()
    owner.close()
    assert len(artifact_resources) == count
    assert all(r["closes"] == 1 for r in artifact_resources)
    assert not list(tmp_path.rglob("workflow.yml"))


@pytest.mark.parametrize(
    "failure", ["none", "project", "run", "acquire", "read", "read-value", "decode"],
)
def test_run_artifact_snapshot_read_lifetime(
    tmp_path, monkeypatch, artifact_resources, failure,
):
    with handles.RunArtifacts(tmp_path, "snapshot", create=True) as owner:
        owner.write_text("workflow.yml", "workflow: {name: 审阅}\n")
    assert all(r["closes"] == 1 for r in artifact_resources)
    artifact_resources.clear()
    identity, source = handles._directory_identity, handles.source_bytes
    verified, reads = [], []
    selected = owner._snapshot_selection

    def identify(handle, expected=None):
        assert expected is not None  # No later enrollment as new historical evidence.
        role = "project" if not verified else "run"
        assert expected == dict(selected[2 if role == "project" else 3])
        verified.append((role, handle))
        if failure == role:
            raise ValueError("fixture identity mismatch")
        return identity(handle, expected)

    def read(handle, name):
        assert verified == [("project", verified[0][1]), ("run", handle)]
        assert name == "workflow.yml"
        reads.append(handle)
        if failure in {"read", "read-value"}:
            error = OSError if failure == "read" else ValueError
            raise error("fixture leaf failure")
        return b"\xff" if failure == "decode" else source(handle, name)

    monkeypatch.setattr(handles, "_directory_identity", identify)
    monkeypatch.setattr(handles, "source_bytes", read)
    if failure == "acquire":
        if os.name == "nt":
            native_open = handles._open_windows_child

            def open_child(parent, name, **kwargs):
                if name == "runs":
                    raise PermissionError("fixture acquisition denied")
                return native_open(parent, name, **kwargs)

            monkeypatch.setattr(handles, "_open_windows_child", open_child)
        else:
            native_open = os.open

            def open_child(name, *args, **kwargs):
                if name == "runs":
                    raise PermissionError("fixture acquisition denied")
                return native_open(name, *args, **kwargs)

            monkeypatch.setattr(handles.os, "open", open_child)
    if failure == "none":
        assert owner.read_snapshot() == "workflow: {name: 审阅}\n"
    else:
        error = {
            "project": ValueError, "run": ValueError, "acquire": PermissionError,
            "read": OSError, "read-value": ValueError, "decode": UnicodeDecodeError,
        }[failure]
        with pytest.raises(error):
            owner.read_snapshot()
    assert len(reads) == (failure in {"none", "read", "read-value", "decode"})
    assert owner.handle is None
    assert owner._snapshot_selection is selected
    assert artifact_resources
    assert all(r["closes"] == 1 for r in artifact_resources)


def test_run_artifact_snapshot_concurrent_inspections(tmp_path, monkeypatch, artifact_resources):
    from threading import Barrier

    with handles.RunArtifacts(tmp_path, "snapshot", create=True) as owner:
        owner.write_text("workflow.yml", "审阅\n")
    assert all(r["closes"] == 1 for r in artifact_resources)
    artifact_resources.clear()
    source = handles.source_bytes
    barrier = Barrier(4)
    readers = []

    def read(handle, name):
        readers.append(handle)
        barrier.wait(timeout=10)
        return source(handle, name)

    monkeypatch.setattr(handles, "source_bytes", read)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for _ in range(3):
            readers.clear()
            futures = [pool.submit(owner.read_snapshot) for _ in range(4)]
            assert [future.result(timeout=15) for future in futures] == ["审阅\n"] * 4
            assert len(set(readers)) == 4
            assert owner.handle is None
            assert artifact_resources
            assert all(r["closes"] == 1 for r in artifact_resources)


def test_run_artifact_snapshot_close_error_keeps_mutable_owner_closed(
    tmp_path, artifact_resources,
):
    owner = handles.RunArtifacts(tmp_path, "snapshot", create=True)
    owner.write_text("workflow.yml", "snapshot\n")

    def failed_close():
        raise OSError("fixture close failed")

    owner._owners.callback(failed_close)
    with pytest.raises(OSError, match="fixture close failed"):
        owner.close()
    assert owner.handle is None
    with pytest.raises(ValueError, match="closed"):
        owner.read_text("workflow.yml")
    owner.close()
    assert artifact_resources
    assert all(r["closes"] == 1 for r in artifact_resources)


def test_run_artifact_live_snapshot_uses_retained_handle(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    with handles.RunArtifacts(project, "snapshot", create=True) as owner:
        owner.write_text("workflow.yml", "original\n")
        if os.name == "nt":
            with pytest.raises(OSError):
                project.rename(tmp_path / "original")
        else:
            project.rename(tmp_path / "original")
            replacement = project / ".specify/workflows/runs/snapshot"
            replacement.mkdir(parents=True)
            (replacement / "workflow.yml").write_text("replacement\n")

        def refuse_reacquisition(*args, **kwargs):
            pytest.fail("Live inspection must use the already acquired owner")

        monkeypatch.setattr(handles, "_OwnedDirectory", refuse_reacquisition)
        assert owner.read_snapshot() == "original\n"


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX open failure; Windows native acquisition cases are separate",
)
def test_lifecycle_owned_directory_partial_acquisition_releases(tmp_path, monkeypatch):
    child = tmp_path / "child"
    child.mkdir()
    original = os.open
    opened = []

    def fail(path, *args, **kwargs):
        if path == "child":
            raise PermissionError("fixture acquisition denied")
        fd = original(path, *args, **kwargs)
        opened.append(fd)
        return fd

    monkeypatch.setattr(os, "open", fail)
    with pytest.raises(PermissionError, match="fixture acquisition denied"):
        handles._OwnedDirectory(child)
    assert opened
    for fd in opened:
        with pytest.raises(OSError):
            os.fstat(fd)


@pytest.mark.skipif(os.name == 'nt', reason='POSIX directory descriptor inheritance')
def test_review9_search_descriptor_cloexec_preserves_flags_and_bad_fd(tmp_path):
    import fcntl
    from specify_cli._file_handles import _directory_cloexec, _source_directory_flags

    fd = os.open(tmp_path, _source_directory_flags())
    try:
        flags = fcntl.fcntl(fd, fcntl.F_GETFD)
        _directory_cloexec(fd)
        assert fcntl.fcntl(fd, fcntl.F_GETFD) == flags | fcntl.FD_CLOEXEC
        assert os.fstat(fd).st_ino == tmp_path.stat().st_ino
    finally:
        os.close(fd)
    with pytest.raises(OSError) as error:
        _directory_cloexec(fd)
    assert error.value.errno == errno.EBADF


@pytest.mark.skipif(os.name == "nt", reason="POSIX acquired-object exchange")
@pytest.mark.parametrize("exchange", [False, True])
def test_round8_run_artifact_acquisition_cleanup(tmp_path, monkeypatch, exchange):
    runs = tmp_path / ".specify/workflows/runs"
    runs.mkdir(parents=True)
    sibling = runs / "sibling"
    sibling.mkdir()
    (sibling / "state.json").write_bytes(b"untouched")
    run = runs / "owned"
    if exchange:
        run.mkdir()
    else:
        run.symlink_to(sibling, target_is_directory=True)
    opened, closed = [], []
    original_open, original_close = os.open, os.close

    def acquire(path, flags, *args, **kwargs):
        if path == "owned" and exchange:
            run.rename(runs / "original")
            run.symlink_to(sibling, target_is_directory=True)
        fd = original_open(path, flags, *args, **kwargs)
        opened.append(fd)
        return fd

    def close(fd):
        closed.append(fd)
        return original_close(fd)

    monkeypatch.setattr(os, "open", acquire)
    monkeypatch.setattr(os, "close", close)
    with pytest.raises(OSError):
        handles.RunArtifacts(tmp_path, "owned", create=True)
    assert opened and sorted(opened) == sorted(closed)
    assert {p.name: p.read_bytes() for p in sibling.iterdir()} == {"state.json": b"untouched"}


@pytest.mark.parametrize("mode", [stat.S_IFLNK, stat.S_IFREG, stat.S_IFDIR])
@pytest.mark.parametrize("create", [False, True])
def test_round8_run_artifact_windows_acquired_mode(tmp_path, monkeypatch, mode, create):
    calls, closed = [], []

    @contextmanager
    def root(*args):
        yield SimpleNamespace(handle=0, path=tmp_path, identity={"scheme": "legacy64"})

    def child(parent, name, **kwargs):
        calls.append((name, kwargs))
        return len(calls)

    monkeypatch.setattr(handles, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(handles, "_OwnedDirectory", root)
    monkeypatch.setattr(handles, "_open_windows_child", child)
    monkeypatch.setattr(handles, "_windows_mode", lambda handle: mode if handle == 4 else stat.S_IFDIR)
    monkeypatch.setattr(handles, "_windows_api", lambda: SimpleNamespace(CloseHandle=closed.append))
    monkeypatch.setattr(handles, "_directory_identity", lambda *a: {"scheme": "legacy64"})
    if mode == stat.S_IFDIR:
        with handles.RunArtifacts(tmp_path, "owned", create=create) as owner:
            assert owner.handle == 4
    else:
        with pytest.raises(NotADirectoryError):
            handles.RunArtifacts(tmp_path, "owned", create=create)
    assert [options["follow_links"] for _, options in calls] == [True, True, True, False]
    assert all(options["disposition"] == (3 if create else 1) for _, options in calls)
    assert closed == [4, 3, 2, 1]


def test_round8_run_artifact_trusted_prefix_alias(tmp_path):
    from tests.workflows.subprocess_support import symlink_or_skip

    storage = tmp_path / "storage"
    storage.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    symlink_or_skip(project / ".specify", storage, directory=True)
    alias = tmp_path / "alias"
    symlink_or_skip(alias, project, directory=True)
    with handles.RunArtifacts(alias, "owned", create=True) as owner:
        owner.write_text("state.json", "selected")
    assert (storage / "workflows/runs/owned/state.json").read_text() == "selected"
