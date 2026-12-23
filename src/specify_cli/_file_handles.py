"""Private platform primitives for confined filesystem operations."""

from collections.abc import Iterator
from contextlib import contextmanager
import errno
import functools
import os
import secrets
import stat
import struct
import sys
import tempfile
from pathlib import Path, PureWindowsPath
from typing import Literal, NamedTuple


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


class _WindowsFileIdentity(NamedTuple):
    kind: _IdentityKind
    volume: int
    file_id: bytes


def _open_windows_child(
    parent: int, name: str, *, directory: bool | None, access: int,
    sharing: int, allow_reparse: bool = False,
) -> int:
    """Open one component relative to an already validated directory handle."""
    if PureWindowsPath(name).parts != (name,) or PureWindowsPath(name).anchor or name == ".." or "\0" in name:
        raise ValueError(f"Expected a single relative Windows path component: {name!r}")
    return _nt_open_relative(
        parent, name, directory=directory, access=access, sharing=sharing,
        allow_reparse=allow_reparse,
    )


def _windows_reopen(handle: int, *, access: int, sharing: int) -> int:
    """Open another handle on the object ``handle`` refers to, not on any name.

    A relative open with an empty name reaches the object itself, so a rename
    or replacement of its name cannot redirect it.
    """
    return _nt_open_relative(handle, "", directory=None, access=access, sharing=sharing)


def _nt_open_relative(
    parent: int, name: str, *, directory: bool | None, access: int,
    sharing: int, allow_reparse: bool = False,
) -> int:
    """``NtCreateFile`` open of ``name`` relative to ``parent``; callers validate ``name``."""
    encoded_length = len(name.encode("utf-16-le", errors="surrogatepass"))
    if encoded_length > 65532:
        raise OSError(errno.ENAMETOOLONG, "Windows path component is too long", name)

    import ctypes
    from ctypes import wintypes
    from . import _windows_abi as abi

    native = ctypes.WinDLL("ntdll")
    create = native.NtCreateFile
    create.argtypes = [
        ctypes.POINTER(wintypes.HANDLE), ctypes.c_uint32,
        abi._ObjectAttributesPointer, abi._IoStatusBlockPointer,
        wintypes.LPVOID, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, wintypes.LPVOID, ctypes.c_uint32,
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
        ctypes.sizeof(abi._ObjectAttributes), parent, ctypes.pointer(unicode_name),
        0x40 | (0 if allow_reparse else 0x1000), None, None,
    )
    handle = wintypes.HANDLE()
    status = abi._IoStatusBlock()
    options = 0x00200000 | 0x20  # FILE_OPEN_REPARSE_POINT | FILE_SYNCHRONOUS_IO_NONALERT.
    if directory is not None:
        options |= 0x1 if directory else 0x40
    result = create(
        ctypes.byref(handle), access | 0x100000,  # SYNCHRONIZE is required for synchronous I/O.
        ctypes.byref(attributes), ctypes.byref(status), None, 0,
        sharing, 1, options, None, 0,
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
        parent, name, directory=None, access=0x80 | (0x10000 if deleting else 0),
        sharing=0x7, allow_reparse=True,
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
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.LPDWORD, wintypes.LPVOID,
    ]
    control.restype = wintypes.BOOL
    buffer = ctypes.create_string_buffer(16384)
    length = wintypes.DWORD()
    if not control(
        handle, 0x900A8, None, 0, buffer, len(buffer), ctypes.byref(length), None
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    data = buffer.raw[:length.value]
    if len(data) < 20:
        raise OSError(errno.EIO, "Incomplete Windows symlink data")
    tag, size, _, offset, count, _, _, flags = struct.unpack_from("<IHHHHHHI", data)
    end = 20 + offset + count
    if (
        tag != 0xA000000C or offset % 2 or not count or count % 2 or flags & ~1
        or 8 + size > len(data) or end > 8 + size
    ):
        raise OSError(errno.EIO, "Invalid Windows symlink data")
    target = data[20 + offset:end].decode("utf-16-le", errors="surrogatepass")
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
        if not _windows_api().GetFileInformationByHandleEx(handle, kind, buffer, len(buffer)):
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
            name = data[offset + 68:end].decode("utf-16-le", errors="surrogatepass")
            if name not in (".", ".."):
                if PureWindowsPath(name).parts != (name,) or PureWindowsPath(name).anchor or "\0" in name:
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
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD
    ]
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    return kernel


