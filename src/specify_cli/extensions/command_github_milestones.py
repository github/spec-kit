"""CLI adapter for the installed GitHub milestone tracker."""

from __future__ import annotations

import runpy
import sys
from typing import Optional

import typer

from . import _commands


@_commands.extension_app.command("github-milestones")
def github_milestones(
    apply: Optional[str] = typer.Option(None, "--apply", help="Publish a confirmed preview."),
) -> None:
    """Preview or publish the installed GitHub extension's milestone tracker."""
    from .._project import resolve_specify_project_files

    with resolve_specify_project_files() as files:
        script = files.root / ".specify/extensions/github/scripts/python/milestone_issues.py"
        files.read_bytes(script)
    saved_path, saved_argv = sys.path[:], sys.argv[:]
    try:
        sys.path.insert(0, str(script.parent))
        sys.argv = [str(script), *(["--apply", apply] if apply else [])]
        runpy.run_path(str(script), run_name="__main__")
    finally:
        sys.path[:], sys.argv[:] = saved_path, saved_argv
