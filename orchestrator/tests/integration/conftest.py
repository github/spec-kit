"""Fixtures for tests against the real ``specify`` CLI from this checkout."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SPECIFY = shutil.which("specify", path=str(Path(sys.executable).parent)) or shutil.which("specify")


@pytest.fixture
def isolated_path(monkeypatch, tmp_path):
    """PATH with only Python's bin dir and the system basics: no agent CLIs."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("specify", "sdlc"):
        found = shutil.which(name, path=str(Path(sys.executable).parent))
        if found:
            (bin_dir / Path(found).name).symlink_to(found)
    system = ["/usr/bin", "/bin"] if os.name != "nt" else [os.environ.get("SystemRoot", r"C:\Windows")]
    monkeypatch.setenv("PATH", os.pathsep.join([str(bin_dir), *system]))
    for agent in ("claude", "copilot", "gemini"):
        assert shutil.which(agent) is None


@pytest.fixture
def speckit_project(tmp_path, isolated_path):
    if SPECIFY is None:
        pytest.skip("specify CLI not installed")
    root = tmp_path / "proj"
    root.mkdir()
    proc = subprocess.run(
        [SPECIFY, "init", "--here", "--integration", "claude", "--script", "sh",
         "--ignore-agent-tools", "--non-interactive", "--force"],
        cwd=root, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stderr[-2000:]
    return root



@pytest.fixture
def fake_agent(isolated_path, tmp_path):
    """Put the scripted agent on PATH as ``claude``; returns the file of prompts it received."""
    script = Path(__file__).with_name("fake_agent.py")
    shim = tmp_path / "bin" / "claude"
    shim.write_text(f"#!{sys.executable}\nimport runpy\nrunpy.run_path({str(script)!r}, run_name='__main__')\n")
    shim.chmod(0o755)
    return shim