def _open_windows_handle(
    path: Path, *, directory: bool, overwrite: bool = False,
    create_attributes: int | None = None, parent: int | None = None, traverse: bool = False,
    pin: bool = True,
) -> int:
    if parent is not None and create_attributes is not None:
        raise ValueError("Relative Windows handle opens do not support creation")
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
            str(path), access, sharing, None,
            3 if create_attributes is None else 1,  # OPEN_EXISTING or CREATE_NEW.
            0x00200000 | 0x02000000 | (create_attributes or 0), None,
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
            raise OSError(errno.ELOOP, "Refusing a reparse-point filesystem path", str(path))
        if bool(attributes.attributes & 0x10) != directory:
            raise OSError(errno.EINVAL, "Unexpected filesystem object type", str(path))
        return handle
    except BaseException:
        kernel.CloseHandle(handle)
        raise


@contextmanager
def _windows_handle(
    path: Path, *, directory: bool, parent: int | None = None, traverse: bool = False,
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
        handle = _open_windows_handle(path, directory=directory, parent=parent, traverse=traverse)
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
        wintypes.HANDLE, abi._IoStatusBlockPointer, wintypes.LPVOID,
        ctypes.c_uint32, ctypes.c_int,
    ]
    query.restype = ctypes.c_int32
    dos_error = native.RtlNtStatusToDosError
    dos_error.argtypes = [ctypes.c_int32]
    dos_error.restype = ctypes.c_uint32
    attributes = FilesystemAttributes()
    status = abi._IoStatusBlock()
    result = query(
        handle, ctypes.byref(status), ctypes.byref(attributes),
        ctypes.sizeof(attributes), 5,  # FileFsAttributeInformation.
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
        raise OSError(errno.ENOTSUP, f"No reliable legacy file identity for {filesystem}")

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
    return _WindowsFileIdentity("legacy64", information.volume, index.to_bytes(8, "little"))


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


# macOS ``acl_perm_t`` bits (sys/acl.h). An allow entry with any of these lets its
# grantee move an existing entry out of a directory, or move the directory
# itself, or rewrite its ACL or owner to grant itself those rights. Adding
# entries alone cannot replace one already there, so ``add_file`` and
# ``add_subdirectory`` are not counted.
_DARWIN_ACL_DELETE = 1 << 4
_DARWIN_ACL_DELETE_CHILD = 1 << 6
_DARWIN_ACL_WRITE_SECURITY = 1 << 12
_DARWIN_ACL_CHANGE_OWNER = 1 << 13
_DARWIN_ACL_REPLACEMENT_RIGHTS = (
    _DARWIN_ACL_DELETE | _DARWIN_ACL_DELETE_CHILD
    | _DARWIN_ACL_WRITE_SECURITY | _DARWIN_ACL_CHANGE_OWNER
)
_DARWIN_ACL_ENTRY_ONLY_INHERIT = 1 << 8


@functools.cache
def _darwin_acl_library():
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    libc.acl_get_fd_np.restype = ctypes.c_void_p
    libc.acl_get_fd_np.argtypes = [ctypes.c_int, ctypes.c_int]
    libc.acl_get_entry.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
    libc.acl_get_tag_type.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    libc.acl_get_permset_mask_np.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint64)]
    libc.acl_get_flagset_np.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    libc.acl_get_flag_np.argtypes = [ctypes.c_void_p, ctypes.c_int]
    libc.acl_free.argtypes = [ctypes.c_void_p]
    return libc


