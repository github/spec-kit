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
