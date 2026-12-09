"""Private platform primitives for confined filesystem operations."""

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
import errno
import os
import secrets
import stat
import struct
import sys
import tempfile
from pathlib import Path, PureWindowsPath
from typing import BinaryIO, Literal, NamedTuple, TextIO


_IdentityKind = Literal["fileid128", "legacy64"]


def rename_noreplace(source: Path, destination: Path) -> None:
    """Rename on the same filesystem without ever replacing the destination."""
    if os.name == "nt":
        os.rename(source, destination)  # Windows does not enable replacement for os.rename.
        return

    unsupported = "Atomic no-clobber rename is unavailable on this platform"
    if sys.platform not in {"darwin", "linux"}:
        raise OSError(errno.ENOTSUP, unsupported, source, None, destination)

    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        if sys.platform == "darwin":
            rename = libc.renamex_np
            rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
            args = (os.fsencode(source), os.fsencode(destination), 0x4)  # RENAME_EXCL
        else:
            rename = libc.renameat2
            rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            args = (-100, os.fsencode(source), -100, os.fsencode(destination), 1)  # AT_FDCWD, RENAME_NOREPLACE
    except (ImportError, AttributeError) as exc:
        raise OSError(errno.ENOTSUP, unsupported, source, None, destination) from exc

    rename.restype = ctypes.c_int
    if rename(*args) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), source, None, destination)


def workflow_discovery_mode(path):
    """Ordinary discovery metadata, without predicate error suppression.

    This does not establish a retained source capability. Callers classify the
    no-follow mode and apply their own absence/error policy.
    """
    return Path(path).stat(follow_symlinks=False).st_mode


class _WindowsFileIdentity(NamedTuple):
    kind: _IdentityKind
    volume: int
    file_id: bytes


def _open_windows_child(
    parent: int,
    name: str,
    *,
    directory: bool | None,
    access: int,
    sharing: int,
    allow_reparse: bool = False,
    disposition: int = 1,
    follow_links: bool = False,
) -> int:
    """Open one component relative to an already validated directory handle."""
    if (
        PureWindowsPath(name).parts != (name,)
        or PureWindowsPath(name).anchor
        or name == ".."
        or "\0" in name
    ):
        raise ValueError(f"Expected a single relative Windows path component: {name!r}")
    encoded_length = len(name.encode("utf-16-le", errors="surrogatepass"))
    if encoded_length > 65532:
        raise OSError(errno.ENAMETOOLONG, "Windows path component is too long", name)

    import ctypes
    from ctypes import wintypes
    from . import _windows_abi as abi

    native = ctypes.WinDLL("ntdll")
    create = native.NtCreateFile
    create.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        ctypes.c_uint32,
        abi._ObjectAttributesPointer,
        abi._IoStatusBlockPointer,
        wintypes.LPVOID,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        wintypes.LPVOID,
        ctypes.c_uint32,
    ]
    create.restype = ctypes.c_int32
    dos_error = native.RtlNtStatusToDosError
    dos_error.argtypes = [ctypes.c_int32]
    dos_error.restype = ctypes.c_uint32
    buffer = ctypes.create_unicode_buffer(name)
    unicode_name = abi._UnicodeString(
        encoded_length, encoded_length + 2, ctypes.cast(buffer, wintypes.LPWSTR)
    )
    # OBJ_DONT_REPARSE and FILE_OPEN_REPARSE_POINT keep resolution on this handle.
    attributes = abi._ObjectAttributes(
        ctypes.sizeof(abi._ObjectAttributes),
        parent,
        ctypes.pointer(unicode_name),
        0x40 | (0 if allow_reparse or follow_links else 0x1000),
        None,
        None,
    )
    handle = wintypes.HANDLE()
    status = abi._IoStatusBlock()
    options = (0 if follow_links else 0x00200000) | 0x20
    if directory is not None:
        options |= 0x1 if directory else 0x40
    result = create(
        ctypes.byref(handle),
        access | 0x100000,  # SYNCHRONIZE is required for synchronous I/O.
        ctypes.byref(attributes),
        ctypes.byref(status),
        None,
        0,
        sharing,
        disposition,
        options,
        None,
        0,
    )
    if result < 0:
        raise ctypes.WinError(dos_error(result))
    if not handle.value:
        raise OSError(errno.EBADF, "Native child open returned no handle", name)
    return handle.value


@contextmanager
def _windows_entry(parent: int, name: str, *, deleting: bool = False) -> Iterator[int]:
    """Open the leaf itself relative to its directory, including allowed links."""
    handle = _open_windows_child(
        parent,
        name,
        directory=None,
        access=0x80 | (0x10000 if deleting else 0),
        sharing=0x7,
        allow_reparse=True,
    )
    try:
        yield handle
    finally:
        _windows_api().CloseHandle(handle)