def _darwin_allow_entries(fd: int) -> list[tuple[int, bool]]:
    """Each macOS extended ACL allow entry's permission mask, and whether it is only inherited.

    Deny entries grant nothing, so they are left out. Whom an entry names is
    not read: an allow entry is counted whoever it is for. An ``only_inherit``
    entry grants nothing on the file itself, only on what is later created in it.
    """
    import ctypes

    libc = _darwin_acl_library()

    def fail():
        code = ctypes.get_errno()
        raise OSError(code, f"Could not read ACL entries: {os.strerror(code)}")

    acl = libc.acl_get_fd_np(fd, 0x00000100)  # ACL_TYPE_EXTENDED
    if not acl:
        code = ctypes.get_errno()
        # No ACL, or a filesystem that cannot hold one.
        if code in (errno.ENOENT, errno.ENOTSUP, errno.EOPNOTSUPP):
            return []
        fail()
    try:
        entries: list[tuple[int, bool]] = []
        entry = ctypes.c_void_p()
        tag = ctypes.c_int()
        mask = ctypes.c_uint64()
        flags = ctypes.c_void_p()
        which = 0  # ACL_FIRST_ENTRY, then ACL_NEXT_ENTRY
        while libc.acl_get_entry(acl, which, ctypes.byref(entry)) == 0:
            which = -1
            if libc.acl_get_tag_type(entry, ctypes.byref(tag)) != 0:
                fail()
            if tag.value != 1:  # ACL_EXTENDED_ALLOW
                continue
            if libc.acl_get_permset_mask_np(entry, ctypes.byref(mask)) != 0:
                fail()
            if libc.acl_get_flagset_np(entry, ctypes.byref(flags)) != 0:
                fail()
            only_inherit = libc.acl_get_flag_np(flags, _DARWIN_ACL_ENTRY_ONLY_INHERIT)
            if only_inherit < 0:
                fail()
            entries.append((mask.value, bool(only_inherit)))
        return entries
    finally:
        libc.acl_free(acl)


def _has_inherited_allow_entry(fd: int) -> bool:
    """Whether a macOS file's ACL has an allow entry; deny entries grant nothing."""
    return bool(_darwin_allow_entries(fd))


def _has_replacement_allow_entry(fd: int) -> bool:
    """Whether a macOS directory's ACL lets someone move or replace entries in it, or it."""
    return any(
        rights & _DARWIN_ACL_REPLACEMENT_RIGHTS
        for rights, only_inherit in _darwin_allow_entries(fd)
        if not only_inherit
    )


_NFS4_ACCESS_ALLOWED = 0
_NFS4_INHERIT_ONLY = 0x8
_NFS4_DELETE_CHILD = 0x40
# Changing the ACL or the owner lets the grantee grant itself the rest.
_NFS4_TAKEOVER_RIGHTS = 0x40000 | 0x80000
# Read, write or append data.
_NFS4_FILE_RIGHTS = 0x1 | 0x2 | 0x4 | _NFS4_TAKEOVER_RIGHTS
# List, add files or subdirectories, search, delete entries, or move it away.
_NFS4_DIRECTORY_RIGHTS = (
    0x1 | 0x2 | 0x4 | 0x20 | _NFS4_DELETE_CHILD | 0x10000 | _NFS4_TAKEOVER_RIGHTS
)
_NFS4_REPLACEMENT_RIGHTS = 0x10000 | _NFS4_TAKEOVER_RIGHTS


def _nfs4_acl_opens(fd: int, *, directory: bool) -> bool:
    """Whether a Linux NFSv4 mount reports an ACL opening a private entry to non-owners."""
    return bool(
        _nfs4_rights_of_others(fd) & (_NFS4_DIRECTORY_RIGHTS if directory else _NFS4_FILE_RIGHTS)
    )


def _nfs4_acl_lets_others_replace(fd: int, *, sticky: bool) -> bool:
    """Whether a directory's NFSv4 ACL lets someone move or replace entries in it, or it.

    The sticky bit limits deleting entries to their owners, so a shared temp
    directory whose ACL spells out mode ``1777`` is not refused for that.
    """
    rights = _NFS4_REPLACEMENT_RIGHTS | (0 if sticky else _NFS4_DELETE_CHILD)
    return bool(_nfs4_rights_of_others(fd) & rights)


