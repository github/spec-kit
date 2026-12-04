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
        reads.append((str(path), mode))
        assert str(path) == "/proc/100/stat"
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
