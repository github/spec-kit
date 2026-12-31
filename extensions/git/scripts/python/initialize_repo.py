#!/usr/bin/env python3
"""Git extension: initialize_repo.py

Initialize a Git repository with an initial commit.
Python port of ``initialize-repo.sh`` / ``initialize-repo.ps1``.
Customizable — replace this script to add .gitignore templates,
default branch config, git-flow, LFS, signing, etc.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path


def _err(message: str) -> None:
    try:
        print(message, file=sys.stderr)
    except UnicodeEncodeError:
        encoding = getattr(sys.stderr, "encoding", None) or "ascii"
        safe = message.encode(encoding, errors="backslashreplace").decode(encoding)
        print(safe, file=sys.stderr)


def _find_project_root(start: Path) -> Path | None:
    current = start
    while True:
        if (current / ".specify").is_dir() or (current / ".git").exists():
            return current
        if current.parent == current:
            return None
        current = current.parent


def _strip_yaml_comment(value: str) -> str:
    """Drop a trailing YAML comment from a scalar value.

    A ``#`` inside a quoted value, or not preceded by whitespace, is part of
    the value.
    """
    quoted = re.match(r"""("(?:[^"\\]|\\.)*"|'(?:[^']|'')*')\s+#""", value)
    if quoted:
        return quoted[1]
    if value.startswith(('"', "'")):
        return value
    return re.sub(r"(^|\s+)#.*$", "", value)


def _read_commit_message(repo_root: Path) -> str:
    """Read init_commit_message from git-config.yml, mirroring the bash sed pipeline."""
    default = "[Spec Kit] Initial commit"
    config_file = repo_root / ".specify" / "extensions" / "git" / "git-config.yml"
    if not config_file.is_file():
        return default
    try:
        lines = config_file.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return default
    for line in lines:
        if line.startswith("init_commit_message:"):
            value = _strip_yaml_comment(re.sub(r"^init_commit_message:\s*", "", line))
            value = re.sub(r"^[\"']", "", value)
            value = re.sub(r"[\"']*$", "", value)
            if value:
                return value
    return default


def main() -> int:
    script_dir = Path(__file__).resolve().parent
    repo_root = _find_project_root(script_dir) or Path.cwd()

    commit_msg = _read_commit_message(repo_root)

    if shutil.which("git") is None:
        _err("[specify] Warning: Git not found; skipped repository initialization")
        return 0

    probe = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if probe.returncode == 0:
        _err("[specify] Git repository already initialized; skipping")
        return 0

    steps = [
        (["git", "init", "-q"], "git init"),
        (["git", "add", "."], "git add"),
        (["git", "commit", "--allow-empty", "-q", "-m", commit_msg], "git commit"),
    ]
    for cmd, label in steps:
        result = subprocess.run(
            cmd,
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode != 0:
            output = ((result.stdout or "") + (result.stderr or "")).strip()
            _err(f"[specify] Error: {label} failed: {output}")
            return 1

    _err("[OK] Git repository initialized")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