def _nfs4_rights_of_others(fd: int) -> int:
    """The rights an entry's NFSv4 ACL allows anyone but its owner, combined.

    Zero where there is no such ACL. The mode need not show an entry that names
    a user or group. Deny entries are not subtracted.
    """
    # Python only has ``getxattr`` on Linux.
    if not hasattr(os, "getxattr"):
        return 0
    try:
        acl = _nfs4_acl(fd)
    except OSError as error:
        # Not an NFSv4 mount, or its server does not support ACLs.
        if error.errno in (errno.ENODATA, errno.ENOTSUP, errno.EOPNOTSUPP):
            return 0
        raise
    rights = 0
    # XDR nfsace4<>: a count, then type, flags, mask and a padded principal each.
    try:
        (count,), offset = struct.unpack_from(">I", acl), 4
        for _ in range(count):
            kind, flags, mask, length = struct.unpack_from(">4I", acl, offset)
            offset += 16
            who = acl[offset:offset + length]
            offset += (length + 3) & ~3
            if offset > len(acl):
                raise ValueError("truncated entry")
            if kind == _NFS4_ACCESS_ALLOWED and not flags & _NFS4_INHERIT_ONLY and who != b"OWNER@":
                rights |= mask
    except (struct.error, ValueError) as error:
        raise OSError(errno.EINVAL, f"Could not read NFSv4 ACL entries: {error}") from error
    return rights


def _nfs4_acl(fd: int) -> bytes:
    try:
        return os.getxattr(fd, "system.nfs4_acl")
    except OSError as error:
        if error.errno != errno.EBADF:
            raise
    # ``fgetxattr`` rejects an ``O_PATH`` descriptor. Opening ``.`` under a
    # directory's gives a readable one on the same directory.
    try:
        readable = os.open(
            ".", os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0), dir_fd=fd
        )
    except PermissionError:
        # Search-only: its ``/proc`` entry names the same directory.
        return os.getxattr(f"/proc/self/fd/{fd}", "system.nfs4_acl")
    try:
        return os.getxattr(readable, "system.nfs4_acl")
    finally:
        os.close(readable)


@contextmanager
def windows_read_fd(handle: int) -> Iterator[int]:
    """Read the validated object through an independently owned duplicate."""
    import _winapi
    import msvcrt

    process = _winapi.GetCurrentProcess()
    duplicate = _winapi.DuplicateHandle(
        process, handle, process, 0, False, _winapi.DUPLICATE_SAME_ACCESS
    )
    try:
        fd = msvcrt.open_osfhandle(duplicate, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        _winapi.CloseHandle(duplicate)
        raise
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _windows_overwrite_fd(
    path: Path, *, create: bool = True, parent: int | None = None,
) -> Iterator[int]:
    """Open/create without following a new leaf or changing the CRT mask."""
    if parent is not None and create:
        raise ValueError("Relative Windows handle opens do not support creation")
    try:
        handle = (
            _open_windows_handle(path, directory=False, overwrite=True)
            if parent is None else
            _open_windows_handle(path, directory=False, overwrite=True, parent=parent)
        )
    except FileNotFoundError:
        if not create:
            raise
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
            fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_BINARY, 0o666)
            try:
                readonly = not os.fstat(fd).st_mode & stat.S_IWRITE
            finally:
                try:
                    os.chmod(probe, 0o600)
                finally:
                    os.close(fd)
                    os.unlink(probe)
    return 0x1 if readonly else 0


_GENERIC_WRITE = 0x40000000
_DELETE = 0x00010000
_READ_CONTROL = 0x00020000
_SE_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION = 0x1
_DACL_SECURITY_INFORMATION = 0x4
_SE_DACL_PROTECTED = 0x1000
_ACCESS_ALLOWED_ACE_TYPE = 0
_ACCESS_DENIED_ACE_TYPE = 1
_OBJECT_INHERIT_ACE = 0x1
_CONTAINER_INHERIT_ACE = 0x2
_NO_PROPAGATE_INHERIT_ACE = 0x4
_CREATE_NEW = 1
_FILE_ATTRIBUTE_NORMAL = 0x80
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_DISPOSITION_INFO = 4
_TOKEN_QUERY = 0x8
_TOKEN_USER = 1
_ERROR_INSUFFICIENT_BUFFER = 122
_SDDL_REVISION_1 = 1
_FILE_PERSISTENT_ACLS = 0x8


