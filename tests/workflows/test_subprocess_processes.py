"""Owned process observation filters before reads and parses arbitrary comm bytes."""

import io
import time
from types import SimpleNamespace

import pytest

from specify_cli import _file_handles as native
from specify_cli.workflows import _subprocess_processes as processes


@pytest.mark.parametrize("state,live", [(b"S", True), (b"R", True), (b"Z", False), (b"X", False)])
def test_owned_procfs_byte_records(monkeypatch, state, live):
    record = b"100 (name \xff (nested)\ncomm) " + state + b" 1 100 100 0 0"
    monkeypatch.setattr(processes, "linux_group_records", lambda *a: iter([record]))
    assert processes._linux_group_live(100, time.monotonic() + 1) is live


@pytest.mark.parametrize("record", [b"bad", b"1 (comm) S", b"1 (comm) S nope 100", b"1 (comm) S 1 -1"])
def test_malformed_owned_procfs_is_explicit(monkeypatch, record):
    monkeypatch.setattr(processes, "linux_group_records", lambda *a: iter([record]))
    with pytest.raises(ValueError, match="process stat"):
        processes._linux_group_live(100, time.monotonic() + 1)


def test_changed_group_is_rechecked(monkeypatch):
    monkeypatch.setattr(processes, "linux_group_records", lambda *a: iter([b"1 (comm) S 1 200"]))
    assert not processes._linux_group_live(100, time.monotonic() + 1)


@pytest.mark.parametrize("failure", [None, PermissionError("owned denied"), ProcessLookupError()])
def test_kernel_group_filter_precedes_reads(monkeypatch, failure):
    from contextlib import nullcontext

    entries = [SimpleNamespace(name=n, path="/proc/" + n) for n in ("self", "200", "100")]
    monkeypatch.setattr(native.os, "scandir", lambda p: nullcontext(entries))
    monkeypatch.setattr(native.os, "getpgid", lambda pid: pid, raising=False)
    reads = []

    def read(path, mode):
        reads.append((path.as_posix(), mode))
        assert path.as_posix() == "/proc/100/stat"
        if failure is not None:
            raise failure
        return io.BytesIO(b"100 (comm) S 1 100")

    monkeypatch.setattr("builtins.open", read)
    if isinstance(failure, PermissionError):
        with pytest.raises(PermissionError, match="owned denied"):
            list(native.linux_group_records(100, time.monotonic() + 1))
    else:
        result = list(native.linux_group_records(100, time.monotonic() + 1))
        assert bool(result) is (failure is None)
    assert reads == [("/proc/100/stat", "rb")]


def test_procfs_deadline_and_unclassifiable_candidate(monkeypatch):
    from contextlib import nullcontext

    entry = SimpleNamespace(name="100", path="/proc/100")
    monkeypatch.setattr(native.os, "scandir", lambda p: nullcontext([entry]))
    with pytest.raises(TimeoutError):
        list(native.linux_group_records(100, 0))

    def denied(pid):
        raise PermissionError("cannot classify")

    monkeypatch.setattr(native.os, "getpgid", denied, raising=False)
    with pytest.raises(PermissionError, match="classify"):
        list(native.linux_group_records(100, time.monotonic() + 1))


@pytest.mark.parametrize("case", [
    "live", "zombie", "zero-pid", "esrch", "enumeration-error", "query-error",
    "empty-result", "full-buffer", "short-record", "deadline",
])
def test_round2_darwin_observation_decisions(monkeypatch, case):
    import ctypes
    import errno

    calls = []

    def listpids(kind, group, buffer, capacity):
        assert (kind, group) == (2, 321)
        calls.append("enumerate")
        if buffer is None:
            return -1 if case == "enumeration-error" else 4
        buffer[0] = 0 if case == "zero-pid" else 123
        return capacity if case == "full-buffer" else 0 if case == "empty-result" else 4

    def pidinfo(pid, flavor, argument, data, capacity):
        assert (pid, flavor, argument) == (123, 3, 0)
        calls.append("query")
        if case in {"esrch", "query-error"}:
            ctypes.set_errno(errno.ESRCH if case == "esrch" else errno.EACCES)
            return -1
        data[1] = 5 if case in {"zombie", "short-record"} else 2
        return 4 if case == "short-record" else 20

    monkeypatch.setattr(ctypes, "CDLL", lambda *a, **k: SimpleNamespace(
        proc_listpids=listpids, proc_pidinfo=pidinfo,
    ))
    monkeypatch.setattr(processes, "time", SimpleNamespace(monotonic=lambda: 1))
    if case in {"enumeration-error", "query-error", "empty-result", "full-buffer", "deadline"}:
        with pytest.raises(OSError):
            processes._darwin_group_live(321, 1 if case == "deadline" else 2)
    else:
        assert processes._darwin_group_live(321, 2) is (case in {"live", "short-record"})
    if case in {"deadline", "zero-pid", "enumeration-error", "empty-result", "full-buffer"}:
        assert "query" not in calls


@pytest.mark.parametrize("active", [0, 1, 9, None])
def test_round2_windows_job_observation(monkeypatch, active):
    import ctypes

    def query(job, kind, data, size, returned):
        assert (job, kind, returned) == (42, 1, None)
        assert size == ctypes.sizeof(data._obj)
        data._obj.active = active or 0
        return active is not None

    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: SimpleNamespace(
        QueryInformationJobObject=query,
    ), raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(ctypes, "WinError", lambda code: OSError(code, "query denied"), raising=False)
    if active is None:
        with pytest.raises(OSError, match="query denied"):
            processes.job_live(42)
    else:
        assert processes.job_live(42) is bool(active)


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32", "unsupported"])
@pytest.mark.parametrize("case", ["immediate", "eventual", "live", "expired", "error"])
def test_round2_quiescent_dispatch_and_deadlines(monkeypatch, platform, case):
    now, calls = [0.0], []

    def observe(*args):
        calls.append(args)
        if case == "error":
            raise OSError("unobservable")
        return case == "live" or case == "eventual" and len(calls) == 1

    monkeypatch.setattr(processes, "os", SimpleNamespace(name="nt" if platform == "win32" else "posix"))
    monkeypatch.setattr(processes, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(processes, "time", SimpleNamespace(
        monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
    ))
    for observer in ("job_live", "_linux_group_live", "_darwin_group_live"):
        monkeypatch.setattr(processes, observer, observe)
    deadline = 0 if case == "expired" else 0.05
    if case != "expired" and (platform == "unsupported" or case == "error"):
        with pytest.raises(OSError):
            processes.quiescent(321, 42, deadline)
    else:
        assert processes.quiescent(321, 42, deadline) is (case in {"immediate", "eventual"})
    assert now[0] <= 0.05
    if case == "expired":
        assert calls == []
    elif platform != "unsupported":
        assert calls[0] == ((42,) if platform == "win32" else (321, deadline))
