"""Interpreter resolution and executable generated-hook regressions."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys

import pytest

from specify_cli.events import _dispatcher_command
from specify_cli.integrations.copilot import CopilotIntegration


def test_generated_posix_hook_falls_back_to_python(tmp_path):
    """Regression: a python-only PATH cannot run the old python3 command."""
    if os.name == "nt":
        pytest.skip("POSIX executable fixture")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python").symlink_to(sys.executable)
    dispatcher = tmp_path / ".specify" / "events.py"
    dispatcher.parent.mkdir()
    dispatcher.write_text("print('hook executed')\n", encoding="utf-8")
    command = _dispatcher_command(
        CopilotIntegration(), tmp_path, "speckit.demo", "stop", target_os="posix"
    )
    result = subprocess.run(
        ["/bin/sh", "-c", command],
        cwd=tmp_path,
        env={**os.environ, "PATH": str(bin_dir)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "hook executed\n"


def test_generated_windows_hook_supports_launcher(tmp_path):
    command = _dispatcher_command(
        CopilotIntegration(), tmp_path, "speckit.demo", "stop", target_os="windows"
    )
    assert "'py'" in command
    assert "'-3'" in command


@pytest.mark.parametrize("location", ["PATH", "relative", "absolute"])
@pytest.mark.parametrize("working", [True, False])
def test_resolution_probes_location(tmp_path, monkeypatch, location, working):
    from specify_cli import hook_interpreters as hooks

    candidate = {
        "PATH": "python3",
        "relative": ".venv/bin/python",
        "absolute": str(tmp_path / "absolute python"),
    }[location]
    monkeypatch.setattr(hooks, "interpreter_candidates", lambda **kw: [(candidate,)])
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0 if working else 1)

    monkeypatch.setattr(hooks.subprocess, "run", run)
    assert hooks.resolve_hook_interpreter(tmp_path) == (
        (candidate,) if working else None
    )
    assert calls[0][0][0] == candidate
    assert calls[0][1]["cwd"] == tmp_path
    assert calls[0][1]["stdin"] == subprocess.DEVNULL
    assert calls[0][1]["timeout"] > 0


def test_windows_candidate_order_and_launcher_argv():
    from specify_cli.hook_interpreters import interpreter_candidates

    candidates = interpreter_candidates(windows=True, running="/current/python")
    assert candidates == [
        (".venv/bin/python",),
        (".venv/Scripts/python.exe",),
        ("python3",),
        ("python",),
        ("py", "-3"),
        ("/current/python",),
    ]


@pytest.mark.parametrize(
    "failure", [OSError("cannot execute"), subprocess.TimeoutExpired("python", 5)]
)
def test_bad_candidate_does_not_hide_working_fallback(tmp_path, monkeypatch, failure):
    from specify_cli import hook_interpreters as hooks

    monkeypatch.setattr(
        hooks, "interpreter_candidates", lambda **kw: [("bad",), ("py", "-3")]
    )

    def run(argv, **kwargs):
        if argv[0] == "bad":
            raise failure
        assert argv[:2] == ["py", "-3"]
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(hooks.subprocess, "run", run)
    assert hooks.resolve_hook_interpreter(tmp_path) == ("py", "-3")


@pytest.mark.skipif(os.name == "nt", reason="POSIX launch")
@pytest.mark.parametrize("exit_code", [0, 7])
def test_runtime_preserves_project_root_stdin_args_and_exit(tmp_path, exit_code):
    from specify_cli.hook_interpreters import render_hook_command

    root = tmp_path / "project with spaces"
    root.mkdir()
    interpreter = root / ".venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    interpreter.symlink_to(sys.executable)
    script = root / "hook.py"
    script.write_text(
        "import json,sys\n"
        "print(json.dumps([sys.argv[1:],sys.stdin.read()]))\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    command = render_hook_command(
        [str(script), "arg with spaces", "x;'$&"],
        target_os="posix",
        project_root=str(root),
        running="",
    )
    result = subprocess.run(
        ["/bin/sh", "-c", command],
        cwd=tmp_path,
        env={**os.environ, "PATH": ""},
        input="payload",
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == exit_code, result.stderr
    assert json.loads(result.stdout) == [["arg with spaces", "x;'$&"], "payload"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX launch")
def test_exhaustion_is_actionable_and_unsuccessful(tmp_path):
    from specify_cli.hook_interpreters import render_hook_command

    command = render_hook_command(
        ["never-run.py", "speckit.demo"],
        target_os="posix",
        project_root=str(tmp_path),
        running="",
    )
    result = subprocess.run(
        ["/bin/sh", "-c", command],
        env={**os.environ, "PATH": ""},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode != 0
    assert "interpreter" in result.stderr
    assert "python3" in result.stderr
    assert "PATH" in result.stderr
    assert "retry" in result.stderr
    assert not result.stdout


def test_powershell_launcher_only_preserves_arguments_and_no_retry(
    tmp_path, monkeypatch
):
    from specify_cli import hook_interpreters as hooks

    powershell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell unavailable")
    if os.name == "nt":
        launcher = shutil.which("py")
        if not launcher:
            pytest.skip("Windows Python launcher unavailable")
    else:
        launcher = tmp_path / "py"
        launcher.write_text(
            "#!/bin/sh\n[ \"$1\" = '-3' ] || exit 12\nshift\n"
            f'exec {shlex.quote(sys.executable)} "$@"\n',
            encoding="utf-8",
        )
        launcher.chmod(0o755)
    monkeypatch.setattr(
        hooks, "interpreter_candidates", lambda **kw: [(str(launcher), "-3")]
    )
    script = tmp_path / "hook with spaces.py"
    script.write_text(
        "import sys\nprint('|'.join(sys.argv[1:])+'|'+sys.stdin.read())\nsys.exit(9)\n",
        encoding="utf-8",
    )
    command = hooks.render_hook_command(
        [str(script), "a'b", "stop"],
        target_os="windows",
        project_root=str(tmp_path),
        running="",
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        input="payload",
        timeout=30,
        check=False,
    )
    assert result.returncode == 9, result.stderr
    assert result.stdout.strip() == "a'b|stop|payload"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink fixtures")
@pytest.mark.parametrize("location", ["PATH", "relative", "absolute"])
@pytest.mark.parametrize("working", [True, False])
def test_real_resolution_location(tmp_path, monkeypatch, location, working):
    from specify_cli import hook_interpreters as hooks

    binary = tmp_path / "bin" / "python"
    binary.parent.mkdir()
    if working:
        binary.symlink_to(sys.executable)
    candidate = {
        "PATH": "python",
        "relative": "bin/python",
        "absolute": str(binary),
    }[location]
    monkeypatch.setenv("PATH", str(binary.parent))
    monkeypatch.setattr(hooks, "interpreter_candidates", lambda **kw: [(candidate,)])
    assert hooks.resolve_hook_interpreter(tmp_path) == (
        (candidate,) if working else None
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell watchdog")
def test_generated_probe_timeout_falls_back(tmp_path, monkeypatch):
    from specify_cli import hook_interpreters as hooks

    blocked = tmp_path / "blocked"
    blocked.write_text("#!/bin/sh\nexec /bin/sleep 30\n", encoding="utf-8")
    blocked.chmod(0o755)
    monkeypatch.setattr(hooks, "PROBE_TIMEOUT", 1)
    monkeypatch.setattr(
        hooks,
        "interpreter_candidates",
        lambda **kw: [(str(blocked),), (sys.executable,)],
    )
    script = tmp_path / "hook.py"
    script.write_text("print('fallback')\n", encoding="utf-8")
    command = hooks.render_hook_command(
        [str(script)], target_os="posix", project_root=str(tmp_path), running=""
    )
    result = subprocess.run(
        ["/bin/sh", "-c", command],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "fallback\n"


@pytest.mark.parametrize("working", [True, False])
def test_opencode_generated_plugin_executes_or_reports_missing_interpreter(
    tmp_path, working
):
    from specify_cli.events import _build_opencode_plugin

    node = shutil.which("node")
    if not node:
        pytest.skip("Node unavailable")
    if os.name == "nt":
        pytest.skip("POSIX fixture with isolated PATH")
    project = tmp_path / "project"
    dispatcher = project / ".specify" / "events.py"
    dispatcher.parent.mkdir(parents=True)
    dispatcher.write_text("print('context-from-hook')\n", encoding="utf-8")
    interpreter = project / ".venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    if working:
        interpreter.symlink_to(sys.executable)
    plugin = tmp_path / "plugin.ts"
    content = _build_opencode_plugin(
        {"session_start": [{"command": "speckit.demo"}]},
        {"session_start": "experimental.chat.system.transform"},
    )
    # Remove only the generation-host fallback to test an exhausted runtime.
    content = content.replace(json.dumps(sys.executable), "''")
    plugin.write_text(content, encoding="utf-8")
    harness = (
        f"import factory from {json.dumps(plugin.as_uri())};"
        f"const hooks=await factory({{directory:{json.dumps(str(project))}}});"
        "const output={system:[]};"
        "await hooks['experimental.chat.system.transform']({sessionID:'demo'},output);"
        "console.log(JSON.stringify(output));"
    )
    result = subprocess.run(
        [node, "--input-type=module", "-e", harness],
        cwd=tmp_path,
        env={**os.environ, "PATH": ""},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if working:
        assert result.returncode == 0, result.stderr
        assert "context-from-hook" in result.stdout
    else:
        assert result.returncode != 0
        assert "hook interpreter" in result.stderr and "retry" in result.stderr


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink fixture")
@pytest.mark.parametrize("shell", ["posix", "windows"])
def test_generated_hook_relocates_and_finds_project_from_subdirectory(tmp_path, shell):
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if shell == "windows" and not powershell:
        pytest.skip("PowerShell unavailable")
    project = tmp_path / "original project"
    interpreter = project / ".venv/bin/python"
    interpreter.parent.mkdir(parents=True)
    interpreter.symlink_to(sys.executable)
    dispatcher = project / ".specify/events.py"
    dispatcher.parent.mkdir()
    dispatcher.write_text("print('relocated')\n", encoding="utf-8")
    command = _dispatcher_command(
        CopilotIntegration(), project, "speckit.demo", "stop", target_os=shell
    )
    relocated = tmp_path / "relocated project"
    project.rename(relocated)
    subdirectory = relocated / "nested/subdirectory"
    subdirectory.mkdir(parents=True)
    argv = (
        [powershell, "-NoProfile", "-NonInteractive", "-Command", command]
        if shell == "windows"
        else ["/bin/sh", "-c", command]
    )
    result = subprocess.run(
        argv,
        cwd=subdirectory,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "relocated"


@pytest.mark.parametrize("working", [True, False])
def test_powershell_candidate_failure_and_exhaustion(tmp_path, monkeypatch, working):
    from specify_cli import hook_interpreters as hooks

    powershell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell unavailable")
    candidates = [(str(tmp_path / "missing-python"),)]
    if working:
        candidates.append((sys.executable,))
    monkeypatch.setattr(hooks, "interpreter_candidates", lambda **kw: candidates)
    script = tmp_path / "hook.py"
    script.write_text("print('working fallback')\n", encoding="utf-8")
    command = hooks.render_hook_command(
        [str(script)], target_os="windows", project_root=str(tmp_path), running=""
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if working:
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "working fallback"
        assert not result.stderr
    else:
        assert result.returncode == 127
        assert not result.stdout
        assert "hook interpreter" in result.stderr and "retry" in result.stderr


def test_cmd_wrapper_preserves_shell_sensitive_arguments(tmp_path, monkeypatch):
    from specify_cli import hook_interpreters as hooks

    powershell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell unavailable")
    monkeypatch.setattr(
        hooks, "interpreter_candidates", lambda **kw: [(sys.executable,)]
    )
    script = tmp_path / "hook.py"
    script.write_text(
        "import json,sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8"
    )
    arguments = ["percent%PATH%", "ampersand&", "bang!", "quote'\""]
    command = hooks.render_hook_command(
        [str(script), *arguments], target_os="cmd", project_root=str(tmp_path)
    )
    assert "percent%PATH%" not in command
    if os.name == "nt":
        argv = [os.environ["COMSPEC"], "/c", command]
    else:
        argv = [
            powershell,
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            command.split()[-1],
        ]
    result = subprocess.run(
        argv, capture_output=True, text=True, timeout=30, check=False
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == arguments


@pytest.mark.parametrize("target", ["posix", "windows"])
def test_missing_runtime_project_root_is_actionable(tmp_path, target):
    from specify_cli.hook_interpreters import render_hook_command

    if target == "posix":
        if os.name == "nt":
            pytest.skip("POSIX shell")
        argv = ["/bin/sh", "-c"]
    else:
        powershell = shutil.which("powershell.exe") or shutil.which("pwsh")
        if not powershell:
            pytest.skip("PowerShell unavailable")
        argv = [powershell, "-NoProfile", "-NonInteractive", "-Command"]
    command = render_hook_command(
        [".specify/events.py"], target_os=target, project_root=".", running=""
    )
    result = subprocess.run(
        [*argv, command],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 127
    assert "project root" in result.stderr and "retry" in result.stderr
    assert not result.stdout


def test_handler_interpreter_failure_uses_existing_event_error_reporting(
    tmp_path, monkeypatch, capsys
):
    from specify_cli import events
    from specify_cli.hook_interpreters import interpreter_diagnostic

    monkeypatch.setattr(
        events, "_find_command_template", lambda *args: (tmp_path / "command.md", None)
    )

    def unavailable(*args):
        raise ValueError(interpreter_diagnostic("speckit.demo"))

    monkeypatch.setattr(events, "_resolve_event_command_argv", unavailable)
    assert (
        events.resolve_and_run_event_command("speckit.demo", "stop", "{}", tmp_path)
        == 2
    )
    error = capsys.readouterr().err
    assert "speckit.demo" in error and "hook interpreter" in error and "retry" in error
    assert "Traceback" not in error