def _windows_mode(handle: int) -> int:
    import ctypes

    class Attributes(ctypes.Structure):
        _fields_ = [("attributes", ctypes.c_uint32), ("tag", ctypes.c_uint32)]

    info = Attributes()
    if not _windows_api().GetFileInformationByHandleEx(
        handle, 9, ctypes.byref(info), ctypes.sizeof(info)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    if info.attributes & 0x400:
        if info.tag != 0xA000000C:
            raise OSError(errno.ELOOP, "Unsupported Windows reparse point")
        return stat.S_IFLNK
    return stat.S_IFDIR if info.attributes & 0x10 else stat.S_IFREG


def _windows_readlink(handle: int) -> str:
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    control = kernel.DeviceIoControl
    control.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPDWORD,
        wintypes.LPVOID,
    ]
    control.restype = wintypes.BOOL
    buffer = ctypes.create_string_buffer(16384)
    length = wintypes.DWORD()
    if not control(
        handle, 0x900A8, None, 0, buffer, len(buffer), ctypes.byref(length), None
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    data = buffer.raw[: length.value]
    if len(data) < 20:
        raise OSError(errno.EIO, "Incomplete Windows symlink data")
    tag, size, _, offset, count, _, _, flags = struct.unpack_from("<IHHHHHHI", data)
    end = 20 + offset + count
    if (
        tag != 0xA000000C
        or offset % 2
        or not count
        or count % 2
        or flags & ~1
        or 8 + size > len(data)
        or end > 8 + size
    ):
        raise OSError(errno.EIO, "Invalid Windows symlink data")
    target = data[20 + offset : end].decode("utf-16-le", errors="surrogatepass")
    if "\0" in target:
        raise OSError(errno.EIO, "Invalid Windows symlink target")
    if not flags & 1 and target.startswith("\\??\\"):
        target = "\\\\?\\" + target[4:]
    return target


def _windows_directory_names(handle: int) -> list[str]:
    import ctypes

    buffer = ctypes.create_string_buffer(131072)
    names = []
    kind = 15  # FileFullDirectoryRestartInfo, then FileFullDirectoryInfo.
    while True:
        if not _windows_api().GetFileInformationByHandleEx(
            handle, kind, buffer, len(buffer)
        ):
            error = ctypes.get_last_error()
            if error == 18:  # ERROR_NO_MORE_FILES.
                return names
            raise ctypes.WinError(error)
        kind = 14
        data = buffer.raw
        offset = 0
        while True:
            if offset + 68 > len(data):
                raise OSError(errno.EIO, "Incomplete Windows directory entry")
            next_entry = struct.unpack_from("<I", data, offset)[0]
            size = struct.unpack_from("<I", data, offset + 60)[0]
            end = offset + 68 + size
            if not size or size % 2 or end > len(data):
                raise OSError(errno.EIO, "Invalid Windows directory entry")
            name = data[offset + 68 : end].decode("utf-16-le", errors="surrogatepass")
            if name not in (".", ".."):
                if (
                    PureWindowsPath(name).parts != (name,)
                    or PureWindowsPath(name).anchor
                    or "\0" in name
                ):
                    raise OSError(errno.EIO, "Invalid Windows directory component")
                names.append(name)
            if not next_entry:
                break
            if next_entry % 8 or next_entry < 68 + size:
                raise OSError(errno.EIO, "Invalid Windows directory entry offset")
            offset += next_entry


def _windows_delete(handle: int) -> None:
    """Mark the opened object for removal, never reopen its pathname."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    dispose = kernel.SetFileInformationByHandle
    dispose.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    dispose.restype = wintypes.BOOL
    delete = ctypes.c_int32(True)
    if not dispose(handle, 4, ctypes.byref(delete), ctypes.sizeof(delete)):
        raise ctypes.WinError(ctypes.get_last_error())


def _windows_api():
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    return kernel


def _open_windows_handle(
    path: Path,
    *,
    directory: bool,
    overwrite: bool = False,
    create_attributes: int | None = None,
    parent: int | None = None,
    traverse: bool = False,
    pin: bool = True,
) -> int:
    if parent is not None and (overwrite or create_attributes is not None):
        raise ValueError(
            "Relative Windows handle opens do not support creation or overwrite"
        )
    import ctypes
    from ctypes import wintypes

    class AttributeTagInfo(ctypes.Structure):
        _fields_ = [("attributes", wintypes.DWORD), ("tag", wintypes.DWORD)]

    kernel = _windows_api()
    access = (0x80 | (0x20 if traverse else 0x1)) if directory else 0x80000000
    if not pin:
        access = 0x80
    if overwrite:
        access = 0x40000000 | 0x80
    sharing = 0x3 if pin else 0x7
    if parent is None:
        # FILE_TRAVERSE participates in sharing checks without requiring enumeration.
        handle = kernel.CreateFileW(
            str(path),
            access,
            sharing,
            None,
            3 if create_attributes is None else 1,  # OPEN_EXISTING or CREATE_NEW.
            0x00200000 | 0x02000000 | (create_attributes or 0),
            None,
        )
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        handle = _open_windows_child(
            parent, str(path), directory=directory, access=access, sharing=sharing
        )
    try:
        attributes = AttributeTagInfo()
        if not kernel.GetFileInformationByHandleEx(
            handle, 9, ctypes.byref(attributes), ctypes.sizeof(attributes)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        if attributes.attributes & 0x400:
            raise OSError(
                errno.ELOOP, "Refusing a reparse-point filesystem path", str(path)
            )
        if bool(attributes.attributes & 0x10) != directory:
            raise OSError(errno.EINVAL, "Unexpected filesystem object type", str(path))
        return handle
    except BaseException:
        kernel.CloseHandle(handle)
        raise


@contextmanager
def _windows_handle(
    path: Path,
    *,
    directory: bool,
    parent: int | None = None,
    traverse: bool = False,
    pin: bool = True,
) -> Iterator[int]:
    """Open a non-reparse object, optionally relative to a retained parent."""
    if not pin:
        handle = _open_windows_handle(
            path, directory=directory, parent=parent, traverse=traverse, pin=False
        )
    elif parent is None and not traverse:
        handle = _open_windows_handle(path, directory=directory)
    else:
        handle = _open_windows_handle(
            path, directory=directory, parent=parent, traverse=traverse
        )
    try:
        yield handle
    finally:
        _windows_api().CloseHandle(handle)


def _windows_filesystem(handle: int) -> str:
    """Query the opened volume, including network filesystems, without a pathname."""
    import ctypes
    from ctypes import wintypes
    from . import _windows_abi as abi

    class FilesystemAttributes(ctypes.Structure):
        _fields_ = [
            ("attributes", ctypes.c_uint32),
            ("maximum_component", ctypes.c_int32),
            ("name_length", ctypes.c_uint32),
            ("name", ctypes.c_uint16 * 261),
        ]

    native = ctypes.WinDLL("ntdll")
    query = native.NtQueryVolumeInformationFile
    query.argtypes = [
        wintypes.HANDLE,
        abi._IoStatusBlockPointer,
        wintypes.LPVOID,
        ctypes.c_uint32,
        ctypes.c_int,
    ]
    query.restype = ctypes.c_int32
    dos_error = native.RtlNtStatusToDosError
    dos_error.argtypes = [ctypes.c_int32]
    dos_error.restype = ctypes.c_uint32
    attributes = FilesystemAttributes()
    status = abi._IoStatusBlock()
    result = query(
        handle,
        ctypes.byref(status),
        ctypes.byref(attributes),
        ctypes.sizeof(attributes),
        5,  # FileFsAttributeInformation.
    )
    if result != 0:
        raise ctypes.WinError(dos_error(result))
    length = attributes.name_length
    if not length or length % 2 or length > ctypes.sizeof(attributes.name):
        raise OSError(errno.EINVAL, "Invalid filesystem name from volume query")
    return bytes(attributes.name)[:length].decode("utf-16-le")


def _windows_legacy_file_id(handle: int) -> _WindowsFileIdentity:
    """Query a live legacy identity only on filesystems with usable 64-bit IDs."""
    import ctypes
    from ctypes import wintypes

    filesystem = _windows_filesystem(handle).upper()
    # ReFS needs 128 bits; unknown drivers may report non-identifying indexes.
    if filesystem not in {"FAT", "FAT32", "EXFAT", "NTFS"}:
        raise OSError(
            errno.ENOTSUP, f"No reliable legacy file identity for {filesystem}"
        )

    class FileInformation(ctypes.Structure):
        _fields_ = [
            ("attributes", ctypes.c_uint32),
            ("times", ctypes.c_uint32 * 6),
            ("volume", ctypes.c_uint32),
            ("size_high", ctypes.c_uint32),
            ("size_low", ctypes.c_uint32),
            ("links", ctypes.c_uint32),
            ("index_high", ctypes.c_uint32),
            ("index_low", ctypes.c_uint32),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    query = kernel.GetFileInformationByHandle
    query.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
    query.restype = wintypes.BOOL
    information = FileInformation()
    if not query(handle, ctypes.byref(information)):
        raise ctypes.WinError(ctypes.get_last_error())
    index = (information.index_high << 32) | information.index_low
    if not index:
        raise OSError(errno.ENOTSUP, "No usable legacy file identity")
    return _WindowsFileIdentity(
        "legacy64", information.volume, index.to_bytes(8, "little")
    )


def _windows_file_id(
    handle: int, *, kind: _IdentityKind | None = None
) -> _WindowsFileIdentity:
    """Select a supported identity once, or query the already selected scheme."""
    if kind == "legacy64":
        return _windows_legacy_file_id(handle)
    import ctypes
    from ctypes import wintypes

    class FileIdInfo(ctypes.Structure):
        _fields_ = [
            ("volume", ctypes.c_ulonglong),
            ("file_id", ctypes.c_ubyte * 16),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    info = kernel.GetFileInformationByHandleEx
    info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    info.restype = wintypes.BOOL
    identity = FileIdInfo()
    if not info(handle, 18, ctypes.byref(identity), ctypes.sizeof(identity)):
        error = ctypes.get_last_error()
        if kind is None and error in (1, 50, 87):
            return _windows_legacy_file_id(handle)
        raise ctypes.WinError(error)
    value = bytes(identity.file_id)
    if not any(value):
        if kind is None:
            return _windows_legacy_file_id(handle)
        raise OSError(errno.ENOTSUP, "No usable extended file identity")
    return _WindowsFileIdentity("fileid128", identity.volume, value)


def _windows_stat(handle: int) -> os.stat_result:
    """Get Python's native metadata without taking ownership of a borrowed handle."""
    import _winapi
    import msvcrt

    process = _winapi.GetCurrentProcess()
    duplicate = _winapi.DuplicateHandle(
        process, handle, process, 0, False, _winapi.DUPLICATE_SAME_ACCESS
    )
    try:
        fd = msvcrt.open_osfhandle(duplicate, os.O_RDONLY | os.O_NOINHERIT)
    except BaseException:
        _winapi.CloseHandle(duplicate)
        raise
    try:
        return os.fstat(fd)
    finally:
        os.close(fd)


def _windows_read_descriptor(handle: int) -> int:
    """Transfer a non-inheritable duplicate of the validated object to CRT."""
    import _winapi
    import msvcrt

    process = _winapi.GetCurrentProcess()
    duplicate = _winapi.DuplicateHandle(
        process, handle, process, 0, False, _winapi.DUPLICATE_SAME_ACCESS
    )
    try:
        return msvcrt.open_osfhandle(duplicate, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        _winapi.CloseHandle(duplicate)
        raise


@contextmanager
def windows_read_fd(handle: int) -> Iterator[int]:
    """Read the validated object through an independently owned duplicate."""
    fd = _windows_read_descriptor(handle)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _windows_overwrite_fd(path: Path) -> Iterator[int]:
    """Open/create without following a new leaf or changing the CRT mask."""
    try:
        handle = _open_windows_handle(path, directory=False, overwrite=True)
    except FileNotFoundError:
        attributes = _windows_creation_attributes()
        handle = _open_windows_handle(
            path, directory=False, overwrite=True, create_attributes=attributes
        )
    try:
        import msvcrt

        fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
    except BaseException:
        _windows_api().CloseHandle(handle)
        raise
    try:
        yield fd
    finally:
        os.close(fd)


def _windows_creation_attributes() -> int:
    """Capture CRT-masked permissions in independent runtime-owned storage."""
    with tempfile.TemporaryDirectory(prefix="specify-mode-") as directory:
        parent = Path(directory)
        with _windows_handle(parent, directory=True):
            probe = parent / f".specify-mode-{secrets.token_hex(16)}.tmp"
            fd = os.open(
                probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_BINARY, 0o666
            )
            try:
                readonly = not os.fstat(fd).st_mode & stat.S_IWRITE
            finally:
                try:
                    os.chmod(probe, 0o600)
                finally:
                    os.close(fd)
                    os.unlink(probe)
    return 0x1 if readonly else 0


def _write_windows_snapshot(parent: int, content: str) -> None:
    """Overwrite the retained leaf, preserving its write check and DACL.

    This snapshot-specific operation deliberately retains published non-atomic
    overwrite semantics. Failures after truncation can leave partial contents;
    JSON checkpoints continue to use the separate atomic replacement writer.
    """
    import _winapi
    import msvcrt

    handle = _open_windows_child(
        parent, "workflow.yml", directory=False, access=0x40000000 | 0x80,
        sharing=0x3, disposition=3,
    )
    try:
        if not stat.S_ISREG(_windows_mode(handle)):
            raise OSError(errno.EINVAL, "Run snapshot must be a regular file")
        process = _winapi.GetCurrentProcess()
        duplicate = _winapi.DuplicateHandle(
            process, handle, process, 0, False, _winapi.DUPLICATE_SAME_ACCESS
        )
        try:
            fd = msvcrt.open_osfhandle(duplicate, os.O_WRONLY | os.O_BINARY)
        except BaseException:
            _winapi.CloseHandle(duplicate)
            raise
        try:
            # Construct the borrowing wrapper before mutating the opened leaf.
            with borrowed_text_writer(fd, errors="backslashreplace") as stream:
                os.lseek(fd, 0, os.SEEK_SET)
                os.ftruncate(fd, 0)
                stream.write(content)
                stream.flush()
        finally:
            os.close(fd)
    finally:
        _windows_api().CloseHandle(handle)


@contextmanager
def borrowed_text_writer(
    fd: int, *, encoding: str = "utf-8", errors: str = "strict"
) -> Iterator[TextIO]:
    """Own a text wrapper while leaving its descriptor with the caller.

    The caller must establish its raw-descriptor cleanup before entering this
    context, including when wrapper construction fails. Closing a partially
    constructed or completed wrapper cannot close the borrowed descriptor.
    """
    with os.fdopen(fd, "w", encoding=encoding, errors=errors, closefd=False) as stream:
        yield stream


# Trusted installation metadata and standalone worker stdio.
def installation_directory_exists(path: Path) -> bool:
    """Probe trusted installation metadata, following its ordinary OS aliases."""
    return path.is_dir()


def same_installation_directory(path: Path, expected: Path) -> bool:
    """Compare directory objects with OS samefile identity, not path spelling."""
    actual_stat, expected_stat = path.stat(), expected.stat()
    return (
        stat.S_ISDIR(actual_stat.st_mode)
        and stat.S_ISDIR(expected_stat.st_mode)
        and os.path.samestat(actual_stat, expected_stat)
    )


class WorkerStdio(NamedTuple):
    incoming: BinaryIO
    outgoing: BinaryIO


def _close_stdio_stream(stream: BinaryIO | TextIO) -> None:
    with suppress(OSError):
        stream.close()


@contextmanager
def _stdio_control(fd: int, mode: str) -> Iterator[BinaryIO]:
    duplicate = os.dup(fd)
    try:
        os.set_inheritable(duplicate, False)
        if os.name == "nt":
            import msvcrt

            msvcrt.setmode(duplicate, os.O_BINARY)
        stream = os.fdopen(duplicate, mode, buffering=0)
    except BaseException:
        with suppress(OSError):
            os.close(duplicate)
        raise
    try:
        yield stream
    finally:
        _close_stdio_stream(stream)


@contextmanager
def worker_stdio() -> Iterator[WorkerStdio]:
    """Own control streams and isolate workload stdio before application imports.

    Borrow fd0/1/2 without closing them. Redirection stays in place on exit;
    restoring control fd1 would expose framing to subsequent workload output.
    """
    import sys

    # A closed standard descriptor must not be reused by the first duplicate.
    for fd in (0, 1, 2):
        os.fstat(fd)
    previous = sys.stdin, sys.stdout, sys.stderr
    with ExitStack() as owners:
        incoming = owners.enter_context(_stdio_control(0, "rb"))
        outgoing = owners.enter_context(_stdio_control(1, "wb"))
        eof_read, eof_write = os.pipe()
        try:
            # A closed-writer pipe provides EOF without NUL's character-device
            # isatty behavior on Windows, including for inherited helper stdin.
            os.close(eof_write)
            os.dup2(eof_read, 0)
        finally:
            # Own the read end immediately. Never retry a raw close error:
            # its number may already have been reused.
            os.close(eof_read)
        os.dup2(2, 1)
        streams = []
        for fd, mode, options in (
            (0, "r", {}),
            (1, "w", {"errors": "replace", "buffering": 1}),
            (2, "w", {"errors": "replace", "buffering": 1}),
        ):
            stream = open(fd, mode, encoding="utf-8", closefd=False, **options)
            owners.callback(_close_stdio_stream, stream)
            streams.append(stream)
        sys.stdin, sys.stdout, sys.stderr = streams
        try:
            yield WorkerStdio(incoming, outgoing)
        finally:
            sys.stdin, sys.stdout, sys.stderr = previous


def _check_directory_identity(value):
    """Validate durable evidence without opening a path or selecting a backend."""
    if not isinstance(value, dict):
        raise ValueError("Invalid directory identity")
    if value.get("platform") == "posix" and value.get("scheme") == "devino":
        if (
            set(value)
            not in (
                {"platform", "scheme", "device", "inode"},
                {"platform", "scheme", "device", "inode", "birth_ns"},
            )
            or any(
                type(value[k]) is not int or value[k] < 0 for k in ("device", "inode")
            )
            or not value["inode"]
        ):
            raise ValueError("Invalid POSIX directory identity")
        if "birth_ns" in value and (
            type(value["birth_ns"]) is not int or value["birth_ns"] < 0
        ):
            raise ValueError("Invalid directory birth time")
    elif (
        value.get("platform") == "windows"
        and isinstance(value.get("scheme"), str)
        and value.get("scheme") in {"fileid128", "legacy64"}
    ):
        size = 32 if value["scheme"] == "fileid128" else 16
        if (
            set(value) != {"platform", "scheme", "volume", "file_id"}
            or type(value["volume"]) is not int
            or not 0 <= value["volume"] < 2 ** (64 if size == 32 else 32)
            or not isinstance(value["file_id"], str)
            or len(value["file_id"]) != size
            or any(c not in "0123456789abcdef" for c in value["file_id"])
            or not int(value["file_id"], 16)
        ):
            raise ValueError("Invalid Windows directory identity")
    else:
        raise ValueError("Unsupported directory identity platform or scheme")


def _directory_identity(handle, expected=None):
    """Query the already selected identity scheme from an owned object."""
    if expected is not None:
        _check_directory_identity(expected)
        if expected["platform"] != ("windows" if os.name == "nt" else "posix"):
            raise OSError(errno.ENOTSUP, "Directory identity platform is unavailable")
    if os.name == "nt":
        value = _windows_file_id(
            handle, kind=None if expected is None else expected["scheme"]
        )
        result = {
            "platform": "windows",
            "scheme": value.kind,
            "volume": value.volume,
            "file_id": value.file_id.hex(),
        }
    else:
        value = os.fstat(handle)
        if not stat.S_ISDIR(value.st_mode):
            raise NotADirectoryError("Execution root is not a directory")
        result = {
            "platform": "posix",
            "scheme": "devino",
            "device": value.st_dev,
            "inode": value.st_ino,
        }
        birth = getattr(value, "st_birthtime_ns", None)
        if birth is None and hasattr(value, "st_birthtime"):
            birth = int(value.st_birthtime * 1_000_000_000)
        if birth is not None:
            result["birth_ns"] = birth
    _check_directory_identity(result)
    if expected is not None and result != expected:
        raise ValueError("Bound execution root identity changed")
    return result


def _directory_cloexec(fd):
    """Use fcntl for search-only descriptors (Darwin rejects their ioctl)."""
    import fcntl

    flags = fcntl.fcntl(fd, fcntl.F_GETFD)
    fcntl.fcntl(fd, fcntl.F_SETFD, flags | fcntl.FD_CLOEXEC)


def _source_directory_flags():
    import sys

    access = getattr(os, "O_PATH", 0) or getattr(os, "O_SEARCH", 0)
    if not access:
        access = 0x40000000 if sys.platform == "darwin" else os.O_RDONLY
    return access | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)


def source_child(parent, name):
    """Open a no-follow directory below a retained parent."""
    if os.name == "nt":
        handle = _open_windows_child(
            parent, name, directory=True, access=0x80 | 0x20, sharing=0x3
        )
        return handle, lambda: _windows_api().CloseHandle(handle)
    fd = os.open(name, _source_directory_flags(), dir_fd=parent)
    return fd, lambda: os.close(fd)


def source_names(handle, parent, name, identity):
    if os.name == "nt":
        if parent is None:
            raise OSError(errno.ENOTSUP, "Source enumeration needs a retained parent")
        fd = _open_windows_child(
            parent, name, directory=True, access=0x80 | 0x1, sharing=0x3
        )
        try:
            _directory_identity(fd, identity)
            return _windows_directory_names(fd)
        finally:
            _windows_api().CloseHandle(fd)
    fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=handle)
    try:
        return os.listdir(fd)
    finally:
        os.close(fd)


