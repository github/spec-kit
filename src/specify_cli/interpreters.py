"""Explicit interpreter selection and native hook launch commands."""

from __future__ import annotations

import base64
import os
import shlex
import shutil
import subprocess
from pathlib import Path

INTERPRETER_VARIABLES = {
    "sh": "SPEC_KIT_INTERPRETER_BASH",
    "py": "SPEC_KIT_INTERPRETER_PYTHON",
    "ps": "SPEC_KIT_INTERPRETER_POWERSHELL",
}


def select_interpreter(
    script_type: str, project_root: Path | None = None, *, windows: bool | None = None
) -> str:
    """Select one executable without probing or searching alternative environments."""
    windows = os.name == "nt" if windows is None else windows
    default = {"sh": "bash", "py": "python" if windows else "python3",
               "ps": "powershell.exe" if windows else "pwsh"}[script_type]
    executable = os.environ.get(INTERPRETER_VARIABLES[script_type]) or default
    if project_root is not None and ("/" in executable or "\\" in executable):
        executable = os.path.abspath(project_root / executable)
    return executable


def interpreter_diagnostic(context: str, script_type: str, executable: str) -> str:
    """Explain a failure of the actual selection, not hypothetical candidates."""
    return (
        f'Cannot launch interpreter "{executable}" for {context}. '
        f"Install or repair it, or set {INTERPRETER_VARIABLES[script_type]} "
        "to one working executable name or path; then retry."
    )


def resolve_executable(executable: str, project_root: Path, *, windows: bool | None = None) -> str:
    """Prevent Windows' implicit current-directory search for a bare selection."""
    windows = os.name == "nt" if windows is None else windows
    if not windows or "/" in executable or "\\" in executable:
        return executable
    # Python 3.11 does not apply PATHEXT to absolute candidates.
    extensions = (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";")
    if any(executable.lower().endswith(extension.lower()) for extension in extensions):
        extensions = [""]
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        if not directory:
            continue
        for extension in extensions:
            candidate = os.path.abspath(project_root / directory.strip('"') / (executable + extension))
            resolved = shutil.which(candidate)
            if resolved:
                return resolved
    raise FileNotFoundError(f"Selected executable {executable!r} was not found on PATH")


def powershell_literal(value: str) -> str:
    """Keep typographic PowerShell delimiters and native arguments literal."""
    if any(char in value for char in "\u2018\u2019\u201a\u201b\u201c\u201d"):
        encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
        return (
            "([Text.Encoding]::UTF8.GetString("
            f"[Convert]::FromBase64String('{encoded}')))"
        )
    return "'" + value.replace("'", "''") + "'"


def render_hook_command(
    arguments: list[str], *, target_os: str, project_root: str
) -> str:
    """Read the runtime Python override and execute the requested hook once."""
    windows = target_os in {"windows", "cmd"}
    default = "python" if windows else "python3"
    context = "generated hook " + " ".join(arguments[1:3])
    guidance = (
        f" for {context}. Install or repair the interpreter, or set "
        "SPEC_KIT_INTERPRETER_PYTHON to one working executable name or path; then retry."
    )
    if target_os in {"windows", "cmd"}:
        quote = powershell_literal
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
                if project_root == "." else ""
            )
            + "$exe = $env:SPEC_KIT_INTERPRETER_PYTHON; "
            f"if (-not $exe) {{ $exe = '{default}' }}; "
            "$hook = New-Object System.Diagnostics.Process; "
            "try { "
            "if ($exe.Contains('/') -or $exe.Contains('\\')) { "
            "$exe = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($exe) "
            "} else { "
            "$application = @(Get-Command -Name ([System.Management.Automation.WildcardPattern]::Escape($exe)) "
            "-CommandType Application -ErrorAction Stop)[0]; "
            "$exe = $application.Path }; "
            "$hook.StartInfo.FileName = $exe; "
            "$hook.StartInfo.WorkingDirectory = (Get-Location).ProviderPath; "
            "$hook.StartInfo.UseShellExecute = $false; "
            f"$hook.StartInfo.Arguments = {quote(subprocess.list2cmdline(arguments))}; "
            "$null = $hook.Start(); $hook.WaitForExit(); $code = $hook.ExitCode } "
            "catch [System.ComponentModel.Win32Exception], [System.Management.Automation.RuntimeException] { "
            "[Console]::Error.WriteLine('Cannot launch interpreter ' + $exe + "
            f"{quote(guidance)} + ' ' + $_.Exception.Message); $code = 127 "
            "} finally { $hook.Dispose() }; exit $code }"
        )
        if target_os == "cmd":
            encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
            options = f"-NoProfile -NonInteractive -EncodedCommand {encoded}"
            return f"powershell.exe {options}"
        return script

    failure = (
        'printf "%s\\n" "Cannot launch interpreter $_speckit_python"'
        + shlex.quote(guidance) + " >&2; exit 127"
    )
    return (
        f"speckit_python() ( cd {shlex.quote(project_root)} || exit; "
        + (
            "while [ ! -f .specify/events.py ]; do "
            'if [ "$PWD" = / ]; then '
            "printf '%s\\n' 'Cannot locate the hook project root; "
            "run from the project directory and retry.' >&2; exit 127; fi; "
            "cd .. || exit; done; "
            if project_root == "." else ""
        )
        + (
            'case "${OS:-}" in Windows_NT) _speckit_default=python;; '
            '*) _speckit_default=python3;; esac; '
            if target_os == "host" else ""
        )
        + '_speckit_python="${SPEC_KIT_INTERPRETER_PYTHON:-'
        + ("$_speckit_default" if target_os == "host" else default) + '}"; '
        + 'if ! _speckit_path=$(command -v "$_speckit_python") '
        '|| [ ! -f "$_speckit_path" ] || [ ! -x "$_speckit_path" ]; then '
        + failure + "; fi; "
        + f"trap {shlex.quote(failure)} 0; "
        'exec "$_speckit_path" "$@"; ); '
        "speckit_python " + shlex.join(arguments)
    )
