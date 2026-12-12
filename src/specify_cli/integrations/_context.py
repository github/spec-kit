"""Child environments and executable lookup for integration dispatch."""

from __future__ import annotations

import inspect
import os
import shutil
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from os import PathLike, fspath
from pathlib import PureWindowsPath

ADDITIONAL_CONTEXT_ENV = "SPECKIT_ADDITIONAL_CONTEXT"


class DispatchPathError(ValueError):
    """The caller's PATH cannot be represented safely for a child process."""


@dataclass(frozen=True)
class DispatchLocation:
    """The caller's working directory, including Windows per-drive directories."""

    cwd: str
    drive_cwds: dict[str, str]


def capture_dispatch_location() -> DispatchLocation:
    cwd = os.getcwd()
    # Windows resolves D:foo against D's current directory, which need not
    # be the process's current directory. Capture it before the workflow runs.
    drives = (
        {f"{letter}:": os.path.abspath(f"{letter}:.") for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"}
        if os.name == "nt" else {}
    )
    return DispatchLocation(cwd, drives)


def _anchored(path: str, location: DispatchLocation) -> str:
    if os.name == "nt":
        drive, tail = os.path.splitdrive(path)
        if drive and (drive.startswith(("\\\\", "//")) or tail.startswith(("/", "\\"))):
            return path
        if drive:
            drive_cwd = location.drive_cwds.get(drive.upper())
            return os.path.join(drive_cwd, tail) if drive_cwd is not None else path
        if tail.startswith(("/", "\\")):
            return os.path.join(os.path.splitdrive(location.cwd)[0], tail)
    elif os.path.isabs(path):
        return path
    return os.path.join(location.cwd, path)


def env_key_matches(key: object, name: str, *, os_name: str | None = None) -> bool:
    """Return True when *key* names *name* under the active platform's casing rules."""
    if not isinstance(key, str):
        return False
    platform_name = os.name if os_name is None else os_name
    return key == name or (platform_name == "nt" and key.upper() == name.upper())


def dispatch_environment(additional_context: str | None) -> dict[str, str]:
    """Copy the environment without inheriting another dispatch's context.

    This is also used by shell steps, whose PATH must remain unchanged.
    """
    env = dict(os.environ)
    for key in list(env):
        if env_key_matches(key, ADDITIONAL_CONTEXT_ENV):
            del env[key]
    if additional_context:
        env[ADDITIONAL_CONTEXT_ENV] = additional_context
    return env


@dataclass(frozen=True)
class _Dispatch:
    location: DispatchLocation
    environment: dict[str, str]
    windows_prepend_cwd: bool = False


_dispatch: ContextVar[_Dispatch | None] = ContextVar("integration_dispatch", default=None)


@contextmanager
def integration_dispatch(
    location: DispatchLocation | None = None, *, fresh: bool = False
) -> Iterator[None]:
    """Pin one environment and caller location for preflight and subprocesses."""
    if not fresh and _dispatch.get() is not None:
        yield
        return
    location = location or capture_dispatch_location()
    env = dispatch_environment(None)
    path_key = next((key for key in env if env_key_matches(key, "PATH")), None)
    original_path = env.get(path_key) if path_key else None
    windows_prepend_cwd = False
    if os.name == "nt" and original_path != "":
        search_path = original_path if original_path is not None else os.defpath
        if sys.version_info < (3, 12):
            windows_prepend_cwd = os.curdir not in search_path.split(os.pathsep)
        else:
            import _winapi

            # For bare names the native policy is independent of the name.
            # Capture it now instead of consulting a later process environment.
            windows_prepend_cwd = _winapi.NeedCurrentDirectoryForExePath("speckit")
    if path_key in env and original_path:
        anchored = [_anchored(part, location) for part in original_path.split(os.pathsep)]
        if any(os.pathsep in part for part in anchored):
            raise DispatchPathError(
                f"Cannot stabilize PATH: a caller-anchored entry contains the PATH separator "
                f"{os.pathsep!r}. Use absolute PATH entries or start from a directory without it."
            )
        env[path_key] = os.pathsep.join(anchored)
    token = _dispatch.set(_Dispatch(location, env, windows_prepend_cwd))
    try:
        yield
    finally:
        _dispatch.reset(token)


def scoped_dispatch(method):
    """Keep direct dispatch calls compatible while pinning their environment."""
    @wraps(method)
    def invoke(*args, **kwargs):
        with integration_dispatch():
            return method(*args, **kwargs)
    return invoke


def integration_environment(additional_context: str | None) -> dict[str, str]:
    """Return the scoped integration child environment with isolated context."""
    dispatch = _dispatch.get()
    if dispatch is None:
        with integration_dispatch():
            return integration_environment(additional_context)
    env = dict(dispatch.environment)
    if additional_context:
        env[ADDITIONAL_CONTEXT_ENV] = additional_context
    return env


def dispatch_probe_options() -> dict[str, object]:
    """Use the dispatch environment and caller directory for CLI probes."""
    dispatch = _dispatch.get()
    if dispatch is None:
        return {}
    return {"cwd": dispatch.location.cwd, "env": dict(dispatch.environment)}


def empty_path_bare_command(command: str) -> bool:
    """Preserve the historical direct subprocess fallback for an empty PATH."""
    dispatch = _dispatch.get()
    if dispatch is None or os.path.dirname(command):
        return False
    if os.name == "nt" and os.path.splitdrive(command)[0]:
        return False
    key = next((key for key in dispatch.environment if env_key_matches(key, "PATH")), None)
    return key in dispatch.environment and dispatch.environment[key] == ""


def fully_qualified_windows_executable(command: str) -> bool:
    """Whether *command* is independent of every Windows working directory."""
    if os.name != "nt":
        return False
    path = PureWindowsPath(command)
    drive = path.drive
    return bool(
        path.root
        and path.is_absolute()
        and (
            drive.startswith("\\\\")
            or (len(drive) == 2 and drive[0] in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz" and drive[1] == ":")
        )
    )


def _windows_names(command: str, env: dict[str, str]) -> list[str]:
    key = next((key for key in env if key.upper() == "PATHEXT"), None)
    extensions = (env.get(key) if key else None) or ".COM;.EXE;.BAT;.CMD;.VBS;.JS;.WS;.MSC"
    extensions = [ext for ext in extensions.split(os.pathsep) if ext]
    if sys.version_info >= (3, 12):
        extensions = [ext.rstrip(".") for ext in extensions]
    matches_extension = any(command.upper().endswith(ext.upper()) for ext in extensions)
    if sys.version_info < (3, 12) and matches_extension:
        return [command]
    names = [command + ext for ext in extensions]
    return [command, *names] if matches_extension else names


def _windows_exact_executable(candidate: str) -> str | None:
    # Windows os.access treats F_OK and X_OK alike. F_OK makes Python 3.12+
    # which() check the exact name before consulting live PATHEXT; discard any
    # suffix match so only the captured PATHEXT drives our candidate ordering.
    found = shutil.which(candidate, mode=os.F_OK)
    # Python 3.12+ splits and rejoins qualified names, which can remove
    # separators at that boundary. Do not normalize '..': it may cross links.
    expected = os.path.join(*os.path.split(candidate)) if sys.version_info >= (3, 12) else candidate
    if found is not None and os.path.normcase(found) == os.path.normcase(expected):
        return found
    return None


def _is_explicit_relative_path(command: str) -> bool:
    """Return True when *command* is a relative path with a directory component."""
    if os.name == "nt":
        drive, tail = os.path.splitdrive(command)
        return (
            not drive
            and not tail.startswith(("/", "\\"))
            and bool(os.path.dirname(tail))
        )
    return bool(os.path.dirname(command)) and not os.path.isabs(command)


def _qualified_lookup(executable: str, env: dict[str, str]) -> str | None:
    if os.name != "nt":
        return shutil.which(executable)
    # Python 3.11 checks a qualified name directly; modern which()
    # applies PATHEXT even when the name has a directory component.
    if sys.version_info < (3, 12):
        return _windows_exact_executable(executable)
    for name in _windows_names(executable, env):
        found = _windows_exact_executable(name)
        if found is not None:
            return found
    return None


def _accepts_project_root(lookup: Callable[..., str | None]) -> bool:
    if lookup is _DEFAULT_DISPATCH_WHICH:
        return True
    side_effect = getattr(lookup, "side_effect", None)
    target = side_effect if callable(side_effect) else lookup
    try:
        parameters = inspect.signature(target).parameters
    except (TypeError, ValueError):
        return False
    if any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    ):
        return True
    parameter = parameters.get("project_root")
    return parameter is not None and parameter.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    )


