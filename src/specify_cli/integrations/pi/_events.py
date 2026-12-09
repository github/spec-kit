"""Pi-specific runtime event extension generation, validation, and lifecycle."""

from __future__ import annotations

import hashlib
import json
import logging
import sys
from pathlib import Path

from ...events import (
    EVENT_TIMEOUT_BUFFER,
    InstalledEventHandler,
    ResolvedEvents,
    _ensure_safe_destination,
)
from ...file_helper import FileHelper, FileHelperError
from .._context import dispatch_which
from .._file_changes import unlink as _unlink_file, write_text as _write_text
from ..base import IntegrationBase
from ..manifest import IntegrationManifest, _prune_empty_parents

logger = logging.getLogger(__name__)


def build_pi_ts_extension(filtered_events: ResolvedEvents) -> str:
    """Build a Pi TypeScript extension for session_start handlers.

    The generated extension is also valid JavaScript (ESM) so it can be loaded
    directly in Node without a TypeScript compiler.
    """
    handlers = []
    for cfg in filtered_events.get("session_start", []):
        try:
            timeout = int(cfg.get("timeout", 60))
        except (TypeError, ValueError):
            timeout = 60
        handlers.append({"command": str(cfg.get("command", "")), "timeout": timeout})
    events = {"session_start": handlers}
    calls = []
    for cfg in handlers:
        cmd_js = json.dumps(cfg["command"])
        calls.append(
            f'        try {{ const text = runEvent({cmd_js}, "session_start", payload, ctx, {cfg["timeout"]}); '
            f'if (text) contexts.push(text); }} catch (e) {{ '
            f'console.error("specify event " + {cmd_js} + " (session_start) failed: " + '
            f"(e instanceof Error ? e.message : String(e))); }}"
        )
    return (
        "// speckit-events: "
        + json.dumps(events)
        + "\n"
        + '''import { execFileSync } from 'child_process';
import * as fs from 'fs';
import * as path from 'path';

const interpreterCache = new Map();

function canRun(py, code) {
  try {
    execFileSync(py, ['-I', '-c', code], {
      stdio: ['ignore', 'ignore', 'ignore'],
      timeout: 10000,
    });
    return true;
  } catch (e) {
    return false;
  }
}

function selectInterpreter(directory) {
  if (interpreterCache.has(directory)) {
    return interpreterCache.get(directory);
  }
  const venvPy = path.join(directory, '.venv', 'bin', 'python');
  const venvWin = path.join(directory, '.venv', 'Scripts', 'python.exe');
  const venvCandidates = (
    process.platform === 'win32' ? [venvWin, venvPy] : [venvPy, venvWin]
  ).filter((py) => fs.existsSync(py));
  const pathCandidates = process.platform === 'win32' ? ['python', 'python3'] : ['python3', 'python'];
  const selected = (
    venvCandidates.find((py) => canRun(py, 'import specify_cli')) ||
    pathCandidates.find((py) => canRun(py, 'import specify_cli')) ||
    venvCandidates.find((py) => canRun(py, '')) ||
    pathCandidates.find((py) => canRun(py, '')) ||
    pathCandidates[0]
  );
  interpreterCache.set(directory, selected);
  return selected;
}

function runEvent(command, eventName, event, ctx, timeoutSec) {
  const directory = ctx.cwd;
  const DISPATCHER = path.join(directory, '.specify', 'events.py');
  const INTERPRETER = selectInterpreter(directory);
  return execFileSync(INTERPRETER, [DISPATCHER, command, eventName, String(timeoutSec)], {
    cwd: ctx.cwd,
    input: JSON.stringify({ input: event, output: {} }),
    stdio: ['pipe', 'pipe', 'inherit'],
    env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
    encoding: 'utf-8',
    timeout: (timeoutSec + BUFFER) * 1000,
  });
}

export default function (pi) {
  const sessionStartCache = new Map();
  pi.on("session_start", (event, ctx) => {
    sessionStartCache.delete(ctx.sessionManager.getSessionId());
    interpreterCache.delete(ctx.cwd);
  });
  pi.on("session_shutdown", (event, ctx) => {
    sessionStartCache.delete(ctx.sessionManager.getSessionId());
  });
  pi.on("before_agent_start", (event, ctx) => {
    try {
      const sessionId = ctx.sessionManager.getSessionId();
      let cached = sessionStartCache.get(sessionId);
      if (cached === undefined) {
        const contexts = [];
        const payload = { session_id: sessionId, cwd: ctx.cwd, hook_event_name: "session_start" };
CALLS
        cached = contexts.join("\\n\\n");
        sessionStartCache.set(sessionId, cached);
      }
      if (cached) return { systemPrompt: event.systemPrompt + "\\n\\n" + cached };
    } catch (e) {
      console.error(`specify event session_start failed: ${e instanceof Error ? e.message : String(e)}`);
    }
  });
}
'''.replace("BUFFER", str(EVENT_TIMEOUT_BUFFER)).replace("CALLS", "\n".join(calls))
    )