def source_mode(parent, name):
    if os.name == "nt":
        with _windows_entry(parent, name) as fd:
            return _windows_mode(fd)
    return os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode


def _source_descriptor(parent, name):
    """Acquire once; return ownership of the actual no-follow regular file."""
    with ExitStack() as owners:
        if os.name == "nt":
            import _winapi

            handle = _open_windows_child(
                parent, name, directory=False, access=0x80 | 0x1, sharing=0x7
            )
            try:
                if not stat.S_ISREG(_windows_mode(handle)):
                    raise OSError(errno.EINVAL, "Source must be a regular file")
                fd = _windows_read_descriptor(handle)
                owners.callback(os.close, fd)
            finally:
                # The CRT duplicate retains the same validated object. Keep its
                # cleanup armed until releasing the original also succeeds.
                _winapi.CloseHandle(handle)
        else:
            fd = os.open(
                name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                dir_fd=parent,
            )
            owners.callback(os.close, fd)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError(errno.EINVAL, "Source must be a regular file")
        owners.pop_all()  # Ownership passes to io.open's FileIO, never a path.
        return fd


def source_open(parent, name, mode="r", buffering=-1, encoding=None, errors=None, newline=None):
    """Standard read wrappers over an owned anchored file, with Path.open options.

    io.open validates options and owns the opener's descriptor on all later
    wrapper-construction and close paths. Its opener never opens the pathname.
    Each call acquires a new file object, so streams have independent offsets.
    """
    import io

    if mode not in {"r", "rt", "rb"}:
        raise ValueError(f"Invalid source read mode: {mode!r}")
    return io.open(
        name, mode, buffering, encoding, errors, newline,
        opener=lambda _path, _flags: _source_descriptor(parent, name),
    )