def _windows_create_private_fd(path: Path) -> int:
    """Create ``path`` owned by, and only accessible to, the current user.

    The owner and protected access-control list are set by the call that
    creates the file, and nothing is shared until it closes, so the content is
    never readable under an inherited list. A volume that does not persist
    access-control lists would drop that list, so the empty file is removed and
    the call refused. Returns a binary CRT descriptor.
    """
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel, advapi, attributes_type = _windows_security_api()
    descriptor = ctypes.c_void_p()
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        _windows_owner_only_sddl(), _SDDL_REVISION_1, ctypes.byref(descriptor), None,
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attributes = attributes_type(ctypes.sizeof(attributes_type), descriptor, False)
        # DELETE lets a later failure remove the file through its own handle.
        handle = kernel.CreateFileW(
            str(path), _GENERIC_WRITE | _DELETE, 0, ctypes.byref(attributes), _CREATE_NEW,
            _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OPEN_REPARSE_POINT, None,
        )
        if handle is None or handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.LocalFree(descriptor)
    try:
        _require_persistent_acls(kernel, handle, path)
        return msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
    except BaseException as error:
        # No descriptor reaches the caller, so remove the empty file here. With
        # no sharing, nothing else could have opened, renamed or replaced it.
        class FileDispositionInfo(ctypes.Structure):
            _fields_ = [("DeleteFile", wintypes.BOOLEAN)]

        try:
            disposition = FileDispositionInfo(True)
            if not kernel.SetFileInformationByHandle(
                handle, _FILE_DISPOSITION_INFO, ctypes.byref(disposition),
                ctypes.sizeof(disposition),
            ):
                raise ctypes.WinError(ctypes.get_last_error())
        except Exception as cleanup_error:
            error.add_note(f"Could not remove empty file {path}: {cleanup_error}")
        finally:
            if not kernel.CloseHandle(handle):
                error.add_note(f"Could not close {path}: {ctypes.WinError(ctypes.get_last_error())}")
        raise


def _require_persistent_acls(kernel, handle: int, path: Path) -> None:
    """Refuse a volume that drops security descriptors, such as FAT or exFAT."""
    import ctypes
    from ctypes import wintypes

    flags = wintypes.DWORD()
    if not kernel.GetVolumeInformationByHandleW(
        handle, None, 0, None, None, ctypes.byref(flags), None, 0,
    ):
        error = ctypes.WinError(ctypes.get_last_error())
        error.add_note(f"Could not check that the volume holding {path} keeps access-control lists")
        raise error
    if not flags.value & _FILE_PERSISTENT_ACLS:
        raise PermissionError(
            errno.EACCES,
            f"Refusing to write {path}: its volume does not keep access-control lists",
        )


def _windows_owner_only_sddl() -> str:
    """The security descriptor, as SDDL, private files are created with."""
    sid = _windows_current_user_sid()
    return f"O:{sid}D:P(A;;FA;;;{sid})"


def _windows_private_directory_sddl() -> str:
    """The security descriptor, as SDDL, private directories are created with.

    Its one entry is inherited by every file and directory created inside, so
    they are as private as the directory without being created specially.
    """
    sid = _windows_current_user_sid()
    return f"O:{sid}D:P(A;OICI;FA;;;{sid})"