def validate_pi_event_handlers(filtered: ResolvedEvents) -> None:
    """Reject restrictive matchers that Pi's before_agent_start hook cannot enforce."""
    for handler in filtered.get("session_start", []):
        matcher = handler.get("matcher")
        if matcher not in (None, "", "*"):
            command = handler.get("command", "")
            raise ValueError(
                f"Pi events do not support restrictive matcher {matcher!r} "
                f"for session_start handler {command!r}"
            )


def _check_install_destination(
    integration: IntegrationBase,
    project_root: Path,
    manifest: IntegrationManifest | None,
    *,
    force: bool = False,
) -> tuple[str, Path] | None:
    """Validate destination safety, ownership, and hash before writing the Pi extension."""
    config_file = getattr(integration, "events_config_file", None)
    if not config_file:
        return None
    rel = Path(config_file).as_posix()
    config_path = project_root / rel
    _ensure_safe_destination(config_path, project_root)
    if config_path.exists() and not force:
        if manifest is not None and rel in manifest.files:
            owner: IntegrationManifest | None = manifest
        else:
            try:
                owner = IntegrationManifest.load(integration.key, project_root)
            except (FileNotFoundError, OSError, ValueError):
                owner = None
        if (
            owner is None
            or rel not in owner.files
            or owner.is_recovered(rel)
            or owner.ownership_modes.get(rel) == "partial"
        ):
            raise ValueError(
                f"Refusing to overwrite unowned Pi extension {rel}; pass --force to replace it."
            )
        try:
            on_disk = config_path.read_bytes()
        except OSError as exc:
            raise ValueError(
                f"Refusing to overwrite unreadable Pi extension {rel}: {exc}; pass --force to replace it."
            ) from exc
        if hashlib.sha256(on_disk).hexdigest() != owner.files[rel]:
            raise ValueError(
                f"Refusing to overwrite modified Pi extension {rel}; pass --force to replace it."
            )
    return rel, config_path


def preflight_pi_events(
    integration: IntegrationBase,
    project_root: Path,
    filtered: ResolvedEvents,
    *,
    force: bool = False,
) -> None:
    """Validate Pi event handlers and destination before mutating files."""
    validate_pi_event_handlers(filtered)
    _check_install_destination(integration, project_root, None, force=force)


def install_pi_events(
    integration: IntegrationBase,
    project_root: Path,
    manifest: IntegrationManifest,
    filtered: ResolvedEvents,
    *,
    force: bool = False,
) -> list[Path]:
    """Generate and record the Pi TypeScript event extension."""
    validate_pi_event_handlers(filtered)
    dest = _check_install_destination(integration, project_root, manifest, force=force)
    if dest is None:
        return []
    rel, config_path = dest
    config_path.parent.mkdir(parents=True, exist_ok=True)
    content = build_pi_ts_extension(filtered)
    _write_text(config_path, content, encoding="utf-8")
    manifest.record_file(rel, config_path.read_bytes(), ownership="whole")
    return [config_path]


def ensure_pi_context_python(project_root: Path | None) -> None:
    """Fail closed when no runnable Python is available for Pi's event dispatcher."""
    candidates: list[str] = []
    if project_root is not None:
        venv_py = project_root / ".venv" / "bin" / "python"
        venv_win = project_root / ".venv" / "Scripts" / "python.exe"
        venv_paths = (venv_win, venv_py) if sys.platform == "win32" else (venv_py, venv_win)
        for venv_path in venv_paths:
            if venv_path.is_file():
                candidates.append(str(venv_path))
    path_names = ("python", "python3") if sys.platform == "win32" else ("python3", "python")
    for name in path_names:
        found = dispatch_which(name)
        if found:
            candidates.append(found)
    for candidate in candidates:
        if IntegrationBase._interpreter_runs(candidate):
            return
    raise ValueError(
        "Pi cannot run .specify/events.py to deliver additional_context because no "
        "runnable Python interpreter was found in the project's .venv or on PATH. "
        "Create a project .venv (for example, `uv venv`) or make `python`/`python3` "
        "available on PATH."
    )


