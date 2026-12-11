"""Observe only an owned process group/job before releasing its identity."""

from __future__ import annotations

import os
import sys
import time

from specify_cli._file_handles import linux_group_records


def _linux_group_live(group, deadline):
    for record in linux_group_records(group, deadline):
        boundary = record.rfind(b") ")
        opening = record.find(b" (")
        if opening < 1 or boundary <= opening or not record[:opening].isdigit():
            raise ValueError("Malformed owned process stat record")
        fields = record[boundary + 2:].split()
        if len(fields) < 3 or fields[0] not in {bytes([s]) for s in b"RSDZTWtXxKWPIN"}:
            raise ValueError("Malformed owned process stat fields")
        try:
            parent, recorded_group = int(fields[1]), int(fields[2])
        except ValueError:
            raise ValueError("Malformed owned process stat numeric fields") from None
        if parent < 0 or recorded_group < 0:
            raise ValueError("Invalid owned process stat identity")
        if recorded_group == group and fields[0] not in {b"Z", b"X", b"x"}:
            return True
    return False


def _darwin_group_live(group, deadline):
    import ctypes

    library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    listpids = library.proc_listpids
    listpids.argtypes = [
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    listpids.restype = ctypes.c_int
    # PROC_PGRP_ONLY selects this group in the kernel.
    size = listpids(2, group, None, 0)
    if size <= 0:
        raise OSError(ctypes.get_errno(), "Cannot enumerate owned process group")
    pids = (ctypes.c_int * (size // 4 + 32))()
    count = listpids(2, group, pids, ctypes.sizeof(pids))
    if count <= 0 or count >= ctypes.sizeof(pids):
        raise OSError("Incomplete owned process group observation")
    info = library.proc_pidinfo
    info.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint64,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    info.restype = ctypes.c_int
    for pid in pids[: count // 4]:
        if not pid:
            continue
        if time.monotonic() >= deadline:
            raise TimeoutError("Owned process group observation timed out")
        # proc_bsdinfo starts with flags, status, xstatus, pid, ppid.
        data = (ctypes.c_uint32 * 64)()
        length = info(pid, 3, 0, data, ctypes.sizeof(data))
        if length <= 0:
            import errno

            if ctypes.get_errno() == errno.ESRCH:
                continue
            raise OSError(ctypes.get_errno(), "Cannot observe owned process")
        if length < 20 or data[1] != 5:  # SZOMB
            return True
    return False


def job_live(job):
    import ctypes
    from ctypes import wintypes

    class Accounting(ctypes.Structure):
        _fields_ = [
            ("times", ctypes.c_int64 * 4),
            ("page_faults", wintypes.DWORD),
            ("total", wintypes.DWORD),
            ("active", wintypes.DWORD),
            ("terminated", wintypes.DWORD),
        ]

    query = ctypes.WinDLL("kernel32", use_last_error=True).QueryInformationJobObject
    query.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPVOID,
    ]
    query.restype = wintypes.BOOL
    data = Accounting()
    if not query(job, 1, ctypes.byref(data), ctypes.sizeof(data), None):
        raise ctypes.WinError(ctypes.get_last_error())
    return bool(data.active)


def quiescent(group, job, deadline):
    while time.monotonic() < deadline:
        live = (
            job_live(job)
            if os.name == "nt"
            else (
                _linux_group_live(group, deadline)
                if sys.platform.startswith("linux")
                else _darwin_group_live(group, deadline)
                if sys.platform == "darwin"
                else _unsupported()
            )
        )
        if not live:
            return True
        time.sleep(min(0.02, max(0, deadline - time.monotonic())))
    return False


def _unsupported():
    raise OSError("Owned process group observation is unavailable")
