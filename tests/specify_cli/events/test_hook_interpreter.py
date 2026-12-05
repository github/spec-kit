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

HAS_SH = shutil.which("sh") is not None
POWERSHELL_EXE = (
    shutil.which("pwsh")
    or (shutil.which("powershell.exe") if os.name == "nt" else None)
    or (shutil.which("powershell") if os.name == "nt" else None)
)


def _write_exec_shim(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8", newline="\n")
    path.chmod(0o755)
    return path


def _install_echo_dispatcher_project(tmp_path: Path, *, exit_code: int = 0) -> None:
    """Create a tiny .specify/events.py that records argv and piped stdin."""
    dispatcher = tmp_path / EVENTS_DISPATCHER_REL
    dispatcher.parent.mkdir(parents=True, exist_ok=True)
    dispatcher.write_text(
        "import json, os, sys\n"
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
        venv_py.write_text("", encoding="utf-8")

        monkeypatch.setattr(
            IntegrationBase, "_interpreter_runs", staticmethod(lambda path: True)
        )
        for spelling in (".venv/Scripts/python.exe", r".venv\Scripts\python.exe"):
            status = check_hook_interpreter(spelling, tmp_path)
            assert status.available is True
            assert status.resolution_kind == "venv"

        monkeypatch.setattr(
            IntegrationBase, "_interpreter_runs", staticmethod(lambda path: False)
        )
        assert (
            check_hook_interpreter(".venv/Scripts/python.exe", tmp_path).available
            is False
        )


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
        exe.write_text("", encoding="utf-8")

        monkeypatch.setattr(
            IntegrationBase, "_interpreter_runs", staticmethod(lambda path: True)
        )
        ok = check_hook_interpreter(str(exe), tmp_path)
        assert ok.available is True
        assert ok.resolution_kind == "absolute"

        monkeypatch.setattr(
            IntegrationBase, "_interpreter_runs", staticmethod(lambda path: False)
        )
        assert check_hook_interpreter(str(exe), tmp_path).available is False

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
        assert "$null | & $c" in cmd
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
        venv_py.write_text("", encoding="utf-8")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: r"C:\Windows\py.exe" if name == "py" else None,
        )
        assert _resolve_interpreter(tmp_path) == ".venv/Scripts/python.exe"

    def test_host_never_hardcodes_ephemeral_sys_executable_when_path_empty(
        self, tmp_path, monkeypatch
    ):
        """Under uvx with no system Python on PATH, emit portable default instead of uvx path."""
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)
        monkeypatch.setattr(
            "specify_cli.events.sys.executable",
            "/tmp/uv-ephemeral/archive-v0/abc/bin/python",
        )
        assert _resolve_interpreter(tmp_path) == "python3"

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

        # 4. Project .venv/bin/python takes precedence over PATH python3!
        _write_exec_shim(
            tmp_path / ".venv" / "bin" / "python",
            f'#!/bin/sh\nSHIM_TAG=venv exec {real_py} "$@"\n',
        )
        res = run_with_bin(bin_python3)
        assert res.returncode == 0, res.stderr
        assert json.loads(res.stdout)["tag"] == "venv"
        (tmp_path / ".venv" / "bin" / "python").unlink()

        # 5. Missing all interpreters -> actionable stderr and exit 127.
        empty_bin = tmp_path / "bin_empty"
        empty_bin.mkdir()
        res = run_with_bin(empty_bin)
        assert res.returncode == 127
        assert "no Python 3 interpreter found" in res.stderr

        # 6. Non-zero exit code from dispatcher propagates (no fallback re-run).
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
        shim_dir = tmp_path / "shims"
        shim_dir.mkdir()
        if os.name == "nt":
            # Stub python.cmd exits 9009 (Store alias); py.cmd forwards -3 to sys.executable.
            (shim_dir / "python.cmd").write_text("@echo off\r\nexit /b 9009\r\n", encoding="utf-8")
            (shim_dir / "py.cmd").write_text(
                f'@echo off\r\nif "%~1"=="-3" (\r\n  shift\r\n  set SHIM_TAG=win-py3\r\n  "{sys.executable}" %2 %3 %4 %5 %6 %7\r\n  exit /b %ERRORLEVEL%\r\n)\r\nexit /b 103\r\n',
                encoding="utf-8",
            )
            env = {**os.environ, "PATH": f"{shim_dir};{os.environ.get('PATH', '')}"}
        else:
            _write_exec_shim(shim_dir / "python", "#!/bin/sh\nexit 9009\n")
            _write_exec_shim(
                shim_dir / "py",
                f'#!/bin/sh\nif [ "$1" = "-3" ]; then shift; SHIM_TAG=win-py3 exec {shlex.quote(sys.executable)} "$@"; fi\nexit 103\n',
            )
            env = {**os.environ, "PATH": str(shim_dir)}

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
