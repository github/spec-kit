"""PowerShell host selection and invocation for the test suite."""

import re
import shutil
import subprocess
from pathlib import Path

PWSH = shutil.which("pwsh")
HAS_PWSH = PWSH is not None


def powershell_version() -> str:
    if PWSH is None:
        raise ValueError("PowerShell 7 or newer (pwsh) was not found on PATH")
    result = subprocess.run(
        [PWSH, "-NoProfile", "-NonInteractive", "-Command", "$PSVersionTable.PSVersion.ToString()"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    version = result.stdout.strip()
    if result.returncode != 0 or not re.fullmatch(r"\d+(?:\.\d+){1,3}(?:[-+][\w.+-]+)?", version):
        raise ValueError(f"Could not verify PowerShell at {PWSH}: {result.stderr.strip() or version!r}")
    if int(version.split(".")[0]) < 7:
        raise ValueError(f"PowerShell 7 or newer is required; {PWSH} reported {version}")
    return version


def script_invocation(script: Path, *args: str) -> str:
    """Build a PowerShell call expression, preserving literal paths and arguments."""
    def quote(word: str) -> str:
        return "'" + word.replace("'", "''") + "'"

    words = [quote(str(script))] + [
        arg if re.fullmatch(r"-[A-Za-z]+", arg) else quote(arg) for arg in args
    ]
    return "& " + " ".join(words)