def _windows_create_private_directory(
    path: Path, *, hold: bool = False
) -> tuple[int, _WindowsFileIdentity] | None:
    """Create directory ``path`` owned by, and only accessible to, the current user.

    One native call creates the directory, with its owner and protected,
    inheritable access-control list, and returns its handle, relative to a
    handle on the parent: nothing can be swapped in between creating and
    checking it, so nothing is ever created inside under an inherited list. A
    volume that does not persist access-control lists, or a directory that does
    not come out with that owner and a list allowing no one else, is removed
    through the handle and the call refused. An existing name raises
    ``FileExistsError``.

    With ``hold``, a handle that pins the directory is returned with the
    directory's identity. The creating
    handle, which has ``DELETE``, is closed and the directory reopened by name
    with traverse and read rights only, its identity checked against the one
    created. A handle reopened from the creating one, with read-attributes
    access only and full sharing, stays open across that handoff so the
    identity cannot be freed and reused by a replacement before the check. That handle withholds delete sharing, so until it is closed
    nothing can rename or remove the directory, and paths inside it keep
    reaching the checked directory; holding no ``DELETE`` itself, it does not
    stop other opens that withhold delete sharing. Close it, then remove the
    directory with ``_windows_remove_directory_if_same``. If reading the
    identity or pinning fails, the new directory is removed if it is still the
    one created, and the error notes any directory left behind.
    """
    import ctypes

    kernel, advapi, _ = _windows_security_api()
    descriptor = ctypes.c_void_p()
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        _windows_private_directory_sddl(), _SDDL_REVISION_1, ctypes.byref(descriptor), None,
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        with _windows_handle(path.parent, directory=True, pin=False) as parent:
            created = _create_windows_directory(parent, path.name, descriptor.value)
            try:
                try:
                    _require_persistent_acls(kernel, created, path)
                    _require_windows_owner_only(created, path)
                except BaseException as error:
                    try:
                        _windows_delete(created)
                    except OSError as cleanup_error:
                        error.add_note(f"Could not remove empty directory {path}: {cleanup_error}")
                    raise
                if not hold:
                    return None
                try:
                    identity = _windows_file_id(created)
                    # Held from before the creating handle closes until the pin
                    # is open, so the directory's file ID cannot be freed and
                    # reused by a replacement in between. It shares delete and
                    # holds no DELETE, so it neither blocks the pin nor the
                    # cleanup, and pins nothing itself.
                    keeper = _windows_reopen(created, access=0x80, sharing=0x7)
                except BaseException as error:
                    try:
                        _windows_delete(created)
                    except OSError as cleanup_error:
                        error.add_note(f"Could not remove empty directory {path}: {cleanup_error}")
                    raise
            finally:
                kernel.CloseHandle(created)
            try:
                return _windows_pin_directory(parent, path, identity), identity
            except BaseException as error:
                try:
                    _windows_remove_directory_if_same(path, identity)
                except (OSError, ValueError) as cleanup_error:
                    error.add_note(f"Left {path}: {cleanup_error}")
                raise
            finally:
                kernel.CloseHandle(keeper)
    finally:
        kernel.LocalFree(descriptor)


def _windows_pin_directory(parent: int, path: Path, identity: _WindowsFileIdentity) -> int:
    """Reopen ``path.name`` under ``parent`` to pin it, refusing anything but ``identity``."""
    # FILE_TRAVERSE takes part in sharing checks; sharing read and write but not
    # delete stops anyone else renaming or removing the directory.
    handle = _open_windows_child(
        parent, path.name, directory=True, access=0x20 | 0x80 | _READ_CONTROL, sharing=0x3,
    )
    try:
        if _windows_file_id(handle, kind=identity.kind) != identity:
            from .file_helper import FileHelperError  # defined there, which imports this module

            error = FileHelperError(f"Another process replaced the new directory {path}")
            error.add_note(f"Left {path}: another process replaced the new directory")
            raise error
    except BaseException:
        _windows_api().CloseHandle(handle)
        raise
    return handle


def _windows_remove_directory_if_same(path: Path, identity: _WindowsFileIdentity) -> None:
    """Remove empty directory ``path`` only if it is still the one with ``identity``."""
    with _windows_handle(path.parent, directory=True, pin=False) as parent:
        handle = _open_windows_child(
            parent, path.name, directory=True, access=_DELETE | 0x80, sharing=0x7,
        )
        try:
            if _windows_file_id(handle, kind=identity.kind) != identity:
                from .file_helper import FileHelperError  # defined there, which imports this module

                raise FileHelperError(f"Left {path}: another directory has taken its name")
            _windows_delete(handle)
        finally:
            _windows_api().CloseHandle(handle)


