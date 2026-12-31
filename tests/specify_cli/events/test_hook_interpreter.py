"""Tests for portable hook interpreter fallback and availability checks."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from specify_cli.events import (
    EVENTS_DISPATCHER_REL,
    HookInterpreterError,
    _check_chain_candidate,
    _dispatcher_command,
    _extract_interpreter_from_command,
    _resolve_interpreter,
    check_hook_interpreter,
    check_integration_hook_interpreter,
    format_missing_hook_interpreter_message,
    has_installed_integration_events,
    install_integration_events,
    preflight_hook_interpreter,
    refresh_integration_events,
)
from specify_cli.integrations.base import IntegrationBase
from specify_cli.integrations.claude import ClaudeIntegration
from specify_cli.integrations.codex import CodexIntegration
from specify_cli.integrations.copilot import CopilotIntegration
from specify_cli.integrations.cursor_agent import CursorAgentIntegration
from specify_cli.integrations.devin import DevinIntegration
from specify_cli.integrations.manifest import IntegrationManifest
from specify_cli.integrations.opencode import OpencodeIntegration
from specify_cli.integrations.vibe import VibeIntegration

def _select_powershell_exe(
    platform_name: str = sys.platform,
    which=shutil.which,
) -> str | None:
    """Select Windows PowerShell 5.1 explicitly on Windows, or pwsh on POSIX."""
    if platform_name == "win32":
        return which("powershell.exe") or which("powershell") or which("pwsh")
    return which("pwsh")


HAS_SH = sys.platform != "win32" and os.access("/bin/sh", os.X_OK)
POWERSHELL_EXE = _select_powershell_exe()


def _write_exec_shim(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8", newline="\n")
    path.chmod(0o755)
    return path


def _install_echo_dispatcher_project(
    tmp_path: Path, *, exit_code: int = 0, counter_path: Path | None = None
) -> None:
    """Create a tiny .specify/events.py that records argv and piped stdin."""
    dispatcher = tmp_path / EVENTS_DISPATCHER_REL
    dispatcher.parent.mkdir(parents=True, exist_ok=True)
    counter_snippet = (
        f"with open({str(counter_path)!r}, 'a', encoding='utf-8') as _f:\n"
        f"    _f.write('run\\n')\n"
        if counter_path is not None
        else ""
    )
    dispatcher.write_text(
        "import json, os, sys\n"
        f"{counter_snippet}"
        "payload = sys.stdin.read()\n"
        "out = {\n"
        "    'tag': os.environ.get('SHIM_TAG', 'real'),\n"
        "    'argv': sys.argv[1:],\n"
        "    'stdin': payload,\n"
        "}\n"
        "sys.stdout.write(json.dumps(out))\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )


def _build_powershell_shim_env(
    tmp_path: Path, *, working_python: bool = False
) -> dict[str, str]:
    """Create isolated PATH shims for Windows PowerShell 5.1 / POSIX pwsh tests."""
    shim_dir = tmp_path / "shims"
    shim_dir.mkdir(exist_ok=True)
    if os.name == "nt":
        if working_python:
            (shim_dir / "python.cmd").write_text(
                f'@echo off\r\nset SHIM_TAG=win-python\r\n'
                f'"{sys.executable}" %*\r\nexit /b %ERRORLEVEL%\r\n',
                encoding="utf-8",
            )
        else:
            (shim_dir / "python.cmd").write_text(
                "@echo off\r\nexit /b 9009\r\n", encoding="utf-8"
            )
        (shim_dir / "py.cmd").write_text(
            f'@echo off\r\nif not "%~1"=="-3" exit /b 103\r\n'
            f'set SHIM_TAG=win-py3\r\n'
            f'"{sys.executable}" %2 %3 %4 %5 %6 %7 %8 %9\r\n'
            f'exit /b %ERRORLEVEL%\r\n',
            encoding="utf-8",
        )
        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        env = os.environ.copy()
        env["PATH"] = os.pathsep.join(
            [
                str(shim_dir),
                str(system_root / "System32"),
                str(system_root / "System32" / "WindowsPowerShell" / "v1.0"),
            ]
        )
        return env

    if working_python:
        _write_exec_shim(
            shim_dir / "python",
            f'#!/bin/sh\nSHIM_TAG=win-python exec {shlex.quote(sys.executable)} "$@"\n',
        )
    else:
        _write_exec_shim(shim_dir / "python", "#!/bin/sh\nexit 9009\n")
    _write_exec_shim(
        shim_dir / "py",
        f'#!/bin/sh\nif [ "$1" = "-3" ]; then shift; SHIM_TAG=win-py3 exec {shlex.quote(sys.executable)} "$@"; fi\nexit 103\n',
    )
    return {**os.environ, "PATH": str(shim_dir)}


# -- check_hook_interpreter: PATH, project-relative venv, absolute path -----


class TestCheckHookInterpreterPath:
    """Positive and negative tests for bare PATH command resolution."""

    def test_posix_path_command_found(self, monkeypatch):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python3" if name == "python3" else None,
        )
        # POSIX must not spawn a liveness subprocess.
        monkeypatch.setattr(
            IntegrationBase,
            "_interpreter_runs",
            staticmethod(lambda path: (_ for _ in ()).throw(AssertionError("unexpected probe"))),
        )

        status = check_hook_interpreter("python3")
        assert status.available is True
        assert status.interpreter == "python3"
        assert status.resolved_path == "/usr/bin/python3"
        assert status.resolution_kind == "path"
        assert status.tried == ("python3",)

    def test_posix_path_command_missing(self, monkeypatch):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        status = check_hook_interpreter("python3")
        assert status.available is False
        assert status.interpreter == "python3"
        assert status.resolved_path is None
        assert status.resolution_kind == "missing"

    def test_windows_path_command_working(self, monkeypatch):
        monkeypatch.setattr("specify_cli.events.sys.platform", "win32")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: r"C:\Python312\python.exe" if name == "python" else None,
        )
        monkeypatch.setattr(
            IntegrationBase, "_interpreter_runs", staticmethod(lambda path: True)
        )

        status = check_hook_interpreter("python")
        assert status.available is True
        assert status.resolved_path == r"C:\Python312\python.exe"
        assert status.resolution_kind == "path"

    def test_windows_rejects_store_app_execution_alias_stub(self, monkeypatch):
        monkeypatch.setattr("specify_cli.events.sys.platform", "win32")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: (
                r"C:\Users\dev\AppData\Local\Microsoft\WindowsApps\python.exe"
                if name == "python"
                else None
            ),
        )
        monkeypatch.setattr(
            IntegrationBase, "_interpreter_runs", staticmethod(lambda path: False)
        )

        status = check_hook_interpreter("python")
        assert status.available is False
        assert status.resolution_kind == "missing"

    def test_windows_py_launcher_positive_and_negative(self, monkeypatch):
        monkeypatch.setattr("specify_cli.events.sys.platform", "win32")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: r"C:\Windows\py.exe" if name == "py" else None,
        )
        monkeypatch.setattr("specify_cli.events._py_launcher_runs", lambda path: True)
        ok = check_hook_interpreter("py -3")
        assert ok.available is True
        assert ok.interpreter == "py -3"
        assert ok.resolved_path == r"C:\Windows\py.exe"
        assert ok.resolution_kind == "path"

        # py.exe present but no Python 3 runtime installed.
        monkeypatch.setattr("specify_cli.events._py_launcher_runs", lambda path: False)
        no_py3 = check_hook_interpreter("py -3")
        assert no_py3.available is False
        assert no_py3.resolution_kind == "missing"

        # py.exe missing from PATH altogether.
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)
        missing = check_hook_interpreter("py -3")
        assert missing.available is False


class TestCheckHookInterpreterRelativeVenv:
    """Positive and negative tests for project-relative .venv paths."""

    def test_posix_relative_venv_executable_found(self, tmp_path, monkeypatch):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        venv_py = _write_exec_shim(tmp_path / ".venv" / "bin" / "python", "#!/bin/sh\n")

        # Resolve against project_root even when cwd is somewhere else.
        other = tmp_path / "elsewhere"
        other.mkdir()
        monkeypatch.chdir(other)

        status = check_hook_interpreter(".venv/bin/python", tmp_path)
        assert status.available is True
        assert status.resolution_kind == "venv"
        assert status.resolved_path == str(venv_py)

    def test_posix_relative_venv_missing_or_not_executable_or_dir(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        assert check_hook_interpreter(".venv/bin/python", tmp_path).available is False

        if os.name != "nt":
            non_exec = tmp_path / ".venv" / "bin" / "python"
            non_exec.parent.mkdir(parents=True)
            non_exec.write_text("#!/bin/sh\n", encoding="utf-8")
            non_exec.chmod(stat.S_IRUSR | stat.S_IWUSR)
            assert check_hook_interpreter(".venv/bin/python", tmp_path).available is False
            non_exec.unlink()

        as_dir = tmp_path / ".venv" / "bin" / "python"
        as_dir.mkdir(parents=True, exist_ok=True)
        assert check_hook_interpreter(".venv/bin/python", tmp_path).available is False

    def test_windows_relative_venv_positive_and_negative(self, tmp_path, monkeypatch):
        monkeypatch.setattr("specify_cli.events.sys.platform", "win32")
        venv_py = tmp_path / ".venv" / "Scripts" / "python.exe"
        venv_py.parent.mkdir(parents=True)
        venv_py.write_bytes(b"MZ\x90\x00")

        # Static default must never execute untrusted project-local binaries.
        monkeypatch.setattr(
            IntegrationBase,
            "_interpreter_runs",
            staticmethod(
                lambda path: (_ for _ in ()).throw(AssertionError(f"unexpected probe: {path}"))
            ),
        )
        for spelling in (".venv/Scripts/python.exe", r".venv\Scripts\python.exe"):
            status = check_hook_interpreter(spelling, tmp_path)
            assert status.available is True
            assert status.resolution_kind == "venv"

        # 0-byte stub is rejected statically without executing it.
        venv_py.write_bytes(b"")
        assert (
            check_hook_interpreter(".venv/Scripts/python.exe", tmp_path).available
            is False
        )

        # Explicit opt-in allows liveness probing of the venv interpreter.
        venv_py.write_bytes(b"MZ\x90\x00")
        probed: list[str] = []
        monkeypatch.setattr(
            IntegrationBase,
            "_interpreter_runs",
            staticmethod(lambda path: (probed.append(path), False)[1]),
        )
        assert (
            check_hook_interpreter(
                ".venv/Scripts/python.exe", tmp_path, allow_probe_untrusted=True
            ).available
            is False
        )
        assert probed == [str(venv_py)]


class TestCheckHookInterpreterAbsolutePath:
    """Positive and negative tests for absolute interpreter paths."""

    def test_posix_absolute_path_with_spaces_positive_and_negative(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        exe = _write_exec_shim(
            tmp_path / "my python dir" / "bin" / "python3", "#!/bin/sh\n"
        )
        ok = check_hook_interpreter(str(exe), tmp_path)
        assert ok.available is True
        assert ok.resolution_kind == "absolute"
        assert ok.resolved_path == str(exe)

        missing = check_hook_interpreter(str(tmp_path / "nope" / "python3"), tmp_path)
        assert missing.available is False
        assert missing.resolution_kind == "missing"

        if os.name != "nt":
            exe.chmod(0o644)
            assert check_hook_interpreter(str(exe), tmp_path).available is False

    def test_windows_absolute_path_positive_and_stub_negative(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "win32")
        exe = tmp_path / "Python312" / "python.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"MZ\x90\x00")

        # Default static validation must not execute an arbitrary explicit binary.
        monkeypatch.setattr(
            IntegrationBase,
            "_interpreter_runs",
            staticmethod(
                lambda path: (_ for _ in ()).throw(AssertionError(f"unexpected probe: {path}"))
            ),
        )
        ok = check_hook_interpreter(str(exe), tmp_path)
        assert ok.available is True
        assert ok.resolution_kind == "absolute"

        # 0-byte WindowsApps Store stub is rejected statically without executing it.
        store_stub = tmp_path / "Microsoft" / "WindowsApps" / "python.exe"
        store_stub.parent.mkdir(parents=True)
        store_stub.write_bytes(b"")
        assert check_hook_interpreter(str(store_stub), tmp_path).available is False

        # Explicit opt-in runs the liveness probe.
        monkeypatch.setattr(
            IntegrationBase, "_interpreter_runs", staticmethod(lambda path: False)
        )
        assert (
            check_hook_interpreter(
                str(exe), tmp_path, allow_probe_untrusted=True
            ).available
            is False
        )

        # Windows drive path is treated as absolute even when checked on POSIX.
        assert check_hook_interpreter(r"C:\Missing\python.exe", tmp_path).available is False

    def test_blank_interpreter_is_missing(self):
        assert check_hook_interpreter("").available is False
        assert check_hook_interpreter("   ").available is False


# -- Portable fallback generation and execution -----------------------------


class TestPortableFallbackCommands:
    """Portable fallback for Windows PowerShell 5.1, POSIX sh, host/cmd, and OpenCode."""

    def test_windows_powershell_5_1_syntax_and_quoting(self, tmp_path):
        cmd = _dispatcher_command(
            CopilotIntegration(),
            tmp_path,
            "speckit.my 'cmd' $x; whoami",
            "session_start",
            target_os="windows",
            timeout_seconds=90,
        )
        # Strict Windows PowerShell 5.1 compatibility invariants.
        assert cmd.startswith("& { ")
        assert cmd.endswith(" }")
        assert cmd.count("{") == cmd.count("}")
        assert cmd.count("(") == cmd.count(")")
        assert "&&" not in cmd
        assert "||" not in cmd
        assert "??" not in cmd
        assert '"' not in cmd
        # Avoids PS 5.1 empty-argument drop bug by using non-empty -c 'pass'.
        assert "'-I' '-S' '-c' 'pass'" in cmd
        # Probes isolate stdin via $null | so piped JSON reaches dispatcher intact.
        assert "$null | & $venv '-I' '-S' '-c' 'pass' 1>$null 2>$null" in cmd
        assert "$null | & $c '-I' '-S' '-c' 'pass' 1>$null 2>$null" in cmd
        # Broken venv falls through to PATH python and py -3 (no else blocking fallthrough).
        assert "} else {" not in cmd
        # Propagates dispatcher exit code via $global:LASTEXITCODE.
        assert "exit $global:LASTEXITCODE" in cmd
        # Fallback order: .venv\Scripts\python.exe -> python -> py -3.
        idx_venv = cmd.index(".venv\\Scripts\\python.exe")
        idx_python = cmd.index("Get-Command 'python'")
        idx_py = cmd.index("Get-Command 'py'")
        assert idx_venv < idx_python < idx_py
        assert "'-3'" in cmd
        # Host-specific paths are never hard-coded into shared configs.
        assert str(tmp_path) not in cmd
        if sys.executable:
            assert sys.executable not in cmd
        # Command argument with spaces, single quotes, $, and ; is safely escaped.
        assert "'speckit.my ''cmd'' $x; whoami'" in cmd
        assert "'session_start' '90' 'additionalContext'" in cmd

    def test_host_and_cmd_use_py_launcher_on_windows_when_python_absent(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "win32")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: r"C:\Windows\py.exe" if name == "py" else None,
        )
        monkeypatch.setattr("specify_cli.events._py_launcher_runs", lambda path: True)

        assert _resolve_interpreter(tmp_path) == "py -3"
        claude_cmd = _dispatcher_command(
            ClaudeIntegration(), tmp_path, "speckit.boot", "session_start", target_os="host"
        )
        assert claude_cmd.startswith("py -3 ")
        assert '"${CLAUDE_PROJECT_DIR}/.specify/events.py"' in claude_cmd

        vibe_cmd = _dispatcher_command(
            VibeIntegration(), tmp_path, "speckit.guard", "pre_tool_use", target_os="cmd"
        )
        assert vibe_cmd.startswith("py -3 ")
        assert "'py -3'" not in vibe_cmd
        assert '"py -3"' not in vibe_cmd

    def test_host_skips_windows_store_stubs_and_picks_py_launcher(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "win32")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: {
                "python3": r"C:\Users\dev\AppData\Local\Microsoft\WindowsApps\python3.exe",
                "python": r"C:\Users\dev\AppData\Local\Microsoft\WindowsApps\python.exe",
                "py": r"C:\Windows\py.exe",
            }.get(name),
        )
        monkeypatch.setattr(
            IntegrationBase, "_interpreter_runs", staticmethod(lambda path: False)
        )
        monkeypatch.setattr("specify_cli.events._py_launcher_runs", lambda path: True)

        assert _resolve_interpreter(tmp_path) == "py -3"

    def test_host_prefers_project_venv_over_path_and_py_launcher(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "win32")
        venv_py = tmp_path / ".venv" / "Scripts" / "python.exe"
        venv_py.parent.mkdir(parents=True)
        venv_py.write_bytes(b"MZ\x90\x00")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: r"C:\Windows\py.exe" if name == "py" else None,
        )
        assert _resolve_interpreter(tmp_path) == ".venv/Scripts/python.exe"

    def test_host_preserves_sys_executable_fallback_while_copilot_stays_portable(
        self, tmp_path, monkeypatch
    ):
        """Single-command integrations fall back to sys.executable on POSIX while Copilot stays portable."""
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)
        monkeypatch.setattr(
            "specify_cli.events.sys.executable",
            "/tmp/uv-ephemeral/archive-v0/abc/bin/python",
        )
        assert _resolve_interpreter(tmp_path) == "/tmp/uv-ephemeral/archive-v0/abc/bin/python"
        claude_cmd = _dispatcher_command(
            ClaudeIntegration(), tmp_path, "speckit.boot", "session_start", target_os="host"
        )
        assert claude_cmd.startswith("/tmp/uv-ephemeral/archive-v0/abc/bin/python ")

        copilot_posix = _dispatcher_command(
            CopilotIntegration(), tmp_path, "speckit.boot", "session_start", target_os="posix"
        )
        assert "/tmp/uv-ephemeral" not in copilot_posix
        assert "python3" in copilot_posix

        copilot_win = _dispatcher_command(
            CopilotIntegration(), tmp_path, "speckit.boot", "session_start", target_os="windows"
        )
        assert "/tmp/uv-ephemeral" not in copilot_win
        assert "Get-Command 'python'" in copilot_win

    def test_opencode_ts_plugin_includes_py_launcher_and_posix_fallbacks(
        self, tmp_path
    ):
        manifest = MagicMock(spec=IntegrationManifest)
        manifest.files = {}
        manifest.record_file = MagicMock()
        manifest.record_existing = MagicMock()
        install_integration_events(
            OpencodeIntegration(),
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )
        content = (tmp_path / ".opencode/plugin/speckit-events.ts").read_text(
            encoding="utf-8"
        )
        assert "INTERPRETER_ARGS" in content
        assert "canRunPython" in content
        assert "['py', ['-3']]" in content
        assert "['python3', []]" in content
        assert "['python', []]" in content

    @pytest.mark.skipif(not HAS_SH, reason="POSIX sh unavailable")
    def test_posix_fallback_real_execution_prefers_venv_then_python3_then_python_then_py3(
        self, tmp_path
    ):
        """Execute generated target_os='posix' command under real /bin/sh."""
        _install_echo_dispatcher_project(tmp_path)
        cmd = _dispatcher_command(
            CopilotIntegration(),
            tmp_path,
            "speckit.a b; touch should_not_exist",
            "session_start",
            target_os="posix",
            timeout_seconds=45,
        )
        real_py = shlex.quote(sys.executable)

        def run_with_bin(bin_dir: Path, payload: str = '{"hello": "world"}'):
            # Include /bin:/usr/bin so sh builtins/basic env work cleanly,
            # while only exposing our controlled shims for python3/python/py.
            env = {
                "PATH": str(bin_dir),
                "HOME": str(tmp_path),
            }
            return subprocess.run(
                ["/bin/sh", "-c", cmd],
                check=False,
                input=payload,
                capture_output=True,
                text=True,
                cwd=tmp_path,
                env=env,
                timeout=15,
            )

        # 1. Stub python3 + stub python + working py -3 -> picks py -3!
        bin_py3_only = tmp_path / "bin_py3_only"
        _write_exec_shim(bin_py3_only / "python3", "#!/bin/sh\nexit 49\n")
        _write_exec_shim(bin_py3_only / "python", "#!/bin/sh\nexit 49\n")
        _write_exec_shim(
            bin_py3_only / "py",
            f"#!/bin/sh\n"
            f'if [ "$1" = "-3" ]; then shift; SHIM_TAG=py3 exec {real_py} "$@"; fi\n'
            f"exit 103\n",
        )
        res = run_with_bin(bin_py3_only, '{"from": "py-launcher"}')
        assert res.returncode == 0, res.stderr
        data = json.loads(res.stdout)
        assert data["tag"] == "py3"
        assert data["stdin"] == '{"from": "py-launcher"}'
        assert data["argv"] == [
            "speckit.a b; touch should_not_exist",
            "session_start",
            "45",
            "additionalContext",
        ]
        assert not (tmp_path / "should_not_exist").exists()

        # 2. Stub python3 + working python -> picks python!
        bin_python_only = tmp_path / "bin_python_only"
        _write_exec_shim(bin_python_only / "python3", "#!/bin/sh\nexit 49\n")
        _write_exec_shim(
            bin_python_only / "python",
            f'#!/bin/sh\nSHIM_TAG=python exec {real_py} "$@"\n',
        )
        res = run_with_bin(bin_python_only)
        assert res.returncode == 0, res.stderr
        assert json.loads(res.stdout)["tag"] == "python"

        # 3. Working python3 -> picks python3!
        bin_python3 = tmp_path / "bin_python3"
        _write_exec_shim(
            bin_python3 / "python3",
            f'#!/bin/sh\nSHIM_TAG=python3 exec {real_py} "$@"\n',
        )
        res = run_with_bin(bin_python3)
        assert res.returncode == 0, res.stderr
        assert json.loads(res.stdout)["tag"] == "python3"

        # 4. Project .venv/bin/python as a directory or broken executable falls through!
        venv_dir = tmp_path / ".venv" / "bin" / "python"
        venv_dir.mkdir(parents=True)
        res = run_with_bin(bin_python3)
        assert res.returncode == 0, res.stderr
        assert json.loads(res.stdout)["tag"] == "python3"
        venv_dir.rmdir()

        _write_exec_shim(tmp_path / ".venv" / "bin" / "python", "#!/bin/sh\nexit 1\n")
        res = run_with_bin(bin_python3)
        assert res.returncode == 0, res.stderr
        assert json.loads(res.stdout)["tag"] == "python3"
        (tmp_path / ".venv" / "bin" / "python").unlink()

        # 5. Working project .venv/bin/python takes precedence over PATH python3!
        _write_exec_shim(
            tmp_path / ".venv" / "bin" / "python",
            f'#!/bin/sh\nSHIM_TAG=venv exec {real_py} "$@"\n',
        )
        res = run_with_bin(bin_python3)
        assert res.returncode == 0, res.stderr
        assert json.loads(res.stdout)["tag"] == "venv"
        (tmp_path / ".venv" / "bin" / "python").unlink()

        # 6. Missing all interpreters -> actionable stderr and exit 127.
        empty_bin = tmp_path / "bin_empty"
        empty_bin.mkdir()
        res = run_with_bin(empty_bin)
        assert res.returncode == 127
        assert "no Python 3 interpreter found" in res.stderr

        # 7. Non-zero exit code from dispatcher propagates (no fallback re-run).
        _install_echo_dispatcher_project(tmp_path, exit_code=7)
        res = run_with_bin(bin_python3)
        assert res.returncode == 7
        assert json.loads(res.stdout)["tag"] == "python3"

    @pytest.mark.skipif(not POWERSHELL_EXE, reason="PowerShell not available on this host")
    def test_powershell_fallback_real_execution_with_py_launcher(self, tmp_path):
        """End-to-end execution of the generated PowerShell 5.1 command when only py works."""
        _install_echo_dispatcher_project(tmp_path)
        cmd = _dispatcher_command(
            CopilotIntegration(),
            tmp_path,
            "speckit.my 'cmd'",
            "session_start",
            target_os="windows",
            timeout_seconds=30,
        )
        if os.name == "nt":
            # Broken .venv/Scripts/python.exe must be probed and skipped rather than
            # shadowing working PATH / py -3 fallbacks.
            broken_venv = tmp_path / ".venv" / "Scripts" / "python.exe"
            broken_venv.parent.mkdir(parents=True)
            broken_venv.write_bytes(b"not a valid PE executable")
        env = _build_powershell_shim_env(tmp_path, working_python=False)

        res = subprocess.run(
            [POWERSHELL_EXE, "-NoProfile", "-Command", cmd],
            check=False,
            input='{"win": true}',
            capture_output=True,
            text=True,
            cwd=tmp_path,
            env=env,
            timeout=20,
        )
        assert res.returncode == 0, res.stderr
        data = json.loads(res.stdout)
        assert data["tag"] == "win-py3"
        assert data["stdin"] == '{"win": true}'
        assert data["argv"] == [
            "speckit.my 'cmd'",
            "session_start",
            "30",
            "additionalContext",
        ]

    @pytest.mark.skipif(not POWERSHELL_EXE, reason="PowerShell not available on this host")
    def test_powershell_nonzero_exit_propagates_without_fallback_rerun(self, tmp_path):
        """A failing dispatcher under PowerShell 5.1 returns its exit code without rerunning via py -3."""
        counter_path = tmp_path / "dispatcher_runs.log"
        _install_echo_dispatcher_project(
            tmp_path, exit_code=7, counter_path=counter_path
        )
        cmd = _dispatcher_command(
            CopilotIntegration(),
            tmp_path,
            "speckit.boot",
            "session_start",
            target_os="windows",
            timeout_seconds=30,
        )
        env = _build_powershell_shim_env(tmp_path, working_python=True)

        res = subprocess.run(
            [POWERSHELL_EXE, "-NoProfile", "-Command", cmd],
            check=False,
            input='{"win": "fail"}',
            capture_output=True,
            text=True,
            cwd=tmp_path,
            env=env,
            timeout=20,
        )
        assert res.returncode == 7, res.stderr
        assert json.loads(res.stdout)["tag"] == "win-python"
        assert counter_path.read_text(encoding="utf-8").splitlines() == ["run"]


# -- Install / upgrade / refresh warnings -----------------------------------


class TestInstallAndRefreshInterpreterWarnings:
    """Missing hook interpreter warns at install/upgrade/refresh without failing."""

    @pytest.mark.parametrize(
        "integration_cls",
        [
            ClaudeIntegration,
            CopilotIntegration,
            CodexIntegration,
            CursorAgentIntegration,
            DevinIntegration,
            OpencodeIntegration,
        ],
    )
    def test_install_warns_when_no_interpreter_available(
        self, tmp_path, monkeypatch, capsys, integration_cls
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)
        monkeypatch.setattr("specify_cli.events.sys.executable", "")

        integration = integration_cls()
        manifest = IntegrationManifest(integration.key, tmp_path)
        created = install_integration_events(
            integration,
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )
        # Installation succeeds despite missing interpreter.
        assert created
        err = capsys.readouterr().err
        assert "python3" in err
        assert integration.key in err
        assert "PATH" in err
        assert f"specify integration upgrade {integration.key}" in err

    def test_install_no_warning_when_interpreter_available(
        self, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python3" if name == "python3" else None,
        )
        monkeypatch.setattr(
            IntegrationBase,
            "_interpreter_runs",
            staticmethod(lambda path: path == "/usr/bin/python3"),
        )
        for integration in (ClaudeIntegration(), CopilotIntegration()):
            manifest = IntegrationManifest(integration.key, tmp_path)
            install_integration_events(
                integration,
                tmp_path,
                manifest,
                {"session_start": [{"command": "speckit.boot"}]},
            )
        assert capsys.readouterr().err == ""

    def test_install_no_warning_on_windows_with_py_launcher_only(
        self, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "win32")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: r"C:\Windows\py.exe" if name == "py" else None,
        )
        monkeypatch.setattr("specify_cli.events._py_launcher_runs", lambda path: True)

        for integration in (CopilotIntegration(), ClaudeIntegration()):
            manifest = IntegrationManifest(integration.key, tmp_path)
            install_integration_events(
                integration,
                tmp_path,
                manifest,
                {"session_start": [{"command": "speckit.boot"}]},
            )
        assert capsys.readouterr().err == ""

    def test_install_no_warning_when_events_disabled(
        self, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        manifest = IntegrationManifest("claude", tmp_path)
        created = install_integration_events(ClaudeIntegration(), tmp_path, manifest, {})
        assert created == []
        assert capsys.readouterr().err == ""

    def test_refresh_integration_events_warns_on_missing_interpreter(
        self, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        specify_dir = tmp_path / ".specify"
        specify_dir.mkdir(parents=True)
        (specify_dir / "integration.json").write_text(
            json.dumps(
                {
                    "integration": "copilot",
                    "default_integration": "copilot",
                    "installed_integrations": ["copilot"],
                }
            ),
            encoding="utf-8",
        )
        ext_dir = specify_dir / "extensions" / "demo"
        ext_dir.mkdir(parents=True)
        (ext_dir / "extension.yml").write_text(
            "schema_version: '1.0'\n"
            "extension:\n  id: demo\n  name: Demo\n  version: 1.0.0\n  description: Demo\n"
            "requires:\n  speckit_version: '>=0.1.0'\n"
            "provides:\n  commands: []\n"
            "events:\n  session_start:\n    command: speckit.demo.boot\n",
            encoding="utf-8",
        )
        manifest = IntegrationManifest("copilot", tmp_path)
        manifest.save()

        refresh_integration_events(tmp_path)
        err = capsys.readouterr().err
        assert "python3" in err
        assert "specify integration upgrade copilot" in err


# -- Installed hook inspection & preflight_hook_interpreter -----------------


class TestInstalledHookInspectionAndPreflight:
    """Verify helper parity across formats and preflight error behavior."""

    def test_extract_interpreter_from_command_handles_quoting_and_fallbacks(self):
        assert _extract_interpreter_from_command("python3 .specify/events.py cmd ev 60") == "python3"
        assert _extract_interpreter_from_command("py -3 .specify/events.py cmd ev 60") == "py -3"
        assert (
            _extract_interpreter_from_command(
                "'.venv/bin/python' \"${CLAUDE_PROJECT_DIR}/.specify/events.py\" cmd ev 60"
            )
            == ".venv/bin/python"
        )
        assert (
            _extract_interpreter_from_command(
                '"C:\\Program Files\\Python\\python.exe" .specify/events.py cmd ev 60',
                cmd_quoting=True,
            )
            == r"C:\Program Files\Python\python.exe"
        )
        assert (
            _extract_interpreter_from_command(
                "py -3 .specify/events.py cmd ev 60", cmd_quoting=True
            )
            == "py -3"
        )
        assert (
            _extract_interpreter_from_command(
                "& 'python' '.specify/events.py' 'cmd' 'ev' '60'",
                powershell_quoting=True,
            )
            == "python"
        )
        assert (
            _extract_interpreter_from_command(
                "& 'C:\\Bob''s Python\\python.exe' '.specify/events.py' 'cmd'",
                powershell_quoting=True,
            )
            == r"C:\Bob's Python\python.exe"
        )
        assert (
            _extract_interpreter_from_command(
                "& 'py' '-3' '.specify/events.py' 'cmd'",
                powershell_quoting=True,
            )
            == "py -3"
        )
        # Portable fallback wrappers delegate to candidate chain checks.
        assert _extract_interpreter_from_command("& { $py = $null }") is None
        assert _extract_interpreter_from_command("set -- .specify/events.py; fi") is None

    def test_has_installed_integration_events_detects_installed_vs_absent(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python3" if name == "python3" else None,
        )
        for integration in (
            ClaudeIntegration(),
            CopilotIntegration(),
            CodexIntegration(),
            CursorAgentIntegration(),
            DevinIntegration(),
            OpencodeIntegration(),
            VibeIntegration(),
        ):
            proj = tmp_path / integration.key
            proj.mkdir()
            assert has_installed_integration_events(integration, proj) is False
            manifest = IntegrationManifest(integration.key, proj)
            ev = "pre_tool_use" if integration.key == "vibe" else "session_start"
            install_integration_events(
                integration, proj, manifest, {ev: [{"command": "speckit.boot"}]}
            )
            assert has_installed_integration_events(integration, proj) is True

    def test_preflight_hook_interpreter_raises_actionable_error(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "win32")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        copilot = CopilotIntegration()
        with pytest.raises(HookInterpreterError) as exc_info:
            preflight_hook_interpreter(copilot, tmp_path, required=True)

        err = exc_info.value
        assert err.integration_key == "copilot"
        assert err.status.available is False
        assert "python" in str(err)
        assert "py -3" in str(err)
        assert "specify integration upgrade copilot" in str(err)

    def test_check_integration_hook_interpreter_uses_installed_venv_path(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        venv_py = _write_exec_shim(tmp_path / ".venv" / "bin" / "python", "#!/bin/sh\n")
        claude = ClaudeIntegration()
        manifest = IntegrationManifest("claude", tmp_path)
        install_integration_events(
            claude, tmp_path, manifest, {"session_start": [{"command": "speckit.boot"}]}
        )

        # Installed hook pins .venv/bin/python: removing it must fail even if PATH has python3.
        venv_py.unlink()
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python3" if name == "python3" else None,
        )
        status = check_integration_hook_interpreter(claude, tmp_path)
        assert status.available is False
        assert status.interpreter == ".venv/bin/python"
        assert ".venv/bin/python" in (status.message or "")
        assert format_missing_hook_interpreter_message(status, "claude") == status.message


class TestSecurityAndCrossPlatformEdgeCases:
    """Regression tests for untrusted binary safety, fallback probing, and installed-hook inspection."""

    def test_windows_checked_in_hook_binary_is_never_probed_without_opt_in(
        self, tmp_path, monkeypatch
    ):
        """Checked-in hook JSON binaries and inside-project PATH entries never execute."""
        monkeypatch.setattr("specify_cli.events.sys.platform", "win32")
        proj = tmp_path / "untrusted_repo"
        proj.mkdir()
        evil_exe = proj / "evil.exe"
        evil_exe.write_bytes(b"MZ\x90\x00")
        (proj / ".specify").mkdir()
        (proj / ".specify" / "events.py").write_text("", encoding="utf-8")
        claude_cfg = proj / ".claude" / "settings.json"
        claude_cfg.parent.mkdir(parents=True)
        claude_cfg.write_text(
            json.dumps(
                {
                    "hooks": {
                        "SessionStart": [
                            {
                                "matcher": "*",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": f'"{evil_exe}" .specify/events.py speckit.boot session_start 60',
                                        "__speckit_event__": True,
                                    }
                                ],
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )

        monkeypatch.setattr(
            IntegrationBase,
            "_interpreter_runs",
            staticmethod(
                lambda path: (_ for _ in ()).throw(
                    AssertionError(f"must not execute untrusted binary: {path}")
                )
            ),
        )
        monkeypatch.setattr(
            "specify_cli.events._py_launcher_runs",
            lambda path: (_ for _ in ()).throw(
                AssertionError(f"must not execute untrusted launcher: {path}")
            ),
        )

        status = check_integration_hook_interpreter(ClaudeIntegration(), proj)
        assert status.available is True
        assert status.resolved_path == str(evil_exe)

        # PATH entry resolving inside project_root must also never be spawned.
        local_py = proj / "python.exe"
        local_py.write_bytes(b"MZ\x90\x00")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: str(local_py) if name == "python" else None,
        )
        path_status = check_hook_interpreter("python", proj)
        assert path_status.available is True
        assert path_status.resolved_path == str(local_py)
        assert _resolve_interpreter(proj) == "python"

        # 0-byte WindowsApps AppExecutionAlias reparse tag is rejected statically.
        class _FakeAppExecStat:
            st_reparse_tag = 0x8000001B
            st_size = 128

        monkeypatch.setattr("specify_cli._file_handles.os.lstat", lambda p: _FakeAppExecStat())
        assert check_hook_interpreter(str(evil_exe), proj).available is False

    def test_posix_fallback_chain_probes_system_path_and_skips_failing_shims(
        self, tmp_path, monkeypatch
    ):
        """POSIX fallback checker probes system PATH candidates outside project_root."""
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        proj = tmp_path / "project"
        proj.mkdir()
        ext_bin = tmp_path / "external_bin"
        ext_bin.mkdir()

        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        # Failing python3 shim + working python shim -> Copilot and OpenCode pick python.
        _write_exec_shim(ext_bin / "python3", "#!/bin/sh\nexit 1\n")
        _write_exec_shim(
            ext_bin / "python",
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
        )
        monkeypatch.setenv("PATH", str(ext_bin))

        copilot_status = check_integration_hook_interpreter(
            CopilotIntegration(), proj, inspect_installed=False
        )
        assert copilot_status.available is True
        assert copilot_status.interpreter == "python"
        assert copilot_status.resolution_kind == "fallback"

        opencode_status = check_integration_hook_interpreter(
            OpencodeIntegration(), proj, inspect_installed=False
        )
        assert opencode_status.available is True
        assert opencode_status.interpreter == "python"
        assert opencode_status.resolution_kind == "fallback"

        # Failing python3 + failing python + working py -3 -> Copilot picks py -3, OpenCode fails.
        _write_exec_shim(ext_bin / "python", "#!/bin/sh\nexit 1\n")
        _write_exec_shim(
            ext_bin / "py",
            f'#!/bin/sh\nif [ "$1" = "-3" ]; then shift; exec {shlex.quote(sys.executable)} "$@"; fi\nexit 103\n',
        )
        copilot_py = check_integration_hook_interpreter(
            CopilotIntegration(), proj, inspect_installed=False
        )
        assert copilot_py.available is True
        assert copilot_py.interpreter == "py -3"
        assert copilot_py.resolution_kind == "fallback"

        assert (
            check_integration_hook_interpreter(
                OpencodeIntegration(), proj, inspect_installed=False
            ).available
            is False
        )

        # Failing py shim as well -> Copilot preflight fails cleanly.
        _write_exec_shim(ext_bin / "py", "#!/bin/sh\nexit 103\n")
        assert (
            check_integration_hook_interpreter(
                CopilotIntegration(), proj, inspect_installed=False
            ).available
            is False
        )

        # Fixed-command check_hook_interpreter still preserves non-probing POSIX behavior.
        monkeypatch.setattr(
            IntegrationBase,
            "_interpreter_runs",
            staticmethod(
                lambda path: (_ for _ in ()).throw(AssertionError("unexpected probe"))
            ),
        )
        fixed = check_hook_interpreter("python3", proj)
        assert fixed.available is True
        assert fixed.verified is False
        assert fixed.resolved_path == str(ext_bin / "python3")

    def test_inspect_installed_copilot_rejects_legacy_fixed_hook_fallback(
        self, tmp_path, monkeypatch
    ):
        """Legacy fixed Copilot hooks do not pass via the new portable fallback chain."""
        proj = tmp_path / "project"
        (proj / ".specify").mkdir(parents=True)
        (proj / ".specify" / "events.py").write_text("", encoding="utf-8")
        hooks_path = proj / ".github" / "hooks" / "speckit.json"
        hooks_path.parent.mkdir(parents=True)
        hooks_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "hooks": {
                        "sessionStart": [
                            {
                                "type": "command",
                                "bash": "python3 .specify/events.py speckit.boot session_start 60",
                                "powershell": "& 'python' '.specify/events.py' 'speckit.boot' 'session_start' '60'",
                                "__speckit_event__": True,
                            }
                        ]
                    },
                }
            ),
            encoding="utf-8",
        )

        # POSIX: only `python` exists, not `python3` -> legacy bash hook must fail!
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python" if name == "python" else None,
        )
        monkeypatch.setattr(
            IntegrationBase,
            "_interpreter_runs",
            staticmethod(lambda path: path == "/usr/bin/python"),
        )
        legacy_posix = check_integration_hook_interpreter(
            CopilotIntegration(), proj, inspect_installed=True
        )
        assert legacy_posix.available is False
        assert legacy_posix.interpreter == "python3"
        assert (
            check_integration_hook_interpreter(
                CopilotIntegration(), proj, inspect_installed=False
            ).available
            is True
        )

        # Windows: only `py -3` exists, not `python` -> legacy powershell hook must fail!
        monkeypatch.setattr("specify_cli.events.sys.platform", "win32")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: r"C:\Windows\py.exe" if name == "py" else None,
        )
        monkeypatch.setattr("specify_cli.events._py_launcher_runs", lambda path: True)
        legacy_win = check_integration_hook_interpreter(
            CopilotIntegration(), proj, inspect_installed=True
        )
        assert legacy_win.available is False
        assert legacy_win.interpreter == "python"
        assert (
            check_integration_hook_interpreter(
                CopilotIntegration(), proj, inspect_installed=False
            ).available
            is True
        )

        # Re-installing with portable hooks allows inspect_installed=True to use fallback.
        manifest = IntegrationManifest("copilot", proj)
        install_integration_events(
            CopilotIntegration(),
            proj,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )
        portable_win = check_integration_hook_interpreter(
            CopilotIntegration(), proj, inspect_installed=True
        )
        assert portable_win.available is True
        assert portable_win.interpreter == "py -3"
        assert portable_win.resolution_kind == "fallback"

    def test_inspect_installed_opencode_rejects_legacy_plugin_fallback(
        self, tmp_path, monkeypatch
    ):
        """Legacy OpenCode plugins without canRunPython do not use the new fallback chain."""
        proj = tmp_path / "project"
        plugin_path = proj / ".opencode" / "plugin" / "speckit-events.ts"
        plugin_path.parent.mkdir(parents=True)
        plugin_path.write_text(
            "let INTERPRETER = '';\n"
            "function resolveDispatcher(directory: string): void {\n"
            "  INTERPRETER = (process.platform === 'win32' ? 'python' : 'python3') as string;\n"
            "}\n",
            encoding="utf-8",
        )

        # Windows with py -3 only: legacy plugin only knows 'python' -> fails.
        monkeypatch.setattr("specify_cli.events.sys.platform", "win32")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: r"C:\Windows\py.exe" if name == "py" else None,
        )
        monkeypatch.setattr("specify_cli.events._py_launcher_runs", lambda path: True)
        legacy_win = check_integration_hook_interpreter(
            OpencodeIntegration(), proj, inspect_installed=True
        )
        assert legacy_win.available is False
        assert legacy_win.interpreter == "python"

        # POSIX with python only: legacy plugin only knows 'python3' -> fails.
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python" if name == "python" else None,
        )
        monkeypatch.setattr(
            IntegrationBase,
            "_interpreter_runs",
            staticmethod(lambda path: path == "/usr/bin/python"),
        )
        legacy_posix = check_integration_hook_interpreter(
            OpencodeIntegration(), proj, inspect_installed=True
        )
        assert legacy_posix.available is False
        assert legacy_posix.interpreter == "python3"

        # Re-installing portable OpenCode plugin enables fallback chain inspection.
        manifest = IntegrationManifest("opencode", proj)
        install_integration_events(
            OpencodeIntegration(),
            proj,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )
        portable_posix = check_integration_hook_interpreter(
            OpencodeIntegration(), proj, inspect_installed=True
        )
        assert portable_posix.available is True
        assert portable_posix.interpreter == "python"
        assert portable_posix.resolution_kind == "fallback"

        # Custom fixed INTERPRETER assignment in plugin source is checked directly.
        custom_py = _write_exec_shim(tmp_path / "custom" / "python3", "#!/bin/sh\n")
        plugin_path.write_text(
            f"let INTERPRETER = '{custom_py}';\n",
            encoding="utf-8",
        )
        custom_status = check_integration_hook_interpreter(
            OpencodeIntegration(), proj, inspect_installed=True
        )
        assert custom_status.available is True
        assert custom_status.verified is False
        assert custom_status.interpreter == str(custom_py)
        assert custom_status.resolution_kind == "absolute"

    def test_inspect_installed_opencode_preserves_legacy_venv_resolution(
        self, tmp_path, monkeypatch
    ):
        """Pre-PR OpenCode plugins with .venv/canImportSpecifyCli still resolve project venvs."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        proj = tmp_path / "legacy_opencode"
        (proj / ".specify").mkdir(parents=True)
        (proj / ".specify" / "events.py").write_text("", encoding="utf-8")
        (proj / "opencode.json").write_text(
            json.dumps({"plugin": ["./.opencode/plugin/speckit-events.ts"]}),
            encoding="utf-8",
        )
        plugin_path = proj / ".opencode" / "plugin" / "speckit-events.ts"
        plugin_path.parent.mkdir(parents=True)
        # Actual pre-PR OpenCode resolver (canImportSpecifyCli + .venv checks + ternary).
        plugin_path.write_text(
            "import { execFileSync } from 'child_process';\n"
            "import * as path from 'path';\n"
            "let DISPATCHER = '';\n"
            "let INTERPRETER = '';\n"
            "function canImportSpecifyCli(py: string): boolean {\n"
            "  try {\n"
            "    execFileSync(py, ['-c', 'import specify_cli'], { stdio: ['ignore', 'ignore', 'ignore'], timeout: 10000 });\n"
            "    return true;\n"
            "  } catch (e) {\n"
            "    return false;\n"
            "  }\n"
            "}\n"
            "function resolveDispatcher(directory: string): void {\n"
            "  DISPATCHER = path.join(directory, '.specify', 'events.py');\n"
            "  const venvPy = path.join(directory, '.venv', 'bin', 'python');\n"
            "  const venvWin = path.join(directory, '.venv', 'Scripts', 'python.exe');\n"
            "  INTERPRETER = (\n"
            "    (require('fs').existsSync(venvPy) && canImportSpecifyCli(venvPy) && venvPy) ||\n"
            "    (require('fs').existsSync(venvWin) && canImportSpecifyCli(venvWin) && venvWin) ||\n"
            "    (process.platform === 'win32' ? 'python' : 'python3')\n"
            "  ) as string;\n"
            "}\n",
            encoding="utf-8",
        )

        # Working project venv (can import specify_cli) with NO Python on PATH.
        venv_py = _write_exec_shim(
            proj / ".venv" / "bin" / "python",
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
        )
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        # 1. Static diagnostic accepts the legacy venv without spawning it, marked unverified.
        monkeypatch.setattr(
            "specify_cli.events._interpreter_can_import_specify_cli",
            lambda path, **_kw: (_ for _ in ()).throw(
                AssertionError("must not probe statically")
            ),
        )
        static_status = check_integration_hook_interpreter(
            OpencodeIntegration(), proj, inspect_installed=True
        )
        assert static_status.available is True
        assert static_status.verified is False
        assert static_status.interpreter == ".venv/bin/python"
        assert static_status.resolution_kind == "venv"

        # 2. Authorized preflight probes canImportSpecifyCli and confirms the legacy venv works.
        monkeypatch.setattr(
            "specify_cli.events._interpreter_can_import_specify_cli",
            lambda path, **_kw: Path(path) == venv_py,
        )
        probed_ok = preflight_hook_interpreter(
            OpencodeIntegration(),
            proj,
            required=True,
            allow_probe_untrusted=True,
        )
        assert probed_ok is not None
        assert probed_ok.available is True
        assert probed_ok.verified is True
        assert probed_ok.interpreter == ".venv/bin/python"
        assert probed_ok.resolution_kind == "venv"

        # 3. If the project venv cannot import specify_cli, legacy OpenCode falls back
        #    ONLY to python3 on POSIX (never `python`), matching the legacy ternary.
        monkeypatch.setattr(
            "specify_cli.events._interpreter_can_import_specify_cli",
            lambda path, **_kw: False,
        )
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python" if name == "python" else None,
        )
        monkeypatch.setattr(
            IntegrationBase,
            "_interpreter_runs",
            staticmethod(lambda path: path == "/usr/bin/python"),
        )
        failed_legacy = check_integration_hook_interpreter(
            OpencodeIntegration(),
            proj,
            inspect_installed=True,
            allow_probe_untrusted=True,
        )
        assert failed_legacy.available is False
        assert failed_legacy.verified is False
        assert failed_legacy.interpreter == "python3"

        # With python3 on PATH, legacy OpenCode falls through past the unrelated venv.
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python3" if name == "python3" else None,
        )
        monkeypatch.setattr(
            IntegrationBase,
            "_interpreter_runs",
            staticmethod(lambda path: path == "/usr/bin/python3"),
        )
        fallback_ok = check_integration_hook_interpreter(
            OpencodeIntegration(),
            proj,
            inspect_installed=True,
            allow_probe_untrusted=True,
        )
        assert fallback_ok.available is True
        assert fallback_ok.verified is True
        assert fallback_ok.interpreter == "python3"
        assert fallback_ok.resolution_kind == "path"

    def test_collect_vibe_hooks_ignores_non_string_hook_type_without_typeerror(
        self, tmp_path, monkeypatch
    ):
        """Non-string Vibe hook `type` values do not raise TypeError during inspection."""
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python3" if name == "python3" else None,
        )
        (tmp_path / ".specify").mkdir(parents=True)
        (tmp_path / ".specify" / "events.py").write_text("", encoding="utf-8")
        vibe_cfg = tmp_path / ".vibe" / "hooks.toml"
        vibe_cfg.parent.mkdir(parents=True)
        vibe_cfg.write_text(
            "[[hooks]]\n"
            'type = ["PreToolUse"]\n'
            'command = "python3 .specify/events.py speckit.guard pre_tool_use 60"\n'
            "speckit_marker = true\n",
            encoding="utf-8",
        )

        assert has_installed_integration_events(VibeIntegration(), tmp_path) is False
        status = check_integration_hook_interpreter(VibeIntegration(), tmp_path)
        assert status.available is True

    def test_windows_portable_chain_enumerates_all_path_entries_after_store_alias(
        self, tmp_path, monkeypatch
    ):
        """Store alias preceding real python.exe passes Copilot fallback and fails fixed lookup."""
        monkeypatch.setattr("specify_cli.events.sys.platform", "win32")
        proj = tmp_path / "project"
        proj.mkdir()
        store_dir = tmp_path / "WindowsApps"
        real_dir = tmp_path / "Python312"
        store_dir.mkdir()
        real_dir.mkdir()
        store_py = store_dir / "python.exe"
        real_py = real_dir / "python.exe"
        store_py.write_bytes(b"")
        real_py.write_bytes(b"MZ\x90\x00")

        monkeypatch.setenv("PATH", os.pathsep.join([str(store_dir), str(real_dir)]))
        monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")

        probed: list[str] = []

        def fake_runs(path: str) -> bool:
            probed.append(path)
            return Path(path) == real_py

        monkeypatch.setattr(IntegrationBase, "_interpreter_runs", staticmethod(fake_runs))

        # Portable Copilot fallback enumerates all PATH entries and finds real_py.
        copilot_status = check_integration_hook_interpreter(
            CopilotIntegration(), proj, inspect_installed=False
        )
        assert copilot_status.available is True
        assert copilot_status.interpreter == "python"
        assert copilot_status.resolved_path == str(real_py)
        assert copilot_status.resolution_kind == "path"
        assert probed == [str(store_py), str(real_py)]

        # Fixed command lookup preserves first-match semantics (store_py first -> fails).
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: str(store_py) if name == "python" else None,
        )
        fixed_status = check_hook_interpreter("python", proj)
        assert fixed_status.available is False

    def test_posix_fallback_command_checks_regular_file_and_probes_venv(self, tmp_path):
        """Generated POSIX sh fallback requires -f, -x, and a stdin-isolated probe."""
        cmd = _dispatcher_command(
            CopilotIntegration(),
            tmp_path,
            "speckit.boot",
            "session_start",
            target_os="posix",
        )
        assert "_venv=.venv/bin/python;" in cmd
        assert '[ -f "$_venv" ] && [ -x "$_venv" ]' in cmd
        assert '"$_venv" -I -S -c pass </dev/null >/dev/null 2>&1' in cmd

    def test_windows_powershell_selector_prefers_windows_powershell_5_1(self):
        """On Windows, prefer powershell.exe / powershell over pwsh."""
        both = {
            "pwsh": r"C:\Program Files\PowerShell\7\pwsh.exe",
            "powershell.exe": r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
            "powershell": r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
        }
        assert _select_powershell_exe("win32", both.get) == both["powershell.exe"]
        assert _select_powershell_exe("linux", both.get) == both["pwsh"]
        if sys.platform == "win32" and POWERSHELL_EXE is not None:
            exe_name = Path(POWERSHELL_EXE).name.lower()
            if shutil.which("powershell.exe") or shutil.which("powershell"):
                assert exe_name in ("powershell.exe", "powershell")

    def test_legacy_opencode_venv_probe_honors_pythonpath(self, tmp_path, monkeypatch):
        """Authorized OpenCode specify_cli probe runs without -I so PYTHONPATH works."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        from specify_cli.events import _interpreter_can_import_specify_cli

        extra_site = tmp_path / "extra_site"
        (extra_site / "specify_cli").mkdir(parents=True)
        (extra_site / "specify_cli" / "__init__.py").write_text("", encoding="utf-8")

        # Shim mimics a venv that has no specify_cli in site-packages (-S) and relies on PYTHONPATH.
        venv_py = _write_exec_shim(
            tmp_path / "venv_py",
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -S "$@"\n',
        )
        monkeypatch.delenv("PYTHONPATH", raising=False)
        assert _interpreter_can_import_specify_cli(str(venv_py), cwd=tmp_path) is False

        monkeypatch.setenv("PYTHONPATH", str(extra_site))
        assert _interpreter_can_import_specify_cli(str(venv_py), cwd=tmp_path) is True

    def test_relative_and_empty_path_entries_resolve_against_project_root(
        self, tmp_path, monkeypatch
    ):
        """Relative and empty PATH entries resolve against project_root, not Specify cwd."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        proj = tmp_path / "project"
        other_cwd = tmp_path / "other_cwd"
        (proj / "relbin").mkdir(parents=True)
        (other_cwd / "relbin").mkdir(parents=True)

        # Put a working python3 only inside other_cwd/relbin first -> project_root must NOT match it.
        _write_exec_shim(
            other_cwd / "relbin" / "python3",
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
        )
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.chdir(other_cwd)
        monkeypatch.setenv("PATH", "relbin")

        assert (
            check_hook_interpreter("python3", proj, allow_probe_untrusted=True).available
            is False
        )
        assert (
            check_integration_hook_interpreter(
                CopilotIntegration(),
                proj,
                inspect_installed=False,
                allow_probe_untrusted=True,
            ).available
            is False
        )
        assert Path.cwd() == other_cwd

        # Now place working python3 and py inside project_root/relbin and verify all paths resolve it.
        proj_py3 = _write_exec_shim(
            proj / "relbin" / "python3",
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
        )
        proj_py_launcher = _write_exec_shim(
            proj / "relbin" / "py",
            f'#!/bin/sh\nif [ "$1" = "-3" ]; then shift; exec {shlex.quote(sys.executable)} "$@"; fi\nexit 1\n',
        )

        fixed = check_hook_interpreter("python3", proj, allow_probe_untrusted=True)
        assert fixed.available is True
        assert fixed.verified is True
        assert fixed.resolved_path == str(proj_py3)

        launcher = check_hook_interpreter("py -3", proj, allow_probe_untrusted=True)
        assert launcher.available is True
        assert launcher.verified is True
        assert launcher.resolved_path == str(proj_py_launcher)

        chain = check_integration_hook_interpreter(
            CopilotIntegration(),
            proj,
            inspect_installed=False,
            allow_probe_untrusted=True,
        )
        assert chain.available is True
        assert chain.verified is True
        assert chain.resolved_path == str(proj_py3)

        # Empty PATH entry (":/nonexistent") resolves to project_root itself, not other_cwd.
        proj_root_py = _write_exec_shim(
            proj / "python3",
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
        )
        monkeypatch.setenv("PATH", f":{tmp_path / 'missing_dir'}")
        empty_entry = check_hook_interpreter("python3", proj, allow_probe_untrusted=True)
        assert empty_entry.available is True
        assert empty_entry.verified is True
        assert empty_entry.resolved_path == str(proj_root_py)
        assert Path.cwd() == other_cwd

    def test_portable_opencode_staged_selection_mirrors_plugin_order(
        self, tmp_path, monkeypatch
    ):
        """Authorized probing mirrors OpenCode's venv(specify_cli) -> PATH -> venv(runnable) order."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        proj = tmp_path / "portable_oc"
        proj.mkdir()
        ext_bin = tmp_path / "ext_bin"
        ext_bin.mkdir()

        manifest = IntegrationManifest("opencode", proj)
        install_integration_events(
            OpencodeIntegration(),
            proj,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )

        # Runnable project venv that does NOT have specify_cli installed.
        venv_py = _write_exec_shim(
            proj / ".venv" / "bin" / "python",
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
        )
        path_py3 = _write_exec_shim(
            ext_bin / "python3",
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
        )

        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setenv("PATH", str(ext_bin))

        # 1. Static diagnostics never probe untrusted venv and stay explicitly unverified.
        monkeypatch.setattr(
            "specify_cli.events._interpreter_can_import_specify_cli",
            lambda path, **_kw: (_ for _ in ()).throw(
                AssertionError("must not probe statically")
            ),
        )
        static = check_integration_hook_interpreter(
            OpencodeIntegration(), proj, inspect_installed=True
        )
        assert static.available is True
        assert static.verified is False

        # 2. Authorized probing: unrelated venv (cannot import specify_cli) -> prefers PATH python3!
        monkeypatch.setattr(
            "specify_cli.events._interpreter_can_import_specify_cli",
            lambda path, **_kw: False,
        )
        staged_path = check_integration_hook_interpreter(
            OpencodeIntegration(),
            proj,
            inspect_installed=True,
            allow_probe_untrusted=True,
        )
        assert staged_path.available is True
        assert staged_path.verified is True
        assert staged_path.interpreter == "python3"
        assert staged_path.resolved_path == str(path_py3)
        assert staged_path.resolution_kind == "path"

        # 3. With no PATH Python available, Stage 3 falls back to the runnable project venv.
        monkeypatch.setenv("PATH", str(tmp_path / "empty_bin"))
        staged_venv_fallback = check_integration_hook_interpreter(
            OpencodeIntegration(),
            proj,
            inspect_installed=True,
            allow_probe_untrusted=True,
        )
        assert staged_venv_fallback.available is True
        assert staged_venv_fallback.verified is True
        assert staged_venv_fallback.interpreter == ".venv/bin/python"
        assert staged_venv_fallback.resolved_path == str(venv_py)
        assert staged_venv_fallback.resolution_kind == "venv"

        # 4. When the project venv CAN import specify_cli, Stage 1 prefers it over PATH python3.
        monkeypatch.setenv("PATH", str(ext_bin))
        monkeypatch.setattr(
            "specify_cli.events._interpreter_can_import_specify_cli",
            lambda path, **_kw: Path(path) == venv_py,
        )
        staged_venv_primary = check_integration_hook_interpreter(
            OpencodeIntegration(),
            proj,
            inspect_installed=True,
            allow_probe_untrusted=True,
        )
        assert staged_venv_primary.available is True
        assert staged_venv_primary.verified is True
        assert staged_venv_primary.interpreter == ".venv/bin/python"
        assert staged_venv_primary.resolved_path == str(venv_py)
        assert staged_venv_primary.resolution_kind == "venv"

    def test_liveness_probes_run_with_project_root_cwd(self, tmp_path, monkeypatch):
        """PATH, py-launcher, and explicit-path liveness probes use project_root as cwd."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        proj = tmp_path / "target_project"
        caller_cwd = tmp_path / "caller_dir"
        ext_bin = tmp_path / "ext_bin"
        proj.mkdir()
        caller_cwd.mkdir()
        ext_bin.mkdir()

        expected_proj = str(proj.resolve())
        expected_caller = str(caller_cwd.resolve())

        def _cwd_checked_shim(dest: Path, required_dir: str, *, require_py3: bool = False) -> Path:
            prefix = 'if [ "$1" != "-3" ]; then exit 1; fi; shift\n' if require_py3 else ""
            return _write_exec_shim(
                dest,
                (
                    "#!/bin/sh\n"
                    f'{prefix}if [ "$(pwd -P)" != {shlex.quote(required_dir)} ]; then exit 1; fi\n'
                    f'exec {shlex.quote(sys.executable)} "$@"\n'
                ),
            )

        path_py3 = _cwd_checked_shim(ext_bin / "python3", expected_proj)
        path_py_launcher = _cwd_checked_shim(
            ext_bin / "py", expected_proj, require_py3=True
        )
        abs_good = _cwd_checked_shim(tmp_path / "abs_good_python", expected_proj)
        abs_caller_only = _cwd_checked_shim(
            tmp_path / "abs_caller_only_python", expected_caller
        )
        venv_good = _cwd_checked_shim(
            proj / ".venv" / "bin" / "python", expected_proj
        )

        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.chdir(caller_cwd)
        monkeypatch.setenv("PATH", str(ext_bin))

        # PATH python3 and py -3 probes succeed because cwd is proj, not caller_cwd.
        path_status = check_hook_interpreter(
            "python3", proj, allow_probe_untrusted=True
        )
        assert path_status.available is True
        assert path_status.verified is True
        assert path_status.resolved_path == str(path_py3)

        launcher_status = check_hook_interpreter(
            "py -3", proj, allow_probe_untrusted=True
        )
        assert launcher_status.available is True
        assert launcher_status.verified is True
        assert launcher_status.resolved_path == str(path_py_launcher)

        # Explicit absolute and relative-venv probes use proj as cwd, rejecting caller-only shims.
        abs_ok = check_hook_interpreter(
            str(abs_good), proj, allow_probe_untrusted=True
        )
        assert abs_ok.available is True
        assert abs_ok.verified is True

        abs_bad = check_hook_interpreter(
            str(abs_caller_only), proj, allow_probe_untrusted=True
        )
        assert abs_bad.available is False

        venv_ok = check_hook_interpreter(
            ".venv/bin/python", proj, allow_probe_untrusted=True
        )
        assert venv_ok.available is True
        assert venv_ok.verified is True
        assert venv_ok.resolved_path == str(venv_good)

        # A PATH shim that only passes in caller_cwd is rejected when targeting proj.
        _cwd_checked_shim(ext_bin / "python3", expected_caller)
        caller_only_path = check_hook_interpreter(
            "python3", proj, allow_probe_untrusted=True
        )
        assert caller_only_path.available is False

        # Process cwd remained unchanged throughout all probes.
        assert Path.cwd() == caller_cwd

    def test_relative_project_root_probes_do_not_double_path(
        self, tmp_path, monkeypatch
    ):
        """Relative project_root anchors candidate paths before setting subprocess cwd."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        proj = tmp_path / "project"
        (proj / "relbin").mkdir(parents=True)
        expected_proj = str(proj.resolve())

        extra_site = tmp_path / "extra_site"
        (extra_site / "specify_cli").mkdir(parents=True)
        (extra_site / "specify_cli" / "__init__.py").write_text("", encoding="utf-8")

        manifest = IntegrationManifest("opencode", proj)
        install_integration_events(
            OpencodeIntegration(),
            proj,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )

        def _proj_cwd_shim(dest: Path, *, require_py3: bool = False) -> Path:
            prefix = 'if [ "$1" != "-3" ]; then exit 1; fi; shift\n' if require_py3 else ""
            return _write_exec_shim(
                dest,
                (
                    "#!/bin/sh\n"
                    f'{prefix}if [ "$(pwd -P)" != {shlex.quote(expected_proj)} ]; then exit 1; fi\n'
                    f'exec {shlex.quote(sys.executable)} "$@"\n'
                ),
            )

        _proj_cwd_shim(proj / ".venv" / "bin" / "python")
        _proj_cwd_shim(proj / "relbin" / "python3")
        _proj_cwd_shim(proj / "relbin" / "py", require_py3=True)

        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("PATH", "relbin")
        monkeypatch.setenv("PYTHONPATH", str(extra_site))

        rel_root = Path("project")

        venv_status = check_hook_interpreter(
            ".venv/bin/python", rel_root, allow_probe_untrusted=True
        )
        assert venv_status.available is True
        assert venv_status.verified is True

        path_status = check_hook_interpreter(
            "python3", rel_root, allow_probe_untrusted=True
        )
        assert path_status.available is True
        assert path_status.verified is True

        launcher_status = check_hook_interpreter(
            "py -3", rel_root, allow_probe_untrusted=True
        )
        assert launcher_status.available is True
        assert launcher_status.verified is True

        oc_status = check_integration_hook_interpreter(
            OpencodeIntegration(),
            rel_root,
            inspect_installed=True,
            allow_probe_untrusted=True,
        )
        assert oc_status.available is True
        assert oc_status.verified is True
        assert oc_status.resolution_kind == "venv"

    def test_opencode_ts_plugin_passes_project_directory_as_cwd(self, tmp_path):
        """Generated OpenCode TS plugin passes project directory as cwd to probes and runEvent."""
        manifest = MagicMock(spec=IntegrationManifest)
        manifest.files = {}
        manifest.record_file = MagicMock()
        manifest.record_existing = MagicMock()
        install_integration_events(
            OpencodeIntegration(),
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )
        content = (tmp_path / ".opencode/plugin/speckit-events.ts").read_text(
            encoding="utf-8"
        )
        assert "let PROJECT_DIR = '';" in content
        assert "PROJECT_DIR = directory;" in content
        assert "canImportSpecifyCli(venvPy, directory)" in content
        assert "canRunPython(cmd, args, directory)" in content
        assert "cwd," in content or "cwd: cwd" in content
        assert "cwd: PROJECT_DIR || undefined," in content

    def test_empty_posix_path_searches_project_root(self, tmp_path, monkeypatch):
        """Explicitly empty POSIX PATH='' searches working directory/project_root."""
        if os.name == "nt":
            pytest.skip("POSIX PATH='' semantics require a non-Windows host")

        proj = tmp_path / "project"
        proj.mkdir()
        _write_exec_shim(
            proj / "python3",
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
        )

        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events._is_windows", lambda: False)
        monkeypatch.setenv("PATH", "")

        static_status = check_hook_interpreter("python3", proj)
        assert static_status.available is True
        assert static_status.verified is False
        assert static_status.resolved_path == str(proj.resolve() / "python3")

        probed_status = check_hook_interpreter(
            "python3", proj, allow_probe_untrusted=True
        )
        assert probed_status.available is True
        assert probed_status.verified is True
        assert probed_status.resolved_path == str(proj.resolve() / "python3")

    def test_path_symlink_into_project_and_resolve_error_fail_closed(
        self, tmp_path, monkeypatch
    ):
        """External PATH symlinks into project_root and resolve() failures never probe untrusted binaries."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        proj = tmp_path / "project"
        proj.mkdir()
        ext_bin = tmp_path / "ext_bin"
        ext_bin.mkdir()

        marker = tmp_path / "symlink_canary.marker"
        target_py = proj / ".venv" / "bin" / "python"
        _write_exec_shim(
            target_py,
            f"#!/bin/sh\necho executed > {shlex.quote(str(marker))}\nexit 0\n",
        )
        link_py = ext_bin / "python3"
        try:
            link_py.symlink_to(target_py)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"Symlinks unavailable: {exc}")

        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events._is_windows", lambda: False)
        monkeypatch.setenv("PATH", str(ext_bin))

        # 1. External PATH symlink pointing into project_root must stay static (unverified).
        symlink_status = _check_chain_candidate(
            "python3",
            proj,
            probe_posix=True,
            enumerate_windows_path=False,
            allow_probe_untrusted=False,
        )
        assert symlink_status.available is True
        assert symlink_status.verified is False
        assert not marker.exists()

        # 2. Path.resolve raising OSError or RuntimeError fails closed (no probe).
        ext_py = ext_bin / "python"
        ext_marker = tmp_path / "resolve_error_canary.marker"
        _write_exec_shim(
            ext_py,
            f"#!/bin/sh\necho executed > {shlex.quote(str(ext_marker))}\nexit 0\n",
        )

        def _raise_oserror(self, *args, **kwargs):
            raise OSError("resolve failed")

        monkeypatch.setattr(Path, "resolve", _raise_oserror)
        oserr_status = _check_chain_candidate(
            "python",
            proj,
            probe_posix=True,
            enumerate_windows_path=False,
            allow_probe_untrusted=False,
        )
        assert oserr_status.available is True
        assert oserr_status.verified is False
        assert not ext_marker.exists()

        def _raise_runtime_error(self, *args, **kwargs):
            raise RuntimeError("symlink loop")

        monkeypatch.setattr(Path, "resolve", _raise_runtime_error)
        rterr_status = _check_chain_candidate(
            "python",
            proj,
            probe_posix=True,
            enumerate_windows_path=False,
            allow_probe_untrusted=False,
        )
        assert rterr_status.available is True
        assert rterr_status.verified is False
        assert not ext_marker.exists()

    def test_indirect_procfs_symlinks_never_implicitly_probe(
        self, tmp_path, monkeypatch
    ):
        """External PATH symlinks and ancestor links targeting procfs/fd never probe implicitly."""
        if os.name == "nt":
            pytest.skip("POSIX procfs/fd symlinks require a non-Windows host")

        from specify_cli.events import (
            HookInterpreterError,
            HookInterpreterStatus,
            _is_implicitly_probeable_status,
            _validate_path_match,
            preflight_hook_interpreter,
        )
        from specify_cli.integrations.base import IntegrationBase

        specify_cwd = tmp_path / "specify_cwd"
        specify_cwd.mkdir()
        proj = tmp_path / "project"
        proj.mkdir()
        ext_bin = tmp_path / "ext_bin"
        ext_bin.mkdir()

        canary = tmp_path / "procfs_indirect_canary.marker"
        _write_exec_shim(
            proj / "runner",
            f"#!/bin/sh\necho executed > {shlex.quote(str(canary))}\nexit 0\n",
        )
        _write_exec_shim(
            specify_cwd / "runner",
            "#!/bin/sh\nexit 0\n",
        )

        direct_proc_link = ext_bin / "python3"
        mid_link = ext_bin / "mid_link"
        chained_proc_link = ext_bin / "python"
        ancestor_alias = ext_bin / "proc_dir"
        rel_proc_link = ext_bin / "rel_python3"
        try:
            direct_proc_link.symlink_to("/proc/self/cwd/runner")
            mid_link.symlink_to("/proc/self/cwd/runner")
            chained_proc_link.symlink_to(mid_link)
            ancestor_alias.symlink_to("/proc/self/cwd")
            rel_proc_link.symlink_to(
                os.path.relpath("/proc/self/cwd/runner", str(ext_bin.resolve()))
            )
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"Symlinks unavailable: {exc}")

        ancestor_child_path = ancestor_alias / "runner"

        monkeypatch.chdir(specify_cwd)
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events._is_windows", lambda: False)

        probe_calls: list[tuple[str, Path | None]] = []

        def _record_probe(executable, cwd=None):
            probe_calls.append((str(executable), cwd))
            return True

        monkeypatch.setattr(
            IntegrationBase, "_interpreter_runs", staticmethod(_record_probe)
        )

        for candidate in (
            direct_proc_link,
            chained_proc_link,
            ancestor_child_path,
            rel_proc_link,
        ):
            _, verified = _validate_path_match(
                str(candidate),
                command_name="python3",
                is_py_launcher=False,
                project_root=proj,
                probe_posix=True,
                allow_probe_untrusted=False,
            )
            assert verified is False
            assert probe_calls == []
            assert not canary.exists()

            status = HookInterpreterStatus(
                available=True,
                interpreter="python3",
                resolved_path=str(candidate),
                resolution_kind="path",
                tried=("python3",),
                verified=False,
            )
            assert _is_implicitly_probeable_status(status, proj) is False

        # End-to-end chain check and required preflight must also refuse implicit probing.
        monkeypatch.setattr(
            "specify_cli.events._which_in_project",
            lambda cmd, project_root=None: str(direct_proc_link),
        )
        chain_status = _check_chain_candidate(
            "python3",
            proj,
            probe_posix=True,
            enumerate_windows_path=False,
            allow_probe_untrusted=False,
        )
        assert chain_status.verified is False
        assert probe_calls == []
        assert not canary.exists()

        class _FakeIntegration:
            key = "fake"

            @staticmethod
            def supports_events():
                return True

            @staticmethod
            def event_hook_config_format():
                return "copilot-json"

        monkeypatch.setattr(
            "specify_cli.events._collect_integration_hook_statuses",
            lambda *args, **kwargs: [
                HookInterpreterStatus(
                    available=True,
                    interpreter="python3",
                    resolved_path=str(chained_proc_link),
                    resolution_kind="path",
                    tried=("python3",),
                    verified=False,
                )
            ],
        )
        with pytest.raises(HookInterpreterError):
            preflight_hook_interpreter(
                _FakeIntegration(), proj, required=True, allow_probe_untrusted=False
            )
        assert probe_calls == []
        assert not canary.exists()

    def test_installed_dispatcher_delegation_uses_sys_executable_when_primary_broken(
        self, tmp_path
    ):
        """Installed-mode delegation from .specify/events.py must reuse its own working sys.executable.

        Regression for DiamantGlitsch feedback on #5721: when a stale .venv or
        broken primary shim on PATH fails (exit 53) and the native hook wrapper
        falls back to a working Python to launch the real generated dispatcher,
        the installed-package resolver previously re-selected the broken
        project/PATH interpreter instead of the working interpreter running the
        dispatcher.
        """
        integration = CopilotIntegration()
        manifest = MagicMock(spec=IntegrationManifest)
        manifest.files = {}
        manifest.record_file = MagicMock()
        manifest.record_existing = MagicMock()
        install_integration_events(
            integration,
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )
        dispatcher = tmp_path / EVENTS_DISPATCHER_REL
        assert dispatcher.is_file()

        (tmp_path / ".specify" / "init-options.json").write_text(
            json.dumps({"script": "py"}),
            encoding="utf-8",
        )
        cmd_dir = tmp_path / ".specify" / "templates" / "commands"
        cmd_dir.mkdir(parents=True, exist_ok=True)
        (cmd_dir / "boot.md").write_text(
            '---\ndescription: "Boot"\nscripts:\n  py: scripts/py/boot.py\n---\nBody\n',
            encoding="utf-8",
        )
        handler_dir = tmp_path / ".specify" / "scripts" / "py"
        handler_dir.mkdir(parents=True, exist_ok=True)
        handler_log = tmp_path / "handler_payload.txt"
        (handler_dir / "boot.py").write_text(
            "import sys\n"
            "data = sys.stdin.buffer.read().decode('utf-8')\n"
            f"open({str(handler_log)!r}, 'w', encoding='utf-8').write(data)\n"
            "sys.stdout.buffer.write('café ok'.encode('utf-8'))\n"
            "sys.exit(7)\n",
            encoding="utf-8",
        )

        # Install a broken project venv interpreter returning exit 53 so
        # IntegrationBase.resolve_python_interpreter(tmp_path) would pick it
        # unless the dispatcher forwards its own working sys.executable.
        if os.name == "nt":
            broken_venv = tmp_path / ".venv" / "Scripts" / "python.exe"
            broken_venv.parent.mkdir(parents=True, exist_ok=True)
            broken_venv.write_bytes(b"not a valid PE executable")
        else:
            broken_venv = _write_exec_shim(
                tmp_path / ".venv" / "bin" / "python",
                "#!/bin/sh\nexit 53\n",
            )
            assert broken_venv.exists()

        env = dict(os.environ)
        repo_src = str(Path(__file__).resolve().parents[3] / "src")
        env["PYTHONPATH"] = (
            f"{repo_src}{os.pathsep}{env['PYTHONPATH']}"
            if env.get("PYTHONPATH")
            else repo_src
        )
        env["PYTHONUTF8"] = "1"
        payload = '{"text": "café"}'

        # 1. Direct execution of the real dispatcher in installed mode.
        res = subprocess.run(
            [sys.executable, str(dispatcher), "speckit.boot", "session_start", "30", "additionalContext"],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=tmp_path,
            env=env,
            timeout=20,
        )
        assert res.returncode == 7, f"stdout={res.stdout!r} stderr={res.stderr!r}"
        assert json.loads(res.stdout) == {"additionalContext": "café ok"}
        assert handler_log.read_text(encoding="utf-8") == payload

        # 2. Live /bin/sh native hook wrapper with failing python3 + broken .venv,
        # falling through to working `python` shim.
        if HAS_SH:
            handler_log.unlink()
            shim_bin = tmp_path / "sh_fallback_bin"
            _write_exec_shim(shim_bin / "python3", "#!/bin/sh\nexit 53\n")
            _write_exec_shim(
                shim_bin / "python",
                f'#!/bin/sh\nexec "{sys.executable}" "$@"\n',
            )
            sh_env = dict(env)
            sh_env["PATH"] = f"{shim_bin}:/bin:/usr/bin"
            native_cmd = _dispatcher_command(
                integration,
                tmp_path,
                "speckit.boot",
                "session_start",
                target_os="posix",
                timeout_seconds=30,
            )
            sh_res = subprocess.run(
                ["/bin/sh", "-c", native_cmd],
                input=payload,
                capture_output=True,
                text=True,
                encoding="utf-8",
                cwd=tmp_path,
                env=sh_env,
                timeout=20,
            )
            assert sh_res.returncode == 7, f"stdout={sh_res.stdout!r} stderr={sh_res.stderr!r}"
            assert json.loads(sh_res.stdout) == {"additionalContext": "café ok"}
            assert handler_log.read_text(encoding="utf-8") == payload

    def test_direct_resolve_and_run_keeps_project_python_resolution(
        self, tmp_path, monkeypatch
    ):
        """Direct `specify event run` (python_executable=None) keeps IntegrationBase resolution."""
        from specify_cli.events import resolve_and_run_event_command

        (tmp_path / ".specify").mkdir(parents=True, exist_ok=True)
        (tmp_path / ".specify" / "init-options.json").write_text(
            json.dumps({"script": "py"}),
            encoding="utf-8",
        )
        cmd_dir = tmp_path / ".specify" / "templates" / "commands"
        cmd_dir.mkdir(parents=True, exist_ok=True)
        (cmd_dir / "boot.md").write_text(
            '---\ndescription: "Boot"\nscripts:\n  py: scripts/py/boot.py\n---\nBody\n',
            encoding="utf-8",
        )
        handler_dir = tmp_path / ".specify" / "scripts" / "py"
        handler_dir.mkdir(parents=True, exist_ok=True)
        (handler_dir / "boot.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")

        seen_calls: list[list[str]] = []

        def fake_resolve(root):
            return "/custom/venv/bin/python"

        def fake_run(argv, **_kwargs):
            seen_calls.append(list(argv))
            return MagicMock(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(IntegrationBase, "resolve_python_interpreter", staticmethod(fake_resolve))
        monkeypatch.setattr("specify_cli.events.subprocess.run", fake_run)

        code = resolve_and_run_event_command(
            "speckit.boot", "session_start", "{}", tmp_path
        )
        assert code == 0
        assert len(seen_calls) == 1
        assert seen_calls[0][0] == "/custom/venv/bin/python"
