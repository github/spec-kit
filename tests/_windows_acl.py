"""Read and loosen Windows access-control lists in native tests."""

import os
import shutil
import subprocess
from pathlib import Path

EVERYONE = "S-1-1-0"


def windows_acl(path: Path) -> tuple[str, bool, list[str]]:
    """``path``'s owner SID, whether its list is protected, and its rules as ``"<sid> <type> <rights>"``."""
    # A step's PowerShell 7 puts its own module paths in PSModulePath, and Windows
    # PowerShell then fails to load Microsoft.PowerShell.Security for Get-Acl.
    env = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
    # The path travels in the environment, so no quoting can break the script.
    env["SPECKIT_ACL_PATH"] = str(path)
    script = (
        "$acl = Get-Acl -LiteralPath $env:SPECKIT_ACL_PATH; "
        "$sid = [System.Security.Principal.SecurityIdentifier]; "
        "$acl.GetOwner($sid).Value; "
        "$acl.AreAccessRulesProtected; "
        "$acl.GetAccessRules($true, $true, $sid) | ForEach-Object { "
        "\"$($_.IdentityReference.Value) $($_.AccessControlType) $($_.FileSystemRights)\" }"
    )
    result = subprocess.run(
        [shutil.which("pwsh") or "powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr
    owner, protected, *rules = result.stdout.strip().splitlines()
    return owner, protected == "True", rules


def grant_everyone_inheritable_read(directory: Path) -> None:
    """Make ``directory`` hand read access to everyone down to new entries, like a shared temp dir."""
    result = subprocess.run(
        ["icacls", str(directory), "/grant", f"*{EVERYONE}:(OI)(CI)(R)"],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