def _create_windows_directory(parent: int, name: str, descriptor: int) -> int:
    """Create directory ``name`` under the ``parent`` handle with ``descriptor``; return its handle.

    The handle has ``DELETE``, ``FILE_READ_ATTRIBUTES`` and ``READ_CONTROL``,
    shares read and write but not delete, and refers to the directory this call
    created. A link in ``name`` is not followed.
    """
    if PureWindowsPath(name).parts != (name,) or PureWindowsPath(name).anchor or name in (".", ".."):
        raise ValueError(f"Expected a single relative Windows path component: {name!r}")
    if "\0" in name:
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
        ctypes.POINTER(wintypes.HANDLE), ctypes.c_uint32,
        abi._ObjectAttributesPointer, abi._IoStatusBlockPointer,
        wintypes.LPVOID, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, wintypes.LPVOID, ctypes.c_uint32,
    ]
    create.restype = ctypes.c_int32
    dos_error = native.RtlNtStatusToDosError
    dos_error.argtypes = [ctypes.c_int32]
    dos_error.restype = ctypes.c_uint32
    buffer = ctypes.create_unicode_buffer(name)
    unicode_name = abi._UnicodeString(
        encoded_length, encoded_length + 2, ctypes.cast(buffer, wintypes.LPWSTR)
    )
    # OBJ_CASE_INSENSITIVE | OBJ_DONT_REPARSE, with the new object's descriptor.
    attributes = abi._ObjectAttributes(
        ctypes.sizeof(abi._ObjectAttributes), parent, ctypes.pointer(unicode_name),
        0x40 | 0x1000, descriptor, None,
    )
    handle = wintypes.HANDLE()
    status = abi._IoStatusBlock()
    result = create(
        ctypes.byref(handle),
        _DELETE | 0x80 | _READ_CONTROL | 0x100000,  # SYNCHRONIZE, for synchronous I/O.
        ctypes.byref(attributes), ctypes.byref(status), None, 0,
        0x3,  # FILE_SHARE_READ | FILE_SHARE_WRITE: no one may rename or delete it.
        2,  # FILE_CREATE: fail if the name exists.
        0x1 | 0x20 | 0x00200000,  # DIRECTORY_FILE, SYNCHRONOUS_IO_NONALERT, OPEN_REPARSE_POINT
        None, 0,
    )
    if result < 0:
        raise ctypes.WinError(dos_error(result))
    if not handle.value:
        raise OSError(errno.EBADF, "Native directory create returned no handle", name)
    return handle.value


