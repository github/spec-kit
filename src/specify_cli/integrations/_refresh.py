"""Operation-local results and manifest protections for explicit refresh."""

import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from ..file_helper import FileHelper, FileHelperError, SymlinkDeniedError, UnsupportedPathError
from ._outputs import (
    DEV_CACHE_DIR, digest, linked_file, output_directory_exists, output_key, read_output,
    record_key, recorded_hash, recorded_keys, recording_root,
)


class PreservedEditError(OSError):
    """An existing file is not provably generated, so refresh must keep it."""


@dataclass
class RefreshResult:
    failed: bool = False
    agent: str | None = None
    files: FileHelper | None = None
    protected: set[Path] = field(default_factory=set)
    protected_ids: set[tuple[int, int]] = field(default_factory=set)
    # Output keys with the digest of content that is known to be generated. The
    # key alone proves nothing: a file can be edited between two phases.
    proven: set[tuple[str, str]] = field(default_factory=set)
    # Output keys whose write has started but not completed.
    reported: set[Path] = field(default_factory=set)


_current: ContextVar[RefreshResult | None] = ContextVar("integration_refresh", default=None)


@contextmanager
def track_refresh(agent: str | None = None):
    result = RefreshResult(agent=agent)
    token = _current.set(result)
    try:
        yield result
    finally:
        _current.reset(token)


def refresh_active() -> bool:
    return _current.get() is not None


def registration_failed() -> None:
    result = _current.get()
    if result is not None:
        result.failed = True


def protect_edits(root: Path, paths: set[str]) -> None:
    result = _current.get()
    if result is None:
        return
    for path in paths:
        target = root / path
        result.protected.add(target)
        if result.files is not None:
            try:
                identity = result.files.file_identity(target)
                if identity is not None:
                    result.protected_ids.add(identity)
                resolved, resolved_id = result.files.resolved_file(target)
            except (OSError, ValueError):
                # The manifest snapshot already warned about unsafe paths.
                # Keep their lexical protection without traversing them.
                continue
            result.protected.add(resolved)
            if resolved_id is not None:
                result.protected_ids.add(resolved_id)


def trust_generated(hashes: dict[str, str]) -> None:
    """Add proofs of generated output that predate the registered-output record."""
    result = _current.get()
    if result is not None:
        result.proven.update(hashes.items())


def _refreshed_key(result: RefreshResult | None, path: Path) -> str | None:
    """Return the key under which *path*, an output or a cache file, is tracked."""
    if result is None or result.files is None:
        return None
    return record_key(result.files.root, path)


def current_output_hash(path: Path) -> str | None:
    """Hash the output at *path* once for the record and the refresh, if one is active."""
    result = _current.get()
    root = recording_root()
    if root is None and result is not None and result.files is not None:
        root = result.files.root
    content = None if root is None else read_output(root, path)
    return None if content is None else digest(content)


def output_change_completed(path: Path, content_hash: str | None) -> None:
    """Trust the bytes that this refresh has just written, if it wrote any."""
    result = _current.get()
    key = _refreshed_key(result, path)
    if result is not None and key is not None and content_hash is not None:
        result.proven.add((key, content_hash))


def written_by_refresh(path: Path, content_hash: str) -> bool:
    """Whether this refresh wrote the content; True outside a refresh.

    Refresh writes only agent outputs. A manifest file that is not one, such as
    an integration's script below ``.specify``, was changed by someone else.
    """
    result = _current.get()
    return result is None or (_refreshed_key(result, path), content_hash) in result.proven


def reports_unremoved(path: Path) -> bool:
    """Report an unneeded output that refresh left because a link leads to its directory.

    Cleanup never follows such links. Callers keep owning the file, which nothing
    would track otherwise.
    """
    result = _current.get()
    if (
        result is None or result.files is None
        or read_output(result.files.root, path) is None
        or output_directory_exists(result.files.root, path.parent)
    ):
        return False
    report_registration_error(result.agent or "", ValueError(
        f"Could not remove {path}, which is no longer needed, because its directory is "
        f"reached through a link. Remove it and rerun the command"
    ))
    return True


@contextmanager
def refresh_files(files: FileHelper):
    result = _current.get()
    if result is None:
        yield
        return
    previous = result.files
    result.files = files
    try:
        yield
    finally:
        result.files = previous


def _check_protected(result: RefreshResult, path: Path) -> None:
    if path in result.protected:
        result.failed = True
        raise PreservedEditError(f"Preserving local edits in {path}")


def _is_own_cache(agent: str | None, path: Path, cache: Path) -> bool:
    """Whether *cache* is the file that a development install renders for *path*.

    Commands are cached in ``.specify-dev/agent-commands/<agent>/`` and mirrored
    extension skills in ``.specify-dev/extension-skills/``, both followed by the
    path of the output below its agent directory.
    """
    parts = cache.parts
    start = len(parts) - parts[::-1].index(DEV_CACHE_DIR)
    kind, *output = parts[start:] or ("",)
    if kind == "agent-commands" and output[:1] == [agent]:
        output = output[1:]
    elif kind != "extension-skills":
        return False
    return bool(output) and path.parts[-len(output):] == tuple(output)


