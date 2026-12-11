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


def report_registration_error(agent: str, exc: Exception) -> None:
    if _current.get() is not None:
        from .. import _print_cli_warning

        _print_cli_warning("register commands for", "integration", agent, exc)