def _require_windows_owner_only(handle: int, path: Path) -> None:
    """Refuse an object not owned by the current user, or whose DACL lets anyone else in.

    The DACL must be present and protected from inheritance, and every entry
    that allows access must name the current user; deny entries are allowed.
    One of the user's entries must be inherited by both files and directories
    created inside, at every depth, or they would get the creator's default
    DACL instead.
    """
    import ctypes
    from ctypes import wintypes

    kernel, advapi, _ = _windows_security_api()
    owner = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    descriptor = ctypes.c_void_p()
    result = advapi.GetSecurityInfo(
        handle, _SE_FILE_OBJECT, _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION,
        ctypes.byref(owner), None, ctypes.byref(dacl), None, ctypes.byref(descriptor),
    )
    if result:
        raise ctypes.WinError(result)
    try:
        user = _windows_current_user_sid()
        found = _windows_sid_string(advapi, kernel, owner.value)
        if found != user:
            raise PermissionError(
                errno.EACCES, f"Refusing {path}: it is owned by {found}, not the caller",
            )
        control = wintypes.WORD()
        revision = wintypes.DWORD()
        if not advapi.GetSecurityDescriptorControl(
            descriptor, ctypes.byref(control), ctypes.byref(revision),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        if not dacl.value or not control.value & _SE_DACL_PROTECTED:
            raise PermissionError(
                errno.EACCES,
                f"Refusing {path}: its access-control list is missing or not protected",
            )
        inherited = False
        for kind, flags, sid_address in _windows_acl_entries(advapi, dacl.value):
            if kind == _ACCESS_DENIED_ACE_TYPE:
                continue
            if kind != _ACCESS_ALLOWED_ACE_TYPE:
                raise PermissionError(
                    errno.EACCES, f"Refusing {path}: unexpected access-control entry type {kind}",
                )
            grantee = _windows_sid_string(advapi, kernel, sid_address)
            if grantee != user:
                raise PermissionError(
                    errno.EACCES, f"Refusing {path}: its access-control list allows {grantee}",
                )
            both = _OBJECT_INHERIT_ACE | _CONTAINER_INHERIT_ACE
            if flags & both == both and not flags & _NO_PROPAGATE_INHERIT_ACE:
                inherited = True
        if not inherited:
            raise PermissionError(
                errno.EACCES,
                f"Refusing {path}: no entry for its owner is inherited by every file "
                "and directory created inside",
            )
    finally:
        kernel.LocalFree(descriptor)


def _windows_acl_entries(advapi, acl: int) -> Iterator[tuple[int, int, int]]:
    """Each entry's type, flags and SID address (valid for the standard entry types)."""
    import ctypes

    class AclHeader(ctypes.Structure):
        _fields_ = [
            ("revision", ctypes.c_ubyte), ("sbz1", ctypes.c_ubyte), ("size", ctypes.c_uint16),
            ("count", ctypes.c_uint16), ("sbz2", ctypes.c_uint16),
        ]

    count = AclHeader.from_address(acl).count
    for index in range(count):
        entry = ctypes.c_void_p()
        if not advapi.GetAce(acl, index, ctypes.byref(entry)):
            raise ctypes.WinError(ctypes.get_last_error())
        kind = ctypes.c_ubyte.from_address(entry.value).value
        flags = ctypes.c_ubyte.from_address(entry.value + 1).value
        # ACE_HEADER (4 bytes) then ACCESS_MASK (4 bytes), then the SID.
        yield kind, flags, entry.value + 8


def _windows_sid_string(advapi, kernel, sid: int | None) -> str:
    import ctypes
    from ctypes import wintypes

    if not sid:
        return "no owner"
    text = wintypes.LPWSTR()
    if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return text.value
    finally:
        kernel.LocalFree(text)


@functools.lru_cache(maxsize=1)
def _windows_current_user_sid() -> str:
    import ctypes
    from ctypes import wintypes

    kernel, advapi, _ = _windows_security_api()
    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = wintypes.DWORD()
        if not advapi.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(size)):
            code = ctypes.get_last_error()
            if code != _ERROR_INSUFFICIENT_BUFFER:
                raise ctypes.WinError(code)
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi.GetTokenInformation(
            token, _TOKEN_USER, buffer, size, ctypes.byref(size),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        # TOKEN_USER starts with SID_AND_ATTRIBUTES, whose first field is the SID.
        sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
        text = wintypes.LPWSTR()
        if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            value = text.value
        finally:
            kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    finally:
        kernel.CloseHandle(token)
    if not value or not value.startswith("S-"):
        raise OSError(errno.EINVAL, "Could not read the current user's security identifier")
    return value


@functools.lru_cache(maxsize=1)
def _windows_security_api():
    """kernel32 and advapi32 with private prototypes, and SECURITY_ATTRIBUTES."""
    import ctypes
    from ctypes import wintypes

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(SecurityAttributes), wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateDirectoryW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(SecurityAttributes)]
    kernel.CreateDirectoryW.restype = wintypes.BOOL
    kernel.SetFileInformationByHandle.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
    ]
    kernel.SetFileInformationByHandle.restype = wintypes.BOOL
    kernel.GetVolumeInformationByHandleW.argtypes = [
        wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    kernel.GetVolumeInformationByHandleW.restype = wintypes.BOOL
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), wintypes.LPVOID,
    ]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    advapi.OpenProcessToken.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi.OpenProcessToken.restype = wintypes.BOOL
    advapi.GetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi.GetTokenInformation.restype = wintypes.BOOL
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    advapi.GetSecurityInfo.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi.GetSecurityInfo.restype = wintypes.DWORD
    advapi.GetSecurityDescriptorControl.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(wintypes.WORD), ctypes.POINTER(wintypes.DWORD),
    ]
    advapi.GetSecurityDescriptorControl.restype = wintypes.BOOL
    advapi.GetAce.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    advapi.GetAce.restype = wintypes.BOOL
    return kernel, advapi, SecurityAttributes
