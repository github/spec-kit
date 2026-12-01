"""Interpreter resolution and executable generated-hook regressions."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import venv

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
    expected = str(tmp_path / candidate) if location == "relative" else candidate
    assert hooks.resolve_hook_interpreter(tmp_path) == (
        (expected,) if working else None
    )
    assert calls[0][0][0] == expected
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
    expected = str(tmp_path / candidate) if location == "relative" else candidate
    assert hooks.resolve_hook_interpreter(tmp_path) == (
        (expected,) if working else None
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
@pytest.mark.parametrize("invoke", [True, False])
def test_opencode_generated_plugin_executes_or_reports_missing_interpreter(
    tmp_path, working, invoke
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
        "console.log('factory loaded');"
        "const output={system:[]};"
        "await hooks['experimental.chat.system.transform']("
        + ("{sessionID:'demo'}" if invoke else "{}")
        + ",output);"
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
    assert "factory loaded" in result.stdout, result.stderr
    if not invoke:
        assert result.returncode == 0, result.stderr
        assert "context-from-hook" not in result.stdout
    elif working:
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


@pytest.mark.parametrize("target", ["windows", "cmd"])
def test_powershell_default_candidates_use_launcher_only_path(tmp_path, target):
    from specify_cli.hook_interpreters import render_hook_command

    powershell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell unavailable")
    binary = tmp_path / "bin"
    binary.mkdir()
    if os.name == "nt":
        launcher = shutil.which("py.exe")
        if not launcher:
            pytest.skip("Windows Python launcher unavailable")
        shutil.copy2(launcher, binary / "py.exe")
    else:
        launcher = binary / "py"
        launcher.write_text(
            "#!/bin/sh\n[ \"$1\" = '-3' ] || exit 12\nshift\n"
            f'exec {shlex.quote(sys.executable)} "$@"\n',
            encoding="utf-8",
        )
        launcher.chmod(0o755)
    script = tmp_path / "hook.py"
    script.write_text("import sys\nprint(sys.stdin.read())\n", encoding="utf-8")
    command = render_hook_command(
        [str(script)], target_os=target, project_root=str(tmp_path), running=""
    )
    args = (
        ["-EncodedCommand", command.split()[-1]]
        if target == "cmd"
        else ["-Command", command]
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", *args],
        env={**os.environ, "PATH": str(binary)},
        input="launcher-only",
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "launcher-only"


def test_powershell_default_candidates_relocate_project_venv(tmp_path):
    from specify_cli.hook_interpreters import render_hook_command

    powershell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell unavailable")
    project = tmp_path / "original project"
    venv.EnvBuilder(with_pip=False).create(project / ".venv")
    script = project / "hook.py"
    script.write_text("import sys\nprint(sys.prefix)\n", encoding="utf-8")
    relocated = tmp_path / "relocated project"
    project.rename(relocated)
    command = render_hook_command(
        ["hook.py"], target_os="windows", project_root=str(relocated), running=""
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", command],
        cwd=tmp_path,
        env={**os.environ, "PATH": ""},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    from pathlib import Path

    assert Path(result.stdout.strip()).samefile(relocated / ".venv")


@pytest.mark.parametrize("target", ["windows", "cmd"])
def test_powershell_preserves_typographic_quotes(tmp_path, monkeypatch, target):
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
    arguments = ["left\u2018right", "left\u2019right", "a\u201cb\u201d", "plain'quote"]
    command = hooks.render_hook_command(
        [str(script), *arguments], target_os=target, project_root=str(tmp_path)
    )
    args = (
        ["-EncodedCommand", command.split()[-1]]
        if target == "cmd"
        else ["-Command", command]
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == arguments


@pytest.mark.skipif(os.name == "nt", reason="POSIX timer fixture")
@pytest.mark.parametrize("path_timer", [True, False])
def test_posix_probe_handles_missing_absolute_timer(
    tmp_path, monkeypatch, path_timer
):
    from specify_cli import hook_interpreters as hooks

    monkeypatch.setattr(
        hooks, "interpreter_candidates", lambda **kw: [(sys.executable,)]
    )
    binary = tmp_path / "bin"
    binary.mkdir()
    if path_timer:
        (binary / "sleep").symlink_to(shutil.which("sleep"))
    command = hooks.render_hook_command(
        ["-c", "print('working')"], target_os="posix", project_root=str(tmp_path)
    ).replace("/bin/sleep", str(tmp_path / "missing-sleep"))
    result = subprocess.run(
        ["/bin/sh", "-c", command],
        env={**os.environ, "PATH": str(binary)},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if path_timer:
        assert result.returncode == 0, result.stderr
        assert result.stdout == "working\n"
    else:
        assert result.returncode == 127
        assert "sleep" in result.stderr and "retry" in result.stderr


@pytest.mark.parametrize("fallback", [True, False])
def test_powershell_probe_timeout_reaps_and_preserves_input(
    tmp_path, monkeypatch, fallback
):
    from specify_cli import hook_interpreters as hooks

    powershell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell unavailable")
    marker = tmp_path / "probe.pid"
    blocked = tmp_path / "blocked probe.ps1"
    blocked.write_text(
        "[IO.File]::WriteAllText($env:SPECKIT_TEST_PROBE_PID, [string]$PID)\n"
        "Start-Sleep -Seconds 30\n",
        encoding="utf-8",
    )
    candidates = [
        (powershell, "-NoProfile", "-NonInteractive", "-File", str(blocked))
    ]
    if fallback:
        candidates.append((sys.executable,))
    monkeypatch.setattr(hooks, "PROBE_TIMEOUT", 3 if os.name == "nt" else 1)
    monkeypatch.setattr(hooks, "interpreter_candidates", lambda **kw: candidates)
    command = hooks.render_hook_command(
        ["-c", "import sys; print(sys.stdin.read()); sys.exit(7)"],
        target_os="windows",
        project_root=str(tmp_path),
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", command],
        env={**os.environ, "SPECKIT_TEST_PROBE_PID": str(marker)},
        input="once",
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert marker.exists(), result.stderr
    pid = int(marker.read_text(encoding="utf-8"))
    cleanup = subprocess.run(
        [
            powershell, "-NoProfile", "-NonInteractive", "-Command",
            (
                f"$p = Get-Process -Id {pid} -ErrorAction SilentlyContinue; "
                "if ($p) { $p.Kill(); exit 1 }; exit 0"
            ),
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert cleanup.returncode == 0, "timed-out probe was not reaped"
    if fallback:
        assert result.returncode == 7, result.stderr
        assert result.stdout.strip() == "once"
    else:
        assert result.returncode == 127
        assert not result.stdout
        assert "hook interpreter" in result.stderr and "retry" in result.stderr


@pytest.mark.skipif(os.name != "nt", reason="Windows executable lookup")
@pytest.mark.parametrize("working", [True, False])
def test_windows_relative_probe_uses_project_not_callers_venv(
    tmp_path, monkeypatch, working
):
    from specify_cli import hook_interpreters as hooks

    project = tmp_path / "project"
    project.mkdir()
    caller = tmp_path / "caller"
    venv.EnvBuilder(with_pip=False).create(caller / ".venv")
    if working:
        venv.EnvBuilder(with_pip=False).create(project / ".venv")
    relative = ".venv/Scripts/python.exe"
    monkeypatch.setattr(
        hooks, "interpreter_candidates", lambda **kw: [(relative,)]
    )
    with monkeypatch.context() as scoped:
        scoped.chdir(caller)
        assert hooks.resolve_hook_interpreter(project) == (
            (str(project / relative),) if working else None
        )


@pytest.mark.parametrize("exit_code", [0, 7])
def test_project_venv_without_specify_uses_available_full_resolver(tmp_path, exit_code):
    from pathlib import Path

    from specify_cli.events import _EVENTS_DISPATCHER_TEMPLATE

    project = tmp_path / "project"
    venv.EnvBuilder(with_pip=False).create(project / ".venv")
    template = project / ".specify/templates/commands/demo.md"
    template.parent.mkdir(parents=True)
    template.write_text(
        "---\nscripts: {py: scripts/boot.py}\n---\n", encoding="utf-8"
    )
    script = project / ".specify/scripts/boot.py"
    script.parent.mkdir()
    script.write_text(
        "import json,sys\nfrom pathlib import Path\n"
        "with Path('ran').open('a') as f:\n"
        "    f.write(json.dumps([sys.prefix, sys.stdin.read()])+'\\n')\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    (project / ".specify/events.py").write_text(
        _EVENTS_DISPATCHER_TEMPLATE, encoding="utf-8"
    )
    if os.name == "nt":
        powershell = shutil.which("powershell.exe")
        if not powershell:
            pytest.skip("Windows PowerShell unavailable")
        target = "windows"
        prefix = [powershell, "-NoProfile", "-NonInteractive", "-Command"]
    else:
        target = "posix"
        prefix = ["/bin/sh", "-c"]
    command = _dispatcher_command(
        CopilotIntegration(), project, "speckit.demo", "stop", target_os=target
    )
    result = subprocess.run(
        [*prefix, command],
        cwd=project,
        env={**os.environ, "PYTHONPATH": "", "PATH": ""},
        input="payload",
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == exit_code, result.stderr
    records = (project / "ran").read_text().splitlines()
    assert len(records) == 1
    prefix, payload = json.loads(records[0])
    assert Path(prefix).samefile(project / ".venv")
    assert payload == "payload"


@pytest.mark.parametrize("key", ["copilot", "gemini", "vibe"])
def test_native_deadline_reserves_all_resolution_stages(tmp_path, key):
    import tomllib

    from specify_cli.events import install_integration_events
    from specify_cli.hook_interpreters import PROBE_TIMEOUT, interpreter_candidates
    from specify_cli.integrations import get_integration
    from specify_cli.integrations.manifest import IntegrationManifest

    integration = get_integration(key)
    install_integration_events(
        integration, tmp_path, IntegrationManifest(key, tmp_path),
        {"pre_tool_use": [{"command": "speckit.demo", "timeout": 1}]},
    )
    content = (tmp_path / integration.events_config_file).read_text(encoding="utf-8")
    data = tomllib.loads(content) if key == "vibe" else json.loads(content)
    deadlines = []

    def collect(value):
        if isinstance(value, dict):
            for name, child in value.items():
                if name in {"timeout", "timeoutSec"} and isinstance(child, int):
                    deadlines.append(child)
                else:
                    collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    collect(data)
    assert deadlines
    # Native launch, full-resolver delegation, then Python-handler resolution.
    required = 1 + 3 * len(interpreter_candidates(windows=True)) * PROBE_TIMEOUT + 5
    unit = 1000 if getattr(integration, "events_timeout_unit", "s") == "ms" else 1
    assert all(deadline >= required * unit for deadline in deadlines)


def test_full_resolver_probe_matches_dispatcher_import_path(tmp_path, monkeypatch):
    import runpy
    from pathlib import Path

    from specify_cli.events import _EVENTS_DISPATCHER_TEMPLATE

    project = tmp_path / "project"
    venv.EnvBuilder(with_pip=False).create(project / ".venv")
    interpreter = project / ".venv" / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python"
    )
    package = project / "specify_cli"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "events.py").write_text(
        "EVENT_SCRIPT_PATH_CONFINEMENT = True\n", encoding="utf-8"
    )
    dispatcher = project / ".specify/events.py"
    dispatcher.parent.mkdir()
    dispatcher.write_text(_EVENTS_DISPATCHER_TEMPLATE, encoding="utf-8")
    namespace = runpy.run_path(str(dispatcher))
    run = subprocess.run
    probes = []
    dispatched = []

    def run_candidate(argv, **kwargs):
        if "-c" in argv:
            if Path(argv[0]) == interpreter:
                probes.append(argv)
                return run(argv, **kwargs)
            return subprocess.CompletedProcess(argv, 1)
        dispatched.append(argv)
        return subprocess.CompletedProcess(argv, 99)

    monkeypatch.setenv("PYTHONPATH", "")
    monkeypatch.setattr(subprocess, "run", run_candidate)
    assert namespace["_delegate_full_resolver"](project, "payload", 1) is None
    assert len(probes) == 1
    assert not dispatched
