"""Interpreter selection shared by generated hooks and their prerequisite checks."""

from __future__ import annotations

import base64
import os
import shlex
import subprocess
import sys
from pathlib import Path

PROBE_ARGS = ("-I", "-S", "-c", "import sys; sys.exit(sys.version_info < (3, 11))")
PROBE_TIMEOUT = 5


class HookInterpreterError(ValueError):
    """No supported hook interpreter can be executed."""


def interpreter_candidates(
    *,
    windows: bool | None = None,
    running: str | None = None,
) -> list[tuple[str, ...]]:
    """Return argv candidates, retaining launcher arguments as separate elements."""
    windows = os.name == "nt" if windows is None else windows
    running = sys.executable if running is None else running
    candidates = [
        (".venv/bin/python",),
        (".venv/Scripts/python.exe",),
        ("python3",),
        ("python",),
    ]
    if windows:
        candidates.append(("py", "-3"))
    if running and (running,) not in candidates:
        candidates.append((running,))
    return candidates


def resolution_timeout_budget() -> int:
    """Reserve probes for launch, full-resolver delegation, and Python handlers."""
    return 3 * PROBE_TIMEOUT * len(interpreter_candidates(windows=True))


def resolve_hook_interpreter(project_root: Path) -> tuple[str, ...] | None:
    """Probe from the project root without consuming the hook's input."""
    for candidate in interpreter_candidates():
        if "/" in candidate[0] or "\\" in candidate[0]:
            candidate = (
                os.path.abspath(project_root / candidate[0]), *candidate[1:]
            )
        try:
            result = subprocess.run(
                [*candidate, *PROBE_ARGS],
                cwd=project_root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=PROBE_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode == 0:
            return candidate
    return None


def interpreter_diagnostic(
    context: str, candidates: list[tuple[str, ...]] | None = None
) -> str:
    attempts = ", ".join(
        shlex.join(c)
        for c in (interpreter_candidates() if candidates is None else candidates)
    )
    return (
        f"No usable Python 3.11+ hook interpreter for {context}. Tried: {attempts}. "
        "Install Python 3.11+ and expose python3 or python on PATH "
        "(Windows: py -3 is also supported), or repair the project's .venv; "
        "then retry the operation."
    )


def render_hook_command(
    arguments: list[str],
    *,
    target_os: str,
    project_root: str,
    running: str | None = None,
) -> str:
    """Render a runtime resolver; the hook itself is invoked exactly once."""
    windows = target_os in {"windows", "cmd"} or (
        target_os == "host" and os.name == "nt"
    )
    if running is None and windows != (os.name == "nt"):
        running = ""
    candidates = interpreter_candidates(windows=windows, running=running)
    diagnostic = interpreter_diagnostic(
        "generated hook " + " ".join(arguments[1:3]), candidates
    )
    if target_os in {"windows", "cmd"}:

        def quote(value: str) -> str:
            if any(char in value for char in "\u2018\u2019\u201c\u201d"):
                encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
                return (
                    "([Text.Encoding]::UTF8.GetString("
                    f"[Convert]::FromBase64String('{encoded}')))"
                )
            return "'" + value.replace("'", "''") + "'"

        entries = ",".join(
            "@{Exe=" + quote(candidate[0])
            + ";Prefix=" + quote(subprocess.list2cmdline(candidate[1:])) + "}"
            for candidate in candidates
        )
        # ProcessStartInfo.Arguments is available on .NET Framework / PS 5.1;
        # ArgumentList is not. Probe arguments are fixed, not user input.
        probe = subprocess.list2cmdline(list(PROBE_ARGS))
        script = (
            "& { $ErrorActionPreference = 'Stop'; "
            f"Set-Location -LiteralPath {quote(project_root)}; "
            + (
                "while (-not (Test-Path -LiteralPath '.specify/events.py' -PathType Leaf)) { "
                "$here = (Get-Location).Path; $parent = Split-Path -Parent $here; "
                "if (-not $parent -or $parent -eq $here) { "
                "[Console]::Error.WriteLine('Cannot locate the hook project root; "
                "run from the project directory and retry.'); exit 127 }; "
                "Set-Location -LiteralPath $parent }; "
                if project_root == "."
                else ""
            )
            + f"$candidates = @({entries}); "
            "foreach ($candidate in $candidates) { "
            "$exe = $candidate.Exe; "
            "if ($exe.Contains('/') -or $exe.Contains('\\')) { "
            "$exe = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($exe) }; "
            "$prefix = $candidate.Prefix; "
            "$process = New-Object System.Diagnostics.Process; "
            "$process.StartInfo.FileName = $exe; "
            "$process.StartInfo.WorkingDirectory = (Get-Location).Path; "
            "$process.StartInfo.UseShellExecute = $false; "
            "$process.StartInfo.CreateNoWindow = $true; "
            "$process.StartInfo.RedirectStandardInput = $true; "
            "$process.StartInfo.RedirectStandardOutput = $true; "
            "$process.StartInfo.RedirectStandardError = $true; "
            f"$process.StartInfo.Arguments = ($prefix + ' ' + {quote(probe)}); "
            "$usable = $false; "
            "try { "
            "$null = $process.Start(); $process.StandardInput.Close(); "
            f"if ($process.WaitForExit({PROBE_TIMEOUT * 1000})) {{ "
            "$usable = $process.ExitCode -eq 0 "
            "} else { $process.Kill(); $process.WaitForExit() } "
            "} catch [System.ComponentModel.Win32Exception] { "
            "$usable = $false "
            "} finally { $process.Dispose() }; "
            "if ($usable) { "
            "$hook = New-Object System.Diagnostics.Process; "
            "$hook.StartInfo.FileName = $exe; "
            "$hook.StartInfo.WorkingDirectory = (Get-Location).Path; "
            "$hook.StartInfo.UseShellExecute = $false; "
            f"$hook.StartInfo.Arguments = ($prefix + ' ' + {quote(subprocess.list2cmdline(arguments))}); "
            "try { $null = $hook.Start(); $hook.WaitForExit(); "
            "$code = $hook.ExitCode } finally { $hook.Dispose() }; exit $code } "
            "}; "
            f"[Console]::Error.WriteLine({quote(diagnostic)}); exit 127 "
            "}"
        )
        if target_os == "cmd":
            # EncodedCommand avoids cmd.exe reinterpreting hook arguments as
            # percent expansion, redirects, or command separators.
            encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
            return (
                f"powershell.exe -NoProfile -NonInteractive -EncodedCommand {encoded}"
            )
        return script

    quote = shlex.quote
    # A watchdog bounds even executable aliases that never finish their probe.
    # Its trap reaps its own sleep when the probe exits promptly.
    probe = (
        "speckit_probe() { "
        f'"$@" {shlex.join(PROBE_ARGS)} </dev/null >/dev/null 2>&1 & _p=$!; '
        '(trap \'kill "$_s" 2>/dev/null; wait "$_s" 2>/dev/null; exit\' TERM; '
        f'"$_speckit_sleep" {PROBE_TIMEOUT} & _s=$!; '
        'if wait "$_s"; then kill -KILL "$_p" 2>/dev/null; fi) & _t=$!; '
        'wait "$_p" 2>/dev/null; _r=$?; '
        'kill "$_t" 2>/dev/null; wait "$_t" 2>/dev/null; return "$_r"; }; '
    )
    attempts = " ".join(
        f"if speckit_probe {shlex.join(candidate)}; then "
        f'{shlex.join(candidate)} "$@"; return $?; fi;'
        for candidate in candidates
    )
    return (
        f"speckit_python() {{ cd {quote(project_root)} || return; "
        + (
            "while [ ! -f .specify/events.py ]; do "
            'if [ "$PWD" = / ]; then '
            "printf '%s\\n' 'Cannot locate the hook project root; "
            "run from the project directory and retry.' >&2; return 127; fi; "
            "cd .. || return; done; "
            if project_root == "."
            else ""
        )
        + "_speckit_sleep=/bin/sleep; "
        'if [ ! -x "$_speckit_sleep" ]; then '
        '_speckit_sleep=$(command -v sleep) || { '
        "printf '%s\\n' 'Cannot bound hook interpreter probes: "
        "install sleep on PATH and retry.' >&2; return 127; }; fi; "
        + f"{probe}{attempts} "
        f"printf '%s\\n' {quote(diagnostic)} >&2; return 127; }}; "
        "speckit_python " + " ".join(quote(arg) for arg in arguments)
    )