def _check_generated(
    result: RefreshResult, files: FileHelper, path: Path, content: bytes | None = None,
    *, follow: bool = False,
) -> None:
    """Refuse to replace or remove an existing output unless it is provably generated.

    Every check reads the current content, because an output may be edited after
    an earlier phase verified or wrote it. A development link is judged by the
    cache content behind it, which edits made through the link change. Other
    project links are judged only if the operation writes through them
    (*follow*): replacing one leaves its target alone. A home-scoped output must
    be a file or the link that a development install created for it.
    """
    assert result.files is not None
    root = result.files.root
    # Development caches have no key here: refresh writes copies, never links or
    # the caches behind them.
    key = output_key(root, path)
    if key is None:
        return
    proofs = {recorded_hash(root, key)}
    try:
        lexical = files.change_destination(path, removal=True)
        with FileHelper(files.canonical_root) as strict:
            current = strict.read_bytes(lexical)
    except FileNotFoundError:
        return
    except SymlinkDeniedError:
        target = linked_file(root, path)
        development = target is not None and DEV_CACHE_DIR in target.parts
        if key.startswith("~/") and not (
            development and _is_own_cache(result.agent, path, target)
        ):
            result.failed = True
            raise PreservedEditError(
                f"Preserving {path}; it is a link that Spec Kit did not create. "
                f"Remove it and rerun the command to regenerate it"
            ) from None
        if target is None or not (development or follow):
            return
        linked = read_output(root, path)
        if linked is None:
            return  # Dangling, or a directory.
        current = linked
        if development:
            # Another agent's development install may have updated a shared cache.
            proofs.add(recorded_hash(root, record_key(root, target)))
    except (IsADirectoryError, UnsupportedPathError):
        return  # Not a regular file, which the operation itself reports.
    actual = digest(current)
    if not (
        actual in proofs
        or (key, actual) in result.proven
        # Text-mode writes use the platform's line endings.
        or content is not None
        and current.replace(b"\r\n", b"\n") == content.replace(b"\r\n", b"\n")
    ):
        result.failed = True
        raise PreservedEditError(
            f"Preserving local edits in {path}; it does not match the generated output on "
            f"record. Back up or remove it and rerun the command to regenerate it"
        )
    # Later checks may not know the content that this one compared with.
    result.proven.add((key, actual))


def preserves_edit(path: Path, content: str | None = None, *, follow: bool = False) -> bool:
    """Report an existing output that refresh must keep, so callers can skip it.

    Always False outside an explicit refresh. Pass the new *content* so that an
    unrecorded file that already equals it is adopted instead of reported, and
    *follow* if a link at *path* will be written through instead of replaced.
    """
    result = _current.get()
    if result is None:
        return False
    try:
        check_refresh_destination(
            path, removal=not follow,
            content=None if content is None else content.encode("utf-8"),
        )
    except PreservedEditError as exc:
        if path not in result.reported:
            result.reported.add(path)
            report_registration_error(result.agent or "", exc)
        return True
    return False


def check_refresh_destination(
    path: Path, *, removal: bool = False, content: bytes | None = None,
) -> None:
    result = _current.get()
    if result is None:
        return
    _check_protected(result, path)
    files = result.files
    if files is None:
        return
    try:
        if path.is_absolute() and not (
            path.is_relative_to(files.root) or path.is_relative_to(files.canonical_root)
        ):
            # Links are always refused here: the project's ``allow_symlinks``
            # setting covers its own tree, not the user's home directory.
            with FileHelper(Path.home()) as home:
                home.change_destination(path, removal=removal)
                _check_generated(result, home, path, content)
            return
        target = files.change_destination(path, removal=removal)
        relative = path.relative_to(files.root) if path.is_relative_to(files.root) else path
        _validate_destination(result, files.canonical_root, relative, target)
        _check_generated(result, files, path, content, follow=not removal)
    except (ValueError, OSError):
        result.failed = True
        raise


def check_redirected_directory(configured: Path, destination: Path) -> None:
    """Refuse an output root that links lead to state or output that is not its own.

    Checking the resolved directory alone cannot tell that it was redirected.
    """
    result = _current.get()
    if result is None or result.files is None:
        return
    root = result.files.root
    relative = configured.relative_to(root) if configured.is_relative_to(root) else Path()
    try:
        _validate_destination(result, result.files.canonical_root, relative, destination)
    except (ValueError, OSError):
        result.failed = True
        raise