def source_bytes(parent, name):
    with source_open(parent, name, "rb") as stream:
        return stream.read()


def check_directory_cwd(identity):
    if os.name == "nt":
        with _windows_handle(Path("."), directory=True, traverse=True) as handle:
            _directory_identity(handle, identity)
    else:
        fd = os.open(".", _source_directory_flags())
        try:
            _directory_identity(fd, identity)
        finally:
            os.close(fd)


def linux_group_records(group, deadline):
    """Kernel-filter candidates before procfs reads; never adopt scanned PIDs."""
    import time

    with os.scandir("/proc") as entries:
        for entry in entries:
            if time.monotonic() >= deadline:
                raise TimeoutError("Owned process group observation timed out")
            if not entry.name.isdecimal():
                continue
            pid = int(entry.name)
            try:
                if os.getpgid(pid) != group:
                    continue
                with open(Path(entry.path) / "stat", "rb") as stream:
                    yield stream.read()
            except (FileNotFoundError, ProcessLookupError):
                continue


def _windows_rename_relative(handle, parent, name):
    """Atomically replace one sibling through retained native directory handles."""
    import ctypes
    from ctypes import wintypes
    from . import _windows_abi as abi

    class Rename(ctypes.Structure):
        _fields_ = [
            ("replace", ctypes.c_ubyte),
            ("root", wintypes.HANDLE),
            ("length", wintypes.DWORD),
            ("name", ctypes.c_wchar * len(name)),
        ]

    data = Rename(1, parent, len(name.encode("utf-16-le")), name)
    status = abi._IoStatusBlock()
    native = ctypes.WinDLL("ntdll")
    rename = native.NtSetInformationFile
    rename.argtypes = [wintypes.HANDLE, abi._IoStatusBlockPointer, wintypes.LPVOID,
                       wintypes.ULONG, ctypes.c_int]
    rename.restype = ctypes.c_int32
    result = rename(handle, ctypes.byref(status), ctypes.byref(data),
                    Rename.name.offset + data.length, 10)
    if result < 0:
        error = native.RtlNtStatusToDosError
        error.argtypes = [ctypes.c_int32]
        error.restype = wintypes.ULONG
        raise ctypes.WinError(error(result))