def lookup_dispatch_executable(
    command: str,
    *,
    which: Callable[..., str | None] | None = None,
    project_root: PathLike[str] | str | None = None,
) -> str | None:
    """Invoke *which* (defaulting to :func:`dispatch_which`) with *project_root* when supported."""
    lookup = dispatch_which if which is None else which
    if project_root is not None and _accepts_project_root(lookup):
        return lookup(command, project_root=project_root)
    return lookup(command)


def resolve_dispatch_executable(
    command: str,
    *,
    which: Callable[..., str | None] | None = None,
    project_root: PathLike[str] | str | None = None,
) -> str | None:
    """Resolve *command* for subprocess execution under the active dispatch."""
    if _dispatch.get() is None:
        return command
    resolved = lookup_dispatch_executable(
        command, which=which, project_root=project_root
    )
    if resolved:
        return resolved
    if empty_path_bare_command(command) or fully_qualified_windows_executable(command):
        return command
    return None


def dispatch_which(
    command: str,
    *,
    project_root: PathLike[str] | str | None = None,
) -> str | None:
    """Find exactly the executable the integration dispatch will start."""
    dispatch = _dispatch.get()
    if dispatch is None:
        found = shutil.which(command)
        if (
            found is None
            and project_root is not None
            and _is_explicit_relative_path(command)
        ):
            root = fspath(project_root)
            if root:
                return shutil.which(os.path.join(root, command))
        return found
    location, env = dispatch.location, dispatch.environment
    dirname = os.path.dirname(command)
    if dirname or (os.name == "nt" and os.path.splitdrive(command)[0]):
        executable = _anchored(command, location)
        found = _qualified_lookup(executable, env)
        if found is not None:
            return found
        if project_root is not None and _is_explicit_relative_path(command):
            root = fspath(project_root)
            if root:
                project_executable = os.path.join(_anchored(root, location), command)
                return _qualified_lookup(project_executable, env)
        return None
    path_key = next((key for key in env if env_key_matches(key, "PATH")), None)
    path = env.get(path_key) if path_key else None
    if os.name != "nt":
        if path is None:
            try:
                path = os.confstr("CS_PATH")
            except (AttributeError, ValueError):
                path = os.defpath
        found = shutil.which(command, path=path)
        return _anchored(found, location) if found else None
    if path is None:
        path = os.defpath
    if not path:
        return None
    # Reproduce shutil.which's candidate ordering using the captured PATH,
    # PATHEXT and native current-directory policy, not the live environment.
    directories = ([location.cwd] if dispatch.windows_prepend_cwd else []) + path.split(os.pathsep)
    names = _windows_names(command, env)
    for directory in directories:
        directory = _anchored(directory, location)
        for name in names:
            candidate = os.path.join(directory, name)
            found = _windows_exact_executable(candidate)
            if found is not None:
                return found
    return None


_DEFAULT_DISPATCH_WHICH = dispatch_which
