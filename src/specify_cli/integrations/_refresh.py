"""Operation-local results and manifest protections for explicit refresh."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class RefreshResult:
    failed: bool = False
    protected: set[Path] = field(default_factory=set)


_current: ContextVar[RefreshResult | None] = ContextVar("integration_refresh", default=None)


@contextmanager
def track_refresh():
    result = RefreshResult()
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
    if result is not None:
        result.protected.update(root / path for path in paths)


def check_refresh_destination(path: Path) -> None:
    result = _current.get()
    if result is not None and path in result.protected:
        result.failed = True
        raise OSError(f"Preserving local edits in {path}")


def prompt_destination_guard(root: Path, prompt_rel: Path):
    """Check the policy-resolved target on both preflight and publication."""
    if not refresh_active():
        return None

    def validate(destination: Path) -> None:
        check_refresh_destination(destination)
        if destination == root / prompt_rel:
            return

        # A link can redirect a prompt into a different integration's files.
        # Only consult sibling manifests for redirected writes, never unlink.
        from ..integration_state import installed_integration_keys
        from . import get_integration
        from ._helpers import _read_integration_json
        from .manifest import IntegrationManifest

        rel = destination.relative_to(root).as_posix()
        for key in installed_integration_keys(_read_integration_json(root)):
            if get_integration(key) is None:
                continue
            try:
                manifest = IntegrationManifest.load(key, root)
            except FileNotFoundError:
                continue
            if rel in manifest.files:
                registration_failed()
                raise OSError(
                    f"Refusing to redirect a prompt to {destination} tracked by {key}"
                )

    return validate


def report_registration_error(agent: str, exc: Exception) -> None:
    if _current.get() is not None:
        from .. import _print_cli_warning

        _print_cli_warning("register commands for", "integration", agent, exc)