class RunArtifacts:
    """One invocation's selected run directory, retained through terminal saves.

    Standalone RunState keeps its existing pathname API. Invocation operations
    never reconstruct that pathname for mutable operations after acquisition,
    including temp cleanup. Snapshot inspection has a separate readonly lifetime.
    """

    def __init__(self, project_root, run_id, *, create=False, bootstrap_project=False, _expected=None):
        self._owners = ExitStack()
        self.handle = None
        self._snapshot_selection = None
        try:
            if bootstrap_project:
                # Ordinary execute retains legacy preselection creation and
                # trusted aliases. This grants no strict-root or race guarantee.
                Path(project_root).mkdir(parents=True, exist_ok=True)
            # Storage retains its initial trusted aliases. This does not select
            # a workflow source/execution root, whose strict walk is unchanged.
            root = self._owners.enter_context(_OwnedDirectory(
                Path(project_root).resolve(strict=True),
                None if _expected is None else _expected[0],
            ))
            self.project_handle = root.handle
            self.project_path = root.path
            handle = root.handle
            for index, name in enumerate((".specify", "workflows", "runs", run_id)):
                run_leaf = index == 3
                if os.name == "nt":
                    child = _open_windows_child(
                        handle, name, directory=True, access=0x80 | 0x20,
                        sharing=0x3, disposition=3 if create else 1,
                        follow_links=not run_leaf,
                    )
                    self._owners.callback(_windows_api().CloseHandle, child)
                    mode = _windows_mode(child)
                    if not stat.S_ISDIR(mode) or (run_leaf and stat.S_ISLNK(mode)):
                        raise NotADirectoryError(name)
                else:
                    if create:
                        try:
                            os.mkdir(name, dir_fd=handle)
                        except FileExistsError:
                            pass
                    flags = _source_directory_flags()
                    if not run_leaf:
                        flags &= ~os.O_NOFOLLOW
                    child = os.open(name, flags, dir_fd=handle)
                    self._owners.callback(os.close, child)
                handle = child
            identity = _directory_identity(handle, None if _expected is None else _expected[1])
            self.path = root.path / ".specify" / "workflows" / "runs" / run_id
            # Publish evidence only after both acquired objects were identified.
            # Tuples keep this private ticket independent of mutable state/paths.
            self._snapshot_selection = (
                root.path, run_id, tuple(root.identity.items()), tuple(identity.items()),
            )
            self.handle = handle
        except BaseException:
            self.close()
            raise

    def _require_open(self):
        if self.handle is None:
            raise ValueError("Run artifact owner is closed")

    def read_text(self, name):
        self._require_open()
        import io

        with io.TextIOWrapper(io.BytesIO(source_bytes(self.handle, name)), encoding="utf-8") as stream:
            return stream.read()

    @property
    def snapshot_path(self):
        if self._snapshot_selection is None:
            raise ValueError("Run snapshot selection was not captured")
        project, run_id, _, _ = self._snapshot_selection
        return project / ".specify" / "workflows" / "runs" / run_id / "workflow.yml"

    def read_snapshot(self):
        """Inspect workflow.yml without reviving closed invocation authority.

        Saved filesystem IDs have the documented post-close reuse limitations;
        neither the directory's history nor the snapshot contents are frozen.
        """
        if self.handle is not None:
            return self.read_text("workflow.yml")
        if self._snapshot_selection is None:
            raise ValueError("Run snapshot selection was not captured")
        project, run_id, project_identity, run_identity = self._snapshot_selection
        with RunArtifacts(
            project, run_id, create=False,
            _expected=(dict(project_identity), dict(run_identity)),
        ) as inspection:
            # Read from the very handle verified during acquisition, even if
            # its pathname is exchanged after that verification.
            return inspection.read_text("workflow.yml")

    @contextmanager
    def _writer(self, name, *, append=False, on_create=None, mode=0o600):
        self._require_open()
        if os.name == "nt":
            import msvcrt
            import _winapi

            handle = _open_windows_child(
                self.handle, name, directory=False,
                access=0x40000000 | 0x80 | (0 if append else 0x10000),
                sharing=0x7, disposition=3 if append else 2,
            )
            if on_create is not None:
                on_create()
            try:
                if not stat.S_ISREG(_windows_mode(handle)):
                    raise OSError(errno.EINVAL, "Run artifact must be a regular file")
                process = _winapi.GetCurrentProcess()
                duplicate = _winapi.DuplicateHandle(
                    process, handle, process, 0, False, _winapi.DUPLICATE_SAME_ACCESS
                )
                try:
                    fd = msvcrt.open_osfhandle(duplicate, os.O_WRONLY | os.O_BINARY)
                except BaseException:
                    _winapi.CloseHandle(duplicate)
                    raise
                try:
                    if append:
                        os.lseek(fd, 0, os.SEEK_END)
                    with borrowed_text_writer(fd, errors="backslashreplace") as stream:
                        yield stream, handle
                finally:
                    os.close(fd)
            finally:
                _windows_api().CloseHandle(handle)
        else:
            fd = os.open(
                name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
                | os.O_CLOEXEC | (os.O_APPEND if append else os.O_EXCL),
                0o666 if append else mode, dir_fd=self.handle,
            )
            if on_create is not None:
                on_create()
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise OSError(errno.EINVAL, "Run artifact must be a regular file")
                with borrowed_text_writer(fd, errors="backslashreplace") as stream:
                    yield stream, None
            finally:
                os.close(fd)

    def write_snapshot(self, content: str) -> None:
        """Persist workflow.yml through this invocation's retained run owner."""
        self._require_open()
        if os.name == "nt":
            _write_windows_snapshot(self.handle, content)
        else:
            self.write_text("workflow.yml", content, mode=0o666, preserve_posix_mode=True)

    def write_text(self, name, content, *, mode=0o600, preserve_posix_mode=False):
        self._require_open()
        preserved_mode = None
        if preserve_posix_mode and os.name != "nt":
            try:
                previous = source_mode(self.handle, name)
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISREG(previous):
                    raise OSError(errno.EINVAL, "Run snapshot must be a regular file", name)
                preserved_mode = stat.S_IMODE(previous)
        temporary = f".{name}.{secrets.token_hex(16)}.tmp"
        created = False

        def own():
            nonlocal created
            created = True

        try:
            # Keep reused snapshot data private until its complete contents and
            # captured POSIX mode are ready. Fresh files retain umask filtering.
            temporary_mode = mode if preserved_mode is None else 0o600
            with self._writer(temporary, on_create=own, mode=temporary_mode) as (stream, handle):
                stream.write(content)
                stream.flush()
                if preserved_mode is not None:
                    os.fchmod(stream.fileno(), preserved_mode)
                if os.name == "nt":
                    _windows_rename_relative(handle, self.handle, name)
                    created = False
            if os.name != "nt":
                os.replace(temporary, name, src_dir_fd=self.handle, dst_dir_fd=self.handle)
                created = False
        finally:
            if created:
                if os.name == "nt":
                    with _windows_entry(self.handle, temporary, deleting=True) as handle:
                        _windows_delete(handle)
                else:
                    os.unlink(temporary, dir_fd=self.handle)

    def append_text(self, name, content):
        with self._writer(name, append=True) as (stream, _):
            stream.write(content)

    def close(self):
        try:
            self._owners.close()
        finally:
            # A failed native close must never leave mutable authority alive.
            self.handle = None

    def __enter__(self):
        self._require_open()
        return self

    def __exit__(self, *args):
        self.close()


