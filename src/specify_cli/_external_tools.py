"""Low-level lookup, output capture and root resolution for external tools.

Trusted executables live outside every project root, so ``FileHelper`` cannot
own these operations. This module is an explicit boundary of the FileHelper
migration guard; see ``design/file-helper.md``. Keep project I/O out of it.
"""

from __future__ import annotations

import errno
import os
import tempfile
from collections.abc import Iterator
from pathlib import Path


#: Links followed before a path counts as a loop, as in the Linux kernel.
_MAX_LINKS = 40


def _is_within(path: Path, directory: Path) -> bool:
    """Compare by identity, so case and spelling variants cannot hide containment."""
    for candidate in (path, *path.parents):
        try:
            if os.path.samefile(candidate, directory):
                return True
        except OSError:
            continue
    return False


def _passes_through(path: Path, directory: Path) -> bool:
    """Follow *path* one component at a time and report any step into *directory*.

    ``Path.resolve()`` drops intermediate links, so a link outside the checkout
    that reaches an external target through one inside it would look external.
    """
    def is_checkout(step: Path) -> bool:
        # Each parent of a step was itself a step, so comparing one is enough.
        try:
            return os.path.samefile(step, directory)
        except OSError:
            return False

    pending = list(reversed(path.parts[1:]))
    current = Path(path.anchor)
    if is_checkout(current):
        return True
    links = 0
    while pending:
        part = pending.pop()
        if part == "..":
            current = current.parent
            continue
        current /= part
        if is_checkout(current):
            return True
        try:
            target = Path(os.readlink(current))
        except (OSError, ValueError):
            continue  # Not a link.
        links += 1
        if links > _MAX_LINKS:
            raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(path))
        base = current.parent
        if target.anchor:
            base = Path(target.anchor)
            pending.extend(reversed(target.parts[1:]))
        else:
            pending.extend(reversed(target.parts))
        current = base
    return False


def _containing_checkout(root: Path) -> Path:
    """Include the containing worktree when the Spec Kit project is nested."""
    checkout = root.resolve()
    for directory in (checkout, *checkout.parents):
        if os.path.lexists(directory / ".git"):
            return directory
    return checkout


def _external_directories(checkout: Path) -> Iterator[Path]:
    """Yield the absolute PATH entries that do not lie in or lead through *checkout*."""
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        directory = Path(entry)
        try:
            if _passes_through(directory, checkout) or any(
                _is_within(path, checkout)
                for path in (directory, Path(os.path.normpath(entry)), directory.resolve())
            ):
                continue
        except (OSError, RuntimeError):
            # An unusable entry, such as a symlink loop, provides no tool.
            continue
        yield directory


def _links_through(directory: Path, checkout: Path) -> bool:
    """Report whether any link in *directory* leads through *checkout*."""
    with os.scandir(directory) as entries:
        links = [entry.path for entry in entries if entry.is_symlink()]
    for link in links:
        try:
            if _passes_through(Path(link), checkout):
                return True
        except OSError:
            continue  # A symlink loop cannot be executed.
    return False


def trusted_environment(root: Path) -> dict[str, str]:
    """Copy the environment with a PATH that cannot select checkout files.

    A trusted tool still looks up its interpreter and helpers itself. An entry
    that offers any of them through the checkout is dropped as a whole, because
    PATH cannot exclude a single name.
    """
    checkout = _containing_checkout(root)
    entries = []
    for directory in _external_directories(checkout):
        try:
            if not _links_through(directory, checkout):
                entries.append(str(directory))
        except OSError:
            continue
    # An empty PATH would mean the working directory, which is the checkout.
    return {**os.environ, "PATH": os.pathsep.join(entries) or os.devnull}


def find_trusted_executable(name: str, root: Path) -> str | None:
    """Find a tool on absolute PATH entries outside the untrusted checkout.

    Neither the PATH entry as written, nor any link on the way to the final
    executable, nor that executable may lie in the checkout. Checking only the
    target would accept a checkout-provided link to an external interpreter.
    """
    checkout = _containing_checkout(root)
    suffix = ".exe" if os.name == "nt" else ""
    for directory in _external_directories(checkout):
        candidate = directory / (name + suffix)
        try:
            resolved = candidate.resolve()
            if _passes_through(candidate, checkout) or _is_within(resolved, checkout):
                continue
            if resolved.is_file() and os.access(resolved, os.X_OK):
                return str(resolved)
        except (OSError, RuntimeError):
            continue
    return None


def canonical_worktree(path: str) -> Path:
    """Resolve the worktree root Git reported; it may contain the project root."""
    return Path(os.path.realpath(path))


def captured_stream():
    """Open an anonymous temporary file for a child process's stdio."""
    return tempfile.TemporaryFile()
