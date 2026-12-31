"""Low-level lookup, output capture and root resolution for external tools.

Trusted executables live outside every project root, so ``FileHelper`` cannot
own these operations. This module is an explicit boundary of the FileHelper
migration guard; see ``design/file-helper.md``. Keep project I/O out of it.
"""

from __future__ import annotations

import errno
import os
import tempfile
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
    pending = list(reversed(path.parts[1:]))
    current = Path(path.anchor)
    links = 0
    while pending:
        part = pending.pop()
        if part == "..":
            current = current.parent
            continue
        current /= part
        if _is_within(current, directory):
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


def find_trusted_executable(name: str, root: Path) -> str | None:
    """Find a tool on absolute PATH entries outside the untrusted checkout.

    Neither the PATH entry as written, nor any link on the way to the final
    executable, nor that executable may lie in the checkout. Checking only the
    target would accept a checkout-provided link to an external interpreter.
    """
    checkout = root.resolve()
    # Include the containing worktree when the Spec Kit project is nested.
    for directory in (checkout, *checkout.parents):
        if os.path.lexists(directory / ".git"):
            checkout = directory
            break
    suffix = ".exe" if os.name == "nt" else ""
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        directory = Path(entry)
        try:
            resolved = (directory / (name + suffix)).resolve()
            if _passes_through(directory / (name + suffix), checkout) or any(
                _is_within(path, checkout)
                for path in (directory, Path(os.path.normpath(entry)), directory.resolve(), resolved)
            ):
                continue
            if resolved.is_file() and os.access(resolved, os.X_OK):
                return str(resolved)
        except (OSError, RuntimeError):
            # An unusable entry, such as a symlink loop, provides no tool.
            continue
    return None


def canonical_worktree(path: str) -> Path:
    """Resolve the worktree root Git reported; it may contain the project root."""
    return Path(os.path.realpath(path))


def captured_stream():
    """Open an anonymous temporary file for a child process's stdio."""
    return tempfile.TemporaryFile()