class _OwnedDirectory:
    """Strict root walk and live object ownership, separate from trusted aliases.

    No path resolution follows selection. Native references remain alive until
    close, including ancestors on Windows, where pinning excludes delete sharing.
    """

    def __init__(self, target, expected=None):
        self._owners = ExitStack()
        self.path = Path(target)
        self.handle = None
        try:
            if not self.path.is_absolute() or "\0" in str(self.path):
                raise ValueError("Directory root must be absolute and NUL-free")
            if os.name != "nt":
                if (
                    not os.supports_dir_fd
                    or not hasattr(os, "O_NOFOLLOW")
                    or not hasattr(os, "O_DIRECTORY")
                ):
                    raise OSError(
                        errno.ENOTSUP,
                        "Strict directory-relative traversal is unavailable",
                    )
                access = getattr(os, "O_PATH", 0) or getattr(os, "O_SEARCH", 0)
                if not access:
                    import sys

                    access = 0x40000000 if sys.platform == "darwin" else os.O_RDONLY
                self._flags = flags = (
                    access
                    | os.O_DIRECTORY
                    | os.O_NOFOLLOW
                    | getattr(os, "O_CLOEXEC", 0)
                )

                def opened(name, parent=None):
                    fd = os.open(
                        name, flags, **({} if parent is None else {"dir_fd": parent})
                    )
                    self._owners.callback(os.close, fd)
                    return fd
            else:

                def opened(name, parent=None):
                    handle = _open_windows_handle(
                        Path(name), directory=True, parent=parent, traverse=True
                    )
                    self._owners.callback(_windows_api().CloseHandle, handle)
                    return handle

            stack = [opened(self.path.anchor)]
            names = []
            for part in self.path.parts[1:]:
                if part == "..":
                    # Every preceding component was opened, even before '..'.
                    if names:
                        names.pop()
                        stack.pop()
                else:
                    stack.append(opened(part, stack[-1]))
                    names.append(part)
            self.path = Path(self.path.anchor).joinpath(*names)
            self.handle = stack[-1]
            self.parent_handle = stack[-2] if len(stack) > 1 else None
            self.name = names[-1] if names else None
            self._walk = list(zip(stack, names, stack[1:]))
            self.identity = _directory_identity(self.handle, expected)
        except BaseException:
            self.close()
            raise

    def check_cwd(self):
        """Compare the actual cwd object, independent of its displayed spelling."""
        if os.name == "nt":
            with _windows_handle(Path("."), directory=True, traverse=True) as handle:
                _directory_identity(handle, self.identity)
        else:
            fd = os.open(".", self._flags)
            try:
                _directory_identity(fd, self.identity)
            finally:
                os.close(fd)

    def check_path(self):
        """Check launch spelling against retained parents, without reacquiring it.

        Windows pins every component. POSIX allows rename while handles remain
        open, so reject an exchanged execution path before launching workload.
        This is selection validation, not a sandbox for subsequent workload I/O.
        """
        if os.name != "nt":
            for parent, name, child in self._walk:
                current = os.stat(name, dir_fd=parent, follow_symlinks=False)
                selected = os.fstat(child)
                if not stat.S_ISDIR(current.st_mode) or (
                    current.st_dev, current.st_ino
                ) != (selected.st_dev, selected.st_ino):
                    raise OSError(errno.ESTALE, "Bound execution root path changed")

    def close(self):
        self._owners.close()
        self.handle = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def _duplicate_pipe(stream, mode):
    """Independently owned, non-inheritable unbuffered pipe; caller closes it."""
    fd = os.dup(stream.fileno())
    try:
        os.set_inheritable(fd, False)
        if os.name == "nt":
            import msvcrt

            msvcrt.setmode(fd, os.O_BINARY)
        return os.fdopen(fd, mode, buffering=0)
    except BaseException:
        os.close(fd)
        raise


def read_run_text(path):
    """Legacy standalone artifact reads retain their pathname compatibility."""
    with open(path, encoding="utf-8") as stream:
        return stream.read()