def remove_pi_events(
    integration: IntegrationBase,
    project_root: Path,
    manifest: IntegrationManifest | None,
    *,
    force: bool = False,
    check_only: bool = False,
) -> bool:
    """Validate or remove an owned Pi event extension, preserving modified or unowned files.

    Returns ``True`` when an existing extension is preserved on disk (unowned,
    recovered, partial, unreadable, or modified, outside ``check_only``).
    """
    config_file = getattr(integration, "events_config_file", None)
    if not config_file:
        return False
    rel = Path(config_file).as_posix()
    event_path = project_root / rel

    if manifest is not None and rel in manifest.files:
        owner: IntegrationManifest | None = manifest
    else:
        try:
            owner = IntegrationManifest.load(integration.key, project_root)
        except FileNotFoundError:
            owner = None
        except (OSError, ValueError) as exc:
            if not check_only:
                logger.warning(
                    "Could not read prior event manifest for '%s': %s",
                    integration.key,
                    exc,
                )
            return not check_only and event_path.exists()

    if (
        owner is None
        or rel not in owner.files
        or owner.is_recovered(rel)
        or owner.ownership_modes.get(rel) == "partial"
    ):
        if not check_only and manifest is not None and rel in manifest.files:
            manifest.remove(rel)
        return not check_only and event_path.exists()

    if event_path.exists():
        _ensure_safe_destination(event_path, project_root)
        if check_only:
            return False
        if not force:
            try:
                on_disk = event_path.read_bytes()
            except OSError as exc:
                logger.warning(
                    "Preserving unreadable Pi extension %s during cleanup: %s",
                    rel,
                    exc,
                )
                return True
            if hashlib.sha256(on_disk).hexdigest() != owner.files[rel]:
                logger.warning(
                    "Preserving modified Pi extension %s during cleanup; pass --force to remove it.",
                    rel,
                )
                return True
        _unlink_file(event_path, missing_ok=True)
        _prune_empty_parents(project_root, event_path.parent, {project_root})

    if not check_only and manifest is not None:
        manifest.remove(rel)
    return False


def read_pi_installed_event_handlers(
    integration: IntegrationBase, project_root: Path
) -> dict[str, list[InstalledEventHandler]] | None:
    """Trust the embedded handler inventory only for an exact generated extension."""
    config_file = getattr(integration, "events_config_file", None)
    if not config_file or "session_start" not in getattr(integration, "CANONICAL_TO_NATIVE", {}):
        return {}
    try:
        with FileHelper(project_root) as files:
            content = files.read_bytes(config_file)
    except FileNotFoundError:
        return {}
    except (OSError, FileHelperError, RuntimeError):
        return None
    try:
        first_line = content.split(b"\n", 1)[0].removesuffix(b"\r").decode("utf-8")
        prefix = "// speckit-events: "
        if not first_line.startswith(prefix):
            return {}
        events = json.loads(first_line[len(prefix) :])
    except (OSError, UnicodeError, ValueError, RecursionError):
        return {}
    if not isinstance(events, dict) or set(events) != {"session_start"}:
        return {}
    handlers = events["session_start"]
    if not isinstance(handlers, list) or not all(
        isinstance(cfg, dict)
        and set(cfg) == {"command", "timeout"}
        and isinstance(cfg["command"], str)
        and bool(cfg["command"].strip())
        and isinstance(cfg["timeout"], int)
        and not isinstance(cfg["timeout"], bool)
        for cfg in handlers
    ):
        return {}
    rendered = build_pi_ts_extension(events)
    if content not in (
        rendered.encode("utf-8"),
        rendered.replace("\n", "\r\n").encode("utf-8"),
    ):
        return {}
    return {
        "session_start": [
            InstalledEventHandler(cfg["command"], True) for cfg in handlers
        ]
    }