def _validate_destination(result: RefreshResult, root: Path, relative: Path, destination: Path) -> None:
    _check_protected(result, destination)
    if destination == root:
        # Generic outputs may live directly in the trusted project root, which
        # is a directory and so never shares an identity with a tracked file.
        return
    if result.protected_ids and result.files is not None:
        identity = result.files.file_identity(destination)
        if identity in result.protected_ids:
            result.failed = True
            raise PreservedEditError(f"Preserving local edits in {destination}")
    if destination == root / relative:
        return

    # Redirects may target project state, shared speckit files, or another
    # installed integration's tracked output.
    from .._init_options import INIT_OPTIONS_FILE
    from ..integration_state import INTEGRATION_JSON, installed_integration_keys
    from . import get_integration
    from ._helpers import _read_integration_json
    from .manifest import IntegrationManifest

    relative_dest = destination.relative_to(root)
    rel = relative_dest.as_posix()
    rel_key = os.path.normcase(rel)
    if rel_key == os.path.normcase(INIT_OPTIONS_FILE):
        result.failed = True
        raise OSError(f"Refusing to redirect a file change to {destination} (project init options)")
    if rel_key == os.path.normcase(INTEGRATION_JSON):
        result.failed = True
        raise OSError(f"Refusing to redirect a file change to {destination} (integration state)")

    dest_identity = result.files.file_identity(destination) if result.files is not None else None

    def _is_destination(output: str) -> bool:
        """Whether an output is the destination, directly or through its own link."""
        if os.path.normcase(output) == rel_key:
            return True
        if result.files is None:
            return False
        try:
            output_dest, output_id = result.files.resolved_file(root / output)
        except (OSError, ValueError):
            return False
        return output_dest == destination or (
            dest_identity is not None and output_id == dest_identity
        )

    def _check_manifest(key: str) -> None:
        try:
            manifest = IntegrationManifest.load(key, root)
        except FileNotFoundError:
            return
        if any(_is_destination(tracked) for tracked in manifest.files):
            result.failed = True
            raise OSError(f"Refusing to redirect a file change to {destination} tracked by {key}")

    _check_manifest("speckit")
    if relative_dest.parts and os.path.normcase(relative_dest.parts[0]) == ".specify":
        result.failed = True
        raise OSError(f"Refusing to redirect a file change to {destination} inside .specify")
    installed = installed_integration_keys(_read_integration_json(root))
    for key in installed:
        if get_integration(key) is None:
            continue
        _check_manifest(key)

    # Manifests do not list extension and preset outputs. Without a record,
    # the extension registry may still know some of them. An output may itself
    # be a link to this destination, and only the one being changed may use it.
    own_key = os.path.normcase(output_key(root, root / relative) or "")
    outputs = recorded_keys(root) | {key for key, _ in result.proven}
    if any(
        _is_destination(output) for output in outputs
        if not output.startswith("~/") and os.path.normcase(output) != own_key
    ):
        result.failed = True
        raise OSError(
            f"Refusing to redirect a file change to {destination}, a registered agent output"
        )
    # A linked generic directory must not claim what it points to as its own.
    own = _output_roots(root, result.agent, lexical=True) if result.agent else set()
    for key in installed:
        if key != result.agent and any(relative_dest.is_relative_to(path) for path in _output_roots(root, key) - own):
            result.failed = True
            raise OSError(
                f"Refusing to redirect a file change to {destination} in the output of {key}"
            )


def _output_roots(root: Path, agent: str, *, lexical: bool = False) -> set[Path]:
    """Return the project-relative directories that an integration writes agent files to.

    With *lexical*, a generic directory is returned as configured, unresolved.
    """
    if agent == "generic":
        # Its directory is a stored option, not registrar configuration.
        from .generic import configured_directory, registration_directory

        # *root* is canonical here, as is the registration directory.
        directory = configured_directory(root) if lexical else registration_directory(root)
        inside = directory != root and directory.is_relative_to(root)
        return {directory.relative_to(root)} if inside else set()

    from .. import _get_skills_dir
    from ..agents import CommandRegistrar

    registrar = CommandRegistrar()
    registrar._ensure_configs()
    config = registrar.AGENT_CONFIGS.get(agent)
    if not config:
        return set()
    paths = {root / config["dir"], _get_skills_dir(root, agent)}
    return {
        path.relative_to(root) for path in paths
        if path != root and path.is_relative_to(root)
    }


def prompt_destination_guard(root: Path, prompt_rel: Path):
    """Recheck FileHelper's actual destination immediately before publication."""
    result = _current.get()
    if result is None:
        return None

    def validate(destination: Path) -> None:
        try:
            _validate_destination(result, root, prompt_rel, destination)
            if result.files is not None:
                # The prompt may have been edited, or linked elsewhere, since its first check.
                _check_generated(
                    result, result.files, result.files.root / prompt_rel, follow=True,
                )
        except (ValueError, OSError):
            result.failed = True
            raise

    return validate


def report_registration_error(agent: str, exc: Exception) -> None:
    """Report a skipped registration that would otherwise be silent.

    Path-policy refusals are reported by every command. Other skips, such as an
    agent that is not set up, are expected outside an explicit refresh.
    """
    if _current.get() is not None or isinstance(exc, FileHelperError):
        from .. import _print_cli_warning

        _print_cli_warning("register commands for", "integration", agent, exc)


def warn_or_report(
    message: str,
    target: str,
    *,
    phase: str = "register commands for",
    kind: str = "integration",
    stacklevel: int = 2,
) -> None:
    """Fail an explicit refresh with *message*; warn as usual for other commands."""
    if _current.get() is not None:
        from .. import _print_cli_warning

        _print_cli_warning(phase, kind, target, ValueError(message))
        return
    import warnings

    warnings.warn(message, stacklevel=stacklevel + 1)
